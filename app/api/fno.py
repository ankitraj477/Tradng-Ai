"""
Futures & Options (F&O) Desk API Blueprint
Provides defined-risk spread analytics, option chain Greeks, theta decay tracking, and expiry square-off.
"""
from datetime import datetime, timezone
import json
from flask import Blueprint, jsonify, current_app
from ..accounting import portfolio_metrics, is_long_option_position
from ..market_hours import now_ist, IST, market_phase, market_open
from .overview import _enrich_trade, _holding_minutes, _compute_fno_greeks

fno_bp = Blueprint("fno", __name__, url_prefix="/api/desks/fno")


@fno_bp.route("/state", methods=["GET"])
def fno_state():
    db = current_app.config["DB"]
    cfg = current_app.config.get("CFG", {})
    provider = current_app.config.get("PROVIDER")
    account = db.account()
    if not account:
        return jsonify({"error": "Trading account is not initialized."}), 503

    all_positions = db.positions()
    fno_positions = [
        p for p in all_positions
        if str(p.get("product_type", "")).upper() == "FNO"
    ]

    for p in fno_positions:
        p["holding_minutes"] = _holding_minutes(p.get("opened_at"))
        qty = float(p.get("qty", 1) or 1)
        entry = float(p.get("entry_price", 0) or 0)
        curr = float(p.get("current_price", entry) or entry)
        if is_long_option_position(p):
            pos_pnl = (curr - entry) * qty
        else:
            pos_pnl = (entry - curr) * qty
        p["pnl"] = round(pos_pnl, 2)
        p["pnl_pct"] = round(((pos_pnl / (entry * qty)) * 100) if (entry * qty) > 0 else 0.0, 2)
        p["market_value"] = round(curr * qty, 2)
        if isinstance(p.get("legs_info"), str) and p["legs_info"].strip():
            try:
                p["legs"] = json.loads(p["legs_info"])
            except Exception:
                p["legs"] = []

    raw_trades = db.trades_by_product("FNO", 30) if hasattr(db, "trades_by_product") else [
        t for t in db.trades(50) if str(t.get("product_type", "")).upper() == "FNO"
    ]
    enriched_trades = [_enrich_trade(t) for t in raw_trades]

    from ..fno.index_chain import IndexChainManager
    fno_chain = IndexChainManager(provider)
    fno_expiry = fno_chain.get_next_expiry()
    fno_pcr = fno_chain.estimate_pcr("NIFTY")

    short_margin_pct = float(cfg.get("execution", {}).get("short_margin_pct", 0.25))
    metrics = portfolio_metrics(account, all_positions, short_margin_pct)
    total_capital = round(float(metrics["equity"]), 2)
    alloc = db.get_capital_allocation()
    fno_allocated_cap = round(total_capital * (float(alloc.get("fno", 20.0)) / 100.0), 2)
    unrealized_pnl = sum(float(p.get("pnl", 0)) for p in fno_positions)
    realized_pnl = sum(float(t.get("pnl", 0)) for t in enriched_trades if "pnl" in t)
    fno_margin = sum(
        (float(p.get("entry_price", 0) or 0) * float(p.get("qty", 1) or 1))
        if is_long_option_position(p)
        else float(p.get("entry_cost", 0) or 0)
        for p in fno_positions
    )

    # Live active F&O positions & spreads from SQLite (zero mock entries)
    active_spreads = []
    for p in fno_positions:
        sym = str(p.get("symbol", ""))
        underlying = "BANKNIFTY" if "BANKNIFTY" in sym.upper() else "NIFTY"
        active_spreads.append({
            "symbol": sym,
            "name": p.get("strategy") or sym,
            "type": "LONG_OPTION" if is_long_option_position(p) else "DEFINED_RISK_SPREAD",
            "underlying": underlying,
            "expiry": p.get("expiry_date") or fno_expiry,
            "option_type": p.get("option_type") or "",
            "strike_price": p.get("strike_price") or 0.0,
            "entry_price": float(p.get("entry_price") or 0.0),
            "current_price": float(p.get("current_price") or p.get("entry_price") or 0.0),
            "target": p.get("target"),
            "stop_loss": p.get("stop_loss"),
            "legs": p.get("legs", []),
            "status": "RUNNING",
            "pnl": round(float(p.get("pnl") or 0.0), 2),
        })

    # Live portfolio Greeks computed across open F&O positions
    computed_greeks = _compute_fno_greeks(fno_positions, fno_chain)
    greeks = {
        "net_delta": f"{computed_greeks['net_delta']:+.2f}",
        "net_theta": f"{computed_greeks['net_theta']:+.2f} / day",
        "net_gamma": f"{computed_greeks['net_gamma']:+.4f}",
        "net_vega": f"{computed_greeks['net_vega']:+.2f}",
        "raw": computed_greeks,
        "pcr": fno_pcr,
    }

    return jsonify({
        "desk": "FNO_SPREADS",
        "market_phase": market_phase(),
        "market_open": market_open(),
        "next_expiry": fno_expiry,
        "total_capital": total_capital,
        "metrics": {
            "total_capital": total_capital,
            "allocated_capital": fno_allocated_cap,
            "margin_used": round(fno_margin, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "realized_pnl": round(realized_pnl, 2),
            "open_spreads_count": len(active_spreads),
            "pcr": fno_pcr,
            "closed_trades_count": len(enriched_trades)
        },
        "greeks": greeks,
        "positions": fno_positions,
        "trades": enriched_trades,
        "spreads": active_spreads
    })


@fno_bp.route("/positions", methods=["GET"])
def get_fno_positions():
    db = current_app.config["DB"]
    all_positions = db.positions()
    fno_positions = [
        p for p in all_positions
        if str(p.get("product_type", "")).upper() == "FNO"
    ]
    return jsonify({"positions": fno_positions})


@fno_bp.route("/chain", methods=["GET"])
def get_fno_chain():
    provider = current_app.config.get("PROVIDER")
    from ..fno.index_chain import IndexChainManager
    fno_chain = IndexChainManager(provider)
    return jsonify({
        "underlying": "NIFTY",
        "expiry": fno_chain.get_next_expiry(),
        "pcr": fno_chain.estimate_pcr("NIFTY")
    })

