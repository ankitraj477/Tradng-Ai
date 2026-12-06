---
last_mapped_commit: 8ed1340b0f5e0b189676e2feacc7d59423f318d5
last_mapped_at: 2026-12-06
---
# Testing Patterns

**Analysis Date:** 2026-12-06

## Test Framework

**Runner:**
- `pytest` (`9.1.1` in `.venv`) on Python `3.12.4`.
- No `pytest.ini`, `pyproject.toml`, or `tests/conftest.py` exists in the repository root. Because there is no `conftest.py` adding the repo root to `sys.path` (and some test files like `tests/test_10k_capital_scaling.py` do not manually prepend `sys.path`), invoke tests via `python -m pytest` rather than bare `pytest.exe`.

**Assertion Style:**
- Standard `assert` statements, `math.isclose(...)` for floating-point PnL/cash reconciliation (`tests/test_pnl_accounting.py`), and `pytest.raises(ExcType, match=...)` for validation/guardrail assertions (`tests/test_milestone1_data_and_config.py`).

**Run Commands:**
```powershell
# Run the full test suite (269 tests collected under tests/)
# IMPORTANT: Always target tests/ so pytest does not collect live HTTP scripts in scripts/test_*.py
.venv\Scripts\python.exe -m pytest tests/ -q

# Run a targeted test file with verbose output
.venv\Scripts\python.exe -m pytest tests/test_exchange_rules_and_broker.py -v

# Run core safety & cost regression suite (mirrors scripts/run_safety_tests.py)
.venv\Scripts\python.exe scripts/run_safety_tests.py
```

**Important Collection Caveat:**
- Running `.venv\Scripts\python.exe -m pytest` without `tests/` also collects `scripts/test_alloc_api.py`, which executes a live HTTP call to `http://127.0.0.1:5000/api/capital-allocation` at import time and raises `ConnectionError` unless the dashboard server is running. Always pass `tests/` explicitly.

## Test File Organization

**Location & Naming:**
- All unit, integration, milestone acceptance, and regression tests reside in `tests/` (`81` test files, `269` collected tests).
- Name test modules `tests/test_<feature_or_milestone>.py` (`tests/test_pnl_accounting.py`, `tests/test_isolated_runners.py`, `tests/test_milestone1_data_and_config.py`, `tests/test_institutional_execution_guardrails.py`).
- Test functions follow `def test_<behavior>():` with docstrings explaining the invariant or bug ID being verified (`BUG-046`, `AUDIT-001`, `Test 8`).

**Suite Categories:**
- **Accounting & Invariants:** `tests/test_pnl_accounting.py`, `tests/test_v71_accounting.py`, `tests/test_dashboard_accounting_v8.py`, `tests/test_audit_security_and_invariants.py`, `tests/test_costs.py`.
- **Execution, Microstructure & Brokers:** `tests/test_execution.py`, `tests/test_exchange_rules_and_broker.py`, `tests/test_institutional_execution_guardrails.py`, `tests/test_paper_only_enforcement.py`, `tests/test_shoonya_broker.py`.
- **Strategy, Router & Multi-Desk Runners:** `tests/test_strategy_router_and_intraday_expectancy.py`, `tests/test_intraday_multi_strategy_router.py`, `tests/test_isolated_runners.py`, `tests/test_multi_book_desks.py`, `tests/test_swing_amo_and_regime.py`, `tests/test_phase8_intraday.py`.
- **V2 Systematic Milestones (`STRATEGY_SPEC.md`):** `tests/test_milestone1_data_and_config.py` through `tests/test_milestone7_sleeve_d.py`.
- **Operational, Logging & Runtime Controls:** `tests/test_logging.py`, `tests/test_version_system.py`, `tests/test_auto_trading_toggle.py`, `tests/test_v10_runtime.py`, `tests/test_scripts_isolation.py`.

## Database & Provider Mocking

**Database Isolation (`DB`):**
- Never touch `data/trader.db` in tests (`tests/test_scripts_isolation.py` explicitly verifies scripts leave `data/trader.db` SHA-256 unchanged).
- Use `DB(":memory:")` for fast single-thread/unit tests or `DB(str(tmp_path / "test.db"))` when testing file persistence, WAL behavior, or `DATABASE_PATH` env overrides (`tests/test_v10_runtime.py`):

```python
import pytest
from app.db import DB

@pytest.fixture
def test_db(tmp_path):
    db = DB(str(tmp_path / "test_trading.db"))
    db.ensure_account(100000.0, 200000.0)
    return db
```

- For lightweight sizing/unit checks without SQLite, define a minimal `DummyDB` duck-typed stub implementing `.account()`, `.positions()`, `.get_capital_allocation()`, and `.log(...)` (`tests/test_10k_capital_scaling.py`).
- For Flask dashboard endpoint tests, inject an isolated `DB(":memory:")` or `tmp_path` DB into `create_app(db=db, cfg=...)` and use `app.test_client()` (`tests/test_logging.py`, `tests/test_version_system.py`, `tests/test_auto_trading_toggle.py`).

**Provider Mocking:**
- Use `DemoProvider` (`app/data/demo_provider.py`) for deterministic multi-symbol OHLCV data in runner/engine integration tests (`tests/test_isolated_runners.py`).
- Use inline `MockQuoteProvider` / `MockEquityProvider` / `DummyProvider` classes implementing `.quote(symbol)`, `.history(symbol, period=..., interval=...)`, and `.symbols()` with synthetic `pd.DataFrame` bars (`tests/test_strategy_router_and_intraday_expectancy.py`, `tests/test_swing_amo_and_regime.py`, `tests/test_multi_book_desks.py`):

```python
class MockQuoteProvider:
    def __init__(self, price=1000.0):
        self.price = price

    def quote(self, symbol):
        return {"symbol": symbol, "price": self.price}
```

- For `YFinanceProvider` tests (`tests/test_live_data.py`, `tests/test_operational.py`), isolate disk state with `MarketDataCache(tmp_path / "cache")` and `DatasetManifest(tmp_path / "manifest.db")`, and `monkeypatch.setattr(provider, "_download", ...)` to simulate stale feeds, partial batches, or network failures without hitting Yahoo Finance.

## Market-Hours Gating in Tests

Execution engines (`PaperExecution`, `SwingExecution`, `FNOExecution`) check `app.market_hours.market_open()` when `enforce_market_hours` or `live_data` is enabled. Tests handle this in three standardized ways:

1. **Disable gating for deterministic accounting/execution tests:**
   ```python
   cfg = load_config()
   cfg["execution"]["enforce_market_hours"] = False
   ```
   Used in `tests/test_pnl_accounting.py`, `tests/test_audit_comprehensive_fixes.py`, `tests/test_automated_shorting_and_performance.py`, `tests/test_candlestick_and_option_buying.py`.

2. **Force off-market state with `monkeypatch` to test guardrails and AMO queuing:**
   ```python
   import app.market_hours as mh
   monkeypatch.setattr(mh, "market_open", lambda dt=None: False)
   cfg = {"execution": {"enforce_market_hours": True}}
   # Assert normal close returns False, while force=True succeeds
   ```
   Used in `tests/test_institutional_execution_guardrails.py` and `tests/test_multi_book_desks.py`. Note: `tests/test_multi_book_desks.py` line 210 patches `"app.market_hours.market_open"` with `lambda: False` (no `dt` arg) when testing parameterless `market_open()` callers, whereas `lambda dt=None: False` works for both.

3. **Pass explicit IST `datetime` objects for calendar/timing/EOD tests:**
   ```python
   from datetime import datetime
   from zoneinfo import ZoneInfo

   IST = ZoneInfo("Asia/Kolkata")
   dt = datetime.fromisoformat("2026-09-15T10:00:00").replace(tzinfo=IST)
   assert market_open(dt)
   ```
   Used in `tests/test_market_hours_v8.py`, `tests/test_phase8_intraday.py`, and `tests/test_multi_book_desks.py` (`eod_time = 15:20 IST` passed to `PositionManager.manage(dt=eod_time)`).

## Test Structure by Subsystem

**Accounting Tests (`tests/test_pnl_accounting.py`, `tests/test_v71_accounting.py`, `tests/test_milestone2_shared_engine.py`):**
- Verify round-trip LONG and SHORT trades satisfy `sum(t["pnl"]) == ending_cash - starting_cash` within `1e-5` tolerance (`tests/test_pnl_accounting.py`).
- Verify `portfolio_metrics()` handles `None`/`{}` accounts, short reserved margin, and gross/net exposure (`tests/test_v71_accounting.py`, `tests/test_audit_security_and_invariants.py`).
- Property-test `Ledger` over seeded (`random.seed(42)`) random `BUY`/`SELL` sequences across sleeves `"A"`, `"B"`, `"C"`, asserting `ledger.assert_invariants()` after every fill (`tests/test_milestone2_shared_engine.py`).

**Strategy & Router Tests (`tests/test_strategy_router_and_intraday_expectancy.py`, `tests/test_phase8_intraday.py`, `tests/test_milestone3_sleeve_a.py`):**
- Construct explicit OHLCV `pd.DataFrame` fixtures (with `IST` timezone index for intraday VWAP/ORB tests) to assert `decide()` / `propose()` returns `None` when gating fails and exact `BUY`/`SHORT` structures when criteria match.
- Assert anti-lookahead behavior with deliberate positive controls (`tests/test_milestone1_data_and_config.py`) and hand-computed deterministic scores (`tests/test_milestone3_sleeve_a.py`).
- Verify `DeskStrategyRouter.select_best_strategy()` dispatches regime-appropriate strategies and logs dispatch events (`tests/test_strategy_router_and_intraday_expectancy.py`).

**Runner & Integration Tests (`tests/test_isolated_runners.py`, `tests/test_v10_runtime.py`, `tests/test_swing_amo_and_regime.py`):**
- Use an `isolated_env(tmp_path)` fixture creating `(DB(tmp_path / "isolated_desk.db"), DemoProvider(), cfg)` to execute `IntradayDeskRunner.run_cycle()`, `SwingDeskRunner.run_cycle()`, and `FnoDeskRunner.run_cycle()` end-to-end (`tests/test_isolated_runners.py`).
- Monkeypatch desk `run_cycle` methods on `TradingEngine` to verify unified orchestration (`engine.cycle()`) invokes all enabled desks (`tests/test_isolated_runners.py`).
- Use `monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "runtime_test.db"))` when instantiating `TradingEngine(live=False)` to prevent writing to the default `data/trader.db` (`tests/test_v10_runtime.py`).

**Operational & Safety Tests (`tests/test_logging.py`, `tests/test_version_system.py`, `tests/test_paper_only_enforcement.py`):**
- Assert no live broker SDK modules (`kiteconnect`, `smartapi`, `shoonya`, etc.) are loaded in `sys.modules` and `preflight()` reports `paper trading only` (`tests/test_paper_only_enforcement.py`).
- Assert `VERSION`, `app/version.py`, `/health`, `/api/state`, and rendered HTML headers/asset query strings (`?v=__version__`) stay synchronized (`tests/test_version_system.py`).

## Coverage & Gaps

- No coverage threshold or `pytest-cov` configuration is currently enforced in the repository (`requirements.txt` contains runtime dependencies only; `pytest` is installed in `.venv`).
- Note that `tests/test_logging.py` calls `setup_logging()` which writes test log lines to the workspace `logs/trading.log` via `app/logger.py`.

---

*Testing analysis: 2026-12-06*
