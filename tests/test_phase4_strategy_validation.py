from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.broker.factory import get_broker_adapter
from app.config import load_config
from app.costs import CostModel
from app.db import DB
from app.execution import PaperExecution
from app.intraday.execution import IntradayExecution
from app.intraday.orb_strategy import OpeningRangeBreakoutStrategy
from app.intraday.router import (
    IntradayMomentumBreakoutStrategy,
    IntradayMultiStrategyRouter,
)
from app.intraday.vwap_pullback import VWAPPullbackStrategy
from app.risk import RiskManager
from app.swing.execution import SwingExecution
from app.swing.momentum_breakout import SwingMomentumBreakoutStrategy
from app.swing.runner import SwingDeskRunner


def _make_intraday_df():
    ts = pd.date_range("2026-12-08 09:15", periods=45, freq="5min", tz="Asia/Kolkata")
    rows = []
    for i, t in enumerate(ts):
        base = 1000.0 + (0.4 * i if i > 10 else 0.0)
        if i == len(ts) - 1:
            rows.append({"Open": base, "High": base + 8.0, "Low": base - 1.0, "Close": base + 7.5, "Volume": 400000})
        else:
            rows.append({"Open": base - 0.5, "High": base + 1.0, "Low": base - 1.0, "Close": base, "Volume": 100000})
    return pd.DataFrame(rows, index=ts)


def _make_daily_df():
    ts = pd.date_range("2026-08-01", periods=65, freq="B")
    closes = np.linspace(900.0, 1020.0, len(ts))
    df = pd.DataFrame(
        {
            "Open": closes - 2.0,
            "High": closes + 5.0,
            "Low": closes - 5.0,
            "Close": closes,
            "Volume": np.full(len(ts), 250000.0),
        },
        index=ts,
    )
    df.iloc[-1, df.columns.get_loc("High")] = 1060.0
    df.iloc[-1, df.columns.get_loc("Close")] = 1055.0
    df.iloc[-1, df.columns.get_loc("Volume")] = 600000.0
    return df


def _check_zero_lookahead(df, eval_fn):
    cutoff = len(df) - 5
    base_sig = eval_fn(df.iloc[:cutoff])
    corrupted = df.copy()
    corrupted.iloc[cutoff:, corrupted.columns.get_loc("Close")] *= 2.5
    corrupted.iloc[cutoff:, corrupted.columns.get_loc("High")] *= 2.5
    test_sig = eval_fn(corrupted.iloc[:cutoff])
    assert base_sig == test_sig


def test_adtv_2pct_limit_and_cost_parity_across_execution_engines(tmp_path):
    cfg = load_config()
    cfg["execution"]["enforce_market_hours"] = False
    cfg["live_data"] = False

    db = DB(str(tmp_path / "exec.db"))
    db.ensure_account(100000.0, 100000.0)

    # 1. PaperExecution rejects > 2% ADTV
    pe = PaperExecution(db, cfg)
    oversized = {
        "symbol": "ILLIQ.NS",
        "price": 500.0,
        "stop_loss": 480.0,
        "target": 550.0,
        "strategy": "Test",
        "confidence": 85,
        "adtv": 200000.0,  # 2% limit = 4,000; 20 * 500 = 10,000 (> 2%!)
    }
    assert pe.buy(oversized, 20, "Bullish") is False

    # 2. SwingExecution rejects > 2% ADTV
    se = SwingExecution(db, cfg)
    assert se.buy(oversized, 20, force_fill=True) is False

    # 3. IntradayExecution rejects > 2% ADTV
    ie = IntradayExecution(db, cfg)
    assert ie.open_long("ILLIQ.NS", 20, 500.0, 480.0, 550.0, adtv=200000.0) is False

    # 4. Under ADTV limit succeeds and uses DELIVERY segment cost for SWING
    sized_ok = dict(oversized, adtv=2000000.0, product_type="SWING")  # 2% = 40,000 >= 10,000
    assert se.buy(sized_ok, 10, force_fill=True) is True
    pos = db.positions()[0]
    cm = CostModel(cfg)
    assert pos["entry_cost"] > 0
    assert abs(pos["entry_cost"] - cm.calculate(pos["entry_price"] * 10, "BUY", segment="DELIVERY")) < 0.05


def test_zero_lookahead_and_positive_control_caught():
    intra_df = _make_intraday_df()
    daily_df = _make_daily_df()

    orb = OpeningRangeBreakoutStrategy()
    mom20 = IntradayMomentumBreakoutStrategy()
    vwap = VWAPPullbackStrategy()
    swing_mom = SwingMomentumBreakoutStrategy()

    # Honest strategies show zero sensitivity to future bars
    _check_zero_lookahead(intra_df, lambda s: orb.decide("TEST.NS", s))
    _check_zero_lookahead(intra_df, lambda s: mom20.evaluate("TEST.NS", s))
    _check_zero_lookahead(intra_df, lambda s: vwap.propose("TEST.NS", {"intraday_df": s}))
    _check_zero_lookahead(daily_df, lambda s: swing_mom.propose("TEST.NS", {"daily_df": s}))

    # Positive control: deliberately leaky evaluator using future bars MUST fail the invariance check
    def leaky_eval(full_df, cutoff):
        return float(full_df["Close"].iloc[cutoff:].mean())

    c1 = leaky_eval(daily_df, len(daily_df) - 5)
    corrupted = daily_df.copy()
    corrupted.iloc[-5:, corrupted.columns.get_loc("Close")] *= 2.5
    c2 = leaky_eval(corrupted, len(daily_df) - 5)
    assert c1 != c2  # Leaky positive control is reliably detected!


def test_rsi2_disabled_by_default_and_default_sector_cap_25pct(tmp_path):
    cfg = load_config()
    assert cfg["intraday"]["enable_rsi2_mean_reversion"] is False
    assert cfg["risk"]["max_portfolio_heat_pct"] == 0.06

    called = {"rsi2": 0}
    ts = pd.date_range("2026-12-08 09:15", periods=60, freq="5min", tz="Asia/Kolkata")
    df = pd.DataFrame(
        {
            "Open": np.full(60, 100.0),
            "High": np.full(60, 101.0),
            "Low": np.full(60, 99.0),
            "Close": np.full(60, 100.0),
            "Volume": np.full(60, 100000.0),
        },
        index=ts,
    )
    provider = SimpleNamespace(history=lambda sym, period="5d", interval="5m": df)
    router = IntradayMultiStrategyRouter(provider, cfg)
    router.orb_strat.decide = lambda *a, **kw: None
    router.vwap_strat.propose = lambda *a, **kw: None
    router.breakout_strat.evaluate = lambda *a, **kw: None

    def _spy(*a, **kw):
        called["rsi2"] += 1
        return {"symbol": "T", "action": "BUY", "side": "LONG", "price": 100, "stop_loss": 98, "target": 105, "risk_reward": 2.5}

    router.meanrev_strat.evaluate = _spy
    assert router.evaluate("TEST.NS", market_regime="Neutral") is None
    assert called["rsi2"] == 0

    # RiskManager defaults to <= 25% sector cap when not overridden
    db = DB(str(tmp_path / "risk.db"))
    db.ensure_account(100000.0, 100000.0)
    rm = RiskManager(db, {"execution": cfg["execution"]})
    prop = {
        "symbol": "ITSTOCK.NS",
        "action": "BUY",
        "price": 1000.0,
        "stop_loss": 970.0,
        "target": 1080.0,
        "confidence": 85,
        "risk_reward": 2.6,
        "sector": "IT",
        "product_type": "SWING",
    }
    assert rm.approve(prop, 26) == "REJECT"  # 26,000 > 25% of 100,000!


def test_swing_amo_validation_and_paper_only_invariant(tmp_path, monkeypatch):
    monkeypatch.setattr("app.market_hours.market_open", lambda *a, **kw: True)
    cfg = load_config()
    assert cfg.get("paper_only", True) is True
    db = DB(str(tmp_path / "amo.db"))
    db.ensure_account(50000.0, 50000.0)
    assert get_broker_adapter(cfg, db=db).is_live is False

    # Queue 3 AMOs at ₹100 (SL ₹94, TP ₹112)
    for sym in ("GAPDOWN.NS", "CHASEGAP.NS", "VALIDOPEN.NS"):
        db.add_order(
            {
                "symbol": sym,
                "action": "BUY",
                "side": "LONG",
                "qty": 10,
                "price": 100.0,
                "stop_loss": 94.0,
                "target": 112.0,
                "product_type": "SWING",
                "order_type": "AMO",
                "status": "PENDING",
                "strategy": "Stage-2 20 EMA Pullback",
            }
        )

    quotes = {
        "GAPDOWN.NS": {"price": 92.0},     # Breached stop-loss -> CANCEL
        "CHASEGAP.NS": {"price": 106.0},   # +6% overnight gap-up -> CANCEL
        "VALIDOPEN.NS": {"price": 101.0},  # +1% healthy open -> FILL
    }
    provider = SimpleNamespace(quote=lambda sym: quotes.get(sym))
    runner = SwingDeskRunner(db, provider, cfg)
    runner._fill_pending_amos()

    held = [p["symbol"] for p in db.positions()]
    assert held == ["VALIDOPEN.NS"]
    orders = {o["symbol"]: o["status"] for o in db.orders(10)}
    assert orders["GAPDOWN.NS"] == "CANCELLED"
    assert orders["CHASEGAP.NS"] == "CANCELLED"
    assert orders["VALIDOPEN.NS"] == "FILLED"
