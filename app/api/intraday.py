"""
Intraday MIS Desk API Blueprint
Provides dedicated metrics, positions, auto-squareoff countdown, and strategy radar for Day Trading.
"""
from datetime import datetime, timezone
from flask import Blueprint, jsonify, current_app
from ..accounting import portfolio_metrics
from ..market_hours import now_ist, IST, market_phase, market_open
from ..intraday.timing import IntradayTimingManager
from .overview import _enrich_trade, _holding_minutes

intraday_bp = Blueprint("intraday", __name__, url_prefix="/api/desks/intraday")


def _seconds_until_squareoff():
    ist_now = now_ist()
    target_dt = ist_now.replace(hour=15, minute=10, second=0, microsecond=0)
    secs = int((target_dt - ist_now).total_seconds())
    return max(0, secs) if market_open() and secs > 0 else 0


@intraday_bp.route("/state", methods=["GET"])
def intraday_state():
    db = current_app.config["DB"]
    cfg = current_app.config.get("CFG", {})
    account = db.account()
    if not account:
        return jsonify({"error": "Trading account is not initialized."}), 503

    all_positions = db.positions()
    intra_positions = [
        p for p in all_positions
        if str(p.get("product_type", "INTRADAY")).upper() == "INTRADAY"
    ]

    for p in intra_positions:
        p["holding_minutes"] = _holding_minutes(p.get("opened_at"))
        qty = float(p.get("qty", 1) or 1)
        entry = float(p.get("entry_price", 0) or 0)
        curr = float(p.get("current_price", entry) or entry)
        side = str(p.get("side", "LONG")).upper()
        if side in ("SHORT", "SELL"):
            pos_pnl = (entry - curr) * qty
        else:
            pos_pnl = (curr - entry) * qty
        p["pnl"] = round(pos_pnl, 2)
        p["pnl_pct"] = round(((pos_pnl / (entry * qty)) * 100) if (entry * qty) > 0 else 0.0, 2)
        p["market_value"] = round(curr * qty, 2)

    raw_trades = db.trades_by_product("INTRADAY", 50) if hasattr(db, "trades_by_product") else [
        t for t in db.trades(50) if str(t.get("product_type", "INTRADAY")).upper() == "INTRADAY"
    ]
    enriched_trades = [_enrich_trade(t) for t in raw_trades]

    # Calculate Intraday Specific Metrics via unified portfolio_metrics
    short_margin_pct = float(cfg.get("execution", {}).get("short_margin_pct", 0.25))
    metrics = portfolio_metrics(account, all_positions, short_margin_pct)
    total_capital = round(float(metrics["equity"]), 2)
    alloc = db.get_capital_allocation()
    intra_allocated_cap = round(total_capital * (float(alloc.get("intraday", 40.0)) / 100.0), 2)
    intra_unrealized = sum(p.get("pnl", 0.0) for p in intra_positions)

    today_raw = db.trades_today("INTRADAY", 100) if hasattr(db, "trades_today") else raw_trades
    today_enriched = [_enrich_trade(t) for t in today_raw]
    intra_realized = sum(float(t.get("pnl", 0.0) or 0.0) for t in today_enriched)
    intra_margin = sum(float(p.get("market_value", 0)) * 0.20 for p in intra_positions)  # 5x leverage approx

    wins = [t for t in today_enriched if float(t.get("pnl", 0) or 0) > 0]
    win_rate = round((len(wins) / len(today_enriched) * 100) if today_enriched else 0.0, 1)

    timing_mgr = IntradayTimingManager()
    is_open = market_open()
    can_trade_now = timing_mgr.can_enter(now_ist(), allow_midday=True)
    rsi2_enabled = bool((cfg.get("intraday") or {}).get("enable_rsi2_mean_reversion", False))
    active_status = "SCANNING" if (is_open and can_trade_now and float(alloc.get("intraday", 0.0)) > 0) else ("PAUSED_ALLOC_0" if float(alloc.get("intraday", 0.0)) <= 0 else timing_mgr.get_phase())

    strategy_radar = [
        {"name": "Opening Range Breakout (ORB)", "status": "ACTIVE" if float(alloc.get("intraday", 0.0)) > 0 else "PAUSED", "active_window": "09:30 - 14:45 IST", "signal": active_status},
        {"name": "VWAP Pullback", "status": "ACTIVE" if float(alloc.get("intraday", 0.0)) > 0 else "PAUSED", "active_window": "09:30 - 14:45 IST", "signal": active_status},
        {"name": "20-Candle Momentum Breakout", "status": "ACTIVE" if float(alloc.get("intraday", 0.0)) > 0 else "PAUSED", "active_window": "09:30 - 14:45 IST", "signal": active_status},
        {"name": "RSI-2 Mean Reversion", "status": "ACTIVE" if rsi2_enabled else "DISABLED", "active_window": "13:00 - 14:45 IST", "signal": active_status if rsi2_enabled else "DISABLED_BY_BACKTEST"},
    ]

    return jsonify({
        "desk": "INTRADAY_MIS",
        "market_phase": market_phase(),
        "market_open": is_open,
        "squareoff_time": "15:10 IST",
        "seconds_to_squareoff": _seconds_until_squareoff(),
        "total_capital": total_capital,
        "metrics": {
            "total_capital": total_capital,
            "allocated_capital": intra_allocated_cap,
            "margin_used": round(intra_margin, 2),
            "unrealized_pnl": round(intra_unrealized, 2),
            "realized_pnl": round(intra_realized, 2),
            "daily_pnl": round(intra_unrealized + intra_realized, 2),
            "open_positions_count": len(intra_positions),
            "closed_trades_count": len(enriched_trades),
            "win_rate_pct": win_rate
        },
        "positions": intra_positions,
        "trades": enriched_trades,
        "strategy_radar": strategy_radar
    })


@intraday_bp.route("/positions", methods=["GET"])
def get_intraday_positions():
    db = current_app.config["DB"]
    all_positions = db.positions()
    intra_positions = [
        p for p in all_positions
        if str(p.get("product_type", "INTRADAY")).upper() == "INTRADAY"
    ]
    return jsonify({"positions": intra_positions})


@intraday_bp.route("/trades", methods=["GET"])
def get_intraday_trades():
    db = current_app.config["DB"]
    raw_trades = db.trades_by_product("INTRADAY", 50) if hasattr(db, "trades_by_product") else []
    return jsonify({"trades": [_enrich_trade(t) for t in raw_trades]})

