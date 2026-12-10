"""
Index Chain Manager for Nifty 50 and Bank Nifty.
Routes contract lot sizes, Tuesday weekly/monthly expiries, NSE holidays,
statutory option-sell STT, and option-chain / Black-Scholes pricing through
StrategyConfig and MarketCalendar.
"""
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo
import time as _time

from ..market_calendar import MarketCalendar
from ..strategy_config import load_strategy_config
from .pricing import (
    compute_iv_rank,
    estimate_vix_iv,
    fetch_option_chain_snapshot,
    price_multi_leg_structure,
    price_option_leg,
)

IST = ZoneInfo("Asia/Kolkata")

# Default current-schedule lots (prefer IndexChainManager.get_lot_size(index, asof) for date-effective resolution)
LOT_SIZES = {
    "NIFTY": 65,
    "BANKNIFTY": 30,
}

STRIKE_INTERVALS = {
    "NIFTY": 50,
    "BANKNIFTY": 100,
}


def _default_calendar():
    cfg = load_strategy_config()
    return cfg, MarketCalendar(cfg)


class IndexChainManager:
    def __init__(self, provider=None, strategy_cfg=None, calendar=None):
        self.provider = provider
        self.strategy_cfg = strategy_cfg or load_strategy_config()
        self.calendar = calendar or MarketCalendar(self.strategy_cfg)
        self._spot_cache = {}
        self._spot_time = {}
        self._chain_cache = {}
        self._chain_time = {}
        self._iv_cache = None
        self._iv_time = 0.0
        self._pcr_cache = {}
        self._pcr_time = {}
        # Apply 15-second network cache to live providers (with _download) to protect API rate limits
        self._cache_ttl = 15.0 if hasattr(provider, "_download") else 0.0

    def get_lot_size(self, index_name: str = "NIFTY", ref_date: date = None) -> int:
        """Resolve date-effective NSE contract lot size from config/strategy.json."""
        asof = ref_date or datetime.now(IST).date()
        return self.strategy_cfg.get_lot_size(index_name.upper(), asof)

    def get_option_sell_stt_rate(self, ref_date: date = None) -> float:
        """Resolve statutory option-sell STT rate (0.15% from 2026-04-01) from config/strategy.json."""
        asof = ref_date or datetime.now(IST).date()
        return self.strategy_cfg.get_stt_rate("options", asof, side="SELL")

    @staticmethod
    def get_next_expiry(
        ref_date: date = None,
        index_name: str = "NIFTY",
        min_dte: int = 2,
        calendar: MarketCalendar = None,
    ) -> str:
        """
        Calculate next valid NSE expiry using MarketCalendar:
        - NIFTY: Tuesday weekly expiry (rolls to next Tuesday if DTE < min_dte, shifting back on NSE holidays).
        - BANKNIFTY: Last Tuesday of the month (monthly-only, rolls to next month if DTE < min_dte).
        """
        today = ref_date or datetime.now(IST).date()
        sym = str(index_name or "NIFTY").upper()
        if calendar is None:
            _, calendar = _default_calendar()

        weekly_ok = bool(calendar.cfg.raw["contracts"].get(sym, {}).get("weekly_enabled", True))
        if weekly_ok:
            cursor = today
            for _ in range(6):
                exp = calendar.get_weekly_expiry(cursor, sym)
                if (exp - today).days >= int(min_dte):
                    return exp.strftime("%Y-%m-%d")
                cursor = cursor + timedelta(days=7)
            return calendar.get_weekly_expiry(today + timedelta(days=7), sym).strftime("%Y-%m-%d")

        # Monthly-only index (e.g. BANKNIFTY): last Tuesday of current or following month
        year, month = today.year, today.month
        for _ in range(4):
            exp = calendar.get_monthly_expiry(year, month, sym)
            if (exp - today).days >= int(min_dte):
                return exp.strftime("%Y-%m-%d")
            month += 1
            if month > 12:
                month = 1
                year += 1
        return calendar.get_monthly_expiry(year, month, sym).strftime("%Y-%m-%d")

    def is_near_macro_event(self, ref_date: date = None, lookahead_days: int = 2) -> tuple[bool, str]:
        """Return (True, event_desc) when an upcoming scheduled macro/RBI/Budget event is within lookahead_days trading days."""
        today = ref_date or datetime.now(IST).date()
        for ev in self.calendar.events:
            try:
                ev_date = self.calendar._to_date(ev["date"])
            except Exception:
                continue
            if ev_date < today:
                continue
            t_days = len(self.calendar.trading_days_between(today, ev_date)) - 1
            if 0 <= t_days <= lookahead_days:
                return True, f"{ev['name']} ({ev.get('type', 'EVENT')}) on {ev['date']}"
        return False, ""

    @staticmethod
    def round_strike(spot: float, index_name: str = "NIFTY") -> int:
        """Round spot price to the nearest option strike interval."""
        interval = STRIKE_INTERVALS.get(index_name.upper(), 50)
        return int(round(spot / interval) * interval)

    def get_iv(self, default_iv: float = 0.14) -> float:
        now = _time.time()
        if self._cache_ttl > 0 and self._iv_cache is not None and (now - self._iv_time) < max(30.0, self._cache_ttl):
            return self._iv_cache
        iv = estimate_vix_iv(self.provider, default_iv=default_iv)
        if self._cache_ttl > 0:
            self._iv_cache = iv
            self._iv_time = now
        return iv

    def get_iv_rank(self, current_iv: float = None) -> float:
        iv = current_iv if current_iv is not None else self.get_iv()
        return compute_iv_rank(self.provider, iv)

    def get_option_chain(self, index_name: str = "NIFTY", expiry_date: str = None):
        key = (index_name.upper(), expiry_date or "")
        now = _time.time()
        if key in self._chain_cache and (now - self._chain_time.get(key, 0.0)) < 30.0:
            return self._chain_cache[key]
        snap = fetch_option_chain_snapshot(self.provider, index_name, expiry_date=expiry_date)
        if snap:
            self._chain_cache[key] = snap
            self._chain_time[key] = now
        return snap

    def price_leg(self, index_name, strike, option_type, expiry_date, spot=None, iv=None, action="BUY"):
        s = float(spot or self.get_spot_price(index_name))
        vol = float(iv if iv is not None else self.get_iv())
        snap = self.get_option_chain(index_name, expiry_date)
        return price_option_leg(
            spot=s,
            strike=strike,
            option_type=option_type,
            expiry_date=expiry_date,
            iv=vol,
            snapshot=snap,
            action=action,
        )

    def price_structure(self, index_name, legs, expiry_date, spot=None, iv=None):
        s = float(spot or self.get_spot_price(index_name))
        vol = float(iv if iv is not None else self.get_iv())
        snap = self.get_option_chain(index_name, expiry_date)
        return price_multi_leg_structure(
            legs=legs,
            spot=s,
            expiry_date=expiry_date,
            iv=vol,
            snapshot=snap,
        )

    def get_spot_price(self, index_name: str = "NIFTY", force_refresh: bool = False) -> float:
        """Fetch spot price for Nifty 50 or Bank Nifty with fast cache protection."""
        now = _time.time()
        key = index_name.upper()
        if not force_refresh and key in self._spot_cache and (now - self._spot_time.get(key, 0.0)) < self._cache_ttl:
            return self._spot_cache[key]

        symbol = "^NSEI" if key == "NIFTY" else "^NSEBANK"
        if self.provider and hasattr(self.provider, "quote"):
            try:
                q = self.provider.quote(symbol)
                if q and "price" in q:
                    price = float(q["price"])
                    if price > 0:
                        self._spot_cache[key] = price
                        self._spot_time[key] = now
                        return price
            except Exception:
                pass

            # Tier 2: Fetch latest close from recent history if quote was stale at market open
            if hasattr(self.provider, "history"):
                try:
                    df = self.provider.history(symbol, period="2d", interval="5m")
                    if not df.empty:
                        close_col = "Close" if "Close" in df.columns else ("close" if "close" in df.columns else None)
                        if close_col:
                            h_price = float(df.iloc[-1][close_col])
                            if h_price > 0:
                                self._spot_cache[key] = h_price
                                self._spot_time[key] = now
                                return h_price
                except Exception:
                    pass

        if key in self._spot_cache:
            return self._spot_cache[key]

        # In offline/mock test environments without a provider, return standard test base
        if self.provider is None:
            return 24000.0 if key == "NIFTY" else 54000.0

        return 0.0

    def estimate_pcr(self, index_name: str = "NIFTY") -> float:
        """
        Compute Open-Interest Put-Call Ratio (PCR) from live option chain snapshot when
        available; otherwise derive empirical PCR from recent index price/trend skew.
        """
        key = index_name.upper()
        now = _time.time()
        if self._cache_ttl > 0 and key in self._pcr_cache and (now - self._pcr_time.get(key, 0.0)) < max(15.0, self._cache_ttl):
            return self._pcr_cache[key]
        snap = self.get_option_chain(key)
        if snap:
            put_oi = float(snap.get("total_put_oi") or 0.0)
            call_oi = float(snap.get("total_call_oi") or 0.0)
            if call_oi <= 0.0:
                for c in (snap.get("contracts") or snap.get("records") or []):
                    oi = float(c.get("oi") or c.get("openInterest") or 0.0)
                    typ = str(c.get("option_type") or c.get("type") or "").upper()
                    if typ == "PE":
                        put_oi += oi
                    elif typ == "CE":
                        call_oi += oi
            if call_oi > 0.0 and put_oi > 0.0:
                pcr_val = round(put_oi / call_oi, 3)
                if self._cache_ttl > 0:
                    self._pcr_cache[key] = pcr_val
                    self._pcr_time[key] = now
                return pcr_val

        # Fallback from recent intraday index return skew when option chain is absent
        symbol = "^NSEI" if key == "NIFTY" else "^NSEBANK"
        if self.provider and hasattr(self.provider, "history"):
            try:
                df = self.provider.history(symbol, period="5d", interval="5m")
                if df is not None and len(df) >= 10:
                    close_col = "Close" if "Close" in df.columns else ("close" if "close" in df.columns else None)
                    if close_col:
                        closes = df[close_col].astype(float)
                        ema20 = float(closes.ewm(span=min(20, len(closes)), adjust=False).mean().iloc[-1])
                        spot = float(closes.iloc[-1])
                        rel = (spot - ema20) / max(1.0, ema20)
                        # Put writing builds when spot holds above EMA (bullish), call writing when below
                        pcr_est = round(1.0 + max(-0.28, min(0.32, rel * 25.0)), 3)
                        if self._cache_ttl > 0:
                            self._pcr_cache[key] = pcr_est
                            self._pcr_time[key] = now
                        return pcr_est
            except Exception:
                pass
        return 1.00
