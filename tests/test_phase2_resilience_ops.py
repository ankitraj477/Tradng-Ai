import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.dashboard import create_app
from app.data.cache import MarketDataCache
from app.data.manifest import DatasetManifest
from app.data.validator import validate_live_provider_freshness
from app.data.yfinance_provider import YFinanceProvider
from app.db import DB
from app.news import NewsProvider
from app.ops.alerts import AlertManager, MemoryAlertSink
from app.ops.kill_switch import CentralKillSwitch


def _frame(age_seconds=60, freq="5min", periods=80):
    end = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    idx = pd.date_range(end=end, periods=periods, freq=freq)
    return pd.DataFrame(
        {
            "Open": np.full(periods, 100.0),
            "High": np.full(periods, 102.0),
            "Low": np.full(periods, 99.0),
            "Close": np.full(periods, 101.0),
            "Volume": np.full(periods, 5000.0),
        },
        index=idx,
    )


def test_empty_batch_stats_has_timestamp():
    stats = YFinanceProvider._empty_batch_stats(5)
    assert isinstance(stats.get("timestamp"), float)
    assert stats["timestamp"] > 0


def test_quote_not_blocked_by_scanner_download_lock(monkeypatch, tmp_path):
    provider = YFinanceProvider(
        symbols=["AAA.NS"],
        cache=MarketDataCache(tmp_path / "cache"),
        manifest=DatasetManifest(tmp_path / "manifest.db"),
    )

    class FakeYF:
        @staticmethod
        def download(symbols, **kwargs):
            if isinstance(symbols, list):
                time.sleep(0.5)
                return _frame(30)
            return _frame(30)

    monkeypatch.setitem(sys.modules, "yfinance", FakeYF)

    batch_started = threading.Event()
    batch_done = threading.Event()

    def run_batch():
        batch_started.set()
        provider._download_many_chunk(["AAA.NS"], "5d", "5m")
        batch_done.set()

    t = threading.Thread(target=run_batch, daemon=True)
    t.start()
    assert batch_started.wait(timeout=1.0)
    time.sleep(0.05)

    t0 = time.monotonic()
    q = provider.quote("RELIANCE.NS")
    elapsed = time.monotonic() - t0

    assert q["price"] == 101.0
    assert elapsed < 0.35
    assert batch_done.wait(timeout=2.0)


def test_http_429_circuit_breaker_and_daily_cache_fallback(monkeypatch, tmp_path):
    cache = MarketDataCache(tmp_path / "cache")
    manifest = DatasetManifest(tmp_path / "manifest.db")
    provider = YFinanceProvider(
        symbols=["SWING.NS"],
        retries=1,
        max_age_seconds=60,
        cache=cache,
        manifest=manifest,
        rate_limit_cooldown_seconds=10.0,
    )

    daily_df = _frame(age_seconds=7200, freq="1D", periods=30)
    cache.save("SWING.NS", "3mo", "1d", daily_df)

    call_count = {"n": 0}

    class FakeYF429:
        @staticmethod
        def download(*args, **kwargs):
            call_count["n"] += 1
            raise RuntimeError("429 Too Many Requests")

    monkeypatch.setitem(sys.modules, "yfinance", FakeYF429)

    out = provider.history("SWING.NS", period="3mo", interval="1d")
    assert out is not None and not out.empty
    assert call_count["n"] == 2
    assert provider._circuit_open_until > time.time()

    # Subsequent call should short-circuit without calling yf.download again
    out2 = provider.history("SWING.NS", period="3mo", interval="1d")
    assert len(out2) == len(daily_df)
    assert call_count["n"] == 2


def test_delisted_symbol_blocklist_protects_coverage(monkeypatch, tmp_path):
    blocklist_path = tmp_path / "symbol_blocklist.json"
    provider = YFinanceProvider(
        symbols=["LIVE.NS", "DEAD.NS"],
        retries=0,
        max_age_seconds=420,
        min_fresh_data_coverage_pct=0.70,
        cache=MarketDataCache(tmp_path / "cache"),
        manifest=DatasetManifest(tmp_path / "manifest.db"),
        blocklist_file=blocklist_path,
        delisted_threshold=2,
    )

    fresh = _frame(30)
    cols = pd.MultiIndex.from_product([["LIVE.NS"], ["Open", "High", "Low", "Close", "Volume"]])
    batch = fresh.copy()
    batch.columns = cols

    class FakeYF:
        @staticmethod
        def download(*args, **kwargs):
            return batch

    monkeypatch.setitem(sys.modules, "yfinance", FakeYF)

    # First two scans: DEAD.NS missing, reaches delisted_threshold=2 -> blocklisted
    provider.history_many(["LIVE.NS", "DEAD.NS"])
    assert provider.last_batch_stats["coverage_pct"] == 0.5
    provider.history_many(["LIVE.NS", "DEAD.NS"])
    assert "DEAD.NS" in provider.active_blocklist()

    # Third scan skips DEAD.NS so active universe passes 70% fresh gate cleanly
    provider.history_many(["LIVE.NS", "DEAD.NS"])
    assert provider.last_batch_stats["requested"] == 1
    assert provider.last_batch_stats["blocklisted_skipped"] == 1
    assert provider.last_batch_stats["coverage_ok"] is True


def test_news_provider_non_blocking_background_worker(monkeypatch):
    provider = NewsProvider(blocking_default=False, cache_ttl_seconds=60.0)
    called = threading.Event()

    def slow_fetch(limit=20, universe=None):
        time.sleep(0.25)
        called.set()
        with provider._cache_lock:
            provider._cached_items = []
            provider._cache_updated_at = time.time()
        return []

    monkeypatch.setattr(provider, "fetch_sync", slow_fetch)

    t0 = time.monotonic()
    res = provider.recent(limit=10)
    elapsed = time.monotonic() - t0
    assert res == []
    assert elapsed < 0.1
    assert called.wait(timeout=1.5)


def test_kill_switch_check_health_alerts_and_risk_gate():
    db = DB(":memory:")
    db.ensure_account(10000.0, 50000.0)
    sink = MemoryAlertSink()
    alerts = AlertManager(sinks=[sink], throttle_seconds=0)
    provider = SimpleNamespace(last_batch_stats={"timestamp": time.time() - 180.0})

    ks = CentralKillSwitch(
        db,
        provider=provider,
        cfg={"live_data": True},
        alert_manager=alerts,
    )
    ok, reason = ks.check_health(max_stale_seconds=60.0)
    assert ok is False
    assert "stale" in reason.lower()
    assert ks.is_tripped()[0] is True
    assert any(a["category"] == "DATA_OUTAGE" for a in sink.alerts)
    assert any(a["category"] == "KILL_SWITCH" for a in sink.alerts)


def test_cross_process_sqlite_heartbeat_and_health_endpoint(tmp_path):
    db_file = tmp_path / "trader.db"
    engine_db = DB(str(db_file))
    engine_db.ensure_account(10000.0, 50000.0)
    engine_db.set_market("TRENDING_UP", "BULLISH", "25000", True)
    engine_db.set_last_cycle()
    engine_db.count_exception("protection")
    engine_db.count_exception("protection")

    # Separate DB handle simulates separate gunicorn WSGI worker process
    wsgi_db = DB(str(db_file))
    app = create_app(wsgi_db, cfg={"capital": {"starting": 10000.0, "target": 50000.0}})
    res = app.test_client().get("/health")
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["last_cycle_at"] is not None
    assert payload["data_ok"] is True
    assert payload["exceptions"]["protection"] >= 2


def test_validate_live_provider_freshness_rejects_stale_live_quote():
    stale_time = datetime.now(timezone.utc) - timedelta(seconds=600)
    stale_provider = SimpleNamespace(
        max_age_seconds=420,
        last_batch_stats={"requested": 10, "coverage_ok": True, "timestamp": time.time()},
        quote=lambda sym: {"symbol": sym, "price": 24000.0, "timestamp": stale_time},
    )
    ok, msg = validate_live_provider_freshness(stale_provider, {"live_data": True})
    assert ok is False
    assert "stale" in msg.lower()


def test_desk_runners_route_proposals_through_risk_manager(monkeypatch):
    from app.fno.runner import FnoDeskRunner

    db = DB(":memory:")
    db.ensure_account(50000.0, 200000.0)
    db.set_auto_trading(True)

    approve_calls = []

    class RejectingRisk:
        def approve(self, proposal, qty, regime_ctx=None):
            approve_calls.append((proposal.get("symbol"), proposal.get("product_type"), qty))
            return "REJECT"

    provider = SimpleNamespace(quote=lambda sym: {"price": 25000.0})
    runner = FnoDeskRunner(db, provider, cfg={"live_data": False}, risk_manager=RejectingRisk())
    monkeypatch.setattr(
        runner.strategy,
        "propose",
        lambda idx, market_regime=None: {
            "symbol": f"{idx}-2026-12-08-CONDOR-24500P/25500C",
            "strategy": f"{idx} Iron Condor",
            "action": "SELL",
            "price": 45.0,
            "target": 22.5,
            "stop_loss": 90.0,
            "max_loss": 2000.0,
            "margin_required": 2000.0,
            "lot_size": 25,
            "expiry_date": "2026-12-08",
        },
    )
    monkeypatch.setattr(runner.option_buyer, "propose", lambda idx, market_regime=None: None)

    opened = []
    monkeypatch.setattr(runner.execution, "open_spread", lambda spread, lots=1: opened.append(spread) or True)

    runner._run_iteration(is_fast_tick=False)
    assert len(approve_calls) >= 1
    assert len(opened) == 0


def test_swing_runner_live_data_market_open_no_unbound_local(monkeypatch):
    from app.swing.runner import SwingDeskRunner
    db = DB(":memory:")
    db.ensure_account(10000.0, 50000.0)
    db.set_auto_trading(True)
    provider = SimpleNamespace(
        max_age_seconds=420,
        last_batch_stats={"requested": 1, "coverage_ok": True, "timestamp": time.time()},
        quote=lambda sym: {"price": 24000.0, "timestamp": datetime.now(timezone.utc)},
        history=lambda *a, **k: pd.DataFrame(),
    )
    runner = SwingDeskRunner(db, provider, cfg={"live_data": True})
    monkeypatch.setattr("app.swing.runner.market_open", lambda *a, **k: False)
    monkeypatch.setattr(runner.scanner, "scan_stage2_candidates", lambda syms: [])
    # Previously raised UnboundLocalError when live_data=True!
    runner.run_cycle()


