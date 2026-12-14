"""
Dedicated Forensic Trade Audit Logger for Tradng-Ai.

Persists every order/trade lifecycle event (OPEN, CLOSE, AMO_PLACED) with complete
forensic details (entry/exit prices, IST buy & sell timestamps, holding duration,
F&O expiry/strike/option_type/legs, pricing source, spot, costs, P&L, cash impact,
and reasons) into:
  1. logs/trade_audit.jsonl  (machine-readable JSON Lines for queries/APIs)
  2. logs/trade_audit.log    (rotating human-readable IST audit log for debugging)
"""

from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_LOCK = threading.RLock()
_AUDIT_LOGGERS: Dict[str, logging.Logger] = {}


def _fmt_ist(raw_ts: Optional[str]) -> tuple[str, str]:
    """Return (full 'YYYY-MM-DD HH:MM:SS IST', 'YYYY-MM-DD') for an ISO/UTC timestamp."""
    if not raw_ts:
        dt = datetime.now(IST)
        return dt.strftime("%Y-%m-%d %H:%M:%S IST"), dt.strftime("%Y-%m-%d")
    try:
        dt = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt_ist = dt.astimezone(IST)
        return dt_ist.strftime("%Y-%m-%d %H:%M:%S IST"), dt_ist.strftime("%Y-%m-%d")
    except Exception:
        s = str(raw_ts)
        return s, s[:10]


def _resolve_log_dir(db: Any = None, log_dir: Optional[Path] = None) -> Optional[Path]:
    """Skip disk writes for in-memory test DBs unless an explicit log_dir is provided."""
    if log_dir is not None:
        p = Path(log_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    if db is not None and str(getattr(db, "path", "") or "") == ":memory:":
        return None
    p = Path(__file__).resolve().parent.parent / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _get_file_logger(log_dir: Path) -> logging.Logger:
    key = str(log_dir.resolve())
    with _LOCK:
        if key in _AUDIT_LOGGERS:
            return _AUDIT_LOGGERS[key]
        logger = logging.getLogger(f"tradng_ai.trade_audit.{abs(hash(key))}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.handlers.clear()
        handler = RotatingFileHandler(
            filename=str(log_dir / "trade_audit.log"),
            maxBytes=20 * 1024 * 1024,  # 20 MB per file
            backupCount=10,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        _AUDIT_LOGGERS[key] = logger
        return logger


def _parse_legs(legs_val: Any) -> List[Dict[str, Any]]:
    if isinstance(legs_val, list):
        return legs_val
    if isinstance(legs_val, str) and legs_val.strip():
        try:
            decoded = json.loads(legs_val)
            if isinstance(decoded, list):
                return decoded
        except Exception:
            return [{"raw": legs_val}]
    return []


def log_trade_event(
    event: str,
    symbol: str,
    product_type: str,
    side: str,
    action: str,
    qty: int,
    entry_price: float,
    db: Any = None,
    log_dir: Optional[Path] = None,
    **meta: Any,
) -> Optional[Dict[str, Any]]:
    """
    Record a complete forensic trade event (OPEN / CLOSE / AMO_PLACED).
    Never raises into execution paths; always safe offline or under concurrency.
    """
    try:
        target_dir = _resolve_log_dir(db=db, log_dir=log_dir)
        if target_dir is None:
            return None

        now_utc = datetime.now(timezone.utc)
        now_utc_iso = now_utc.isoformat()
        now_ist_str, now_ist_date = _fmt_ist(now_utc_iso)

        ev = str(event or "TRADE").upper()
        prod = str(product_type or "INTRADAY").upper()
        buy_ts_raw = meta.get("opened_at") or meta.get("buy_time") or now_utc_iso
        buy_time_ist, buy_date_ist = _fmt_ist(buy_ts_raw)
        sell_time_ist, sell_date_ist = (now_ist_str, now_ist_date) if ev == "CLOSE" else ("", "")

        legs = _parse_legs(meta.get("legs") or meta.get("legs_info"))
        record: Dict[str, Any] = {
            "event": ev,
            "logged_at_ist": now_ist_str,
            "logged_at_utc": now_utc_iso,
            "product_type": prod,
            "sleeve": meta.get("sleeve") or prod.lower(),
            "symbol": symbol,
            "side": str(side or "").upper(),
            "action": str(action or "").upper(),
            "qty": int(qty),
            "entry_price": round(float(entry_price or 0.0), 4),
            "exit_price": round(float(meta["exit_price"]), 4) if meta.get("exit_price") is not None else None,
            "stop_loss": round(float(meta["stop_loss"]), 4) if meta.get("stop_loss") is not None else None,
            "target": round(float(meta["target"]), 4) if meta.get("target") is not None else None,
            "buy_date_ist": buy_date_ist,
            "buy_time_ist": buy_time_ist,
            "sell_date_ist": sell_date_ist or None,
            "sell_time_ist": sell_time_ist or None,
            "holding_seconds": round(float(meta["holding_seconds"]), 2) if meta.get("holding_seconds") is not None else None,
            "gross_pnl": round(float(meta["gross_pnl"]), 2) if meta.get("gross_pnl") is not None else None,
            "entry_cost": round(float(meta["entry_cost"]), 2) if meta.get("entry_cost") is not None else None,
            "exit_cost": round(float(meta["exit_cost"]), 2) if meta.get("exit_cost") is not None else None,
            "net_pnl": round(float(meta["net_pnl"]), 2) if meta.get("net_pnl") is not None else None,
            "pnl_pct": round(float(meta["pnl_pct"]), 2) if meta.get("pnl_pct") is not None else None,
            "capital_deployed": round(float(meta["capital_deployed"]), 2) if meta.get("capital_deployed") is not None else None,
            "cash_before": round(float(meta["cash_before"]), 2) if meta.get("cash_before") is not None else None,
            "cash_after": round(float(meta["cash_after"]), 2) if meta.get("cash_after") is not None else None,
            "strategy": meta.get("strategy") or "",
            "confidence": meta.get("confidence"),
            "pricing_source": meta.get("pricing_source") or "",
            "spot": round(float(meta["spot"]), 2) if meta.get("spot") is not None else None,
            "iv": round(float(meta["iv"]), 4) if meta.get("iv") is not None else None,
            "expiry_date": meta.get("expiry_date") or "",
            "option_type": meta.get("option_type") or "",
            "strike_price": float(meta["strike_price"]) if meta.get("strike_price") is not None else None,
            "legs": legs,
            "reason": meta.get("reason") or "",
        }

        # Human-readable single-line audit summary
        px_part = (
            f"Entry: ₹{record['entry_price']:.2f} ({buy_time_ist}) -> Exit: ₹{record['exit_price']:.2f} ({sell_time_ist})"
            if record["exit_price"] is not None
            else f"Entry: ₹{record['entry_price']:.2f} ({buy_time_ist})"
        )
        fno_part = ""
        if prod == "FNO" or record["expiry_date"] or record["option_type"]:
            legs_txt = ", ".join(
                f"{l.get('action', '')} {l.get('name') or (str(l.get('strike', '')) + ' ' + str(l.get('type', '')))}".strip()
                for l in legs
            )
            fno_part = (
                f" | Expiry: {record['expiry_date'] or 'N/A'}"
                f" Opt: {record['option_type'] or 'N/A'}"
                f" Strike: {record['strike_price'] or 'N/A'}"
                + (f" Legs: [{legs_txt}]" if legs_txt else "")
            )
        pnl_part = ""
        if record["net_pnl"] is not None:
            pnl_part = (
                f" | Gross: ₹{record['gross_pnl'] or 0.0:+.2f}"
                f" Fees: ₹{(record['entry_cost'] or 0.0) + (record['exit_cost'] or 0.0):.2f}"
                f" Net P&L: ₹{record['net_pnl']:+.2f} ({record['pnl_pct'] or 0.0:+.2f}%)"
            )
        cash_part = ""
        if record["cash_before"] is not None and record["cash_after"] is not None:
            cash_part = f" | Cash: ₹{record['cash_before']:.2f} -> ₹{record['cash_after']:.2f}"
        src_part = f" | Src: {record['pricing_source']}" if record["pricing_source"] else ""
        spot_part = f" Spot: {record['spot']:.2f}" if record["spot"] else ""

        human_line = (
            f"[{now_ist_str}] [{prod}] [{ev}] {symbol} | {record['action']} ({record['side']}) x{record['qty']} | "
            f"{px_part} | SL: {record['stop_loss']} TP: {record['target']}"
            f"{fno_part}{pnl_part}{cash_part}{src_part}{spot_part} | "
            f"Strategy: {record['strategy']} | Reason: {record['reason']}"
        )

        with _LOCK:
            jsonl_path = target_dir / "trade_audit.jsonl"
            with open(jsonl_path, "a", encoding="utf-8") as jf:
                jf.write(json.dumps(record, ensure_ascii=False) + "\n")
            _get_file_logger(target_dir).info(human_line)

        return record
    except Exception:
        return None


def read_recent_trade_audit(limit: int = 100, symbol: Optional[str] = None, product_type: Optional[str] = None, log_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Read the newest N structured trade audit events from logs/trade_audit.jsonl."""
    base_dir = _resolve_log_dir(log_dir=log_dir)
    if base_dir is None:
        return []
    jsonl_path = base_dir / "trade_audit.jsonl"
    if not jsonl_path.exists():
        return []
    try:
        lines = jsonl_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        out: List[Dict[str, Any]] = []
        sym_u = str(symbol or "").upper()
        prod_u = str(product_type or "").upper()
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                item = json.loads(raw)
            except Exception:
                continue
            if sym_u and sym_u not in str(item.get("symbol", "")).upper():
                continue
            if prod_u and str(item.get("product_type", "")).upper() != prod_u:
                continue
            out.append(item)
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []
