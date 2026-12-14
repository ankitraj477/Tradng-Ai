"""
Live NSE Index Option-Chain Feed for NIFTY & BANKNIFTY.
Fetches real exchange-traded contract LTPs, Open Interest, Volume, and expiries,
with thread-safe TTL caching and clean fallback when offline or rate-limited.
"""
import json
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional


_INDEX_SLUGS = {
    "NIFTY": "nifty",
    "BANKNIFTY": "nifty-bank",
}

_CHAIN_CACHE: Dict[tuple[str, str], tuple[float, Dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()
_DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}


def normalize_groww_payload(
    raw: Dict[str, Any],
    index_name: str,
    expiry: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Convert Groww option-chain JSON into Tradng-Ai normalized contract snapshot."""
    if not isinstance(raw, dict):
        return None
    oc = raw.get("optionChain")
    if not isinstance(oc, dict):
        return None

    chains = oc.get("optionChains") or []
    if not isinstance(chains, list) or not chains:
        return None

    exp_dto = oc.get("expiryDetailsDto") or {}
    expiry_dates = list(exp_dto.get("expiryDates") or [])
    actual_expiry = str(exp_dto.get("currentExpiry") or "").strip()[:10]
    req_expiry = str(expiry or "").strip()[:10]
    # Strict expiry validation: never return contracts from a different expiry (e.g. 15 Dec for 22 Dec)
    if req_expiry and actual_expiry and actual_expiry != req_expiry:
        return None
    resolved_expiry = actual_expiry or req_expiry or (expiry_dates[0] if expiry_dates else "")

    contracts: List[Dict[str, Any]] = []
    total_call_oi = 0.0
    total_put_oi = 0.0

    for row in chains:
        if not isinstance(row, dict):
            continue
        raw_strike = row.get("strikePrice")
        if raw_strike is None:
            continue
        try:
            strike_num = float(raw_strike)
        except (ValueError, TypeError):
            continue
        # Groww encodes strikes in paise (e.g. 2555000 -> 25550.0)
        strike = round(strike_num / 100.0, 2) if strike_num >= 100000.0 else strike_num

        for key_name, opt_type in (("callOption", "CE"), ("putOption", "PE")):
            leg = row.get(key_name)
            if not isinstance(leg, dict):
                continue
            ltp = float(leg.get("ltp") or leg.get("close") or 0.0)
            oi = float(leg.get("openInterest") or 0.0)
            vol = float(leg.get("volume") or 0.0)
            if opt_type == "CE":
                total_call_oi += oi
            else:
                total_put_oi += oi

            contracts.append({
                "strike": strike,
                "option_type": opt_type,
                "ltp": round(ltp, 2),
                "lastPrice": round(ltp, 2),
                "close": round(float(leg.get("close") or ltp), 2),
                "oi": oi,
                "openInterest": oi,
                "volume": vol,
                "contract_id": leg.get("growwContractId") or "",
                "display_name": leg.get("longDisplayName") or "",
                "lot_size": int(leg.get("marketLot") or 0),
            })

    if not contracts:
        return None

    return {
        "source": "live_nse_option_chain",
        "index": str(index_name or "NIFTY").upper(),
        "expiry": resolved_expiry,
        "expiry_dates": expiry_dates,
        "total_call_oi": total_call_oi,
        "total_put_oi": total_put_oi,
        "contracts": contracts,
    }


def fetch_live_option_chain(
    index_name: str = "NIFTY",
    expiry: Optional[str] = None,
    cache_ttl: float = 15.0,
    timeout: float = 6.0,
) -> Optional[Dict[str, Any]]:
    """
    Retrieve live NSE index option chain snapshot (NIFTY / BANKNIFTY) with 15s TTL cache.
    Returns None cleanly if network is unavailable or offline.
    """
    idx = str(index_name or "NIFTY").upper()
    slug = _INDEX_SLUGS.get(idx)
    if not slug:
        return None

    exp_key = str(expiry or "").strip()[:10]
    cache_key = (idx, exp_key)
    now_ts = time.time()

    with _CACHE_LOCK:
        cached = _CHAIN_CACHE.get(cache_key)
        if cached and (now_ts - cached[0]) < cache_ttl:
            return cached[1]

    url = f"https://groww.in/v1/api/option_chain_service/v1/option_chain/derivatives/{slug}"
    if exp_key:
        url = f"{url}?expiry={exp_key}"

    try:
        req = urllib.request.Request(url, headers=_DEFAULT_HEADERS)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            raw = json.loads(resp.read().decode("utf-8", errors="ignore"))
        snap = normalize_groww_payload(raw, idx, expiry=exp_key or None)
        if snap:
            with _CACHE_LOCK:
                _CHAIN_CACHE[cache_key] = (now_ts, snap)
            return snap
    except Exception:
        # Serve slightly stale snapshot up to 5 minutes during transient network hiccups
        with _CACHE_LOCK:
            cached = _CHAIN_CACHE.get(cache_key)
            if cached and (now_ts - cached[0]) < 300.0:
                return cached[1]
    return None
