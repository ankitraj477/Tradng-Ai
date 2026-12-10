"""
Swing Position Manager.
Manages multi-day delivery positions across sessions.
CRITICAL RULE: Swing positions are EXEMPT from 15:10 IST intraday square-off.
Implements multi-day breakeven locks and dynamic target expansions.
"""

import time


class SwingPositionManager:
    def __init__(self, db, execution, provider, cfg=None):
        self.db = db
        self.execution = execution
        self.provider = provider
        self.cfg = cfg or {}
        self._last_stale_warn: dict[str, float] = {}

    def _sync_bracket_stop(self, symbol: str, new_stop: float) -> None:
        if hasattr(self.execution, "bracket_manager"):
            try:
                self.execution.bracket_manager.update_stop_loss(symbol, new_stop)
            except Exception:
                pass

    def _confirm_extreme_tick(self, symbol: str, price: float, entry: float) -> bool:
        """Return True if an extreme (>25% drop) tick looks genuine against recent daily bars."""
        if not hasattr(self.provider, "history"):
            return False
        try:
            df = self.provider.history(symbol, period="5d", interval="1d")
            if df is not None and not df.empty and "Close" in df.columns:
                last_close = float(df["Close"].iloc[-1])
                if last_close <= entry * 0.78 and abs(price - last_close) / max(last_close, 1e-6) <= 0.15:
                    return True
        except Exception:
            pass
        return False

    def manage(self) -> int:
        """
        Evaluate and protect all open SWING positions.
        Returns number of positions closed.
        """
        closed = 0

        # Off-market hours safety gate:
        # Swing positions must NEVER be evaluated or stopped out when the exchange is closed.
        from ..market_hours import market_open, now_ist
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        if enforce_hours and not market_open():
            return 0

        positions = self.db.positions_by_product("SWING")

        for p in positions:
            symbol = p["symbol"]
            try:
                # Fetch quote
                q = self.provider.quote(symbol) if hasattr(self.provider, "quote") else None
                price = float(q["price"]) if q and "price" in q else None
                if price is None:
                    continue

                p["current_price"] = price
                p["current_price"] = price
                self.db.update_current_price(symbol, price, product_type="SWING")

                entry = float(p["entry_price"])
                stop = float(p["stop_loss"]) if p.get("stop_loss") is not None else None
                target = float(p["target"]) if p.get("target") is not None else None
                target_step = float(p.get("target_step") or 0.0)
                if target_step <= 0.0 and target is not None:
                    target_step = max(abs(target - entry), entry * 0.08)
                days_held = int(p.get("days_held") or 0)

                # 1. Hard Stop Loss Check with Data Sanity Circuit Breaker (confirm real crashes vs glitch)
                if price <= 0 or (price <= entry * 0.75 and not self._confirm_extreme_tick(symbol, price, entry)):
                    self.db.log("WARN", f"[Swing Desk] ANOMALY PRICE TICK REJECTED: {symbol} ticked at {price:.2f} (Entry: {entry:.2f}). Rejecting corrupt tick.")
                    continue

                now_ist_dt = now_ist()
                is_opening_settlement = (now_ist_dt.hour == 9 and now_ist_dt.minute < 17)

                if stop is not None and price <= stop:
                    if is_opening_settlement:
                        # Allow opening spread widening & noisy auction ticks to settle
                        continue
                    exit_reason = "Swing Trailing Profit Lock" if price > entry else "Swing Stop Loss"
                    if self.execution.close(symbol, price, exit_reason):
                        closed += 1
                    continue

                # 2. Time-Based Stagnation Exit (default max 25 trading days)
                swing_cfg = self.cfg.get("swing", {})
                max_days = int(swing_cfg.get("max_hold_days", swing_cfg.get("max_holding_days", 25)))
                if days_held >= max_days:
                    if self.execution.close(symbol, price, f"Time exit (held {days_held} days)"):
                        closed += 1
                    continue

                # 3. Dynamic Target Expansion (Multi-Day Runner)
                if target is not None and price >= target:
                    dynamic_expansion = bool(
                        swing_cfg.get("trail_after_target", swing_cfg.get("dynamic_target_expansion", True))
                    )
                    if dynamic_expansion:
                        buffer = round(target_step * 0.33, 2)
                        new_stop = max(stop if stop is not None else 0.0, round(target - buffer, 2))
                        new_target = round(target + target_step, 2)

                        self.db.update_stop_and_target(symbol, new_stop, new_target, product_type="SWING")
                        self._sync_bracket_stop(symbol, new_stop)
                        self.db.log(
                            "INFO",
                            f"SWING TARGET EXPANDED: {symbol} reached {price:.2f} (target {target:.2f}). "
                            f"SL ratcheted to {new_stop:.2f} (locked profit: +₹{(new_stop - entry):.2f}/sh), "
                            f"new target: {new_target:.2f}"
                        )
                        stop = new_stop
                        target = new_target
                    else:
                        if self.execution.close(symbol, price, "Swing Target Reached"):
                            closed += 1
                        continue

                # 4. Breakeven Lock at 50% distance to target
                if target is not None and target > entry:
                    halfway_trigger = entry + 0.50 * target_step
                    if price >= halfway_trigger and (stop is None or stop < entry):
                        # Cover delivery costs with 0.3% buffer
                        be_stop = round(entry * 1.003, 2)
                        new_stop = max(stop if stop is not None else 0.0, be_stop)
                        if stop is None or new_stop > stop:
                            self.db.update_stop(symbol, new_stop, product_type="SWING")
                            self._sync_bracket_stop(symbol, new_stop)
                            self.db.log(
                                "INFO",
                                f"SWING BREAKEVEN LOCK: {symbol} reached {price:.2f} (>= {halfway_trigger:.2f}). "
                                f"Stop ratcheted to {new_stop:.2f}"
                            )

            except Exception as e:
                err_msg = str(e)
                if "stale data" in err_msg or "no fresh live data" in err_msg:
                    now_ts = time.time()
                    if (now_ts - self._last_stale_warn.get(symbol, 0.0)) >= 300.0:
                        self.db.log("WARN", f"[Swing Desk] Delayed quote skipped for {symbol} ({err_msg})")
                        self._last_stale_warn[symbol] = now_ts
                else:
                    self.db.log("ERROR", f"Swing manager error for {symbol}: {e!r}")

        return closed
