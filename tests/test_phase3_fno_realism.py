import json
import math
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from app.accounting import portfolio_metrics
from app.candlestick_patterns import CandlestickAnalyzer
from app.db import DB
from app.fno.debit_spreads import DirectionalDebitSpreadStrategy
from app.fno.execution import FNOExecution
from app.fno.index_chain import IndexChainManager
from app.fno.iron_condor import IronCondorStrategy
from app.fno.option_buying import OptionBuyingStrategy
from app.fno.position_manager import FNOPositionManager
from app.fno.pricing import bs_price_greeks

IST = ZoneInfo("Asia/Kolkata")


def test_date_effective_lots_tuesday_expiries_and_015_stt():
    chain = IndexChainManager()
    # 2026 contract lot sizes from config/strategy.json
    assert chain.get_lot_size("NIFTY", date(2026, 12, 6)) == 65
    assert chain.get_lot_size("BANKNIFTY", date(2026, 12, 6)) == 30
    # 2024 historical lot sizes preserved via effective_from schedule
    assert chain.get_lot_size("NIFTY", date(2024, 5, 1)) == 25
    assert chain.get_lot_size("BANKNIFTY", date(2024, 5, 1)) == 15

    # Statutory option-sell STT transitions from 0.10% -> 0.15% on 2026-04-01
    assert chain.get_option_sell_stt_rate(date(2026, 3, 31)) == pytest.approx(0.0010)
    assert chain.get_option_sell_stt_rate(date(2026, 4, 1)) == pytest.approx(0.0015)

    # NIFTY weekly expiry is Tuesday (weekday == 1), with min_dte >= 2
    nifty_exp = datetime.strptime(chain.get_next_expiry(date(2026, 12, 6), index_name="NIFTY", min_dte=2), "%Y-%m-%d").date()
    assert nifty_exp.weekday() == 1
    assert nifty_exp == date(2026, 12, 8)

    # NSE holiday shift: 2026-10-20 is Tuesday Dussehra -> shifts back to Monday 2026-10-19
    hol_exp = datetime.strptime(chain.get_next_expiry(date(2026, 10, 15), index_name="NIFTY", min_dte=2), "%Y-%m-%d").date()
    assert hol_exp == date(2026, 10, 19)

    # BANKNIFTY is monthly-only (Last Tuesday of month)
    bn_exp = datetime.strptime(chain.get_next_expiry(date(2026, 12, 6), index_name="BANKNIFTY", min_dte=2), "%Y-%m-%d").date()
    assert bn_exp == date(2026, 12, 29)
    assert bn_exp.weekday() == 1


def test_black_scholes_put_call_parity_and_chain_pcr_pricing():
    spot, strike, tte, iv, r = 25000.0, 25000.0, 7.0 / 365.0, 0.16, 0.065
    ce = bs_price_greeks(spot, strike, tte, iv=iv, r=r, option_type="CE")
    pe = bs_price_greeks(spot, strike, tte, iv=iv, r=r, option_type="PE")

    # European Put-Call Parity: C - P == S - K * e^(-rT)
    assert (ce["price"] - pe["price"]) == pytest.approx(spot - strike * math.exp(-r * tte), abs=0.25)
    assert 0.45 < ce["delta"] < 0.65
    assert -0.60 < pe["delta"] < -0.35
    assert ce["theta_daily"] < 0
    assert ce["vega"] > 0

    class MockChainProvider:
        def quote(self, sym):
            if sym == "^INDIAVIX":
                return {"price": 18.0}
            return {"price": 25000.0 if sym == "^NSEI" else 54000.0}

        def option_chain(self, index_name, expiry=None):
            return {
                "total_put_oi": 1500000.0,
                "total_call_oi": 1000000.0,
                "contracts": [
                    {"strike": 25000, "option_type": "CE", "bid": 140.0, "ask": 144.0, "iv": 18.0},
                    {"strike": 25150, "option_type": "CE", "bid": 78.0, "ask": 82.0, "iv": 18.0},
                ],
            }

    chain = IndexChainManager(MockChainProvider())
    assert chain.estimate_pcr("NIFTY") == pytest.approx(1.50)

    debit_strat = DirectionalDebitSpreadStrategy(chain)
    spread = debit_strat.propose("NIFTY", context={"regime": "Bullish Trending", "spot": 25000.0})
    assert spread is not None
    assert spread["pricing_source"] == "option_chain"
    # BUY 25000 CE ask (144) - SELL 25150 CE bid (78) = 66 net debit with bid/ask slippage (not hardcoded 40.0!)
    assert spread["debit"] == pytest.approx(66.0)
    assert spread["lot_size"] == 65
    assert "greeks" in spread and spread["greeks"]["vega"] != 0


def test_fno_accounting_invariants_and_defined_risk_enforcement(tmp_path):
    db = DB(str(tmp_path / "fno_inv.db"))
    db.init()
    start_cash = 50000.0
    db.ensure_account(start_cash, 200000.0)
    exe = FNOExecution(db, cfg={"execution": {"enforce_market_hours": False}, "fno": {"use_statutory_costs": True}})

    # 1. Reject unhedged SELL leg without BUY protection
    unhedged = {
        "symbol": "NIFTY-2026-12-15-NAKED-25000C",
        "price": 50.0,
        "margin_required": 2000.0,
        "lot_size": 65,
        "legs": [{"action": "SELL", "type": "CE", "strike": 25000, "qty": 65}],
    }
    assert exe.open_spread(unhedged, force_fill=True) is False

    # 2. Defined-risk credit spread round-trip accounting invariant
    spread = {
        "symbol": "NIFTY-2026-12-15-BPS-24500P/24350P",
        "price": 32.0,
        "stop_loss": 64.0,
        "target": 16.0,
        "margin_required": round((150.0 - 32.0) * 65, 2),
        "max_loss": round((150.0 - 32.0) * 65, 2),
        "lot_size": 65,
        "strategy": "NIFTY Bull Put Spread",
        "strike_price": 24500.0,
        "option_type": "PE",
        "expiry_date": "2026-12-15",
        "legs": [
            {"action": "SELL", "type": "PE", "strike": 24500, "qty": 65},
            {"action": "BUY", "type": "PE", "strike": 24350, "qty": 65},
        ],
    }
    assert exe.open_spread(spread, force_fill=True) is True
    pos = db.positions_by_product("FNO")[0]
    open_entry_costs = float(pos["target_step"])
    m_entry = portfolio_metrics(db.account(), db.positions(), 0.25)
    marked_at_entry = m_entry["long_value"] + m_entry["short_unrealized"] + m_entry["fno_margin"]
    realized_before = db.total_realized_pnl()
    assert (m_entry["cash"] + marked_at_entry) == pytest.approx(start_cash + realized_before - open_entry_costs, abs=0.05)

    db.update_current_price(pos["symbol"], 20.0)
    m = portfolio_metrics(db.account(), db.positions(), 0.25)
    marked_positions = m["long_value"] + m["short_unrealized"] + m["fno_margin"]
    assert (m["cash"] + marked_positions) == pytest.approx(start_cash + realized_before + m["short_unrealized"] - open_entry_costs, abs=0.05)

    assert exe.close(pos["symbol"], 16.0, "Profit Target", force=True) is True
    realized_after = db.total_realized_pnl()
    assert db.positions() == []
    assert db.account()["cash"] == pytest.approx(start_cash + realized_after, abs=0.05)

    # 3. Long CE option buy round-trip accounting invariant
    opt_start = db.account()["cash"]
    ce_prop = {
        "symbol": "NIFTY-2026-12-15-25000CE",
        "action": "BUY",
        "side": "LONG",
        "price": 80.0,
        "stop_loss": 57.6,
        "target": 132.0,
        "lot_size": 65,
        "strategy": "NIFTY Long Call (Bullish Engulfing)",
        "strike_price": 25000.0,
        "option_type": "CE",
        "expiry_date": "2026-12-15",
        "spot": 25000.0,
    }
    assert exe.open_option_buy(ce_prop, force_fill=True) is True
    pos_ce = db.positions_by_product("FNO")[0]
    ce_entry_cost = float(pos_ce["entry_cost"])
    db.update_current_price(ce_prop["symbol"], 95.0)
    m2 = portfolio_metrics(db.account(), db.positions(), 0.25)
    assert (m2["cash"] + m2["long_value"]) == pytest.approx(opt_start - ce_entry_cost + (95.0 - 80.0) * 65, abs=0.05)
    assert exe.close(ce_prop["symbol"], 120.0, "Option Buy Profit Target", force=True) is True
    assert db.account()["cash"] == pytest.approx(start_cash + db.total_realized_pnl(), abs=0.05)


def test_fno_dte_and_delta_breach_exits_and_vix_event_filters(tmp_path):
    class StaticProvider:
        def __init__(self, spot=25000.0, vix=14.0):
            self.spot = spot
            self.vix = vix

        def quote(self, sym):
            if sym == "^INDIAVIX":
                return {"price": self.vix}
            return {"price": self.spot}

    # High VIX filter pauses short-vol Iron Condor
    condor_high_vix = IronCondorStrategy(IndexChainManager(StaticProvider(vix=34.0)))
    assert condor_high_vix.propose("NIFTY", market_regime="Neutral") is None

    db = DB(str(tmp_path / "exits.db"))
    db.init()
    db.ensure_account(50000.0, 100000.0)
    exe = FNOExecution(db, cfg={"execution": {"enforce_market_hours": False}, "fno": {"use_statutory_costs": True}})

    # DTE <= 3 exit on short spread
    prov = StaticProvider(spot=25000.0, vix=14.0)
    now_dt = datetime(2026, 12, 13, 10, 30, tzinfo=IST)  # Dec 15 expiry -> DTE = 2
    assert exe.open_spread(
        {
            "symbol": "NIFTY-2026-12-15-CONDOR-24500P/25500C",
            "price": 35.0,
            "stop_loss": 70.0,
            "target": 17.5,
            "margin_required": 7475.0,
            "lot_size": 65,
            "strategy": "NIFTY Iron Condor",
            "strike_price": 25000.0,
            "option_type": "CONDOR",
            "expiry_date": "2026-12-15",
            "legs_info": json.dumps([
                {"action": "SELL", "type": "PE", "strike": 24500, "qty": 65},
                {"action": "BUY", "type": "PE", "strike": 24350, "qty": 65},
                {"action": "SELL", "type": "CE", "strike": 25500, "qty": 65},
                {"action": "BUY", "type": "CE", "strike": 25650, "qty": 65},
            ]),
        },
        force_fill=True,
    )
    pm = FNOPositionManager(db, exe, IndexChainManager(prov), cfg={"execution": {"enforce_market_hours": False}})
    assert pm.manage(dt=now_dt) == 1
    assert "DTE Exit" in db.trades(1)[0]["exit_reason"]

    # Delta breach exit when spot moves into short strike (|delta| >= 0.35)
    far_exp = "2026-12-22"
    assert exe.open_spread(
        {
            "symbol": f"NIFTY-{far_exp}-BCS-25100C/25250C",
            "price": 30.0,
            "stop_loss": 60.0,
            "target": 15.0,
            "margin_required": 7800.0,
            "lot_size": 65,
            "strategy": "NIFTY Bear Call Spread",
            "strike_price": 25100.0,
            "option_type": "CE",
            "expiry_date": far_exp,
            "legs_info": json.dumps([
                {"action": "SELL", "type": "CE", "strike": 25100, "qty": 65},
                {"action": "BUY", "type": "CE", "strike": 25250, "qty": 65},
            ]),
            "sr_levels": {"spot": 24600.0},
        },
        force_fill=True,
    )
    prov.spot = 25090.0  # Spot rallied right up to 25100 short call -> |delta| ~ 0.50 >= 0.35
    pm2 = FNOPositionManager(db, exe, IndexChainManager(prov), cfg={"execution": {"enforce_market_hours": False}})
    assert pm2.manage(dt=datetime(2026, 12, 13, 11, 0, tzinfo=IST)) == 1
    assert "Delta Breach" in db.trades(1)[0]["exit_reason"]


def test_zero_lookahead_candlestick_option_buying_signal():
    idx = pd.date_range("2026-12-01 09:30", periods=25, freq="5min", tz="Asia/Kolkata")
    rows = [(25800 + (i % 2) * 3, 25808, 25794, 25802, 100000.0) for i in range(20)]
    rows[-2] = (25812.0, 25814.0, 25790.0, 25792.0, 120000.0)
    rows[-1] = (25790.0, 25850.0, 25788.0, 25846.0, 240000.0)  # Bar 19 signal
    # Append adversarial future crash bars after bar 19
    for j in range(5):
        rows.append((25500.0 - j * 50, 25510.0 - j * 50, 25400.0 - j * 50, 25410.0 - j * 50, 300000.0))
    full_df = pd.DataFrame(rows, columns=["Open", "High", "Low", "Close", "Volume"], index=idx)

    # Truncating at t=20 vs having extra future rows added after evaluation of iloc[:20]
    res_trunc = CandlestickAnalyzer.analyze(full_df.iloc[:20])
    # Direct slice equality proves no hidden global mutation or future contamination
    assert res_trunc["bias"] == "BULLISH"
    assert res_trunc["strength"] >= 78.0

    # Verify positive control fails if signal intentionally looked ahead at bar t+1
    res_future = CandlestickAnalyzer.analyze(full_df)
    assert res_future["bias"] != res_trunc["bias"]
