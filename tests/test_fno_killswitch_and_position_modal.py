import json
import time
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.config import load_config
from app.dashboard import create_app
from app.db import DB
from app.fno.iron_condor import IronCondorStrategy
from app.fno.option_buying import OptionBuyingStrategy
from app.fno.runner import FnoDeskRunner
from app.ops.kill_switch import CentralKillSwitch


def _make_cfg():
    cfg = load_config()
    cfg["live_data"] = True
    return cfg


def test_kill_switch_startup_and_live_quote_probe_prevent_false_trips(tmp_path):
    db = DB(str(tmp_path / "ks.db"))
    db.ensure_account(10000.0, 50000.0)
    db.set_auto_trading(True)
    cfg = _make_cfg()

    # 1. Startup placeholder (requested=0) with old timestamp should not trip blindly
    provider_init = SimpleNamespace(
        last_batch_stats={"requested": 0, "timestamp": time.time() - 36000},
    )
    ks = CentralKillSwitch(db, provider=provider_init, cfg=cfg)
    ok, msg = ks.check_health(max_stale_seconds=60.0)
    assert ok is True
    assert msg == "HEALTHY"
    assert ks.is_tripped()[0] is False

    # 2. Stale batch stats (> 900s) when live quote(^NSEI) responds should refresh timestamp & stay HEALTHY
    provider_live = SimpleNamespace(
        last_batch_stats={"requested": 100, "timestamp": time.time() - 5000},
        quote=lambda sym: {"price": 24500.0} if sym == "^NSEI" else None,
    )
    ks_live = CentralKillSwitch(db, provider=provider_live, cfg=cfg)
    ok2, msg2 = ks_live.check_health(max_stale_seconds=900.0)
    assert ok2 is True
    assert msg2 == "HEALTHY"
    assert (time.time() - provider_live.last_batch_stats["timestamp"]) < 5.0

    # 3. Real outage: both batch timestamp stale AND live quote returns None -> MUST trip kill switch
    provider_dead = SimpleNamespace(
        last_batch_stats={"requested": 100, "timestamp": time.time() - 5000},
        quote=lambda sym: None,
    )
    ks_dead = CentralKillSwitch(db, provider=provider_dead, cfg=cfg)
    ok3, _ = ks_dead.check_health(max_stale_seconds=900.0)
    assert ok3 is False
    assert ks_dead.is_tripped()[0] is True


def test_option_buying_steps_otm_to_fit_small_capital_budget():
    dates = pd.date_range("2026-12-01 09:15", periods=40, freq="5min")
    closes = [24500.0 - 5.0 * i for i in range(38)]
    closes.extend([24310.0, 24365.0])  # Strong bullish reversal candle
    rows = []
    for i, c in enumerate(closes):
        if i == len(closes) - 1:
            rows.append({"open": 24305.0, "high": 24370.0, "low": 24300.0, "close": c, "volume": 500000})
        elif i == len(closes) - 2:
            rows.append({"open": 24330.0, "high": 24335.0, "low": 24308.0, "close": 24310.0, "volume": 300000})
        else:
            rows.append({"open": c + 3.0, "high": c + 8.0, "low": c - 8.0, "close": c, "volume": 150000})
    df = pd.DataFrame(rows, index=dates)

    class ChainStub:
        provider = SimpleNamespace(history=lambda sym, period="5d", interval="5m": df)
        calendar = None

        @staticmethod
        def get_iv():
            return 0.14

        @staticmethod
        def get_iv_rank(iv):
            return 45.0

        @staticmethod
        def get_spot_price(idx):
            return 24365.0

        @staticmethod
        def round_strike(spot, idx):
            return int(round(spot / 50.0) * 50)

        @staticmethod
        def get_next_expiry(index_name="NIFTY", min_dte=2, calendar=None):
            return "2026-12-17"

        @staticmethod
        def get_lot_size(idx):
            return 65

        @staticmethod
        def is_near_macro_event(lookahead_days=1):
            return False, None

        @staticmethod
        def price_leg(index_name, strike, option_type, expiry_date, spot, iv, action="BUY"):
            # ATM (24350/24400) costs 125 * 65 = 8125 (> 4664 budget); 2-OTM costs 62 * 65 = 4030 (fits!)
            dist = abs(strike - 24350)
            prem = max(25.0, 125.0 - 0.60 * dist)
            delta = max(0.28, 0.52 - 0.0012 * dist)
            return {
                "fill_price": prem,
                "delta": delta,
                "gamma": 0.001,
                "theta_daily": -5.0,
                "vega": 8.0,
                "slippage": 0.5,
                "source": "BS-Test",
            }

    strat = OptionBuyingStrategy(chain_manager=ChainStub(), cfg={})
    prop = strat.propose("NIFTY", market_regime="Weak bullish", context={"max_loss_budget": 4664.0})
    assert prop is not None
    assert prop["option_type"] == "CE"
    assert prop["strike_price"] > 24350
    assert prop["margin_required"] <= 4664.0


def test_iron_condor_narrows_wings_under_tight_small_account_budget():
    class TightChain:
        provider = None
        calendar = None

        @staticmethod
        def is_near_macro_event(lookahead_days=1):
            return False, None

        @staticmethod
        def get_iv():
            return 0.14

        @staticmethod
        def get_iv_rank(iv):
            return 45.0

        @staticmethod
        def get_spot_price(idx):
            return 24400.0

        @staticmethod
        def round_strike(spot, idx):
            return int(round(spot / 50.0) * 50)

        @staticmethod
        def get_next_expiry(index_name="NIFTY", min_dte=4, calendar=None):
            return "2026-12-17"

        @staticmethod
        def estimate_pcr(idx):
            return 1.0

        @staticmethod
        def get_lot_size(idx):
            return 65

        @staticmethod
        def price_leg(index_name, strike, option_type, expiry_date, spot, iv, action="SELL"):
            return {"delta": 0.18 if abs(strike - spot) >= 150 else 0.45}

        @staticmethod
        def price_structure(idx, legs, expiry_date, spot, iv):
            return {
                "net_credit": 22.0,
                "slippage": 0.5,
                "source": "BS-Test",
                "delta": 0.01,
                "gamma": -0.0004,
                "theta_daily": 15.0,
                "vega": -4.0,
                "max_short_delta": 0.18,
            }

    strat = IronCondorStrategy(chain_manager=TightChain(), cfg={})
    strat.sr_calc = SimpleNamespace(
        calculate_levels=lambda idx, spot: {
            "support_1": 24250.0,
            "resistance_1": 24550.0,
            "structure": "RANGE_BOUND",
        }
    )
    # 100pt wing -> (100 - 22) * 65 = 5070 <= 7900 budget (150pt wing would be 8320 and fail!)
    prop = strat.propose("NIFTY", market_regime="Neutral", context={"max_loss_budget": 7900.0})
    assert prop is not None
    assert prop["max_loss"] == 5070.0


def test_api_state_and_dashboard_expose_clickable_position_detail_modal(tmp_path):
    db = DB(str(tmp_path / "dash.db"))
    db.ensure_account(10000.0, 50000.0)
    legs = [
        {"action": "BUY", "type": "CE", "strike": 24500, "qty": 65, "name": "NIFTY 24500 CE"}
    ]
    db.upsert_position(
        {
            "symbol": "NIFTY-2026-12-17-24500CE",
            "side": "LONG",
            "qty": 65,
            "entry_price": 72.5,
            "current_price": 88.0,
            "stop_loss": 52.2,
            "target": 119.63,
            "strategy": "NIFTY Long Call (Bullish Engulfing)",
            "confidence": 84.0,
            "opened_at": "2026-12-08T04:15:30+00:00",
            "entry_cost": 4712.5,
            "product_type": "FNO",
            "strike_price": 24500.0,
            "option_type": "CE",
            "expiry_date": "2026-12-17",
            "legs_info": json.dumps(legs),
        },
        sleeve="fno",
    )

    cfg = load_config()
    app = create_app(db, cfg)
    client = app.test_client()

    state_res = client.get("/api/state")
    assert state_res.status_code == 200
    payload = state_res.get_json()
    pos = payload["positions"][0]
    assert pos["opened_at_ist"].endswith("IST")
    assert "08 Dec 2026" in pos["opened_at_ist"]
    assert pos["option_label"] == "Call (CE)"
    assert pos["expiry_date"] == "2026-12-17"
    assert pos["strike_price"] == 24500.0
    assert pos["target"] == 119.63
    assert pos["legs"] == legs

    html_res = client.get("/")
    assert html_res.status_code == 200
    html = html_res.get_data(as_text=True)
    assert "position-detail-modal" in html
    assert "F&amp;O Option Contract Details" in html
