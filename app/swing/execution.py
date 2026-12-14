"""
Swing Execution Engine (CNC / Delivery).
Manages multi-day cash delivery purchases and exits using delivery cost models.
"""
from datetime import datetime, timezone
from ..costs import CostModel
from ..exchange_rules import round_to_tick, validate_order_microstructure
from ..bracket_orders import BracketOrderManager


class SwingExecution:
    def __init__(self, db, cfg=None):
        self.db = db
        self.cfg = cfg or {}
        self.bracket_manager = BracketOrderManager(self.db)
        self._cost_model = CostModel(self.cfg)

    def _cost(self, notional: float, action: str, adtv=None) -> float:
        """Calculate delivery taxes and fees (STT 0.1% on buy & sell) using unified CostModel."""
        return self._cost_model.calculate(notional, action, segment="DELIVERY", adtv=adtv)

    def buy_delivery(self, symbol: str, qty: int, price: float, stop_loss: float, target: float, force_fill: bool = False, sector: str = "Unknown", adtv=None, strategy: str = "Swing Pullback") -> bool:
        proposal = {
            "symbol": symbol,
            "price": price,
            "stop_loss": stop_loss,
            "target": target,
            "strategy": strategy,
            "confidence": 80,
            "sector": sector,
            "adtv": adtv,
        }
        return self.buy(proposal, qty, force_fill=force_fill)

    def buy(self, proposal: dict, qty: int, force_fill: bool = False) -> bool:
        """Execute a delivery swing purchase with ADTV, exchange, and cost checks."""
        if qty <= 0:
            return False
        symbol = proposal["symbol"]
        raw_px = round_to_tick(float(proposal["price"]))
        adtv = proposal.get("adtv")
        est_notional = round(raw_px * qty, 2)
        ok_adtv, adtv_reason = self._cost_model.validate_adtv_limit(est_notional, adtv=adtv)
        if not ok_adtv:
            self.db.log("WARN", f"[SWING] BUY REJECTED by ADTV limit for {symbol}: {adtv_reason}")
            return False
        if adtv is not None and float(adtv) > 0:
            price = self._cost_model.apply_slippage(raw_px, "BUY", est_notional, adtv=adtv)
        else:
            price = raw_px

        val = validate_order_microstructure(
            symbol, "BUY", price,
            stop_loss=proposal.get("stop_loss"),
            target=proposal.get("target"),
            prev_close=proposal.get("prev_close")
        )
        if not val["ok"]:
            self.db.log("WARN", f"[SWING] ORDER REJECTED by exchange rules: {val['reason']}")
            return False

        sl = round_to_tick(proposal["stop_loss"]) if proposal.get("stop_loss") is not None else None
        tp = round_to_tick(proposal["target"]) if proposal.get("target") is not None else None

        notional = round(price * qty, 2)
        cost = self._cost(notional, "BUY", adtv=adtv)
        total_req = notional + cost

        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )


        if enforce_hours and not force_fill and not market_open():
            self.db.add_order({
                "symbol": symbol,
                "action": "BUY",
                "side": "LONG",
                "qty": qty,
                "price": price,
                "stop_loss": proposal.get("stop_loss"),
                "target": proposal.get("target"),
                "product_type": "SWING",
                "order_type": "AMO",
                "status": "PENDING",
                "strategy": proposal.get("strategy", "Swing Pullback")
            })
            from ..trade_logger import log_trade_event
            log_trade_event(
                "AMO_PLACED", symbol, "SWING", "LONG", "BUY", qty, price, db=self.db,
                sleeve="swing", stop_loss=proposal.get("stop_loss"), target=proposal.get("target"),
                entry_cost=cost, capital_deployed=notional, strategy=proposal.get("strategy", "Swing Pullback"),
                confidence=proposal.get("confidence", 80), reason="Market Closed AMO Queued",
            )
            self.db.log("INFO", f"[AMO PLACED] Market CLOSED. Placed After-Market Order (AMO) for {symbol} x{qty} @ ₹{price:.2f}. Will execute at 09:15 AM IST.")
            return True

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not row:
                now_str = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO account VALUES(1, 100000.0, 100000.0, 200000.0, 100000.0, ?)", (now_str,))
                row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            acc = dict(row)

            short_margin_pct = float(self.cfg.get("execution", {}).get("short_margin_pct", 0.25))
            open_pos = [dict(r) for r in c.execute("SELECT * FROM positions").fetchall()]
            if any(x["symbol"] == symbol and str(x.get("product_type", "")).upper() == "SWING" for x in open_pos):
                return False
            reserved = sum(
                float(x['entry_price']) * float(x['qty']) * short_margin_pct
                for x in open_pos
                if x['side'] == 'SHORT' and str(x.get('product_type', '')).upper() != 'FNO'
            )
            avail = max(0.0, float(acc['cash']) - reserved)
            if total_req > avail:
                return False

            target_step = abs(float(proposal["target"]) - price) if proposal.get("target") else 0.0
            opened_iso = datetime.now(timezone.utc).isoformat()
            cash_before = float(acc.get("cash", 0.0))

            c.execute(
                """INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, stop_loss, target,
                                         strategy, confidence, opened_at, sector, atr, entry_cost, target_step,
                                         product_type, days_held)
                   VALUES('swing',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    symbol, "LONG", qty, price, price, proposal.get("stop_loss"), proposal.get("target"),
                    proposal.get("strategy", "Swing Pullback"), proposal.get("confidence", 80),
                    opened_iso, proposal.get("sector", "Unknown"),
                    proposal.get("atr", 0.0), cost, target_step, "SWING", 0
                )
            )
            c.execute("UPDATE account SET cash=cash-?, updated_at=? WHERE id=1",
                      (total_req, opened_iso))

        if sl is not None and tp is not None:
            self.bracket_manager.create_bracket(symbol, "LONG", qty, price, sl, tp)

        from ..trade_logger import log_trade_event
        log_trade_event(
            "OPEN", symbol, "SWING", "LONG", "BUY", qty, price, db=self.db,
            sleeve="swing", stop_loss=sl, target=tp, opened_at=opened_iso,
            entry_cost=cost, capital_deployed=notional, cash_before=cash_before, cash_after=cash_before - total_req,
            strategy=proposal.get("strategy", "Swing Pullback"), confidence=proposal.get("confidence", 80),
            reason=proposal.get("reason") or "Swing Delivery Entry",
        )
        self.db.log("INFO", f"SWING BUY {symbol} x{qty} @ {price:.2f} (Target: ₹{proposal.get('target', 0):.2f})")
        return True

    def close(self, symbol: str, price: float, reason: str, force: bool = False) -> bool:
        """Close a swing position."""
        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        if enforce_hours and not force and not market_open():
            self.db.log("WARN", f"[Swing Guard] Refused off-market close for {symbol}: Exchange is CLOSED.")
            return False

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM positions WHERE symbol=? AND UPPER(product_type)='SWING'", (symbol,)).fetchone()
            if not row:
                return False
            p = dict(row)
            qty = p["qty"]
            entry_price = float(p["entry_price"])
            notional = round(price * qty, 2)
            exit_cost = self._cost(notional, "SELL")
            entry_cost = float(p.get("entry_cost") or 0.0)

            gross_pnl = round((price - entry_price) * qty, 2)
            net_pnl = round(gross_pnl - exit_cost - entry_cost, 2)
            pnl_pct = round((net_pnl / (entry_price * qty)) * 100, 2) if entry_price > 0 else 0.0

            holding_sec = 0.0
            if p.get("opened_at"):
                try:
                    opened = datetime.fromisoformat(str(p["opened_at"]).replace("Z", "+00:00"))
                    holding_sec = (datetime.now(timezone.utc) - opened).total_seconds()
                except Exception:
                    pass

            days_held = int(p.get("days_held") or 0)

            acc_row = c.execute("SELECT cash FROM account WHERE id=1").fetchone()
            cash_before = float(acc_row[0]) if acc_row else 0.0
            c.execute(
                """INSERT INTO trades(symbol, action, side, entry_price, exit_price, qty, capital, stop_loss, target,
                                     holding_seconds, pnl, pnl_pct, strategy, confidence, regime, entry_reason,
                                     exit_reason, risk_decision, created_at, product_type, days_held)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    symbol, "SELL", "LONG", entry_price, price, qty, entry_price * qty,
                    p.get("stop_loss"), p.get("target"), holding_sec, net_pnl, pnl_pct,
                    p.get("strategy"), p.get("confidence"), "Swing", "Swing 20 EMA Pullback",
                    reason, "APPROVED", datetime.now(timezone.utc).isoformat(), "SWING", days_held
                )
            )
            pos_sleeve = p.get("sleeve") or "core"
            c.execute("DELETE FROM positions WHERE symbol=? AND sleeve=?", (symbol, pos_sleeve))
            c.execute("UPDATE account SET cash=cash+?, updated_at=? WHERE id=1",
                      (notional - exit_cost, datetime.now(timezone.utc).isoformat()))

        self.bracket_manager.cancel_bracket(symbol, reason=reason)

        from ..trade_logger import log_trade_event
        log_trade_event(
            "CLOSE", symbol, "SWING", "LONG", "SELL", qty, entry_price, db=self.db,
            sleeve=pos_sleeve, exit_price=price, stop_loss=p.get("stop_loss"), target=p.get("target"),
            opened_at=p.get("opened_at"), holding_seconds=holding_sec, gross_pnl=gross_pnl,
            entry_cost=entry_cost, exit_cost=exit_cost, net_pnl=net_pnl, pnl_pct=pnl_pct,
            capital_deployed=entry_price * qty, cash_before=cash_before, cash_after=cash_before + (notional - exit_cost),
            strategy=p.get("strategy"), confidence=p.get("confidence"), reason=f"{reason} (days_held={days_held})",
        )
        self.db.log("INFO", f"SWING SELL {symbol} @ {price:.2f} P&L: ₹{net_pnl:.2f} ({pnl_pct:+.2f}%) Reason: {reason}")
        return True

