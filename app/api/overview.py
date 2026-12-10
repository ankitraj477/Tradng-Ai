"""
Overview & State API Blueprint
Provides primary portfolio metrics, execution history, and state synchronization.
"""
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
from flask import Blueprint, jsonify, render_template, request, current_app

from ..accounting import portfolio_metrics, is_long_option_position
from ..market_hours import market_phase, now_ist, holiday_name, market_open, IST
from ..news_archive import NewsArchive
from ..version import __version__
from .auth import is_authorized

overview_bp = Blueprint("overview", __name__)


def _get_fno_chain(provider):
    """Return a cached IndexChainManager instance per Flask app + provider pair."""
    from ..fno.index_chain import IndexChainManager
    cached = current_app.config.get("_FNO_CHAIN_CACHE")
    prov_id = id(provider) if provider is not None else None
    if cached and cached.get("prov_id") == prov_id and cached.get("chain") is not None:
        return cached["chain"]
    chain = IndexChainManager(provider)
    current_app.config["_FNO_CHAIN_CACHE"] = {"prov_id": prov_id, "chain": chain}
    return chain


def _format_news_items(recent_news_raw):
    """Enrich archived news records consistently for /api/state and /api/news."""
    enriched = []
    now_ts = datetime.now(timezone.utc)
    for n in recent_news_raw:
        pub_iso = n.get("published_at", "")
        time_ago_str = "Recently"
        ist_pub_str = ""
        if pub_iso:
            try:
                dt_val = datetime.fromisoformat(pub_iso.replace("Z", "+00:00"))
                if dt_val.tzinfo is None:
                    dt_val = dt_val.replace(tzinfo=timezone.utc)
                ist_val = dt_val.astimezone(IST)
                ist_pub_str = ist_val.strftime("%I:%M %p IST")
                secs = max(0, (now_ts - dt_val).total_seconds())
                if secs < 60:
                    time_ago_str = "Just now"
                elif secs < 3600:
                    time_ago_str = f"{int(secs // 60)}m ago"
                elif secs < 86400:
                    time_ago_str = f"{int(secs // 3600)}h ago"
                else:
                    time_ago_str = f"{int(secs // 86400)}d ago"
            except Exception:
                pass

        sent = str(n.get("sentiment", "NEUTRAL")).upper()
        mat = str(n.get("materiality", "UNKNOWN")).upper()
        if sent == "POSITIVE":
            takeaway = "🟢 Growth catalyst / Positive earnings momentum"
        elif sent == "NEGATIVE":
            takeaway = "🔴 Risk factor flagged: AI Risk Guard blocks bad news stocks"
        else:
            takeaway = "⚪ Financial news & market intelligence update"

        enriched.append({
            "item_hash": n.get("item_hash"),
            "source": n.get("source"),
            "title": n.get("title"),
            "url": n.get("url"),
            "published_at": pub_iso,
            "published_ist": ist_pub_str,
            "time_ago": time_ago_str,
            "sentiment": sent,
            "materiality": mat,
            "symbols": n.get("symbols", []),
            "takeaway": takeaway,
        })
    return enriched


def _compute_learning_strategies(db, learning):
    """Aggregate real per-strategy win rate and profit factor from closed DB trades."""
    defaults = [
        ("Opening Range Breakout (ORB)", "Intraday MIS", "Volatile / Trending Open", "INTRADAY"),
        ("VWAP Pullback", "Intraday MIS", "Intraday Trending", "INTRADAY"),
        ("Stage-2 20 EMA Pullback", "Swing CNC", "Bullish Trend / Healthy Dip", "SWING"),
        ("Defined-Risk Spreads & Condors", "F&O Desk", "Range-Bound / High IV", "FNO"),
    ]
    raw = db.trades(200) if hasattr(db, "trades") else []
    rec = learning.recommendation() if learning else {}
    rec_mult = float(rec.get("confidence_multiplier", 1.0) or 1.0)
    rec_strat = str(rec.get("recommended_strategy", "") or "").lower()

    out = []
    for title, desk_label, regime_label, prod in defaults:
        matched = [t for t in raw if str(t.get("product_type", "INTRADAY")).upper() == prod]
        if prod == "INTRADAY":
            key = "orb" if "orb" in title.lower() else "vwap"
            specific = [t for t in matched if key in str(t.get("strategy", "")).lower()]
            if specific:
                matched = specific
        wins = [float(t.get("pnl", 0) or 0) for t in matched if float(t.get("pnl", 0) or 0) > 0]
        losses = [abs(float(t.get("pnl", 0) or 0)) for t in matched if float(t.get("pnl", 0) or 0) < 0]
        count = len(matched)
        win_rate = round((len(wins) / count) * 100.0, 1) if count > 0 else None
        gross_win = sum(wins)
        gross_loss = sum(losses)
        pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (round(gross_win, 2) if gross_win > 0 else None)
        mult = rec_mult if rec_strat and (rec_strat in title.lower() or rec_strat in prod.lower()) else 1.0
        out.append({
            "name": title,
            "desk": desk_label,
            "regime": regime_label,
            "trades": count,
            "win_rate": win_rate,
            "profit_factor": pf,
            "multiplier": round(mult, 2),
        })
    return out


def _compute_fno_greeks(fno_positions, fno_chain):
    """Aggregate net Black-Scholes Greeks across live open F&O positions."""
    net_delta = 0.0
    net_theta = 0.0
    net_gamma = 0.0
    net_vega = 0.0
    if not fno_positions or not fno_chain:
        return {
            "net_delta": 0.0,
            "net_theta": 0.0,
            "net_gamma": 0.0,
            "net_vega": 0.0,
        }
    iv = fno_chain.get_iv() if hasattr(fno_chain, "get_iv") else 0.15
    spots = {}
    for pos in fno_positions:
        sym = str(pos.get("symbol", "")).upper()
        idx = "BANKNIFTY" if "BANKNIFTY" in sym else "NIFTY"
        if idx not in spots:
            try:
                spots[idx] = float(fno_chain.get_spot_price(idx) or 0.0)
            except Exception:
                spots[idx] = 0.0
        spot = spots[idx]
        expiry = pos.get("expiry_date") or ""
        legs = pos.get("legs") or []
        if not legs and pos.get("legs_info"):
            try:
                decoded = json.loads(pos["legs_info"])
                if isinstance(decoded, list):
                    legs = decoded
            except Exception:
                legs = []
        if not legs and pos.get("strike_price") and pos.get("option_type"):
            side = str(pos.get("side", "LONG")).upper()
            act = "BUY" if side in ("LONG", "BUY") else "SELL"
            legs = [{
                "action": act,
                "type": str(pos.get("option_type")).upper(),
                "strike": float(pos["strike_price"]),
                "qty": int(pos.get("qty") or 1),
            }]
        if legs and spot > 0 and expiry:
            try:
                if len(legs) > 1:
                    priced = fno_chain.price_structure(idx, legs, expiry_date=expiry, spot=spot, iv=iv)
                    net_delta += float(priced.get("delta") or 0.0)
                    net_theta += float(priced.get("theta_daily") or 0.0) * max(1, int(pos.get("qty") or 1))
                    net_gamma += float(priced.get("gamma") or 0.0)
                    net_vega += float(priced.get("vega") or 0.0)
                else:
                    leg = legs[0]
                    priced = fno_chain.price_leg(
                        idx,
                        float(leg.get("strike") or pos.get("strike_price") or spot),
                        str(leg.get("type") or pos.get("option_type") or "CE").upper(),
                        expiry_date=expiry,
                        spot=spot,
                        iv=iv,
                        action=str(leg.get("action") or "BUY").upper(),
                    )
                    sign = 1.0 if str(leg.get("action") or "BUY").upper() == "BUY" else -1.0
                    qty = int(pos.get("qty") or 1)
                    net_delta += sign * float(priced.get("delta") or 0.0)
                    net_theta += sign * float(priced.get("theta_daily") or 0.0) * qty
                    net_gamma += sign * float(priced.get("gamma") or 0.0)
                    net_vega += sign * float(priced.get("vega") or 0.0)
            except Exception:
                pass
    return {
        "net_delta": round(net_delta, 4),
        "net_theta": round(net_theta, 2),
        "net_gamma": round(net_gamma, 6),
        "net_vega": round(net_vega, 2),
    }


def _swing_live_candidates(db):
    """Build real Swing CNC candidates from pending AMOs and recent Swing decisions."""
    out = []
    seen = set()
    try:
        for o in (db.pending_orders() if hasattr(db, "pending_orders") else []):
            if str(o.get("product_type", "")).upper() != "SWING":
                continue
            sym = o.get("symbol")
            if sym and sym not in seen:
                seen.add(sym)
                out.append({
                    "symbol": sym,
                    "sector": "NSE EQ",
                    "price": float(o.get("price") or 0.0),
                    "strategy": o.get("strategy") or "Swing 20 EMA Pullback",
                    "status": "AMO_QUEUED",
                    "trend": "Stage-2",
                })
        for d in (db.decisions(30) if hasattr(db, "decisions") else []):
            strat = str(d.get("strategy") or "")
            if "swing" in strat.lower() or "stage-2" in strat.lower():
                sym = d.get("symbol")
                if sym and sym not in seen:
                    seen.add(sym)
                    out.append({
                        "symbol": sym,
                        "sector": d.get("sector") or "NSE EQ",
                        "price": None,
                        "strategy": strat,
                        "status": str(d.get("risk_decision") or "QUALIFIED"),
                        "trend": "Stage-2",
                        "confidence": d.get("confidence"),
                    })
    except Exception:
        pass
    return out


def _holding_minutes(opened_at):
    if not opened_at:
        return 0
    try:
        opened = datetime.fromisoformat(str(opened_at))
        if opened.tzinfo is None:
            opened = opened.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - opened).total_seconds() / 60))
    except Exception:
        return 0


def _enrich_trade(t):
    """Enriches trade records with human-readable IST entry and exit timestamps, direction, and P&L %."""
    if not t:
        return t
    trade = dict(t)
    entry = float(trade.get("entry_price", 0) or 0)
    exit_price = float(trade.get("exit_price", 0) or 0)
    qty = float(trade.get("qty", 1) or 1)
    side = str(trade.get("side", "LONG")).upper()
    trade["direction"] = "🟢 LONG" if side == "LONG" else "🔴 SHORT"

    if exit_price > 0 and entry > 0:
        pct = ((exit_price - entry) / entry) * 100 if side == "LONG" else ((entry - exit_price) / entry) * 100
        trade["pnl_pct"] = round(pct, 2)
    elif "pnl" in trade and entry > 0 and qty > 0:
        trade["pnl_pct"] = round((trade["pnl"] / (entry * qty)) * 100, 2)

    try:
        raw_created = str(trade.get("created_at") or "")
        created_dt = datetime.fromisoformat(raw_created.replace("Z", "+00:00")).astimezone(IST)
        exit_time_str = created_dt.strftime("%I:%M %p")
        exit_date_str = created_dt.strftime("%d %b %Y")
        trade["exit_time_ist"] = f"{exit_date_str}, {exit_time_str}"
        trade["exit_time"] = exit_time_str
        trade["exit_date"] = created_dt.strftime("%Y-%m-%d")

        holding_sec = float(trade.get("holding_seconds") or 0.0)
        entry_dt = created_dt - timedelta(seconds=holding_sec)
        entry_time_str = entry_dt.strftime("%I:%M %p")
        entry_date_str = entry_dt.strftime("%d %b %Y")
        trade["entry_time_ist"] = f"{entry_date_str}, {entry_time_str}"
        trade["entry_time"] = entry_time_str
        trade["entry_date"] = entry_dt.strftime("%Y-%m-%d")

        if trade["entry_date"] == trade["exit_date"]:
            trade["timing_display"] = f"{created_dt.strftime('%d %b')} · {entry_time_str} → {exit_time_str}"
        else:
            trade["timing_display"] = f"{entry_dt.strftime('%d %b')} {entry_time_str} → {created_dt.strftime('%d %b')} {exit_time_str}"
    except Exception:
        trade["exit_time_ist"] = str(trade.get("created_at", ""))
        trade["entry_time_ist"] = ""
        trade["timing_display"] = ""
    return trade


@overview_bp.route("/", methods=["GET"])
def home():
    return render_template("base.html")


@overview_bp.route("/health", methods=["GET"])
@overview_bp.route("/api/health", methods=["GET"])
@overview_bp.route("/api/status", methods=["GET"])
def health():
    """BUG-031: Expose engine liveness, cycle heartbeat, and trading readiness."""
    db = current_app.config.get("DB")
    try:
        account = db.account() if db else None
        last_cycle = db.get_last_cycle() if (db and hasattr(db, "get_last_cycle")) else None
        exceptions = db.get_exception_counts() if (db and hasattr(db, "get_exception_counts")) else {}
        market_row = db.market() if (db and hasattr(db, "market")) else {}
        if isinstance(market_row, dict) and market_row.get("data_ok") is not None:
            data_ok = bool(market_row["data_ok"])
        else:
            data_ok = getattr(db, "_data_ok", True) if db else True
        auto_trading = db.is_auto_trading_enabled() if db else False
        is_ready = bool(account and data_ok and auto_trading)

        return jsonify({
            "version": __version__,
            "status": "ok" if account else "degraded",
            "ready": is_ready,
            "paper_only": True,
            "database": "ok" if account else "uninitialized",
            "last_cycle_at": last_cycle,
            "data_ok": data_ok,
            "auto_trading": auto_trading,
            "exceptions": exceptions,
            "market_phase": market_phase(),
            "holiday": holiday_name()
        })
    except Exception as error:
        return jsonify({"status": "error", "paper_only": True, "error": repr(error)}), 500


@overview_bp.route("/api/state", methods=["GET"])
def state():
    db = current_app.config["DB"]
    cfg = current_app.config.get("CFG", {})
    provider = current_app.config.get("PROVIDER")
    learning = current_app.config.get("LEARNING")
    news_archive = current_app.config.get("NEWS_ARCHIVE")

    account = db.account()
    if not account:
        return jsonify({"error": "Trading account is not initialized."}), 503

    short_margin = float(cfg.get("execution", {}).get("short_margin_pct", 0.25))
    positions = db.positions()
    raw_trades = db.trades(30)
    trades = [_enrich_trade(t) for t in raw_trades]
    metrics = portfolio_metrics(account, positions, short_margin)
    realized = db.realized_pnl_today() if hasattr(db, "realized_pnl_today") else db.total_realized_pnl()
    realized_all_time = db.total_realized_pnl()
    starting_cap = float(account.get("starting_capital") or 0.0)
    target_cap = float(account.get("target_capital") or 0.0)
    peak_val = float(account.get("peak_value") or 0.0)
    pnl = metrics["equity"] - starting_cap

    drawdown = 0.0
    if peak_val > 0:
        drawdown = max(0.0, ((peak_val - metrics["equity"]) / peak_val) * 100.0)

    fno_chain = _get_fno_chain(provider)
    chain_snapshots = {}

    for position in positions:
        position["holding_minutes"] = _holding_minutes(position.get("opened_at"))
        qty = float(position.get("qty", 1) or 1)
        entry = float(position.get("entry_price", 0) or 0)
        curr = float(position.get("current_price", entry) or entry)
        side = str(position.get("side", "LONG")).upper()
        p_type = str(position.get("product_type", "INTRADAY")).upper()
        if is_long_option_position(position):
            pos_pnl = (curr - entry) * qty
        elif p_type == "FNO" or side in ("SHORT", "SELL"):
            pos_pnl = (entry - curr) * qty
        else:
            pos_pnl = (curr - entry) * qty
        pos_pnl_pct = ((pos_pnl / (entry * qty)) * 100) if (entry * qty) > 0 else 0.0
        position["pnl"] = round(pos_pnl, 2)
        position["pnl_pct"] = round(pos_pnl_pct, 2)
        position["market_value"] = round(curr * qty, 2)
        opened_raw = position.get("opened_at")
        opened_ist = ""
        if opened_raw:
            try:
                dt_open = datetime.fromisoformat(str(opened_raw).replace("Z", "+00:00"))
                if dt_open.tzinfo is None:
                    dt_open = dt_open.replace(tzinfo=timezone.utc)
                opened_ist = dt_open.astimezone(IST).strftime("%d %b %Y, %I:%M:%S %p IST")
            except Exception:
                opened_ist = str(opened_raw)
        position["opened_at_ist"] = opened_ist

        legs_parsed = []
        raw_legs = position.get("legs_info")
        if isinstance(raw_legs, list):
            legs_parsed = raw_legs
        elif isinstance(raw_legs, str) and raw_legs.strip():
            try:
                decoded = json.loads(raw_legs)
                if isinstance(decoded, list):
                    legs_parsed = decoded
            except Exception:
                legs_parsed = []
        position["legs"] = legs_parsed

        opt_type = str(position.get("option_type") or "").upper()
        if p_type == "FNO" and fno_chain and legs_parsed:
            sym_u = str(position.get("symbol", "")).upper()
            idx_name = "BANKNIFTY" if "BANKNIFTY" in sym_u else "NIFTY"
            exp_dt = str(position.get("expiry_date") or "")
            snap_key = (idx_name, exp_dt)
            if snap_key not in chain_snapshots:
                try:
                    chain_snapshots[snap_key] = fno_chain.get_option_chain(idx_name, exp_dt or None)
                except Exception:
                    chain_snapshots[snap_key] = None
            snap_obj = chain_snapshots.get(snap_key)
            if snap_obj:
                from ..fno.pricing import find_chain_contract
                enriched_legs = []
                for leg in legs_parsed:
                    leg_copy = dict(leg) if isinstance(leg, dict) else {"name": str(leg)}
                    if "strike" in leg_copy:
                        contract = find_chain_contract(
                            snap_obj,
                            float(leg_copy["strike"]),
                            str(leg_copy.get("type") or opt_type or "CE"),
                        )
                        if contract and float(contract.get("ltp") or 0.0) > 0:
                            leg_copy["live_price"] = round(float(contract["ltp"]), 2)
                            leg_copy["quote_source"] = "NSE Live"
                    enriched_legs.append(leg_copy)
                position["legs"] = enriched_legs

        if opt_type == "CE":
            position["option_label"] = "Call (CE)"
        elif opt_type == "PE":
            position["option_label"] = "Put (PE)"
        elif opt_type == "CONDOR":
            position["option_label"] = "Iron Condor (CE + PE)"
        else:
            position["option_label"] = opt_type or ("F&O Contract" if p_type == "FNO" else "")

    decisions = db.decisions(10)
    market = db.market()
    market["market_phase"] = market_phase()
    market["holiday"] = holiday_name()

    alloc = db.get_capital_allocation()
    positions_intra = [p for p in positions if str(p.get("product_type", "INTRADAY")).upper() == "INTRADAY"]
    positions_swing = [p for p in positions if str(p.get("product_type", "")).upper() == "SWING"]
    positions_fno = [p for p in positions if str(p.get("product_type", "")).upper() == "FNO"]

    today_raw = db.trades_today() if hasattr(db, "trades_today") else []
    trades_today = [_enrich_trade(t) for t in today_raw]
    trades_intra_raw = db.trades_by_product("INTRADAY", 50) if hasattr(db, "trades_by_product") else [t for t in raw_trades if str(t.get("product_type", "INTRADAY")).upper() == "INTRADAY"]
    trades_intra = [_enrich_trade(t) for t in trades_intra_raw]

    trades_swing_raw = db.trades_by_product("SWING", 30) if hasattr(db, "trades_by_product") else [t for t in raw_trades if str(t.get("product_type", "")).upper() == "SWING"]
    trades_fno_raw = db.trades_by_product("FNO", 30) if hasattr(db, "trades_by_product") else [t for t in raw_trades if str(t.get("product_type", "")).upper() == "FNO"]
    trades_swing = [_enrich_trade(t) for t in trades_swing_raw]
    trades_fno = [_enrich_trade(t) for t in trades_fno_raw]

    fno_expiry = fno_chain.get_next_expiry()
    fno_pcr = fno_chain.estimate_pcr("NIFTY")
    fno_greeks = _compute_fno_greeks(positions_fno, fno_chain)

    pending_all = db.pending_orders() if hasattr(db, "pending_orders") else []
    orders_fno = [o for o in pending_all if str(o.get("product_type", "")).upper() == "FNO"]
    live_candidates = _swing_live_candidates(db)
    is_light = str(request.args.get("light", "0")).lower() in ("1", "true", "yes")

    # News Archive Intel
    recent_news_raw = [] if is_light else (news_archive.get_recent(limit=35) if news_archive else [])
    news_stats = news_archive.get_news_summary_today() if news_archive else {"total": 0, "positive": 0, "negative": 0, "neutral": 0}
    enriched_news = _format_news_items(recent_news_raw)

    total_capital = round(float(metrics["equity"]), 2)
    allocated_capital = {
        "intraday": round(total_capital * (float(alloc.get("intraday", 0.0)) / 100.0), 2),
        "swing": round(total_capital * (float(alloc.get("swing", 0.0)) / 100.0), 2),
        "fno": round(total_capital * (float(alloc.get("fno", 0.0)) / 100.0), 2),
    }

    ks = current_app.config.get("KILL_SWITCH")
    halted_flag = bool(ks.is_tripped()[0]) if ks else False
    risk_cfg = cfg.get("risk", {})
    fno_cfg = cfg.get("fno", {})
    swing_cfg = cfg.get("swing", {})
    runtime_ui_cfg = {
        "daily_target_pct": float((cfg.get("capital") or {}).get("daily_target_pct", 5.0 if cfg.get("hyper_aggressive") else 2.0)),
        "daily_loss_limit_pct": float(risk_cfg.get("daily_loss_limit_pct", 2.0)),
        "max_open_positions": int(risk_cfg.get("max_open_positions", (cfg.get("market") or {}).get("max_open_positions", 5))),
        "swing_max_hold_days": int(swing_cfg.get("max_hold_days", swing_cfg.get("max_holding_days", 25))),
        "fno_exit_dte": int(fno_cfg.get("spread_exit_dte", 1)),
        "intraday_squareoff": "15:10 IST",
    }

    payload = {
        "version": __version__,
        "paper_only": True,
        "light": is_light,
        "auto_trading": db.is_auto_trading_enabled(),
        "halted": halted_flag,
        "config": runtime_ui_cfg,
        "total_pnl": pnl,
        "margin_used": metrics["reserved_margin"],
        "margin_locked": metrics["reserved_margin"],
        "portfolio": metrics["equity"],
        "equity": metrics["equity"],
        "total_capital": total_capital,
        "allocated_capital": allocated_capital,
        "cash": metrics["cash"],
        "available_cash": metrics["available_cash"],
        "long_value": metrics["long_value"],
        "short_notional": metrics["short_notional"],
        "reserved_margin": metrics["reserved_margin"],
        "gross_exposure": metrics["gross_exposure"],
        "net_exposure": metrics["net_exposure"],
        "realized": round(realized, 2),
        "realized_today": round(realized, 2),
        "realized_all_time": round(realized_all_time, 2),
        "banked_pnl": round(realized, 2),
        "unrealized": (metrics["long_unrealized"] + metrics["short_unrealized"]),
        "unrealized_pnl": round(metrics["long_unrealized"] + metrics["short_unrealized"], 2),
        "daily_pnl": round(realized + (metrics["long_unrealized"] + metrics["short_unrealized"]), 2),
        "pnl": pnl,
        "return_pct": (pnl / starting_cap * 100) if starting_cap > 0 else 0.0,
        "starting_capital": starting_cap,
        "target_capital": target_cap,
        "target": target_cap,
        "progress": (metrics["equity"] / target_cap * 100) if target_cap > 0 else 0.0,
        "peak": peak_val,
        "peak_equity": peak_val,
        "drawdown": drawdown,
        "max_drawdown_pct": drawdown,
        "capital_allocation": alloc,
        "positions": positions,
        "positions_intraday": positions_intra,
        "positions_swing": positions_swing,
        "positions_fno": positions_fno,
        "decisions": decisions,
        "candidates": live_candidates,
        "market": market,
        "learning": learning.recommendation() if learning else {"recommended_strategy": "Momentum", "confidence_multiplier": 1.0},
        "learning_strategies": _compute_learning_strategies(db, learning) if not is_light else None,
        "market_phase": market_phase(),
        "fno_expiry": fno_expiry,
        "fno_pcr": fno_pcr,
        "fno_greeks": fno_greeks,
        "market_open": market_open(),
        "pending_orders": pending_all,
        "orders_fno": orders_fno,
        "updated_at": now_ist().isoformat(),
        "news_stats": news_stats,
    }
    if payload.get("learning_strategies") is None:
        payload.pop("learning_strategies", None)
    if not is_light:
        payload["orders"] = db.orders(50)
        payload["trades"] = trades
        payload["trades_today"] = trades_today
        payload["trades_intraday"] = trades_intra
        payload["trades_swing"] = trades_swing
        payload["trades_fno"] = trades_fno
        payload["equity_curve"] = db.equity()[-120:]
        payload["news"] = enriched_news
    return jsonify(payload)


@overview_bp.route("/api/news", methods=["GET"])
def get_news():
    news_archive = current_app.config.get("NEWS_ARCHIVE")
    recent_news_raw = news_archive.get_recent(limit=35) if news_archive else []
    news_stats = news_archive.get_news_summary_today() if news_archive else {"total": 0, "positive": 0, "negative": 0, "neutral": 0}
    return jsonify({"news": _format_news_items(recent_news_raw), "news_stats": news_stats})


@overview_bp.route("/api/orders", methods=["GET"])
def get_orders():
    db = current_app.config["DB"]
    return jsonify({
        "orders": db.orders(50),
        "pending": db.pending_orders(),
        "market_open": market_open()
    })


@overview_bp.route("/api/account", methods=["GET"])
def get_account():
    db = current_app.config["DB"]
    return jsonify(db.account() or {})


@overview_bp.route("/api/positions", methods=["GET"])
def get_positions():
    db = current_app.config["DB"]
    return jsonify({"positions": db.positions()})


@overview_bp.route("/api/trades", methods=["GET"])
def get_trades():
    db = current_app.config["DB"]
    raw_trades = db.trades(50)
    enriched = [_enrich_trade(t) for t in raw_trades]
    return jsonify({"trades": enriched, "count": len(enriched)})


@overview_bp.route("/api/equity", methods=["GET"])
def get_equity():
    db = current_app.config["DB"]
    return jsonify({"equity_curve": db.equity()})


@overview_bp.route("/api/runtime", methods=["GET"])
def runtime_state():
    cfg = current_app.config.get("CFG", {})
    provider = current_app.config.get("PROVIDER")
    from ..runtime import preflight
    return jsonify(preflight(cfg, provider))


@overview_bp.route("/api/learning", methods=["GET"])
def learning_state():
    learning = current_app.config.get("LEARNING")
    if learning:
        return jsonify(learning.recommendation())
    return jsonify({"recommended_strategy": "Momentum", "confidence_multiplier": 1.0})


@overview_bp.route("/api/capital/allocation", methods=["GET", "POST"])
@overview_bp.route("/api/capital-allocation", methods=["GET", "POST"])
def handle_capital_allocation():
    db = current_app.config["DB"]
    if request.method == "POST":
        if not is_authorized():
            return jsonify({"error": "Unauthorized"}), 401
        payload = request.get_json(silent=True) or {}
        existing = db.get_capital_allocation()
        try:
            i_val = payload.get("intraday", existing.get("intraday", 40.0))
            s_val = payload.get("swing", existing.get("swing", 40.0))
            f_val = payload.get("fno", existing.get("fno", 20.0))
            intra = max(0.0, float(i_val if i_val is not None else 0.0))
            sw = max(0.0, float(s_val if s_val is not None else 0.0))
            fno = max(0.0, float(f_val if f_val is not None else 0.0))
        except (ValueError, TypeError):
            return jsonify({"error": "Invalid capital allocation numbers"}), 400
        updated = db.set_capital_allocation(intra, sw, fno)
        db.log("INFO", f"Capital allocation updated: Intraday={updated['intraday']}%, Swing={updated['swing']}%, F&O={updated['fno']}%")
        return jsonify({"status": "ok", "capital_allocation": updated})
    return jsonify(db.get_capital_allocation())
