"""
Black-Scholes-Merton European option pricing, implied volatility, Greeks,
and live option-chain snapshot lookup with realistic bid/ask spread slippage.
"""
import math
from datetime import date, datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SQRT_2 = math.sqrt(2.0)
SQRT_2PI = math.sqrt(2.0 * math.pi)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT_2))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / SQRT_2PI


def bs_price_greeks(
    spot: float,
    strike: float,
    tte_years: float,
    iv: float = 0.14,
    r: float = 0.065,
    option_type: str = "CE",
) -> Dict[str, float]:
    """Compute theoretical European Call/Put price and Greeks (delta, gamma, theta_daily, vega)."""
    s = max(1e-6, float(spot))
    k = max(1e-6, float(strike))
    t = max(1.0 / (365.0 * 24.0), float(tte_years))
    sigma = max(0.05, min(1.50, float(iv)))
    opt = str(option_type or "CE").upper()
    is_call = opt in ("CE", "CALL", "C")

    sqrt_t = math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    disc = math.exp(-r * t)
    pdf_d1 = _norm_pdf(d1)

    if is_call:
        price = s * _norm_cdf(d1) - k * disc * _norm_cdf(d2)
        delta = _norm_cdf(d1)
        theta_annual = (
            -(s * pdf_d1 * sigma) / (2.0 * sqrt_t)
            - r * k * disc * _norm_cdf(d2)
        )
    else:
        price = k * disc * _norm_cdf(-d2) - s * _norm_cdf(-d1)
        delta = _norm_cdf(d1) - 1.0
        theta_annual = (
            -(s * pdf_d1 * sigma) / (2.0 * sqrt_t)
            + r * k * disc * _norm_cdf(-d2)
        )

    gamma = pdf_d1 / (s * sigma * sqrt_t)
    vega = (s * pdf_d1 * sqrt_t) / 100.0  # per 1% IV move
    theta_daily = theta_annual / 365.0

    return {
        "price": round(max(0.05, float(price)), 2),
        "delta": round(float(delta), 4),
        "gamma": round(float(gamma), 6),
        "theta_daily": round(float(theta_daily), 2),
        "vega": round(float(vega), 2),
        "iv": round(sigma, 4),
    }


def compute_dte_years(expiry_date: Optional[str], ref_dt: Optional[datetime] = None) -> float:
    """Compute time to expiry (in years) up to 15:30 IST on expiry_date."""
    now_dt = ref_dt or datetime.now(IST)
    if not expiry_date:
        return 5.0 / 365.0
    try:
        exp_d = datetime.strptime(str(expiry_date)[:10], "%Y-%m-%d").date()
        exp_dt = datetime(exp_d.year, exp_d.month, exp_d.day, 15, 30, tzinfo=IST)
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=IST)
        secs = max(3600.0, (exp_dt - now_dt).total_seconds())
        return secs / (365.0 * 86400.0)
    except Exception:
        return 5.0 / 365.0


def fetch_option_chain_snapshot(
    provider: Any,
    index_name: str,
    expiry_date: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Attempt to retrieve an option-chain snapshot from an attached provider
    (`option_chain` method) if available; returns None cleanly offline or when unsupported.
    """
    if provider is None:
        return None
    if hasattr(provider, "option_chain"):
        try:
            snap = provider.option_chain(index_name.upper(), expiry=expiry_date)
            if isinstance(snap, dict) and snap:
                return snap
        except Exception:
            return None
    return None


def estimate_vix_iv(provider: Any, default_iv: float = 0.14) -> float:
    """Resolve annualized IV from ^INDIAVIX quote when available, else return bounded default."""
    if provider and hasattr(provider, "quote"):
        try:
            q = provider.quote("^INDIAVIX")
            if q and q.get("price"):
                vix_val = float(q["price"])
                if 5.0 <= vix_val <= 90.0:
                    return round(vix_val / 100.0, 4)
        except Exception:
            pass
    return float(default_iv)


def compute_iv_rank(provider: Any, current_iv: float, lookback_period: str = "3mo") -> float:
    """Estimate IV rank (0-100) from ^INDIAVIX history if available, else neutral 50.0."""
    if provider and hasattr(provider, "history"):
        try:
            df = provider.history("^INDIAVIX", period=lookback_period, interval="1d")
            if df is not None and len(df) >= 10:
                close_col = "Close" if "Close" in df.columns else ("close" if "close" in df.columns else None)
                if close_col:
                    vals = df[close_col].astype(float) / 100.0
                    lo, hi = float(vals.min()), float(vals.max())
                    if hi > lo:
                        return round(max(0.0, min(100.0, ((current_iv - lo) / (hi - lo)) * 100.0)), 1)
        except Exception:
            pass
    # Deterministic monotonic mapping around normal NSE VIX baseline (~11%-22%)
    return round(max(0.0, min(100.0, ((current_iv - 0.10) / 0.14) * 100.0)), 1)


def find_chain_contract(
    snapshot: Optional[Dict[str, Any]],
    strike: float,
    option_type: str,
) -> Optional[Dict[str, Any]]:
    """Lookup a single CE/PE contract inside a normalized option-chain snapshot."""
    if not snapshot:
        return None
    contracts = snapshot.get("contracts") or snapshot.get("records") or []
    opt = str(option_type or "CE").upper()
    target_k = float(strike)
    for c in contracts:
        try:
            c_strike = float(c.get("strike", c.get("strikePrice", -1)))
            c_type = str(c.get("option_type", c.get("type", ""))).upper()
            if abs(c_strike - target_k) < 1e-3 and c_type == opt:
                return c
        except Exception:
            continue
    return None


def price_option_leg(
    spot: float,
    strike: float,
    option_type: str,
    expiry_date: Optional[str],
    iv: float = 0.14,
    snapshot: Optional[Dict[str, Any]] = None,
    action: str = "BUY",
    ref_dt: Optional[datetime] = None,
    spread_slippage_pct: float = 0.015,
) -> Dict[str, Any]:
    """
    Price an individual option leg from live option-chain snapshot or BS fallback,
    applying realistic bid/ask spread slippage based on trade direction.
    """
    tte = compute_dte_years(expiry_date, ref_dt=ref_dt)
    bs = bs_price_greeks(spot=spot, strike=strike, tte_years=tte, iv=iv, option_type=option_type)
    contract = find_chain_contract(snapshot, strike, option_type)

    has_chain_quote = False
    if contract:
        bid = float(contract.get("bid") or 0.0)
        ask = float(contract.get("ask") or 0.0)
        raw_ltp = float(contract.get("ltp") or contract.get("lastPrice") or 0.0)
        if (bid > 0 and ask >= bid) or raw_ltp > 0:
            mid = ((bid + ask) / 2.0) if (bid > 0 and ask >= bid) else raw_ltp
            half_spread = max(0.05, (ask - bid) / 2.0) if (bid > 0 and ask >= bid) else max(0.10, mid * spread_slippage_pct)
            leg_iv = float(contract.get("iv") or iv)
            if leg_iv > 1.0:
                leg_iv = leg_iv / 100.0
            if leg_iv != iv:
                bs = bs_price_greeks(spot=spot, strike=strike, tte_years=tte, iv=leg_iv, option_type=option_type)
            has_chain_quote = True
            source = "option_chain"

    if not has_chain_quote:
        mid = bs["price"]
        half_spread = max(0.10, mid * spread_slippage_pct)
        source = "black_scholes"

    act = str(action or "BUY").upper()
    fill_price = round(mid + half_spread if act == "BUY" else max(0.05, mid - half_spread), 2)
    return {
        "mid": round(mid, 2),
        "fill_price": fill_price,
        "slippage": round(half_spread, 2),
        "source": source,
        **bs,
    }


def price_multi_leg_structure(
    legs: List[Dict[str, Any]],
    spot: float,
    expiry_date: Optional[str],
    iv: float = 0.14,
    snapshot: Optional[Dict[str, Any]] = None,
    ref_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Value all legs in an F&O spread/condor and compute signed net credit,
    net mark-to-market cost, total slippage, and net Greeks.
    """
    net_credit_mid = 0.0
    net_credit_fill = 0.0
    total_slippage = 0.0
    net_delta = 0.0
    net_gamma = 0.0
    net_theta = 0.0
    net_vega = 0.0
    short_deltas: List[float] = []
    sources = set()

    for leg in legs:
        act = str(leg.get("action", "BUY")).upper()
        opt_type = str(leg.get("type", leg.get("option_type", "CE"))).upper()
        strike = float(leg["strike"])
        priced = price_option_leg(
            spot=spot,
            strike=strike,
            option_type=opt_type,
            expiry_date=expiry_date,
            iv=iv,
            snapshot=snapshot,
            action=act,
            ref_dt=ref_dt,
        )
        sign = 1.0 if act == "SELL" else -1.0
        net_credit_mid += sign * priced["mid"]
        net_credit_fill += sign * priced["fill_price"]
        total_slippage += priced["slippage"]
        net_delta += sign * priced["delta"]
        net_gamma += sign * priced["gamma"]
        net_theta += sign * priced["theta_daily"]
        net_vega += sign * priced["vega"]
        if act == "SELL":
            short_deltas.append(abs(priced["delta"]))
        sources.add(priced["source"])

    return {
        "net_credit_mid": round(net_credit_mid, 2),
        "net_credit": round(net_credit_fill, 2),
        "net_debit": round(-net_credit_fill, 2),
        "slippage": round(total_slippage, 2),
        "delta": round(net_delta, 4),
        "gamma": round(net_gamma, 6),
        "theta_daily": round(net_theta, 2),
        "vega": round(net_vega, 2),
        "max_short_delta": round(max(short_deltas) if short_deltas else 0.0, 4),
        "iv": round(iv, 4),
        "source": "option_chain" if sources == {"option_chain"} else "black_scholes",
    }
