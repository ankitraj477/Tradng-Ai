"""
Standalone Futures & Options Desk Runner (F&O).
Runs completely independent of Intraday and Swing.
Manages Nifty 50 / Bank Nifty weekly option spreads with 50% profit-taking,
continuous 2-second S/R check, dynamic pricing, and trailing stop protection.
"""

import time
import threading
from datetime import datetime
from ..market_hours import now_ist
from .index_chain import IndexChainManager
from .iron_condor import IronCondorStrategy
from .option_buying import OptionBuyingStrategy
from .execution import FnoExecution
from .position_manager import FnoPositionManager


class FnoDeskRunner:
    def __init__(self, db, provider, cfg=None, risk_manager=None):
        self.db = db
        self.provider = provider
        self.cfg = cfg or {}
        if risk_manager is not None:
            self.risk = risk_manager
        else:
            from ..risk import RiskManager
            self.risk = RiskManager(db, self.cfg)
        self.chain_manager = IndexChainManager(provider)
        self.execution = FnoExecution(db, self.cfg)
        self.position_manager = FnoPositionManager(db, self.execution, self.chain_manager, self.cfg)
        self.strategy = IronCondorStrategy(chain_manager=self.chain_manager, cfg=self.cfg)
        self.option_buyer = OptionBuyingStrategy(chain_manager=self.chain_manager, cfg=self.cfg)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._fast_thread = None
        self._last_entry_scan_ts = 0.0
        self._last_close_ts: dict[str, float] = {}
        self._last_spread_close_ts: dict[str, float] = {}
        self._last_cash_warn_ts: dict[str, float] = {}

    def start_fast_monitor(self):
        """Start the continuous 2-second S/R, price analysis, and dynamic trailing loop."""
        if self._fast_thread is None or not self._fast_thread.is_alive():
            self._stop_event.clear()
            self._fast_thread = threading.Thread(target=self._fast_loop, name="FnoFastMonitor", daemon=True)
            self._fast_thread.start()

    def stop_fast_monitor(self):
        """Stop the continuous 2-second monitor thread."""
        self._stop_event.set()
        if self._fast_thread and self._fast_thread.is_alive():
            self._fast_thread.join(timeout=2.0)

    def _fast_loop(self):
        """
        Continuous 2-second loop:
        1. Evaluates open positions (S/R defense, theta decay, dynamic trailing SL, 50% target).
        2. Monitors live S/R & spot prices for NIFTY and BANKNIFTY every 2 seconds.
        3. If market is open and capacity is available, enters defined-risk spreads.
        """
        while not self._stop_event.is_set():
            try:
                from ..market_hours import market_open
                enforce_hours = (
                    self.cfg.get("execution", {}).get("enforce_market_hours", False)
                    or self.cfg.get("enforce_market_hours", False)
                    or self.cfg.get("live_data", False)
                )
                if enforce_hours and not market_open():
                    # Market is closed (after 15:30 IST or before 09:15 IST) - stand down and sleep
                    self._stop_event.wait(5.0)
                    continue

                with self._lock:
                    self._run_iteration(is_fast_tick=True)
            except Exception as e:
                try:
                    if hasattr(self.db, "count_exception"):
                        self.db.count_exception("protection")
                    self.db.log("DEBUG", f"[F&O Fast Monitor]: {e!r}")
                except Exception:
                    pass
            self._stop_event.wait(2.0)

    def _fill_pending_amos(self):
        """Execute any queued F&O After-Market Orders (AMOs) when market opens."""
        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        if enforce_hours and not market_open():
            return

        alloc = self.db.get_capital_allocation()
        if (alloc.get("fno", 0.0) / 100.0) <= 0.0:
            return

        pending = [o for o in self.db.pending_orders() if str(o.get("product_type", "")).upper() == "FNO"]
        market_info = self.db.market()
        current_regime = str(market_info.get("regime", "Neutral"))
        acc_budget = self.db.account() or {}
        avail_cash = float(acc_budget.get("cash", 0.0) or 0.0)
        starting_cap = float(acc_budget.get("starting_capital", 10000.0) or 10000.0)
        fno_alloc_pct = alloc.get("fno", 0.0) / 100.0
        base_budget = avail_cash * fno_alloc_pct
        max_loss_budget = (
            max(base_budget, min(avail_cash * 0.85, max(7500.0, starting_cap * 0.85)))
            if (avail_cash <= 25000.0 and fno_alloc_pct >= 0.40)
            else max(base_budget, min(avail_cash * 0.90, max(2000.0, starting_cap * fno_alloc_pct * 0.85)))
        )
        fno_context = {"regime": current_regime, "max_loss_budget": max_loss_budget}

        for order in pending:
            sym = order["symbol"]
            strat = order.get("strategy", "Iron Condor")
            order_side = str(order.get("side", "SHORT")).upper()

            active_fno = self.db.positions_by_product("FNO")
            if len(active_fno) >= 4:
                break

            underlying = "BANKNIFTY" if "BANKNIFTY" in sym else "NIFTY"
            if order_side in ("LONG", "BUY"):
                proposal = self.option_buyer.propose(underlying, market_regime=current_regime, context=fno_context)
                if not proposal:
                    self.db.update_order_status(order["id"], "CANCELLED", rejection_reason="Market Open Candlestick / Regime Mismatch")
                    self.db.log("WARN", f"[F&O AMO CANCELLED] Market Open (09:15 IST): Cancelled {strat} on {sym} due to pattern/regime change.")
                    continue
                if self.risk.approve({**proposal, "action": "BUY", "product_type": "FNO"}, int(proposal.get("lot_size") or 65)) != "APPROVE":
                    self.db.update_order_status(order["id"], "CANCELLED", rejection_reason="Risk Gate Rejected AMO")
                    continue
                success = self.execution.open_option_buy(proposal, lots=1, force_fill=True)
            else:
                spread = self.strategy.propose(underlying, market_regime=current_regime, context=fno_context)
                if not spread:
                    self.db.update_order_status(order["id"], "CANCELLED", rejection_reason="Market Open S/R / Regime Mismatch")
                    self.db.log("WARN", f"[F&O AMO CANCELLED] Market Open (09:15 IST): Cancelled {strat} on {sym} due to adverse morning gap / regime change.")
                    continue
                if self.risk.approve({**spread, "action": "SELL", "product_type": "FNO"}, int(spread.get("lot_size") or 65)) != "APPROVE":
                    self.db.update_order_status(order["id"], "CANCELLED", rejection_reason="Risk Gate Rejected AMO")
                    continue
                success = self.execution.open_spread(spread, lots=1, force_fill=True)

            if success:
                self.db.update_order_status(order["id"], "FILLED")
                self.db.log("INFO", f"[F&O AMO FILLED] Market Open (09:15 IST): Executed F&O AMO for {strat} on {sym}.")
            else:
                self.db.update_order_status(order["id"], "CANCELLED", rejection_reason="Insufficient Margin/Cash")
                self.db.log("WARN", f"[F&O AMO CANCELLED] Could not execute F&O AMO for {sym} (insufficient cash/margin).")

    def _run_iteration(self, is_fast_tick: bool = False):
        """Execute one evaluation iteration for the F&O Options Desk."""
        now = now_ist()
        if not is_fast_tick:
            self.db.log("INFO", f"[F&O Desk] Starting cycle at {now.strftime('%H:%M:%S')} IST")

        # 1. Manage active option spreads (50% profit-taking, 2x stop loss, Thursday expiry)
        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        is_open = market_open(now) if enforce_hours else True

        closed = 0
        if is_open:
            before_pos = {p["symbol"]: str(p.get("side", "SELL")).upper() for p in self.db.positions_by_product("FNO")}
            closed = self.position_manager.manage(now)
            if closed > 0:
                after_syms = {p["symbol"] for p in self.db.positions_by_product("FNO")}
                close_t = time.time()
                for closed_sym, closed_side in before_pos.items():
                    if closed_sym not in after_syms:
                        idx_key = "BANKNIFTY" if "BANKNIFTY" in closed_sym else "NIFTY"
                        if closed_side in ("LONG", "BUY"):
                            self._last_close_ts[idx_key] = close_t
                        else:
                            self._last_spread_close_ts[idx_key] = close_t
                self.db.log("INFO", f"[F&O Desk] Managed and closed {closed} option positions")

        # 1b. Check if auto trading is enabled BEFORE filling AMOs or scanning new entries
        if not self.db.is_auto_trading_enabled():
            return

        # Fill any pending F&O AMOs when market opens
        self._fill_pending_amos()

        # Block new open-market F&O entries from 15:05 to 15:30 IST (prevents post-15:15 EOD Theta Guard churn)
        if enforce_hours and is_open and (now.hour, now.minute) >= (15, 5):
            if not is_fast_tick:
                self.db.log("INFO", f"[F&O Desk] Near market close ({now.strftime('%H:%M')} IST >= 15:05). New F&O entries paused.")
            return

        # Throttle new entry scans on the 2s fast monitor to once every 15s (stops decision/log spam)
        now_ts = time.time()
        if is_fast_tick and (now_ts - self._last_entry_scan_ts) < 15.0:
            return
        self._last_entry_scan_ts = now_ts

        # 2b. Capital Allocation Gate: Respect user's desk allocation percentage
        alloc = self.db.get_capital_allocation()
        fno_alloc_pct = alloc.get("fno", 0.0) / 100.0
        if fno_alloc_pct <= 0.0:
            if not is_fast_tick:
                self.db.log("INFO", "[F&O Desk] F&O capital allocation is 0%. New entries paused.")
            return

        # 3. Capital check for F&O desk (active positions + pending AMOs)
        active_fno = self.db.positions_by_product("FNO")
        pending_fno = [o for o in self.db.pending_orders() if str(o.get("product_type", "")).upper() == "FNO"]
        if (len(active_fno) + len(pending_fno)) >= 4:
            if not is_fast_tick:
                self.db.log("INFO", f"[F&O Desk] Max concurrent F&O positions reached ({len(active_fno)} active, {len(pending_fno)} queued). Monitoring decay & momentum.")
            return

        # 4. Generate defined-risk spreads AND Candlestick-confirmed Call/Put Option Buys
        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        is_open = market_open() if enforce_hours else True
        market_info = self.db.market()
        current_regime = str(market_info.get("regime", "Neutral"))

        def _matches_index(symbol_str: str, idx: str) -> bool:
            s = str(symbol_str or "").upper()
            if idx == "NIFTY":
                return "NIFTY" in s and "BANKNIFTY" not in s
            return "BANKNIFTY" in s

        acc_budget = self.db.account() or {}
        avail_cash = float(acc_budget.get("cash", 0.0) or 0.0)
        starting_cap = float(acc_budget.get("starting_capital", 10000.0) or 10000.0)
        # Capital-tier max-loss guardrail for INR 10,000 -> 50,000 scaling:
        # On small accounts (<= ₹25k), 1 lot of NIFTY (65) / BANKNIFTY (30) needs ~₹4k-₹7.5k margin
        # for defined-risk spreads or liquid strikes, so allow up to 85% of available cash when F&O is enabled.
        base_budget = avail_cash * fno_alloc_pct
        if avail_cash <= 25000.0 and fno_alloc_pct >= 0.40:
            max_loss_budget = max(base_budget, min(avail_cash * 0.85, max(7500.0, starting_cap * 0.85)))
        else:
            max_loss_budget = max(base_budget, min(avail_cash * 0.90, max(2000.0, starting_cap * fno_alloc_pct * 0.85)))
        fno_context = {"regime": current_regime, "max_loss_budget": max_loss_budget}

        for index_sym in ("NIFTY", "BANKNIFTY"):
            active_fno = self.db.positions_by_product("FNO")
            pending_fno = [o for o in self.db.pending_orders() if str(o.get("product_type", "")).upper() == "FNO"]
            if (len(active_fno) + len(pending_fno)) >= 4:
                break

            # 4a. Option Selling (Defined-Risk Spreads / Iron Condor) — max 1 spread per index, max 2 total spreads
            active_spreads = [p for p in active_fno if str(p.get("side", "SELL")).upper() in ("SELL", "SHORT")]
            pending_spreads = [o for o in pending_fno if str(o.get("side", "SHORT")).upper() in ("SELL", "SHORT")]
            has_spread = any(_matches_index(p["symbol"], index_sym) for p in active_spreads) or any(
                _matches_index(o.get("symbol", ""), index_sym) for o in pending_spreads
            )
            if not has_spread and (len(active_spreads) + len(pending_spreads)) < 2:
                if (now_ts - self._last_spread_close_ts.get(index_sym, 0.0)) < 300.0:
                    continue
                try:
                    spread = self.strategy.propose(index_sym, market_regime=current_regime, context=fno_context)
                except TypeError:
                    spread = self.strategy.propose(index_sym, market_regime=current_regime)
                if spread:
                    spread_proposal = {
                        **spread,
                        "action": spread.get("action", "SELL"),
                        "confidence": float(spread.get("confidence", 85.0) or 85.0),
                        "product_type": "FNO",
                    }
                    lot_qty = int(spread.get("lot_size") or self.chain_manager.get_lot_size(index_sym))
                    if self.risk.approve(spread_proposal, lot_qty) == "APPROVE":
                        if self.execution.open_spread(spread, lots=1):
                            self.db.add_decision({
                                "symbol": index_sym,
                                "action": "SELL_SPREAD",
                                "confidence": 85.0,
                                "strategy": spread["strategy"],
                                "reason": (
                                    f"F&O Defined Risk Setup: {spread['strategy']} on {index_sym}. "
                                    f"Net Credit: ₹{spread['price']:.2f}, Max Loss: ₹{spread['max_loss']:.2f}, "
                                    f"50% Target: ₹{spread['target']:.2f}, Expiry: {spread['expiry_date']}"
                                ),
                                "risk_decision": "APPROVED" if is_open else "QUEUED_AMO"
                            })
                elif not is_fast_tick:
                    self.db.log("INFO", f"[F&O Research] Spread stand-down on {index_sym}: S/R boundary or market regime ({current_regime}) did not qualify.")

            # 4b. Option Buying (Directional Call CE / Put PE with Candlestick Pattern Analysis) — max 1 per index, max 2 total buys
            active_fno = self.db.positions_by_product("FNO")
            pending_fno = [o for o in self.db.pending_orders() if str(o.get("product_type", "")).upper() == "FNO"]
            if (len(active_fno) + len(pending_fno)) >= 4:
                break
            active_buys = [p for p in active_fno if str(p.get("side", "")).upper() in ("LONG", "BUY")]
            pending_buys = [o for o in pending_fno if str(o.get("side", "")).upper() in ("LONG", "BUY")]
            has_buy = any(_matches_index(p["symbol"], index_sym) for p in active_buys) or any(
                _matches_index(o.get("symbol", ""), index_sym) for o in pending_buys
            )
            if not has_buy and (len(active_buys) + len(pending_buys)) < 2:
                # 5-minute cooldown after closing a position on the same index to avoid whip-saw flips
                if (now_ts - self._last_close_ts.get(index_sym, 0.0)) < 300.0:
                    continue
                try:
                    opt_buy = self.option_buyer.propose(index_sym, market_regime=current_regime, context=fno_context)
                except TypeError:
                    opt_buy = self.option_buyer.propose(index_sym, market_regime=current_regime)
                if opt_buy:
                    acc_now = self.db.account() or {}
                    cash_now = float(acc_now.get("cash", 0.0) or 0.0)
                    req_cost = float(opt_buy.get("margin_required", 1500.0)) + 25.0
                    if is_open and cash_now < req_cost:
                        if (now_ts - self._last_cash_warn_ts.get(index_sym, 0.0)) >= 300.0:
                            self.db.log("INFO", f"[F&O Option Buy] Insufficient cash for {opt_buy['symbol']}: need ₹{req_cost:.2f}, avail ₹{cash_now:.2f}")
                            self._last_cash_warn_ts[index_sym] = now_ts
                        continue
                    opt_risk_proposal = {
                        **opt_buy,
                        "action": "BUY",
                        "product_type": "FNO",
                    }
                    opt_qty = int(opt_buy.get("lot_size") or self.chain_manager.get_lot_size(index_sym))
                    if self.risk.approve(opt_risk_proposal, opt_qty) != "APPROVE":
                        continue
                    ok_buy = self.execution.open_option_buy(opt_buy, lots=1)
                    if ok_buy:
                        self.db.add_decision({
                            "symbol": opt_buy["symbol"],
                            "action": f"BUY_{opt_buy['option_type']}",
                            "confidence": opt_buy["confidence"],
                            "strategy": opt_buy["strategy"],
                            "reason": opt_buy["reason"],
                            "risk_decision": "APPROVED" if is_open else "QUEUED_AMO"
                        })
                elif not is_fast_tick:
                    self.db.log("INFO", f"[F&O Option Buy] No qualified CE/PE candlestick setup on {index_sym} (Regime: {current_regime}).")

    def run_cycle(self):
        """Execute one complete cycle for the F&O Options Desk from the engine loop."""
        with self._lock:
            self.start_fast_monitor()
            self._run_iteration(is_fast_tick=False)


def run_fno_standalone():
    """CLI entry point for running only the Futures & Options Trading Desk."""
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
    runner = FnoDeskRunner(db, provider, cfg)

    print("==================================================")
    print("   Tradng-Ai PRO: FUTURES & OPTIONS DESK (F&O)    ")
    print("   50% Profit-Taking Rule Active (75%+ Win Rate)  ")
    print("==================================================")
    runner.start_fast_monitor()
    while True:
        try:
            runner.run_cycle()
            time.sleep(10)
        except KeyboardInterrupt:
            print("\nF&O Desk stopped by user.")
            runner.stop_fast_monitor()
            break
        except Exception as e:
            print(f"[F&O Desk Error]: {e}")
            time.sleep(10)


if __name__ == "__main__":
    run_fno_standalone()
