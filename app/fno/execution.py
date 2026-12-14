"""
F&O Execution Engine for Defined-Risk Index Spreads and Long Options.
Handles max-loss margin allocation, multi-leg hedge checks, statutory NSE options costs
(0.15% option-sell STT via CostModel), and exact cash/equity accounting invariants.
"""
from datetime import datetime, timezone
import json as _json
from ..accounting import is_long_option_position
from ..costs import CostModel
from ..exchange_rules import round_to_tick


class FNOExecution:
    def __init__(self, db, cfg=None):
        self.db = db
        self.cfg = cfg or {}
        self.costs = CostModel(self.cfg)

    @staticmethod
    def _has_defined_risk_hedge(proposal: dict) -> bool:
        """Enforce defined-risk invariant: any SELL spread proposal must carry BUY hedge legs and positive max_loss."""
        if float(proposal.get("margin_required") or proposal.get("max_loss") or 0.0) <= 0.0:
            return False
        legs = proposal.get("legs")
        if legs is None and proposal.get("legs_info"):
            try:
                legs = _json.loads(str(proposal["legs_info"]))
            except Exception:
                legs = None
        if isinstance(legs, list) and legs:
            actions = {str(l.get("action", "")).upper() for l in legs if isinstance(l, dict)}
            if "SELL" in actions and "BUY" not in actions:
                return False
        return True

    def _option_tx_cost(self, notional: float, action: str, asof: str = None) -> float:
        return round(float(self.costs.calculate(float(notional), action=action, segment="OPTIONS", asof=asof)), 2)

    def open_spread(self, proposal, lots=1, force_fill=False) -> bool:
        """Open a defined-risk option spread or condor. Queues AMO if market is closed."""
        if hasattr(proposal, "__dict__") and not isinstance(proposal, dict):
            underlying = getattr(proposal, "underlying", "NIFTY")
            strat = getattr(proposal, "strategy_name", "Iron_Condor").replace(" ", "_")
            exp = getattr(proposal, "expiry_date", "Weekly")
            p_dict = {
                "symbol": f"{underlying}_{strat}_{exp}",
                "price": getattr(proposal, "net_credit", 40.0),
                "target": getattr(proposal, "profit_target", 20.0),
                "stop_loss": getattr(proposal, "stop_loss", 80.0),
                "lot_size": getattr(proposal, "lot_size", 25) * lots,
                "margin_required": getattr(proposal, "max_loss", 2500.0) * lots,
                "strategy": getattr(proposal, "strategy_name", "Iron Condor"),
                "confidence": 85,
                "strike_price": getattr(proposal, "short_put", 0.0),
                "option_type": "CONDOR" if "Condor" in strat else "SPREAD",
                "expiry_date": exp,
                "legs_info": f"Short Put: {getattr(proposal, 'short_put', 0)}, Short Call: {getattr(proposal, 'short_call', 0)}"
            }
            proposal = p_dict

        symbol = proposal["symbol"]
        if not self._has_defined_risk_hedge(proposal):
            self.db.log("WARN", f"[F&O Guard] Rejected unhedged or invalid max_loss spread proposal for {symbol}.")
            return False
        qty = int(proposal.get("lot_size", 65))
        margin_req = float(proposal.get("margin_required") or proposal.get("max_loss") or 2500.0)
        entry_credit = round_to_tick(float(proposal["price"]))
        sl = round_to_tick(proposal["stop_loss"]) if proposal.get("stop_loss") is not None else None
        tp = round_to_tick(proposal["target"]) if proposal.get("target") is not None else None
        use_stat = bool((self.cfg.get("fno") or {}).get("use_statutory_costs", False))
        # Deduct round-trip statutory costs at close so locked cash equals exact max_loss margin while open
        entry_tx_cost = 0.0

        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )

        # Off-market hours: Queue as After-Market Order (AMO)
        if enforce_hours and not force_fill and not market_open():
            self.db.add_order({
                "symbol": symbol,
                "action": "SELL",
                "side": "SHORT",
                "qty": qty,
                "price": entry_credit,
                "stop_loss": sl,
                "target": tp,
                "product_type": "FNO",
                "order_type": "AMO",
                "status": "PENDING",
                "strategy": proposal.get("strategy", "Iron Condor")
            })
            from ..trade_logger import log_trade_event
            log_trade_event(
                "AMO_PLACED", symbol, "FNO", "SELL", "SELL", qty, entry_credit, db=self.db,
                sleeve="fno", stop_loss=sl, target=tp, capital_deployed=margin_req,
                strategy=proposal.get("strategy", "Iron Condor"), confidence=proposal.get("confidence", 80),
                pricing_source=proposal.get("pricing_source", ""), spot=proposal.get("sr_levels", {}).get("spot"),
                iv=proposal.get("iv"), expiry_date=proposal.get("expiry_date", ""),
                option_type=proposal.get("option_type", ""), strike_price=proposal.get("strike_price"),
                legs=proposal.get("legs") or proposal.get("legs_info"), reason="Market Closed F&O Spread AMO",
            )
            self.db.log(
                "INFO",
                f"[F&O AMO PLACED] Market CLOSED. Placed F&O After-Market Order (AMO) for {proposal.get('strategy')} on {symbol} "
                f"x{qty} @ ₹{entry_credit:.2f} credit. Will execute at 09:15 AM IST."
            )
            return True

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not row:
                now_str = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO account VALUES(1, 100000.0, 100000.0, 200000.0, 100000.0, ?)", (now_str,))
                row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            acc = dict(row) if row else {"cash": 0.0, "initial_capital": 0.0}
            short_margin_pct = float(self.cfg.get("execution", {}).get("short_margin_pct", 0.25))
            open_pos = [dict(r) for r in c.execute("SELECT * FROM positions").fetchall()]
            if any(p.get("symbol") == symbol and str(p.get("product_type", "")).upper() == "FNO" for p in open_pos):
                return False
            reserved = sum(
                float(x['entry_price']) * float(x['qty']) * short_margin_pct
                for x in open_pos
                if x['side'] == 'SHORT' and str(x.get('product_type', '')).upper() != 'FNO'
            )
            avail = max(0.0, float(acc.get('cash', 0.0)) - reserved)
            if (margin_req + entry_tx_cost) > avail:
                return False

            opened_iso = datetime.now(timezone.utc).isoformat()
            cash_before = float(acc.get("cash", 0.0))
            spot_px = float(proposal.get("sr_levels", {}).get("spot") or 0.0)
            c.execute(
                """INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, stop_loss, target,
                                         strategy, confidence, opened_at, sector, atr, entry_cost, target_step,
                                         product_type, strike_price, option_type, expiry_date, legs_info)
                   VALUES('fno',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    symbol, "SELL", qty, entry_credit, entry_credit,
                    sl, tp,
                    proposal.get("strategy"), proposal.get("confidence", 80),
                    opened_iso, "INDICES",
                    spot_px, margin_req, entry_tx_cost, "FNO",
                    proposal.get("strike_price", 0.0), proposal.get("option_type", ""),
                    proposal.get("expiry_date", ""), proposal.get("legs_info", "")
                )
            )
            # Reserve margin + entry statutory fee in cash (preserving cash + marked_positions == start + realized - open_entry_costs)
            c.execute("UPDATE account SET cash=cash-?, updated_at=? WHERE id=1",
                      (margin_req + entry_tx_cost, opened_iso))

        # Record executed order in orders table
        self.db.add_order({
            "symbol": symbol,
            "action": "SELL",
            "side": "SHORT",
            "qty": qty,
            "price": entry_credit,
            "stop_loss": sl,
            "target": tp,
            "product_type": "FNO",
            "order_type": "REGULAR",
            "status": "FILLED",
            "strategy": proposal.get("strategy", "Iron Condor")
        })

        from ..trade_logger import log_trade_event
        log_trade_event(
            "OPEN", symbol, "FNO", "SELL", "SELL", qty, entry_credit, db=self.db,
            sleeve="fno", stop_loss=sl, target=tp, opened_at=opened_iso,
            entry_cost=entry_tx_cost, capital_deployed=margin_req,
            cash_before=cash_before, cash_after=cash_before - (margin_req + entry_tx_cost),
            strategy=proposal.get("strategy", "Iron Condor"), confidence=proposal.get("confidence", 80),
            pricing_source=proposal.get("pricing_source", ""), spot=spot_px or None,
            iv=proposal.get("iv"), expiry_date=proposal.get("expiry_date", ""),
            option_type=proposal.get("option_type", ""), strike_price=proposal.get("strike_price"),
            legs=proposal.get("legs") or proposal.get("legs_info"),
            reason=proposal.get("reason") or "F&O Spread Opened",
        )
        self.db.log(
            "INFO",
            f"FNO OPEN {proposal.get('strategy', 'Iron Condor')} {symbol} x{qty} (Credit Collected: ₹{entry_credit:.2f}/sh, Margin: ₹{margin_req:.2f})"
        )
        return True

    def open_option_buy(self, proposal: dict, lots: int = 1, force_fill: bool = False) -> bool:
        """Open a directional long Call (CE) or Put (PE) option position. Queues AMO if market is closed."""
        symbol = proposal["symbol"]
        lot_size = int(proposal.get("lot_size", 65))
        qty = lot_size * max(1, int(lots))
        entry_premium = round_to_tick(float(proposal["price"]))
        sl = round_to_tick(proposal["stop_loss"]) if proposal.get("stop_loss") is not None else None
        tp = round_to_tick(proposal["target"]) if proposal.get("target") is not None else None
        option_type = str(proposal.get("option_type", "CE")).upper()
        spot = float(proposal.get("spot") or proposal.get("sr_levels", {}).get("spot") or 0.0)
        if self.cfg.get("fno", {}).get("use_statutory_costs", False):
            fees = self._option_tx_cost(entry_premium * qty, action="BUY")
        else:
            fees = float(self.cfg.get("fno", {}).get("option_buy_entry_fee", 25.0))
        total_req = round((entry_premium * qty) + fees, 2)

        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )

        # Off-market hours: Queue as After-Market Order (AMO)
        if enforce_hours and not force_fill and not market_open():
            self.db.add_order({
                "symbol": symbol,
                "action": "BUY",
                "side": "LONG",
                "qty": qty,
                "price": entry_premium,
                "stop_loss": sl,
                "target": tp,
                "product_type": "FNO",
                "order_type": "AMO",
                "status": "PENDING",
                "strategy": proposal.get("strategy", f"Long {option_type}"),
            })
            from ..trade_logger import log_trade_event
            log_trade_event(
                "AMO_PLACED", symbol, "FNO", "LONG", "BUY", qty, entry_premium, db=self.db,
                sleeve="fno", stop_loss=sl, target=tp, entry_cost=fees, capital_deployed=entry_premium * qty,
                strategy=proposal.get("strategy", f"Long {option_type}"), confidence=proposal.get("confidence", 80),
                pricing_source=proposal.get("pricing_source", ""), spot=spot or None,
                iv=proposal.get("iv"), expiry_date=proposal.get("expiry_date", ""),
                option_type=option_type, strike_price=proposal.get("strike_price"),
                legs=proposal.get("legs") or proposal.get("legs_info"), reason="Market Closed F&O Option Buy AMO",
            )
            self.db.log(
                "INFO",
                f"[F&O AMO PLACED] Market CLOSED. Placed F&O Option Buy AMO for {proposal.get('strategy')} on {symbol} "
                f"x{qty} @ ₹{entry_premium:.2f} (Cost: ₹{total_req:.2f}). Will execute at 09:15 AM IST."
            )
            return True

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not row:
                now_str = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO account VALUES(1, 100000.0, 100000.0, 200000.0, 100000.0, ?)", (now_str,))
                row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            acc = dict(row) if row else {"cash": 0.0}
            short_margin_pct = float(self.cfg.get("execution", {}).get("short_margin_pct", 0.25))
            open_pos = [dict(r) for r in c.execute("SELECT * FROM positions").fetchall()]
            if any(p.get("symbol") == symbol for p in open_pos):
                return False
            reserved = sum(
                float(x["entry_price"]) * float(x["qty"]) * short_margin_pct
                for x in open_pos
                if x["side"] == "SHORT" and str(x.get("product_type", "")).upper() != "FNO"
            )
            avail = max(0.0, float(acc.get("cash", 0.0)) - reserved)
            if total_req > avail:
                self.db.log("INFO", f"[F&O Option Buy] Insufficient cash for {symbol}: need ₹{total_req:.2f}, avail ₹{avail:.2f}")
                return False

            target_step = round(max(0.0, (tp - entry_premium)), 2) if tp else 0.0
            opened_iso = datetime.now(timezone.utc).isoformat()
            cash_before = float(acc.get("cash", 0.0))
            c.execute(
                """INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, stop_loss, target,
                                         strategy, confidence, opened_at, sector, atr, entry_cost, target_step,
                                         product_type, strike_price, option_type, expiry_date, legs_info)
                   VALUES('fno',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    symbol, "LONG", qty, entry_premium, entry_premium,
                    sl, tp,
                    proposal.get("strategy"), proposal.get("confidence", 80),
                    opened_iso, "INDICES",
                    spot, fees, target_step, "FNO",
                    float(proposal.get("strike_price", 0.0)), option_type,
                    proposal.get("expiry_date", ""), proposal.get("legs_info", "")
                )
            )
            c.execute("UPDATE account SET cash=cash-?, updated_at=? WHERE id=1",
                      (total_req, opened_iso))

        self.db.add_order({
            "symbol": symbol,
            "action": "BUY",
            "side": "LONG",
            "qty": qty,
            "price": entry_premium,
            "stop_loss": sl,
            "target": tp,
            "product_type": "FNO",
            "order_type": "REGULAR",
            "status": "FILLED",
            "strategy": proposal.get("strategy", f"Long {option_type}"),
        })

        from ..trade_logger import log_trade_event
        log_trade_event(
            "OPEN", symbol, "FNO", "LONG", "BUY", qty, entry_premium, db=self.db,
            sleeve="fno", stop_loss=sl, target=tp, opened_at=opened_iso,
            entry_cost=fees, capital_deployed=entry_premium * qty,
            cash_before=cash_before, cash_after=cash_before - total_req,
            strategy=proposal.get("strategy", f"Long {option_type}"), confidence=proposal.get("confidence", 80),
            pricing_source=proposal.get("pricing_source", ""), spot=spot or None,
            iv=proposal.get("iv"), expiry_date=proposal.get("expiry_date", ""),
            option_type=option_type, strike_price=proposal.get("strike_price"),
            legs=proposal.get("legs") or proposal.get("legs_info"),
            reason=proposal.get("reason") or "F&O Option Buy Opened",
        )
        self.db.log(
            "INFO",
            f"FNO BUY {proposal.get('strategy')} {symbol} x{qty} @ ₹{entry_premium:.2f} "
            f"(Cost: ₹{total_req:.2f}, SL: ₹{sl}, TP: ₹{tp})"
        )
        return True

    def close(self, symbol: str, current_premium: float, reason: str, force: bool = False) -> bool:
        """Close an F&O option buy (LONG) or spread (SELL) and release capital + P&L."""
        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        if enforce_hours and not force and not market_open():
            self.db.log("WARN", f"[F&O Guard] Refused off-market close for {symbol}: Exchange is CLOSED.")
            return False

        current_premium = round_to_tick(float(current_premium))
        now_utc = datetime.now(timezone.utc)
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM positions WHERE symbol=? AND UPPER(product_type)='FNO'", (symbol,)).fetchone()
            if not row:
                return False
            p = dict(row)
            qty = p["qty"]
            entry_price = float(p["entry_price"])
            side = str(p.get("side", "SELL")).upper()

            holding_seconds = 0.0
            if p.get("opened_at"):
                try:
                    opened_dt = datetime.fromisoformat(str(p["opened_at"]).replace("Z", "+00:00"))
                    if opened_dt.tzinfo is None:
                        opened_dt = opened_dt.replace(tzinfo=timezone.utc)
                    holding_seconds = max(0.0, (now_utc - opened_dt).total_seconds())
                except Exception:
                    holding_seconds = 0.0

            if is_long_option_position(p):
                # Option Buying (LONG CE/PE or Debit Spread): Profit = (Current - Entry) * Qty - Fees
                gross_pnl = round((current_premium - entry_price) * qty, 2)
                entry_fee = float(p.get("entry_cost") or 25.0)
                use_stat = bool((self.cfg.get("fno") or {}).get("use_statutory_costs", False))
                exit_fee = self._option_tx_cost(current_premium * qty, action="SELL") if use_stat else 25.0
                net_pnl = round(gross_pnl - entry_fee - exit_fee, 2)
                capital_invested = max(1.0, entry_price * qty)
                capital_released = round(max(0.0, (current_premium * qty) - exit_fee), 2)
                pnl_pct = round((net_pnl / capital_invested) * 100, 2)
                close_action = "SELL_TO_CLOSE"
                trade_side = "LONG"
                trade_capital = capital_invested
            else:
                # Option Selling (Credit Spread / Condor): Defined-risk cap at max_loss margin
                margin_req = float(p.get("entry_cost") or 2500.0)
                max_gross_loss = -margin_req
                gross_pnl = max(max_gross_loss, round((entry_price - current_premium) * qty, 2))
                use_stat = bool((self.cfg.get("fno") or {}).get("use_statutory_costs", False))
                entry_fee = float(p.get("target_step") or 0.0)
                if use_stat:
                    open_sell_cost = self._option_tx_cost(entry_price * qty, action="SELL")
                    close_buy_cost = self._option_tx_cost(current_premium * qty, action="BUY")
                    exit_fee = round(open_sell_cost + close_buy_cost, 2)
                else:
                    exit_fee = 50.0
                net_pnl = round(gross_pnl - entry_fee - exit_fee, 2)
                capital_released = round(max(0.0, margin_req + net_pnl), 2)
                pnl_pct = round((net_pnl / margin_req) * 100, 2) if margin_req > 0 else 0.0
                close_action = "BUY_TO_CLOSE"
                trade_side = "SELL"
                trade_capital = margin_req

            acc_row = c.execute("SELECT cash FROM account WHERE id=1").fetchone()
            cash_before = float(acc_row[0]) if acc_row else 0.0
            c.execute(
                """INSERT INTO trades(symbol, action, side, entry_price, exit_price, qty, capital, stop_loss, target,
                                     holding_seconds, pnl, pnl_pct, strategy, confidence, regime, entry_reason,
                                     exit_reason, risk_decision, created_at, product_type, strike_price,
                                     option_type, expiry_date)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    symbol, close_action, trade_side, entry_price, current_premium, qty, trade_capital,
                    p.get("stop_loss"), p.get("target"), holding_seconds, net_pnl, pnl_pct,
                    p.get("strategy"), p.get("confidence"), "Index Options", f"{p.get('strategy', 'F&O')} ({symbol})",
                    reason, "APPROVED", now_utc.isoformat(), "FNO",
                    p.get("strike_price", 0.0), p.get("option_type", ""), p.get("expiry_date", "")
                )
            )
            pos_sleeve = p.get("sleeve") or "core"
            c.execute("DELETE FROM positions WHERE symbol=? AND sleeve=?", (symbol, pos_sleeve))
            c.execute("UPDATE account SET cash=cash+?, updated_at=? WHERE id=1",
                      (max(0.0, capital_released), now_utc.isoformat()))

        from ..trade_logger import log_trade_event
        log_trade_event(
            "CLOSE", symbol, "FNO", trade_side, close_action, qty, entry_price, db=self.db,
            sleeve=pos_sleeve, exit_price=current_premium, stop_loss=p.get("stop_loss"), target=p.get("target"),
            opened_at=p.get("opened_at"), holding_seconds=holding_seconds, gross_pnl=gross_pnl,
            entry_cost=entry_fee, exit_cost=exit_fee, net_pnl=net_pnl, pnl_pct=pnl_pct,
            capital_deployed=trade_capital, cash_before=cash_before, cash_after=cash_before + max(0.0, capital_released),
            strategy=p.get("strategy"), confidence=p.get("confidence"),
            spot=float(p.get("atr") or 0.0) or None, expiry_date=p.get("expiry_date", ""),
            option_type=p.get("option_type", ""), strike_price=p.get("strike_price"),
            legs=p.get("legs_info"), reason=reason,
        )
        self.db.log(
            "INFO",
            f"FNO CLOSE {symbol} ({trade_side}) Premium: ₹{current_premium:.2f} (Entry: ₹{entry_price:.2f}) "
            f"Net P&L: ₹{net_pnl:.2f} ({pnl_pct:+.2f}%) Reason: {reason}"
        )
        return True


FnoExecution = FNOExecution
