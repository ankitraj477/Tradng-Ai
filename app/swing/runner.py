"""
Standalone Stocks / Swing Trading Desk Runner (CNC Cash Delivery).
Runs completely independent of Intraday and F&O.
Exempt from 15:10 IST EOD square-off; positions held 3 to 20 days.
"""

import time
from datetime import datetime
from ..market_hours import now_ist, market_open, holiday_name
from ..universe import get_universe_symbols
from .scanner import Stage2SwingScanner
from .pullback_strategy import SwingPullbackStrategy
from .execution import SwingExecution
from .position_manager import SwingPositionManager


class SwingDeskRunner:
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
        self.execution = SwingExecution(db, self.cfg)
        self.position_manager = SwingPositionManager(db, self.execution, provider, self.cfg)
        self.scanner = Stage2SwingScanner(provider, self.cfg)
        self.strategy = SwingPullbackStrategy(provider, self.cfg)
        self._scan_cache: tuple[float, list] = (0.0, [])
        self._reject_log_ts: dict[str, float] = {}

    def cycle(self):
        return self.run_cycle()

    def run_cycle(self):
        """Execute one complete cycle for the Swing Trading Desk."""
        now = now_ist()
        self.db.log("INFO", f"[Swing Desk] Starting cycle at {now.strftime('%H:%M:%S')} IST")

        # 1. Manage active swing delivery holdings (breakeven lock, dynamic multi-day runner, max 25-day hold)
        if now.weekday() < 5 and not holiday_name(now):
            today_date = now.strftime("%Y-%m-%d")
            last_held_date = self.db.get_setting("last_swing_held_date", "")
            if today_date != last_held_date:
                self.db.increment_all_swing_days_held()
                self.db.set_setting("last_swing_held_date", today_date)

        closed = self.position_manager.manage()
        if closed > 0:
            self.db.log("INFO", f"[Swing Desk] Managed and closed {closed} swing delivery positions")

        # 2. Check if auto trading is enabled BEFORE filling AMOs or placing entries
        if not self.db.is_auto_trading_enabled():
            return

        # 1b. If market is open, fill any pending After-Market Orders (AMOs)
        self._fill_pending_amos()

        # 2b. Fresh live-data gate before scanning for new entries (when market is open)
        if self.cfg.get("live_data", False) and market_open(now):
            from ..data.validator import validate_live_provider_freshness
            fresh_ok, fresh_reason = validate_live_provider_freshness(self.provider, self.cfg)
            if not fresh_ok:
                self.db.log("WARN", f"[Swing Desk] DATA STALENESS GATE: {fresh_reason}. New entries paused.")
                return

        # 3. Market Regime Gate (Minervini Rule #1: General Market Direction Confirmation)
        market_state = self.db.market()
        regime = str(market_state.get("regime", "BULLISH")).upper()
        if "STRONG BEARISH" in regime or "EXTREME VOLATILITY" in regime:
            self.db.log("INFO", f"[Swing Desk] General market regime is {regime}. New swing longs paused per Minervini Rule #1.")
            return

        # 4. Capital check for swing desk
        alloc = self.db.get_capital_allocation()
        swing_alloc_pct = alloc.get("swing", 40.0) / 100.0
        if swing_alloc_pct <= 0.0:
            self.db.log("INFO", "[Swing Desk] Swing capital allocation is 0%. New entries paused.")
            return
        account = self.db.account()
        cash = float(account.get("cash", 0.0)) if account else 0.0
        starting = float(account.get("starting_capital", 100000.0)) if account else 100000.0
        max_swing_desk_capital = min(starting * swing_alloc_pct, cash)

        # Count active swing positions + pending AMOs (max 3 concurrent swing holdings for focus)
        current_active = self.db.positions_by_product("SWING")
        pending_orders = [o for o in self.db.pending_orders() if str(o.get("product_type", "")).upper() == "SWING"]
        if (len(current_active) + len(pending_orders)) >= 3:
            self.db.log("INFO", f"[Swing Desk] Max concurrent swing holdings/orders reached ({len(current_active)} active, {len(pending_orders)} queued). Monitoring active trades.")
            return

        # 5. Scan for Stage 2 Trend Template & 20 EMA Pullback candidates (5-min cache avoids 50x 1y downloads/min)
        is_open = market_open(now)
        universe = get_universe_symbols()
        now_ts = time.time()
        cache_ttl = float(self.cfg.get("swing", {}).get("scan_cache_seconds", 300.0))
        if self._scan_cache[1] and (now_ts - self._scan_cache[0]) < cache_ttl:
            candidates = self._scan_cache[1]
        else:
            candidates = self.scanner.scan_stage2_candidates(universe[:50])
            self._scan_cache = (now_ts, candidates)

        for cand in candidates:
            # Re-check active swing count + pending orders inside loop
            current_active = self.db.positions_by_product("SWING")
            pending_orders = [o for o in self.db.pending_orders() if str(o.get("product_type", "")).upper() == "SWING"]
            if (len(current_active) + len(pending_orders)) >= 3:
                break

            sym = cand["symbol"]
            existing = [p for p in current_active if p["symbol"] == sym]
            if existing:
                continue

            already_queued = [o for o in pending_orders if o.get("symbol") == sym]
            if already_queued:
                continue

            # Institutional Risk Gate: Block swing entries on adverse material news (fraud, probe, downgrade)
            catalyst_note = ""
            if self.news_archive:
                has_adverse, headline = self.news_archive.has_negative_material_news(sym)
                if has_adverse:
                    self.db.log("WARN", f"[Swing Desk] Adverse news detected for {sym}: '{headline}'. Trade blocked to preserve capital.")
                    continue
                has_pos, pos_head = self.news_archive.get_positive_material_news(sym)
                if has_pos:
                    catalyst_note = f" + Catalyst: {pos_head[:40]}..."

            # Quality Filter: Minervini score must be >= 80
            if float(cand.get("score", 0)) < 80.0:
                continue

            setup = self.strategy.propose(cand)
            if not setup:
                continue
            setup["rr_ratio"] = setup.get("risk_reward", 2.5)

            price = float(setup["price"])
            per_trade_cap = min(max_swing_desk_capital / 3.0, cash * 0.30)
            qty = int(per_trade_cap / price)
            if qty <= 0:
                continue

            risk_proposal = {
                "symbol": sym,
                "action": "BUY",
                "price": price,
                "stop_loss": setup["stop_loss"],
                "target": setup["target"],
                "confidence": float(cand.get("score", 82.0) or 82.0),
                "risk_reward": float(setup.get("rr_ratio", 2.5) or 2.5),
                "sector": cand.get("sector", "Unknown"),
                "adtv": cand.get("adtv"),
                "product_type": "SWING",
            }
            if self.risk.approve(risk_proposal, qty, regime_ctx={"allowed_sides": ["LONG"], "size_multiplier": 1.0}) != "APPROVE":
                ts_now = time.time()
                if (ts_now - self._reject_log_ts.get(sym, 0.0)) >= 300.0:
                    self._reject_log_ts[sym] = ts_now
                    self.db.log("INFO", f"[Swing Desk] RISK GATE: Rejected BUY {sym} (x{qty})")
                continue

            ok = self.execution.buy_delivery(
                symbol=sym,
                qty=qty,
                price=price,
                stop_loss=setup["stop_loss"],
                target=setup["target"],
                sector=cand.get("sector", "Unknown"),
                adtv=cand.get("adtv"),
                strategy=setup.get("strategy", "Stage-2 20 EMA Pullback"),
            )
            if not ok:
                continue

            # Record AI Research / Decision Stream on Dashboard only after order/holding succeeded
            self.db.add_decision({
                "symbol": sym,
                "action": "BUY",
                "confidence": cand.get("score", 82),
                "strategy": "Stage-2 20 EMA Pullback",
                "reason": (
                    f"Stage-2 leader setup: Price ₹{price:.2f} testing 20 EMA with volume dry-up. "
                    f"52w High Proximity: ₹{cand.get('high_52w', 0):.2f}. "
                    f"Target: ₹{setup['target']:.2f} (+{((setup['target']-price)/price*100):.1f}%), "
                    f"SL: ₹{setup['stop_loss']:.2f} (-{((price-setup['stop_loss'])/price*100):.1f}%), "
                    f"R:R = 1:{setup.get('rr_ratio', 2.5):.1f}{catalyst_note}"
                ),
                "risk_decision": "APPROVED" if is_open else "QUEUED_RESEARCH"
            })

            if not is_open:
                self.db.log(
                    "INFO",
                    f"[Swing Desk] QUEUED AMO (Market Closed): {sym} qty={qty} @ ₹{price:.2f} "
                    f"(Target: ₹{setup['target']:.2f}, SL: ₹{setup['stop_loss']:.2f}). Scheduled for 09:15 AM IST open."
                )
            else:
                self.db.log(
                    "INFO",
                    f"[Swing Desk] OPENED CNC DELIVERY: {sym} qty={qty} @ ₹{price:.2f} "
                    f"(Target: ₹{setup['target']:.2f}, SL: ₹{setup['stop_loss']:.2f}, R:R {setup['rr_ratio']}x)"
                )

    def _fill_pending_amos(self):
        """When market is open, validate and fill eligible After-Market Orders into active holdings."""
        from ..market_hours import market_open
        if not market_open():
            return
        pending = self.db.pending_orders()
        for o in pending:
            if o.get("product_type") == "SWING" and o.get("action") == "BUY":
                sym = o["symbol"]
                qty = int(o["qty"])
                amo_price = float(o.get("price") or 0.0)
                sl = o.get("stop_loss")
                tp = o.get("target")

                if self.news_archive:
                    has_adverse, headline = self.news_archive.has_negative_material_news(sym)
                    if has_adverse:
                        self.db.cancel_order(o["id"], reason=f"Adverse overnight news: {headline[:80]}")
                        self.db.log("WARN", f"[AMO CANCELLED] Adverse news for {sym}: {headline}")
                        continue

                fill_price = None
                if self.provider and hasattr(self.provider, "quote"):
                    try:
                        q = self.provider.quote(sym)
                        if q and "price" in q:
                            fill_price = float(q["price"])
                    except Exception:
                        fill_price = None
                if fill_price is None:
                    fill_price = amo_price

                reject_reason = None
                if fill_price <= 0:
                    reject_reason = "Invalid open price"
                elif sl is not None and float(sl) > 0 and fill_price <= float(sl):
                    reject_reason = f"Open ₹{fill_price:.2f} breached stop-loss ₹{float(sl):.2f}"
                elif tp is not None and float(tp) > 0 and fill_price >= float(tp):
                    reject_reason = f"Open ₹{fill_price:.2f} already reached target ₹{float(tp):.2f}"
                elif amo_price > 0 and abs(fill_price - amo_price) / amo_price > 0.20:
                    reject_reason = f"Corporate-action/gap discontinuity >20% (AMO ₹{amo_price:.2f} -> ₹{fill_price:.2f})"
                elif amo_price > 0 and (fill_price - amo_price) / amo_price > 0.035:
                    reject_reason = f"Gap-up +{((fill_price - amo_price)/amo_price)*100:.1f}% exceeded +3.5% chase guard"

                if reject_reason:
                    self.db.cancel_order(o["id"], reason=reject_reason)
                    self.db.log("WARN", f"[AMO CANCELLED] {sym}: {reject_reason}")
                    continue

                active_swing = self.db.positions_by_product("SWING")
                if any(p.get("symbol") == sym for p in active_swing):
                    self.db.cancel_order(o["id"], reason="Symbol already held in Swing desk")
                    continue
                if len(active_swing) >= 3:
                    self.db.cancel_order(o["id"], reason="Max 3 concurrent swing positions reached")
                    continue

                rr = (float(tp) - fill_price) / max(fill_price - float(sl), 0.01) if (tp and sl and fill_price > float(sl)) else 2.5
                risk_prop = {
                    "symbol": sym,
                    "action": "BUY",
                    "price": fill_price,
                    "stop_loss": sl,
                    "target": tp,
                    "confidence": 80.0,
                    "risk_reward": rr,
                    "sector": o.get("sector") or "Unknown",
                    "adtv": o.get("adtv"),
                    "product_type": "SWING",
                }
                if self.risk.approve(risk_prop, qty, regime_ctx={"allowed_sides": ["LONG"], "size_multiplier": 1.0}) != "APPROVE":
                    self.db.cancel_order(o["id"], reason="Rejected by RiskManager at market open")
                    self.db.log("WARN", f"[AMO CANCELLED] {sym}: Rejected by RiskManager at open")
                    continue

                ok = self.execution.buy_delivery(
                    sym, qty, fill_price, sl, tp, force_fill=True,
                    sector=o.get("sector") or "Unknown",
                    adtv=o.get("adtv"),
                    strategy=o.get("strategy") or "Swing Pullback",
                )
                if ok:
                    self.db.fill_order(o["id"], fill_price=fill_price)
                    self.db.log("INFO", f"[AMO FILLED] Market Open (09:15 IST): Executed AMO for {sym} x{qty} @ ₹{fill_price:.2f} into Holdings.")
                else:
                    self.db.cancel_order(o["id"], reason="Insufficient cash or execution failure at market open")
                    self.db.log("WARN", f"[AMO CANCELLED] Could not execute AMO for {sym} (insufficient capital or risk limit).")


def run_swing_standalone():
    """CLI entry point for running only the Swing Trading Desk."""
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
    runner = SwingDeskRunner(db, provider, cfg)

    print("==================================================")
    print("   Tradng-Ai PRO: STOCKS & SWING DESK (CNC)       ")
    print("   Exempt from 15:10 IST EOD (Multi-day Holding)  ")
    print("==================================================")
    while True:
        try:
            runner.run_cycle()
            time.sleep(15)  # Swing desk scans on a relaxed cycle
        except KeyboardInterrupt:
            print("\nSwing Desk stopped by user.")
            break
        except Exception as e:
            print(f"[Swing Desk Error]: {e}")
            time.sleep(15)


if __name__ == "__main__":
    run_swing_standalone()
