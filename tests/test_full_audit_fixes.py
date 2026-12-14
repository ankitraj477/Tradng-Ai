"""Regression tests for full scratch code & design audit fixes (v8.0.5)."""
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from app.dashboard import create_app
from app.db import DB
from app.execution import PaperExecution
from app.fno.execution import FNOExecution
from app.fno.sr_levels import IndexSRCalculator
from app.intraday.execution import IntradayExecution
from app.intraday.orb_strategy import OpeningRangeBreakoutStrategy
from app.ops.kill_switch import CentralKillSwitch
from app.risk_engine import PortfolioHeatLimiter
from app.swing.execution import SwingExecution
from app.swing.position_manager import SwingPositionManager

ROOT = Path(__file__).resolve().parents[1]


def test_db_ist_realized_pnl_and_trades_today_boundary(monkeypatch):
    """Trades after 18:30 UTC belong to the next IST calendar date."""
    db = DB(":memory:")
    db.init()
    db.ensure_account(10000.0, 50000.0)

    # 2026-12-09T20:00:00Z == 2026-12-10 01:30:00 IST
    with db.conn() as c:
        c.execute(
            """
            INSERT INTO trades(symbol, side, action, qty, entry_price, exit_price, pnl, strategy, exit_reason, product_type, holding_seconds, capital, created_at)
            VALUES('INFY.NS', 'LONG', 'SELL', 5, 1500.0, 1540.0, 200.0, 'Swing', 'Target', 'SWING', 3600, 10200.0, '2026-12-09T20:00:00Z')
            """
        )

    monkeypatch.setattr("app.db.now_ist_date", lambda: "2026-12-10")
    assert db.realized_pnl_today() == 200.0
    today_trades = db.trades_today("SWING")
    assert len(today_trades) == 1
    assert today_trades[0]["symbol"] == "INFY.NS"

    monkeypatch.setattr("app.db.now_ist_date", lambda: "2026-12-09")
    assert db.realized_pnl_today() == 0.0
    assert db.trades_today("SWING") == []


def test_update_peak_only_preserves_concurrent_cash():
    db = DB(":memory:")
    db.init()
    db.ensure_account(10000.0, 50000.0)
    with db.conn() as c:
        c.execute("UPDATE account SET cash=8500.0 WHERE id=1")
    db.update_peak_only(12000.0)
    acc = db.account()
    assert acc["cash"] == 8500.0
    assert acc["peak_value"] == 12000.0


def test_kill_switch_cross_process_reset_and_flatten_cancels_orders():
    class NoopProvider:
        def quote(self, sym):
            raise AssertionError(f"Should not fetch provider quote for synthetic FNO symbol {sym}")

    db = DB(":memory:")
    db.init()
    db.ensure_account(20000.0, 50000.0)

    ks1 = CentralKillSwitch(db, PaperExecution(db, {}), NoopProvider(), {})
    ks2 = CentralKillSwitch(db, PaperExecution(db, {}), NoopProvider(), {})

    ks1.trigger("Operator test")
    tripped, reason = ks2.is_tripped()
    assert tripped is True
    assert "Operator test" in reason

    ks2.reset()
    tripped_after, _ = ks1.is_tripped()
    assert tripped_after is False

    # Add an F&O spread position & a pending AMO order and verify flatten handles both cleanly
    with db.conn() as c:
        c.execute(
            """
            INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, product_type, entry_cost, opened_at)
            VALUES('fno', 'NIFTY-2026-12-15-CONDOR-25000P/26000C', 'SELL', 65, 25.0, 20.0, 'FNO', 4500.0, '2026-12-10T03:45:00Z')
            """
        )
    db.add_order({
        "symbol": "TCS.NS",
        "action": "BUY",
        "side": "LONG",
        "qty": 2,
        "price": 3500.0,
        "order_type": "AMO",
        "product_type": "SWING",
        "status": "PENDING",
    })
    closed = ks1.flatten_portfolio("Emergency test")
    assert closed == 1
    assert db.positions() == []
    assert db.pending_orders() == []


def test_multi_desk_sleeves_and_duplicate_spread_guard():
    db = DB(":memory:")
    db.init()
    db.ensure_account(100000.0, 200000.0)
    cfg = {"execution": {"enforce_market_hours": False}}

    intra = IntradayExecution(db, cfg)
    swing = SwingExecution(db, cfg)
    assert intra.open_long("RELIANCE.NS", 2, 1300.0, 1270.0, 1360.0, 15.0)
    assert swing.buy_delivery("RELIANCE.NS", 3, 1300.0, 1240.0, 1450.0)

    positions = db.positions()
    assert len(positions) == 2
    sleeves = {p["sleeve"]: p for p in positions}
    assert "intraday" in sleeves and "swing" in sleeves

    # Duplicate F&O spread must NOT deduct entry_cost / cash twice
    fno = FNOExecution(db, cfg)
    spread = {
        "symbol": "NIFTY-2026-12-15-CONDOR-25000P/26000C",
        "price": 30.0,
        "margin_required": 4500.0,
        "max_loss": 4500.0,
        "lot_size": 65,
        "stop_loss": 60.0,
        "target": 15.0,
        "expiry_date": "2026-12-15",
        "option_type": "CONDOR",
        "strike_price": 25500.0,
        "legs": [
            {"action": "SELL", "type": "PE", "strike": 25000, "qty": 65},
            {"action": "BUY", "type": "PE", "strike": 24900, "qty": 65},
        ],
    }
    assert fno.open_spread(spread, lots=1) is True
    cash_after_first = db.account()["cash"]
    assert fno.open_spread(spread, lots=1) is False
    assert db.account()["cash"] == cash_after_first


def test_portfolio_heat_limiter_ignores_fno_and_trailing_profit_locks():
    limiter = PortfolioHeatLimiter(max_heat_pct=0.06)
    positions = [
        # Winner with trailing SL locked ABOVE entry -> 0 downside heat
        {"product_type": "SWING", "side": "LONG", "qty": 10, "entry_price": 100.0, "stop_loss": 108.0},
        # Defined-risk F&O spread (not multiplied as equity qty*(entry-sl))
        {"product_type": "FNO", "side": "SELL", "qty": 65, "entry_price": 25.0, "stop_loss": 50.0},
    ]
    # New risk = 100 * 5 = 500 <= 6% of 10000 (600); if trailing/FNO counted, heat would fail!
    ok, _ = limiter.check(10000.0, positions, {"price": 100.0, "stop_loss": 95.0, "action": "BUY"}, 100)
    assert ok is True


def test_swing_position_manager_max_hold_days_and_product_scoping():
    class StubProv:
        def quote(self, sym):
            return {"symbol": sym, "price": 102.0}

    db = DB(":memory:")
    db.init()
    db.ensure_account(50000.0, 100000.0)
    cfg = {"execution": {"enforce_market_hours": False}, "swing": {"max_hold_days": 5}}
    se = SwingExecution(db, cfg)
    assert se.buy_delivery("INFY.NS", 5, 100.0, 92.0, 115.0)
    # Also insert an intraday row to verify Swing updates/closes are strictly scoped to SWING
    with db.conn() as c:
        c.execute(
            """
            INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, stop_loss, target, product_type, opened_at)
            VALUES('intraday', 'INFY.NS', 'LONG', 2, 100.0, 100.0, 97.0, 106.0, 'INTRADAY', '2026-12-10T04:00:00Z')
            """
        )

    with db.conn() as c:
        c.execute("UPDATE positions SET days_held=5 WHERE symbol='INFY.NS' AND sleeve='swing'")

    pm = SwingPositionManager(db, se, StubProv(), cfg)
    assert pm.manage() == 1
    remaining = db.positions()
    assert len(remaining) == 1
    assert remaining[0]["sleeve"] == "intraday"
    assert remaining[0]["current_price"] == 100.0


def test_orb_naive_bars_and_sr_preserves_real_breakout():
    dates = pd.date_range("2026-12-10 09:15", periods=10, freq="5min")
    df = pd.DataFrame(
        {
            "Open": np.full(10, 100.0),
            "High": np.linspace(101.0, 105.0, 10),
            "Low": np.full(10, 99.0),
            "Close": np.full(10, 102.0),
        },
        index=dates,  # intentionally tz-naive
    )
    orb = OpeningRangeBreakoutStrategy(orb_minutes=15)
    rng = orb.calculate_opening_range(df, datetime(2026, 12, 10).date())
    assert rng is not None
    assert rng["low"] == 99.0

    # Real 2.5% breakout above prev session high must NOT be wiped to RANGE_BOUND
    class BreakoutProv:
        def history(self, sym, period="5d", interval="1d"):
            idx = pd.date_range(end="2026-12-09", periods=3, freq="1D")
            return pd.DataFrame(
                {"Open": [24000, 24050, 24100], "High": [24150, 24180, 24200], "Low": [23900, 23950, 23980], "Close": [24050, 24100, 24120]},
                index=idx,
            )

    sr = IndexSRCalculator(provider=BreakoutProv()).calculate_levels("NIFTY", spot_price=24650.0)
    assert sr["structure"] == "BULLISH_BREAKOUT"


def test_api_auth_env_override_non_ascii_and_overview_guards(monkeypatch):
    monkeypatch.setenv("TRADING_AI_DASHBOARD_TOKEN", "env-secret-key")
    db = DB(":memory:")
    db.init()
    db.ensure_account(10000.0, 50000.0)
    # Simulate peak below equity -> drawdown must clamp to 0.0, not negative
    db.update_peak_only(9000.0)

    app = create_app(db=db, cfg={"dashboard": {"token": "default-token", "fail_closed": True}})
    client = app.test_client()

    # Non-ASCII Bearer header must return clean 401 instead of 500 TypeError
    res_bad = client.post("/api/auto-trading/toggle", headers={"Authorization": "Bearer résumé-token"})
    assert res_bad.status_code == 401

    # Old config token must be rejected when TRADING_AI_DASHBOARD_TOKEN is set
    res_old = client.post("/api/auto-trading/toggle", headers={"Authorization": "Bearer default-token"})
    assert res_old.status_code == 401

    res_ok = client.post("/api/auto-trading/toggle", headers={"Authorization": "Bearer env-secret-key"})
    assert res_ok.status_code == 200

    state = client.get("/api/state").get_json()
    assert state["drawdown"] == 0.0
    assert state["halted"] is False
    assert isinstance(state["learning_strategies"], list)
    assert state["config"]["intraday_squareoff"] == "15:10 IST"

    # Zero starting/target capital safety
    with db.conn() as c:
        c.execute("UPDATE account SET starting_capital=0.0, target_capital=0.0 WHERE id=1")
    res_zero = client.get("/api/state")
    assert res_zero.status_code == 200
    assert res_zero.get_json()["return_pct"] == 0.0


def test_frontend_xss_escaping_chart_guard_and_countdown():
    app_js = (ROOT / "web" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    overview_js = (ROOT / "web" / "static" / "js" / "modules" / "overview.js").read_text(encoding="utf-8")
    intraday_js = (ROOT / "web" / "static" / "js" / "modules" / "intraday.js").read_text(encoding="utf-8")

    assert "function escapeHtml(" in app_js
    assert "typeof Chart === 'undefined'" in overview_js
    assert "escapeHtml(pos.symbol)" in overview_js
    assert "target.setHours(15, 10, 0, 0)" in intraday_js


def test_groww_option_chain_normalization_mtm_and_api_legs():
    import json
    from app.fno.index_chain import IndexChainManager
    from app.fno.option_chain_feed import normalize_groww_payload
    from app.fno.pricing import price_multi_leg_structure

    sample_raw = {
        "optionChain": {
            "expiryDetailsDto": {"expiryDates": ["2026-12-15", "2026-12-22"], "currentExpiry": "2026-12-15"},
            "optionChains": [
                {
                    "strikePrice": 2545000,
                    "callOption": {"ltp": 360.0, "openInterest": 5000, "volume": 100},
                    "putOption": {"ltp": 48.10, "openInterest": 12000, "volume": 200},
                },
                {
                    "strikePrice": 2555000,
                    "callOption": {"ltp": 291.80, "openInterest": 6000, "volume": 150},
                    "putOption": {"ltp": 73.45, "openInterest": 18000, "volume": 350},
                },
            ],
        }
    }
    snap = normalize_groww_payload(sample_raw, "NIFTY", expiry="2026-12-15")
    assert snap is not None
    assert snap["expiry"] == "2026-12-15"
    assert snap["total_put_oi"] == 30000.0
    assert snap["total_call_oi"] == 11000.0

    legs = [
        {"action": "SELL", "type": "PE", "strike": 25550, "qty": 65, "name": "NIFTY 25550 PE"},
        {"action": "BUY", "type": "PE", "strike": 25450, "qty": 65, "name": "NIFTY 25450 PE (Hedge)"},
    ]
    priced = price_multi_leg_structure(legs, spot=25900.0, expiry_date="2026-12-15", iv=0.14, snapshot=snap)
    assert priced["source"] == "option_chain"
    assert priced["net_credit_mid"] == round(73.45 - 48.10, 2)

    class ChainProv:
        def quote(self, sym):
            return {"symbol": sym, "price": 25900.0}

        def option_chain(self, idx, expiry=None):
            return snap

    chain = IndexChainManager(ChainProv())
    assert chain.estimate_pcr("NIFTY") == round(30000.0 / 11000.0, 3)

    db = DB(":memory:")
    db.init()
    db.ensure_account(20000.0, 50000.0)
    with db.conn() as c:
        c.execute(
            """
            INSERT INTO positions(sleeve, symbol, side, qty, entry_price, current_price, product_type, entry_cost, option_type, expiry_date, legs_info, opened_at)
            VALUES('fno', 'NIFTY-2026-12-15-CONDOR-25550P/26450C', 'SELL', 65, 28.10, 25.35, 'FNO', 4673.5, 'CONDOR', '2026-12-15', ?, '2026-12-09T03:45:00Z')
            """,
            (json.dumps(legs),),
        )
    app = create_app(db=db, cfg={}, provider=ChainProv())
    client = app.test_client()
    state = client.get("/api/state").get_json()
    pos = state["positions"][0]
    assert pos["legs"][0]["live_price"] == 73.45
    assert pos["legs"][0]["quote_source"] == "NSE Live"
    assert pos["legs"][1]["live_price"] == 48.10


def test_expiry_mismatch_rejection_zero_ltp_guard_and_bool_desk_config():
    from app.fno.index_chain import IndexChainManager
    from app.fno.iron_condor import IronCondorStrategy
    from app.fno.option_chain_feed import normalize_groww_payload
    from app.fno.pricing import price_multi_leg_structure, price_option_leg
    from app.intraday.runner import IntradayDeskRunner

    # 1. Groww payload for Dec 15 MUST be rejected when Dec 22 was requested
    mismatched_raw = {
        "optionChain": {
            "expiryDetailsDto": {"expiryDates": ["2026-12-15", "2026-12-22"], "currentExpiry": "2026-12-15"},
            "optionChains": [{"strikePrice": 2585000, "callOption": {"ltp": 111.95}}],
        }
    }
    assert normalize_groww_payload(mismatched_raw, "NIFTY", expiry="2026-12-22") is None

    # 2. Zero-LTP leg must NOT falsely tag source == "option_chain"
    zero_snap = {"contracts": [{"strike": 25850.0, "option_type": "CE", "ltp": 0.0}]}
    leg_res = price_option_leg(25850.0, 25850.0, "CE", "2026-12-22", iv=0.14, snapshot=zero_snap)
    assert leg_res["source"] == "black_scholes"

    # Multi-leg mixed sources (1 chain + 1 zero fallback) must NOT claim all "option_chain"
    partial_snap = {
        "contracts": [
            {"strike": 26450.0, "option_type": "CE", "ltp": 47.9},
            {"strike": 26600.0, "option_type": "CE", "ltp": 0.0},
        ]
    }
    struct_res = price_multi_leg_structure(
        [{"action": "SELL", "type": "CE", "strike": 26450}, {"action": "BUY", "type": "CE", "strike": 26600}],
        spot=25850.0, expiry_date="2026-12-22", iv=0.14, snapshot=partial_snap,
    )
    assert struct_res["source"] == "black_scholes"

    # 3. Live mode rejects spread entry when option chain snapshot is unavailable
    class NoChainProv:
        def quote(self, sym):
            return {"symbol": sym, "price": 25850.0}

        def history(self, sym, period="5d", interval="1d"):
            idx = pd.date_range(end="2026-12-13", periods=5, freq="1D")
            return pd.DataFrame({"Open": [25800]*5, "High": [25920]*5, "Low": [25750]*5, "Close": [25850]*5}, index=idx)

    strat = IronCondorStrategy(IndexChainManager(NoChainProv()), cfg={"live_data": True})
    assert strat.propose("NIFTY") is None

    # 4. Boolean config cfg["desks"]["intraday"] = True must NOT raise AttributeError
    db = DB(":memory:")
    db.init()
    db.ensure_account(10000.0, 50000.0)
    db.set_auto_trading(False)
    intra_runner = IntradayDeskRunner(
        db, NoChainProv(), cfg={"desks": {"enabled": True, "intraday": True}, "execution": {"enforce_market_hours": False}}
    )
    intra_runner.run_cycle()  # Should complete without AttributeError


def test_forensic_trade_audit_logger_open_close_and_api(tmp_path, monkeypatch):
    from app.trade_logger import read_recent_trade_audit

    monkeypatch.setattr("app.trade_logger._resolve_log_dir", lambda db=None, log_dir=None: tmp_path)

    db = DB(":memory:")
    db.init()
    db.ensure_account(20000.0, 50000.0)
    fno = FNOExecution(db, {"execution": {"enforce_market_hours": False}})

    spread = {
        "symbol": "NIFTY-2026-12-22-BCS-26450C/26600C",
        "price": 18.5,
        "margin_required": 8500.0,
        "max_loss": 8500.0,
        "lot_size": 65,
        "stop_loss": 37.0,
        "target": 9.25,
        "expiry_date": "2026-12-22",
        "option_type": "CE",
        "strike_price": 26450.0,
        "pricing_source": "option_chain",
        "iv": 0.149,
        "sr_levels": {"spot": 25860.0},
        "legs": [
            {"action": "SELL", "type": "CE", "strike": 26450, "qty": 65, "name": "NIFTY 26450 CE"},
            {"action": "BUY", "type": "CE", "strike": 26600, "qty": 65, "name": "NIFTY 26600 CE"},
        ],
        "strategy": "NIFTY Bear Call Spread",
    }
    assert fno.open_spread(spread, lots=1) is True
    assert fno.close("NIFTY-2026-12-22-BCS-26450C/26600C", 9.0, "50% Profit Target") is True

    events = read_recent_trade_audit(limit=10, log_dir=tmp_path)
    assert len(events) == 2
    close_ev, open_ev = events[0], events[1]
    assert open_ev["event"] == "OPEN"
    assert open_ev["expiry_date"] == "2026-12-22"
    assert open_ev["pricing_source"] == "option_chain"
    assert len(open_ev["legs"]) == 2
    assert close_ev["event"] == "CLOSE"
    assert close_ev["entry_price"] == 18.5
    assert close_ev["exit_price"] == 9.0
    assert "IST" in close_ev["buy_time_ist"] and "IST" in close_ev["sell_time_ist"]
    assert close_ev["net_pnl"] > 0

    log_txt = (tmp_path / "trade_audit.log").read_text(encoding="utf-8")
    assert "NIFTY-2026-12-22-BCS-26450C/26600C" in log_txt
    assert "Expiry: 2026-12-22" in log_txt

    app = create_app(db=db, cfg={})
    res = app.test_client().get("/api/audit/trades?product=FNO&limit=5")
    assert res.status_code == 200
    assert res.get_json()["count"] == 2
