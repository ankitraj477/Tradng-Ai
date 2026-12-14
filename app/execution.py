from datetime import datetime, timezone
from .exchange_rules import round_to_tick, validate_order_microstructure
from .bracket_orders import BracketOrderManager

class PaperExecution:
    def __init__(self, db, cfg):
        self.db = db
        self.cfg = cfg
        self.bracket_manager = BracketOrderManager(self.db)
        from .costs import CostModel
        self._cost_model = CostModel(self.cfg)

    def _slip(self, price, side, value=0.0, adtv=None):
        if adtv is None and float(self.cfg.get('execution', {}).get('slippage_bps', 0) or 0) <= 0:
            return round_to_tick(price)
        return self._cost_model.apply_slippage(price, side, value=value or price, adtv=adtv)

    def buy(self, p, qty, regime):
        if qty <= 0 or any(x['symbol'] == p['symbol'] for x in self.db.positions()):
            return False
        adtv = p.get('adtv')
        ok_adtv, adtv_reason = self._cost_model.validate_adtv_limit(float(p['price']) * qty, adtv=adtv)
        if not ok_adtv:
            self.db.log('WARN', f"ORDER REJECTED by ADTV limit for {p['symbol']}: {adtv_reason}")
            return False
        fill = self._slip(p['price'], 'BUY', value=float(p['price']) * qty, adtv=adtv)
        val = validate_order_microstructure(
            p['symbol'], 'BUY', fill,
            stop_loss=p.get('stop_loss'),
            target=p.get('target'),
            prev_close=p.get('prev_close')
        )
        if not val['ok']:
            self.db.log('WARN', f"ORDER REJECTED by exchange rules: {val['reason']}")
            return False

        value = fill * qty
        prod_type = str(p.get('product_type', 'INTRADAY')).upper()
        seg = 'DELIVERY' if prod_type in ('SWING', 'DELIVERY', 'CNC') else 'INTRADAY'
        cost = self.cost(value, 'BUY', seg, adtv=adtv)
        sl = round_to_tick(p['stop_loss']) if p.get('stop_loss') is not None else None
        tp = round_to_tick(p['target']) if p.get('target') is not None else None

        with self.db.conn() as c:
            # BUG-027: Read cash inside transaction and use delta update
            row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not row:
                now_str = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO account VALUES(1, 100000.0, 100000.0, 200000.0, 100000.0, ?)", (now_str,))
                row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            a = dict(row)
            prod_type = str(p.get('product_type', 'INTRADAY')).upper()
            sleeve_name = 'swing' if prod_type == 'SWING' else ('fno' if prod_type == 'FNO' else 'intraday')
            margin_pct = self.cfg.get('execution', {}).get('short_margin_pct', 0.25)
            open_pos = [dict(r) for r in c.execute("SELECT * FROM positions").fetchall()]
            if any(x['symbol'] == p['symbol'] and str(x.get('product_type', 'INTRADAY')).upper() == prod_type for x in open_pos):
                return False
            reserved = sum(
                float(x['entry_price']) * float(x['qty']) * margin_pct
                for x in open_pos
                if x['side'] == 'SHORT' and str(x.get('product_type', '')).upper() != 'FNO'
            )
            avail = max(0.0, float(a['cash']) - reserved)
            if value + cost > avail:
                return False
            target_step = abs(float(tp) - fill) if tp is not None else 0.0
            opened_iso = datetime.now(timezone.utc).isoformat()
            cash_before = float(a.get('cash', 0.0))
            c.execute("""INSERT INTO positions(sleeve,symbol,side,qty,entry_price,current_price,stop_loss,target,strategy,confidence,opened_at,sector,atr,entry_cost,target_step,product_type)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                sleeve_name, p['symbol'], 'LONG', qty, fill, fill, sl, tp, p['strategy'], p['confidence'],
                opened_iso, p.get('sector', 'Unknown'), p.get('atr'), cost, target_step, prod_type
            ))
            c.execute("UPDATE account SET cash=cash-?,updated_at=? WHERE id=1", (value + cost, opened_iso))

        # Register active OCO bracket pair
        if sl is not None and tp is not None:
            self.bracket_manager.create_bracket(p['symbol'], 'LONG', qty, fill, sl, tp)

        from .trade_logger import log_trade_event
        log_trade_event(
            "OPEN", p['symbol'], prod_type, "LONG", "BUY", qty, fill, db=self.db,
            sleeve=sleeve_name, stop_loss=sl, target=tp, opened_at=opened_iso,
            entry_cost=cost, capital_deployed=value, cash_before=cash_before, cash_after=cash_before - (value + cost),
            strategy=p.get('strategy'), confidence=p.get('confidence'), reason=p.get('reason') or regime,
        )
        self.db.log('INFO', f"PAPER BUY {p['symbol']} x{qty} @ {fill:.2f}")
        return True

    def short(self, p, qty, regime):
        if qty <= 0 or any(x['symbol'] == p['symbol'] for x in self.db.positions()):
            return False
        adtv = p.get('adtv')
        ok_adtv, adtv_reason = self._cost_model.validate_adtv_limit(float(p['price']) * qty, adtv=adtv)
        if not ok_adtv:
            self.db.log('WARN', f"ORDER REJECTED by ADTV limit for {p['symbol']}: {adtv_reason}")
            return False
        fill = self._slip(p['price'], 'SELL', value=float(p['price']) * qty, adtv=adtv)
        val = validate_order_microstructure(
            p['symbol'], 'SELL', fill,
            stop_loss=p.get('stop_loss'),
            target=p.get('target'),
            prev_close=p.get('prev_close')
        )
        if not val['ok']:
            self.db.log('WARN', f"ORDER REJECTED by exchange rules: {val['reason']}")
            return False

        notional = fill * qty
        margin_pct = self.cfg['execution'].get('short_margin_pct', 0.25)
        margin = notional * margin_pct
        entry_cost = self.cost(notional, 'SELL', 'INTRADAY', adtv=adtv)
        sl = round_to_tick(p['stop_loss']) if p.get('stop_loss') is not None else None
        tp = round_to_tick(p['target']) if p.get('target') is not None else None

        with self.db.conn() as c:
            # BUG-027: Read cash inside transaction and use delta update
            row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            if not row:
                now_str = datetime.now(timezone.utc).isoformat()
                c.execute("INSERT OR IGNORE INTO account VALUES(1, 100000.0, 100000.0, 200000.0, 100000.0, ?)", (now_str,))
                row = c.execute("SELECT * FROM account WHERE id=1").fetchone()
            a = dict(row)
            prod_type = str(p.get('product_type', 'INTRADAY')).upper()
            sleeve_name = 'swing' if prod_type == 'SWING' else ('fno' if prod_type == 'FNO' else 'intraday')
            open_pos = [dict(r) for r in c.execute("SELECT * FROM positions").fetchall()]
            if any(x['symbol'] == p['symbol'] and str(x.get('product_type', 'INTRADAY')).upper() == prod_type for x in open_pos):
                return False
            reserved = sum(
                float(x['entry_price']) * float(x['qty']) * margin_pct
                for x in open_pos
                if x['side'] == 'SHORT' and str(x.get('product_type', '')).upper() != 'FNO'
            )
            avail = max(0.0, float(a['cash']) - reserved)
            if margin + entry_cost > avail:
                return False
            target_step = abs(fill - float(tp)) if tp is not None else 0.0
            opened_iso = datetime.now(timezone.utc).isoformat()
            cash_before = float(a.get('cash', 0.0))
            c.execute("""INSERT INTO positions(sleeve,symbol,side,qty,entry_price,current_price,stop_loss,target,strategy,confidence,opened_at,sector,atr,entry_cost,target_step,product_type)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                sleeve_name, p['symbol'], 'SHORT', qty, fill, fill, sl, tp, p['strategy'], p['confidence'],
                opened_iso, p.get('sector', 'Unknown'), p.get('atr'), entry_cost, target_step, prod_type
            ))
            # Only actual entry costs leave cash; margin is tracked via position.
            c.execute("UPDATE account SET cash=cash-?,updated_at=? WHERE id=1", (entry_cost, opened_iso))

        # Register active OCO bracket pair
        if sl is not None and tp is not None:
            self.bracket_manager.create_bracket(p['symbol'], 'SHORT', qty, fill, sl, tp)

        from .trade_logger import log_trade_event
        log_trade_event(
            "OPEN", p['symbol'], prod_type, "SHORT", "SHORT", qty, fill, db=self.db,
            sleeve=sleeve_name, stop_loss=sl, target=tp, opened_at=opened_iso,
            entry_cost=entry_cost, capital_deployed=margin, cash_before=cash_before, cash_after=cash_before - entry_cost,
            strategy=p.get('strategy'), confidence=p.get('confidence'), reason=p.get('reason') or regime,
        )
        self.db.log('INFO', f"PAPER SHORT {p['symbol']} x{qty} @ {fill:.2f} margin={margin:.2f}")
        return True

    def mark(self, quotes):
        with self.db.conn() as c:
            for q in quotes:
                c.execute("UPDATE positions SET current_price=? WHERE symbol=?", (round_to_tick(q['price']), q['symbol']))

    def close(self, symbol, price, reason, regime, force: bool = False, sleeve=None, product_type=None):
        from .market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        if enforce_hours and not force and not market_open():
            self.db.log("WARN", f"[Paper Guard] Refused off-market close for {symbol}: Exchange is CLOSED.")
            return False

        with self.db.conn() as c:
            if sleeve:
                row = c.execute("SELECT * FROM positions WHERE symbol=? AND sleeve=?", (symbol, sleeve)).fetchone()
            elif product_type:
                row = c.execute("SELECT * FROM positions WHERE symbol=? AND UPPER(product_type)=?", (symbol, str(product_type).upper())).fetchone()
            else:
                row = c.execute("SELECT * FROM positions WHERE symbol=?", (symbol,)).fetchone()
            if not row:
                return False
            p = dict(row)
            pos_sleeve = p.get("sleeve") or "core"
            side = p['side']
            fill = self._slip(price, 'SELL' if side == 'LONG' else 'BUY')
            notional = abs(fill * p['qty'])
            if side == 'LONG':
                gross = (fill - p['entry_price']) * p['qty']
                released = fill * p['qty']
                entry_cap = p['entry_price'] * p['qty']
            else:
                gross = (p['entry_price'] - fill) * p['qty']
                released = gross
                entry_cap = p['entry_price'] * p['qty']
            entry_cost = float(p.get('entry_cost') or 0)
            prod_type = str(p.get('product_type', 'INTRADAY')).upper()
            seg = 'DELIVERY' if prod_type in ('SWING', 'DELIVERY', 'CNC') else 'INTRADAY'
            exit_cost = self.cost(notional, 'SELL' if side == 'LONG' else 'BUY', seg)
            pnl = gross - exit_cost - entry_cost
            opened_raw = str(p.get('opened_at') or '').replace('Z', '+00:00')
            try:
                opened = datetime.fromisoformat(opened_raw) if opened_raw else datetime.now(timezone.utc)
                if opened.tzinfo is None:
                    opened = opened.replace(tzinfo=timezone.utc)
            except Exception:
                opened = datetime.now(timezone.utc)
            holding = max(0.0, (datetime.now(timezone.utc) - opened).total_seconds())
            pnl_pct = pnl / entry_cap * 100 if entry_cap else 0
            acc_row = c.execute("SELECT cash FROM account WHERE id=1").fetchone()
            cash_before = float(acc_row[0]) if acc_row else 0.0
            c.execute("""INSERT INTO trades(symbol,action,side,entry_price,exit_price,qty,capital,stop_loss,target,holding_seconds,pnl,pnl_pct,strategy,confidence,regime,entry_reason,exit_reason,risk_decision,created_at,product_type)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                symbol, 'SELL' if side == 'LONG' else 'COVER', side, p['entry_price'], fill, p['qty'],
                entry_cap, p['stop_loss'], p['target'], holding, pnl, pnl_pct, p['strategy'],
                p['confidence'], regime, 'AI proposal', reason, 'APPROVED', datetime.now(timezone.utc).isoformat(), prod_type
            ))
            c.execute("DELETE FROM positions WHERE symbol=? AND sleeve=?", (symbol, pos_sleeve))
            # BUG-027: Delta update for cash — all within single transaction
            c.execute("UPDATE account SET cash=cash+?,updated_at=? WHERE id=1", (released - exit_cost, datetime.now(timezone.utc).isoformat()))

        # Cancel active bracket legs for this position
        self.bracket_manager.cancel_bracket(symbol, reason=reason)

        from .trade_logger import log_trade_event
        log_trade_event(
            "CLOSE", symbol, prod_type, side, 'SELL' if side == 'LONG' else 'COVER', p['qty'],
            p['entry_price'], db=self.db, sleeve=pos_sleeve, exit_price=fill,
            stop_loss=p.get('stop_loss'), target=p.get('target'), opened_at=p.get('opened_at'),
            holding_seconds=holding, gross_pnl=gross, entry_cost=entry_cost, exit_cost=exit_cost,
            net_pnl=pnl, pnl_pct=pnl_pct, capital_deployed=entry_cap,
            cash_before=cash_before, cash_after=cash_before + (released - exit_cost),
            strategy=p.get('strategy'), confidence=p.get('confidence'), reason=reason,
        )
        self.db.log('INFO', f"PAPER {side} CLOSE {symbol} @ {fill:.2f} P&L={pnl:.2f}")
        return True

    def cost(self, value, action, segment='INTRADAY', adtv=None):
        if not hasattr(self, '_cost_model'):
            from .costs import CostModel
            self._cost_model = CostModel(self.cfg)
        return self._cost_model.calculate(value, action, segment, adtv=adtv)

