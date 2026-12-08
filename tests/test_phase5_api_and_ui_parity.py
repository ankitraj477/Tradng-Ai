import json
from pathlib import Path

from app.config import load_config
from app.dashboard import create_app
from app.db import DB
from app.fno.execution import FNOExecution
from app.intraday.execution import IntradayExecution
from app.ops.kill_switch import CentralKillSwitch
from app.swing.execution import SwingExecution


def _make_client(tmp_path):
    cfg = load_config()
    cfg["execution"]["enforce_market_hours"] = False
    cfg["live_data"] = False
    cfg.setdefault("dashboard", {})["token"] = "phase5-test-token"
    db = DB(str(tmp_path / "p5.db"))
    db.ensure_account(50000.0, 200000.0)
    db.set_capital_allocation(intraday=40.0, swing=30.0, fno=30.0)
    db.set_auto_trading(True)
    db.set_market("Neutral", "NEUTRAL", 24500.0, True)
    db.set_last_cycle()
    app = create_app(db, cfg)
    ks = CentralKillSwitch(db, cfg=cfg)
    app.config["KILL_SWITCH"] = ks
    return app, db, cfg, app.test_client()


def test_zero_mock_payloads_and_live_desk_state(tmp_path):
    _, db, _, client = _make_client(tmp_path)

    fno = client.get("/api/desks/fno/state").get_json()
    assert fno["spreads"] == []
    assert fno["greeks"]["raw"] == {
        "net_delta": 0.0,
        "net_theta": 0.0,
        "net_gamma": 0.0,
        "net_vega": 0.0,
    }

    swing = client.get("/api/desks/swing/state").get_json()
    assert swing["candidates"] == []
    swing_cands = client.get("/api/desks/swing/candidates").get_json()
    assert swing_cands["candidates"] == []

    intra = client.get("/api/desks/intraday/state").get_json()
    radar = {item["name"]: item for item in intra["strategy_radar"]}
    assert radar["RSI-2 Mean Reversion"]["status"] == "DISABLED"
    assert radar["Opening Range Breakout (ORB)"]["status"] == "ACTIVE"

    # When a real F&O position exists, F&O state populates spreads and non-zero Greeks
    db.upsert_position(
        {
            "symbol": "NIFTY-2026-12-17-24500CE",
            "side": "LONG",
            "qty": 65,
            "entry_price": 120.0,
            "current_price": 135.0,
            "stop_loss": 86.0,
            "target": 198.0,
            "strategy": "NIFTY Long Call (Bullish Engulfing)",
            "confidence": 85.0,
            "entry_cost": 7800.0,
            "product_type": "FNO",
            "strike_price": 24500.0,
            "option_type": "CE",
            "expiry_date": "2026-12-17",
            "legs_info": json.dumps([{"action": "BUY", "type": "CE", "strike": 24500, "qty": 65, "name": "NIFTY 24500 CE"}]),
        },
        sleeve="fno",
    )
    fno_live = client.get("/api/desks/fno/state").get_json()
    assert len(fno_live["spreads"]) == 1
    assert fno_live["spreads"][0]["symbol"] == "NIFTY-2026-12-17-24500CE"
    assert fno_live["spreads"][0]["pnl"] == 975.0


def test_total_and_allocated_capital_parity_across_all_desk_endpoints(tmp_path):
    _, db, cfg, client = _make_client(tmp_path)

    ie = IntradayExecution(db, cfg)
    se = SwingExecution(db, cfg)
    assert ie.open_long("TCS.NS", 2, 1000.0, 960.0, 1080.0) is True
    assert se.buy({"symbol": "INFY.NS", "price": 1500.0, "stop_loss": 1440.0, "target": 1650.0}, 3, force_fill=True) is True

    ov = client.get("/api/state").get_json()
    fno = client.get("/api/desks/fno/state").get_json()
    sw = client.get("/api/desks/swing/state").get_json()
    intra = client.get("/api/desks/intraday/state").get_json()

    assert ov["total_capital"] == fno["total_capital"] == sw["total_capital"] == intra["total_capital"]
    assert fno["metrics"]["allocated_capital"] == ov["allocated_capital"]["fno"]
    assert sw["metrics"]["allocated_capital"] == ov["allocated_capital"]["swing"]
    assert intra["metrics"]["allocated_capital"] == ov["allocated_capital"]["intraday"]


def test_light_polling_history_endpoints_and_ui_js_parity(tmp_path):
    _, db, _, client = _make_client(tmp_path)
    db.add_equity(50123.45, 123.45)

    light = client.get("/api/state?light=1").get_json()
    assert light["light"] is True
    assert "equity_curve" not in light
    assert "trades" not in light
    assert "news" not in light

    full = client.get("/api/state").get_json()
    assert len(full["equity_curve"]) >= 1
    assert full["equity_curve"][-1]["value"] == 50123.45

    assert client.get("/api/equity").status_code == 200
    assert client.get("/api/trades").status_code == 200
    assert client.get("/api/news").status_code == 200

    root = Path(__file__).resolve().parents[1]
    app_js = (root / "web/static/js/app.js").read_text(encoding="utf-8")
    overview_js = (root / "web/static/js/modules/overview.js").read_text(encoding="utf-8")
    fno_js = (root / "web/static/js/modules/fno.js").read_text(encoding="utf-8")
    swing_js = (root / "web/static/js/modules/swing.js").read_text(encoding="utf-8")

    assert "AbortController" in app_js
    assert "/api/state?light=1" in app_js
    assert "data.equity_curve" in overview_js
    assert "data.fno_pcr" in fno_js
    assert "sampleSymbols" not in swing_js

    html = client.get("/").get_data(as_text=True)
    assert "mobile-bottom-nav" in html
    assert "beginner-guide-card" in html
    assert "info-tip" in html
    assert "overview-main-grid" in html


def test_e2e_multi_desk_paper_dry_run_health_and_kill_switch_auth(tmp_path):
    _, db, cfg, client = _make_client(tmp_path)

    # Open across all 3 desks
    ie = IntradayExecution(db, cfg)
    se = SwingExecution(db, cfg)
    fe = FNOExecution(db, cfg)
    assert ie.open_long("RELIANCE.NS", 2, 1200.0, 1170.0, 1260.0) is True
    assert se.buy({"symbol": "HDFCBANK.NS", "price": 1600.0, "stop_loss": 1540.0, "target": 1750.0}, 2, force_fill=True) is True
    assert fe.open_option_buy(
        {
            "symbol": "NIFTY-2026-12-17-24500CE",
            "price": 80.0,
            "stop_loss": 57.6,
            "target": 132.0,
            "lot_size": 65,
            "strategy": "NIFTY Long Call (Hammer)",
            "expiry_date": "2026-12-17",
            "strike_price": 24500.0,
            "option_type": "CE",
            "legs": [{"action": "BUY", "type": "CE", "strike": 24500, "qty": 65}],
        },
        lots=1,
    ) is True
    assert len(db.positions()) == 3

    health = client.get("/health").get_json()
    assert health["paper_only"] is True
    assert health["ready"] is True

    # Auth required on POST kill-switch flatten/reset
    assert client.post("/api/kill-switch/flatten", json={"reason": "test"}).status_code == 401
    headers = {"Authorization": "Bearer phase5-test-token"}
    flat_res = client.post("/api/kill-switch/flatten", json={"reason": "e2e verify"}, headers=headers)
    assert flat_res.status_code == 200
    assert flat_res.get_json()["closed_positions"] == 3
    assert len(db.positions()) == 0

    reset_res = client.post("/api/kill-switch/reset", headers=headers)
    assert reset_res.status_code == 200
    assert reset_res.get_json()["status"] == "reset"
