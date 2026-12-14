"""
Standalone Intraday Trading Desk Runner.
Runs completely independent of Swing and F&O.
"""

import time
from datetime import datetime
from ..market_hours import now_ist, market_open
from ..universe import get_universe_symbols
from .timing import IntradayTimingManager
from .position_manager import IntradayPositionManager
from .execution import IntradayExecution
from .orb_strategy import ORBDeskStrategy
from .router import IntradayMultiStrategyRouter
from .scanner import IntradayScanner


class IntradayDeskRunner:
    def __init__(self, db, provider, cfg=None, news_archive=None, risk_manager=None):
        self.news_archive = news_archive
        self.db = db
        self.provider = provider
        self.cfg = cfg or {}
        if risk_manager is not None:
            self.risk = risk_manager
        else:
            from ..risk import RiskManager
            self.risk = RiskManager(db, self.cfg)
        self.timing = IntradayTimingManager()
        self.execution = IntradayExecution(db, self.cfg)
        self.position_manager = IntradayPositionManager(db, self.execution, provider, self.cfg)
        self.strategy = IntradayMultiStrategyRouter(provider, self.cfg)
        self.scanner = IntradayScanner(provider, self.cfg)

    def run_cycle(self):
        """Execute one complete cycle for the Intraday desk."""
        now = now_ist()
        self.db.log("INFO", f"[Intraday Desk] Starting cycle at {now.strftime('%H:%M:%S')} IST")

        # 1. Manage active intraday positions (stops, targets, 15:10 IST square-off)
        closed = self.position_manager.manage(dt=now)
        if closed > 0:
            self.db.log("INFO", f"[Intraday Desk] Managed and closed {closed} intraday positions")

        # 2. Check market hours and entry window (09:30 - 14:45 IST)
        enforce_hours = self.cfg.get("execution", {}).get("enforce_market_hours", True)
        desks_cfg = self.cfg.get("desks", {})
        intra_cfg = desks_cfg.get("intraday", {}) if isinstance(desks_cfg, dict) else {}
        allow_midday = bool(intra_cfg.get("allow_midday", True)) if isinstance(intra_cfg, dict) else bool(desks_cfg.get("allow_midday", True) if isinstance(desks_cfg, dict) else True)
        if enforce_hours and (not market_open(now) or not self.timing.can_enter(now, allow_midday=allow_midday)):
            self.db.log("INFO", f"[Intraday Desk] Outside intraday entry window. Monitoring only.")
            return

        if not self.db.is_auto_trading_enabled():
            return

        # 2b. Fresh live-data gate before scanning for new entries
        if self.cfg.get("live_data", False):
            from ..data.validator import validate_live_provider_freshness
            fresh_ok, fresh_reason = validate_live_provider_freshness(self.provider, self.cfg)
            if not fresh_ok:
                self.db.log("WARN", f"[Intraday Desk] DATA STALENESS GATE: {fresh_reason}. New entries paused.")
                return

        # 3. Check max open intraday positions
        current_intraday = [p for p in self.db.positions() if p.get("product_type", "INTRADAY") == "INTRADAY"]
        account = self.db.account()
        starting = float(account.get("starting_capital", 100000.0) if account else 100000.0)
        cash = float(account.get("cash", starting) if account else starting)
        cfg_max = int(self.cfg.get("market", {}).get("max_open_positions", 5))
        is_hyper = bool(self.cfg.get("hyper_aggressive", False))
        # For micro-capital accounts (<= 2500), run 1 sniper trade; for small capital (<= 15000), run 2 focused trades
        if starting <= 2500.0:
            max_intra_positions = 1
        elif starting <= 15000.0:
            max_intra_positions = 2
        else:
            max_intra_positions = cfg_max
        if len(current_intraday) >= max_intra_positions:
            self.db.log("INFO", f"[Intraday Desk] Max open positions reached ({len(current_intraday)}/{max_intra_positions}). Monitoring active trades.")
            return

        # 4. Automated Market Regime Evaluation: Bot dynamically decides trade direction
        market_info = self.db.market()
        current_regime = str(market_info.get("regime", "Neutral"))
        current_regime_lower = current_regime.lower()

        # Shorting policy: Allowed only if config permits AND regime is confirmed strongly bearish
        allow_shorts_cfg = self.cfg.get("allow_shorts", "auto")
        regime_allows_short = any(k in current_regime_lower for k in ("strong bearish", "bearish trend", "downtrend"))
        can_short = (allow_shorts_cfg not in (False, "false")) and regime_allows_short

        # Buying policy: Suppress long entries during an active market crash
        can_buy = "strong bearish" not in current_regime_lower

        # 5. Scan candidates & evaluate ORB signals
        alloc = self.db.get_capital_allocation()
        intra_alloc_pct = alloc.get("intraday", 40.0) / 100.0
        if intra_alloc_pct <= 0.0:
            self.db.log("INFO", "[Intraday Desk] Intraday capital allocation is 0%. New entries paused.")
            return

        min_notional = float(self.cfg.get("risk", {}).get("min_trade_notional", 5000.0))

        universe = get_universe_symbols()
        candidates = self.scanner.scan_opening_candidates(universe[:50])
        for cand in candidates:
            if len(current_intraday) >= max_intra_positions:
                break

            sym = cand["symbol"]
            # Skip if already held in intraday
            existing = [p for p in current_intraday if p["symbol"] == sym]
            if existing:
                continue

            sig = self.strategy.evaluate(sym, market_regime=current_regime)
            if sig and sig.action in ("BUY", "SHORT"):
                # Adverse News Gate: Do not buy into corporate probes or fraud news
                catalyst_info = ""
                if sig.action == "BUY" and self.news_archive:
                    has_adverse, headline = self.news_archive.has_negative_material_news(sym)
                    if has_adverse:
                        self.db.log("WARN", f"[Intraday Desk] Adverse news detected for {sym}: '{headline}'. BUY blocked to preserve capital.")
                        continue
                    has_pos, pos_headline = self.news_archive.get_positive_material_news(sym)
                    if has_pos:
                        catalyst_info = f" [News Catalyst: {pos_headline[:45]}...]"

                # Automated Directional Gates
                if sig.action == "SHORT" and not can_short:
                    reason = "disabled in config" if allow_shorts_cfg in (False, "false") else f"market regime '{current_regime}' is not bearish"
                    self.db.log("INFO", f"[Intraday Desk] AUTOMATED REGIME GATE: Blocked SHORT on {sym} ({reason}). Preserving capital.")
                    continue

                if sig.action == "BUY" and not can_buy:
                    self.db.log("INFO", f"[Intraday Desk] AUTOMATED REGIME GATE: Blocked BUY on {sym} during {current_regime} crash.")
                    continue

                quote = self.provider.quote(sym)
                price = float(quote.get("price", cand["price"]))
                if price <= 0:
                    continue

                # Sized capital allocation: Hyper-aggressive sniper sizing deploys up to 88% cash across focused setups
                if is_hyper and starting <= 15000.0:
                    slot_alloc = (starting * intra_alloc_pct * 0.90) / float(max_intra_positions)
                    max_trade_cap = min(cash * 0.88, slot_alloc)
                else:
                    slot_alloc = (starting * intra_alloc_pct) / float(max_intra_positions)
                    max_trade_cap = min(cash * 0.90, slot_alloc)

                qty = int(max_trade_cap / price)
                # Institutional Affordability: For small capital (<= 15k), allow 1 share of high-conviction leader stocks up to desk allocation
                if qty <= 0 and starting <= 15000.0 and price <= (starting * intra_alloc_pct) and price <= cash:
                    qty = 1
                if qty <= 0:
                    self.db.log("INFO", f"[Intraday Desk] SIZING GATE: Skipped {sym} (price ₹{price:.2f} exceeds per-trade allocation ₹{max_trade_cap:.2f})")
                    continue

                trade_notional = qty * price
                # For micro/small-capital accounts, bypass high min_notional barrier for eligible single-share leader trades
                if starting <= 15000.0:
                    effective_min_notional = min(min_notional, price) if price >= 500.0 else min_notional
                else:
                    effective_min_notional = min(min_notional, price) if price >= 2000.0 else min_notional
                if trade_notional < effective_min_notional:
                    self.db.log("INFO", f"[Intraday Desk] SIZING GATE: Skipped {sym} (notional ₹{trade_notional:.2f} < minimum ₹{effective_min_notional:.2f})")
                    continue

                # Institutional Breathing Room Gate:
                # Stop loss must be at least 1.2% or 1.2x ATR away from entry price to prevent noise stop-outs.
                min_sl_dist = max(price * 0.012, 1.2 * float(getattr(sig, "atr", 0.0) or (price * 0.012)))
                max_sl_dist = price * 0.025 # Cap maximum initial risk at 2.5%

                if sig.action == "BUY":
                    raw_sl = float(sig.stop_loss or (price * 0.985))
                    effective_sl = min(raw_sl, price - min_sl_dist)
                    effective_sl = max(effective_sl, price - max_sl_dist)
                    risk = price - effective_sl
                    raw_tp = float(sig.target or (price * 1.045))
                    effective_tp = max(raw_tp, price + (2.0 * risk), round(price * 1.040, 2))
                    rr = round((effective_tp - price) / max(1e-6, risk), 2)
                    risk_proposal = {
                        "symbol": sym,
                        "action": "BUY",
                        "price": price,
                        "stop_loss": effective_sl,
                        "target": effective_tp,
                        "confidence": float(getattr(sig, "confidence", 75.0) or 75.0),
                        "risk_reward": rr,
                        "sector": getattr(sig, "sector", cand.get("sector", "Unknown")),
                        "adtv": cand.get("adtv"),
                        "product_type": "INTRADAY",
                    }
                    if self.risk.approve(risk_proposal, qty, regime_ctx={"allowed_sides": ["LONG", "SHORT"], "size_multiplier": 1.0}) != "APPROVE":
                        self.db.log("INFO", f"[Intraday Desk] RISK GATE: Rejected BUY {sym} (x{qty})")
                        continue

                    ok = self.execution.open_long(
                        sym, qty, price,
                        effective_sl,
                        effective_tp,
                        sig.atr or (price * 0.01),
                        adtv=cand.get("adtv"),
                        sector=risk_proposal["sector"],
                        strategy=getattr(sig, "strategy", "Intraday"),
                    )
                    if ok:
                        strat_name = getattr(sig, "strategy", "Intraday")
                        self.db.log("INFO", f"[Intraday Desk] ENTERED LONG {sym} qty={qty} at {price:.2f} [{strat_name}] (SL: ₹{effective_sl:.2f}, TP: ₹{effective_tp:.2f}, notional: ₹{trade_notional:.2f}){catalyst_info}")
                        current_intraday.append({"symbol": sym})
                elif sig.action == "SHORT":
                    raw_sl = float(sig.stop_loss or (price * 1.015))
                    effective_sl = max(raw_sl, price + min_sl_dist)
                    effective_sl = min(effective_sl, price + max_sl_dist)
                    risk = effective_sl - price
                    raw_tp = float(sig.target or (price * 0.955))
                    effective_tp = min(raw_tp, price - (2.0 * risk), round(price * 0.960, 2))
                    rr = round((price - effective_tp) / max(1e-6, risk), 2)
                    risk_proposal = {
                        "symbol": sym,
                        "action": "SHORT",
                        "price": price,
                        "stop_loss": effective_sl,
                        "target": effective_tp,
                        "confidence": float(getattr(sig, "confidence", 75.0) or 75.0),
                        "risk_reward": rr,
                        "sector": getattr(sig, "sector", cand.get("sector", "Unknown")),
                        "adtv": cand.get("adtv"),
                        "product_type": "INTRADAY",
                    }
                    if self.risk.approve(risk_proposal, qty, regime_ctx={"allowed_sides": ["LONG", "SHORT"], "size_multiplier": 1.0}) != "APPROVE":
                        self.db.log("INFO", f"[Intraday Desk] RISK GATE: Rejected SHORT {sym} (x{qty})")
                        continue

                    ok = self.execution.open_short(
                        sym, qty, price,
                        effective_sl,
                        effective_tp,
                        sig.atr or (price * 0.01),
                        adtv=cand.get("adtv"),
                        sector=risk_proposal["sector"],
                        strategy=getattr(sig, "strategy", "Intraday Short"),
                    )
                    if ok:
                        strat_name = getattr(sig, "strategy", "Intraday")
                        self.db.log("INFO", f"[Intraday Desk] ENTERED SHORT {sym} qty={qty} at {price:.2f} [{strat_name}] (SL: ₹{effective_sl:.2f}, TP: ₹{effective_tp:.2f}, notional: ₹{trade_notional:.2f})")
                        current_intraday.append({"symbol": sym})


def run_intraday_standalone():
    """CLI entry point for running only the Intraday Trading Desk."""
    import json
    from pathlib import Path
    from ..db import DB
    from ..data.demo_provider import DemoProvider as MockProvider

    root = Path(__file__).resolve().parent.parent.parent
    cfg_path = root / "config" / "default.json"
    with open(cfg_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    db = DB(str(root / "data" / "trader.db"))
    provider = MockProvider()
    runner = IntradayDeskRunner(db, provider, cfg)

    print("==================================================")
    print("   Tradng-Ai PRO: INTRADAY TRADING DESK (MIS)    ")
    print("   15:10 IST EOD Auto Square-Off Active           ")
    print("==================================================")
    while True:
        try:
            runner.run_cycle()
            time.sleep(5)
        except KeyboardInterrupt:
            print("\nIntraday Desk stopped by user.")
            break
        except Exception as e:
            print(f"[Intraday Desk Error]: {e}")
            time.sleep(5)


if __name__ == "__main__":
    run_intraday_standalone()
