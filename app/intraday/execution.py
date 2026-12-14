from datetime import datetime, time, timezone
from ..costs import CostModel
from ..exchange_rules import round_to_tick, validate_order_microstructure
from .timing import IntradayTimingManager


class IntradayExecutionEngine:
    """
    Intraday execution and position simulation engine.
    1. Gap-aware stop execution (fills at bar Open if price gaps through stop).
    2. Trading halt / circuit limit detection (zero volume halts execution).
    3. Compulsory EOD square-off before 15:15 IST (at or after 15:10 IST).
    4. Exact NSE intraday transaction cost deduction (STT only on sell, lower stamp).
    """
    def __init__(self, cost_model=None):
        self.costs = cost_model or CostModel()
        self.timing = IntradayTimingManager()
        self.positions = {}
        self.closed_trades = []

    def open_position(self, symbol, side, qty, entry_price, stop_loss, target, timestamp):
        """Enters an intraday position with next-bar entry fill."""
        val = qty * entry_price
        entry_cost = self.costs.calculate(val, action="BUY" if side == "LONG" else "SELL", segment="INTRADAY")
        pos = {
            "symbol": symbol,
            "side": side,
            "qty": int(qty),
            "entry_price": float(entry_price),
            "stop_loss": float(stop_loss),
            "target": float(target),
            "entry_time": timestamp,
            "entry_cost": entry_cost,
            "status": "OPEN"
        }
        self.positions[symbol] = pos
        return pos

    def process_bar(self, symbol, bar, timestamp):
        """
        Processes a single intraday bar against any open position.
        Returns trade exit event dict if closed, else None.
        """
        if symbol not in self.positions:
            return None

        pos = self.positions[symbol]
        vol = float(bar.get("Volume", 1.0))
        o = float(bar["Open"])
        h = float(bar["High"])
        l = float(bar["Low"])
        c = float(bar["Close"])

        # 1. Trading Halt Detection
        if vol <= 0.0:
            return {"status": "HALTED", "symbol": symbol, "timestamp": timestamp}

        exit_price = None
        exit_reason = None

        # 2. Compulsory EOD Square-off at or after 15:10 IST
        if self.timing.must_square_off(timestamp):
            exit_price = c
            exit_reason = "EOD_SQUARE_OFF"

        # 3. Gap-aware Stop and Target execution
        elif pos["side"] == "LONG":
            if o <= pos["stop_loss"]:
                # Gapped down through stop: fill at Open
                exit_price = o
                exit_reason = "STOP_GAP_DOWN"
            elif l <= pos["stop_loss"]:
                # Normal stop hit
                exit_price = pos["stop_loss"]
                exit_reason = "STOP_HIT"
            elif h >= pos["target"]:
                exit_price = pos["target"]
                exit_reason = "TARGET_HIT"

        elif pos["side"] == "SHORT":
            if o >= pos["stop_loss"]:
                # Gapped up through stop: fill at Open
                exit_price = o
                exit_reason = "STOP_GAP_UP"
            elif h >= pos["stop_loss"]:
                # Normal stop hit
                exit_price = pos["stop_loss"]
                exit_reason = "STOP_HIT"
            elif l <= pos["target"]:
                exit_price = pos["target"]
                exit_reason = "TARGET_HIT"

        if exit_price is not None:
            return self._close_position(symbol, exit_price, exit_reason, timestamp)

        return None

    def _close_position(self, symbol, exit_price, reason, timestamp):
        pos = self.positions.pop(symbol)
        qty = pos["qty"]
        exit_val = qty * exit_price
        exit_action = "SELL" if pos["side"] == "LONG" else "BUY"
        exit_cost = self.costs.calculate(exit_val, action=exit_action, segment="INTRADAY")

        total_costs = pos["entry_cost"] + exit_cost
        gross_pnl = (exit_price - pos["entry_price"]) * qty if pos["side"] == "LONG" else (pos["entry_price"] - exit_price) * qty
        net_pnl = gross_pnl - total_costs

        trade = {
            "symbol": symbol,
            "side": pos["side"],
            "qty": qty,
            "entry_price": pos["entry_price"],
            "exit_price": float(exit_price),
            "entry_time": str(pos["entry_time"]),
            "exit_time": str(timestamp),
            "gross_pnl": round(gross_pnl, 2),
            "net_pnl": round(net_pnl, 2),
            "total_costs": round(total_costs, 2),
            "exit_reason": reason
        }
        self.closed_trades.append(trade)
        return trade


from datetime import datetime, timezone


class IntradayExecution:
    """
    Live / Paper Execution Engine dedicated to Intraday MIS trades.
    Uses exact NSE intraday cost deductions and tags all positions product_type='INTRADAY'.
    """
    def __init__(self, db, cfg=None):
        self.db = db
        self.cfg = cfg or {}
        self.costs = CostModel(self.cfg)
        from ..bracket_orders import BracketOrderManager
        self.bracket_manager = BracketOrderManager(self.db)

    def open_long(self, symbol, qty, price, stop_loss, target, atr=0.0, adtv=None, sector="Unknown", strategy="Intraday ORB"):
        if qty <= 0 or any(p.get("symbol") == symbol for p in self.db.positions()):
            return False
        raw_px = round_to_tick(float(price))
        stop_loss = round_to_tick(float(stop_loss)) if stop_loss is not None else 0.0
        target = round_to_tick(float(target)) if target is not None else 0.0

        est_val = qty * raw_px
        ok_adtv, adtv_reason = self.costs.validate_adtv_limit(est_val, adtv=adtv)
        if not ok_adtv:
            self.db.log("WARN", f"[Intraday] BUY REJECTED by ADTV limit for {symbol}: {adtv_reason}")
            return False

        if adtv is not None and float(adtv) > 0:
            price = self.costs.apply_slippage(raw_px, "BUY", est_val, adtv=adtv)
        else:
            price = raw_px

        val_check = validate_order_microstructure(symbol, "BUY", price, stop_loss=stop_loss, target=target)
        if not val_check["ok"]:
            self.db.log("WARN", f"[Intraday] BUY REJECTED by exchange rules: {val_check['reason']}")
            return False

        val = qty * price
        cost = self.costs.calculate(val, action="BUY", segment="INTRADAY", adtv=adtv)
        total_req = val + cost
        target_step = abs(target - price) if target else 0.0

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not row:
                now_str = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO account VALUES(1, 100000.0, 100000.0, 200000.0, 100000.0, ?)", (now_str,))
                row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            acc = dict(row) if row else {"cash": 0.0, "initial_capital": 0.0}
            short_margin_pct = float(self.cfg.get("execution", {}).get("short_margin_pct", 0.25))
            open_pos = [dict(r) for r in c.execute("SELECT * FROM positions").fetchall()]
            if any(x.get("symbol") == symbol and str(x.get("product_type", "INTRADAY")).upper() == "INTRADAY" for x in open_pos):
                return False
            reserved = sum(
                float(x['entry_price']) * float(x['qty']) * short_margin_pct
                for x in open_pos
                if x['side'] == 'SHORT' and str(x.get('product_type', '')).upper() != 'FNO'
            )
            avail = max(0.0, float(acc.get('cash', 0.0)) - reserved)
            if total_req > avail:
                return False
            opened_iso = datetime.now(timezone.utc).isoformat()
            cash_before = float(acc.get("cash", 0.0))
            c.execute(
                """INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, stop_loss, target,
                                         strategy, confidence, opened_at, sector, atr, entry_cost, target_step,
                                         product_type, days_held)
                   VALUES('intraday',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    symbol, "LONG", int(qty), float(price), float(price), float(stop_loss), float(target),
                    strategy, 80, opened_iso, sector or "Unknown",
                    float(atr), cost, target_step, "INTRADAY", 0
                )
            )
            c.execute("UPDATE account SET cash=cash-?, updated_at=? WHERE id=1",
                      (total_req, opened_iso))
        from ..trade_logger import log_trade_event
        log_trade_event(
            "OPEN", symbol, "INTRADAY", "LONG", "BUY", int(qty), float(price), db=self.db,
            sleeve="intraday", stop_loss=float(stop_loss), target=float(target), opened_at=opened_iso,
            entry_cost=cost, capital_deployed=val, cash_before=cash_before, cash_after=cash_before - total_req,
            strategy=strategy, confidence=80, reason="Intraday Long Entry",
        )
        self.db.log("INFO", f"[Intraday] BUY {symbol} x{qty} @ {price:.2f} (SL: {stop_loss:.2f}, TP: {target:.2f})")
        return True

    def open_short(self, symbol, qty, price, stop_loss, target, atr=0.0, adtv=None, sector="Unknown", strategy="Intraday ORB Short"):
        if qty <= 0 or any(p.get("symbol") == symbol for p in self.db.positions()):
            return False
        raw_px = round_to_tick(float(price))
        stop_loss = round_to_tick(float(stop_loss)) if stop_loss is not None else 0.0
        target = round_to_tick(float(target)) if target is not None else 0.0

        est_val = qty * raw_px
        ok_adtv, adtv_reason = self.costs.validate_adtv_limit(est_val, adtv=adtv)
        if not ok_adtv:
            self.db.log("WARN", f"[Intraday] SHORT REJECTED by ADTV limit for {symbol}: {adtv_reason}")
            return False

        if adtv is not None and float(adtv) > 0:
            price = self.costs.apply_slippage(raw_px, "SELL", est_val, adtv=adtv)
        else:
            price = raw_px

        val_check = validate_order_microstructure(symbol, "SELL", price, stop_loss=stop_loss, target=target)
        if not val_check["ok"]:
            self.db.log("WARN", f"[Intraday] SHORT REJECTED by exchange rules: {val_check['reason']}")
            return False

        val = qty * price
        cost = self.costs.calculate(val, action="SELL", segment="INTRADAY", adtv=adtv)
        short_margin_pct = float(self.cfg.get("execution", {}).get("short_margin_pct", 0.25))
        margin_req = val * short_margin_pct + cost
        target_step = abs(price - target) if target else 0.0

        with self.db.conn() as c:
            row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not row:
                now_str = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO account VALUES(1, 100000.0, 100000.0, 200000.0, 100000.0, ?)", (now_str,))
                row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            acc = dict(row) if row else {"cash": 0.0, "initial_capital": 0.0}
            positions = [dict(r) for r in c.execute("SELECT * FROM positions").fetchall()]
            if any(x.get("symbol") == symbol and str(x.get("product_type", "INTRADAY")).upper() == "INTRADAY" for x in positions):
                return False
            reserved_margin = sum(
                float(x["entry_price"]) * float(x["qty"]) * short_margin_pct
                for x in positions if x["side"] == "SHORT" and str(x.get("product_type", "")).upper() != "FNO"
            )
            available_cash = max(0.0, float(acc.get("cash", 0.0)) - reserved_margin)
            if margin_req > available_cash:
                return False
            opened_iso = datetime.now(timezone.utc).isoformat()
            cash_before = float(acc.get("cash", 0.0))
            c.execute(
                """INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, stop_loss, target,
                                         strategy, confidence, opened_at, sector, atr, entry_cost, target_step,
                                         product_type, days_held)
                   VALUES('intraday',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    symbol, "SHORT", int(qty), float(price), float(price), float(stop_loss), float(target),
                    strategy, 80, opened_iso, sector or "Unknown",
                    float(atr), cost, target_step, "INTRADAY", 0
                )
            )
            # Only transaction costs leave cash; margin is tracked via position reserved_margin
            c.execute("UPDATE account SET cash=cash-?, updated_at=? WHERE id=1",
                      (cost, opened_iso))
        from ..trade_logger import log_trade_event
        log_trade_event(
            "OPEN", symbol, "INTRADAY", "SHORT", "SHORT", int(qty), float(price), db=self.db,
            sleeve="intraday", stop_loss=float(stop_loss), target=float(target), opened_at=opened_iso,
            entry_cost=cost, capital_deployed=val * short_margin_pct, cash_before=cash_before, cash_after=cash_before - cost,
            strategy=strategy, confidence=80, reason="Intraday Short Entry",
        )
        self.db.log("INFO", f"[Intraday] SHORT {symbol} x{qty} @ {price:.2f} (SL: {stop_loss:.2f}, TP: {target:.2f}, margin: {val * short_margin_pct:.2f})")
        return True

    def close(self, symbol, exit_price, reason, category="", force: bool = False):
        from ..execution import PaperExecution
        exit_price = round_to_tick(float(exit_price))
        exec_engine = PaperExecution(self.db, self.cfg)
        return exec_engine.close(symbol, exit_price, reason, category, force=force, product_type="INTRADAY")

    def mark(self, quotes):
        from ..execution import PaperExecution
        exec_engine = PaperExecution(self.db, self.cfg)
        return exec_engine.mark(quotes)
