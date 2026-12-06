---
last_mapped_commit: 8ed1340b0f5e0b189676e2feacc7d59423f318d5
last_mapped_at: 2026-12-06
---
<Codebase Structure>
**Analysis Date:** 2026-12-06

## Directory Layout

```text
Tradng-Ai/
├── app/                        # Core Python trading engine, desks, API, ML, and data providers
│   ├── api/                    # Modular Flask REST API blueprints & auth
│   ├── broker/                 # Pluggable broker adapter layer (Paper, Zerodha, Angel, Shoonya)
│   ├── data/                   # Market data providers, cache, manifest, and OHLCV validators
│   ├── engine_v2/              # Pure functional multi-sleeve simulation ledger & forward runner
│   ├── fno/                    # Desk 3: F&O index option spreads, CE/PE buying, S/R & theta mgmt
│   ├── intraday/               # Desk 1: Intraday MIS ORB/VWAP/momentum strategies & 15:10 IST exit
│   ├── ml/                     # Triple-barrier labeling, purged CV, meta-labeling & evaluation
│   ├── ops/                    # Kill switch, single-instance lock, protection worker, retrainer
│   ├── sleeves/                # Systematic portfolio sleeves (Momentum, Trend, MeanRev, Premium)
│   └── swing/                  # Desk 2: Swing CNC Stage-2 scanner, pullback/breakout & AMOs
├── web/                        # Decoupled Flask frontend (Jinja2 templates, CSS, modular JS)
│   ├── static/                 # Theme CSS (`theme.css`, `desks.css`) and JS desk modules
│   └── templates/              # Base layout, header/modal components, and 5 desk views
├── config/                     # JSON configurations for engine, learning, strategy sleeves, holidays
├── cpp/                        # Optional C++ high-speed market scanner (`scanner.cpp`)
├── data/                       # SQLite databases (`trader.db`, `news_archive.db`), CSVs & cache/
│   └── cache/                  # Cached historical OHLCV CSV files (551 files)
├── scripts/                    # Operational, reset, backtest, audit, and smoke-test CLI scripts
├── tests/                      # Pytest unit, accounting, integration, and regression suite (82 files)
├── cloud/                      # VM deployment guide, systemd service, and setup script
├── docker/                     # Container build (`Dockerfile`) and compose definition
├── docs/                       # Subsystem documentation (`BACKTESTING.md`, `DATA_LAYER.md`)
├── audit/                      # Quant audit artifacts (`findings.md`, `validation-report.md`)
├── reports/                    # Generated backtest and evaluation reports
├── logs/                       # Rotating runtime log output
├── .agents/                    # Project rules and domain plugins/skills
├── run.py                      # Primary unified multi-desk + dashboard launcher
├── run_dashboard.py            # Dashboard-only launcher (no background TradingEngine)
├── run_intraday.py             # Standalone Intraday MIS desk launcher
├── run_swing.py                # Standalone Swing CNC desk launcher
├── run_fno.py                  # Standalone F&O spreads desk launcher
├── VERSION                     # Package version metadata
└── requirements.txt            # Python runtime and test dependencies
```

## Directory Purposes

**`app/` (Core Package):**
- Purpose: Houses the `TradingEngine` orchestrator, shared quantitative modules, persistence, and all desk/API subpackages.
- Contains: Core engine (`app/engine.py`), SQLite persistence (`app/db.py`, `app/schema.py`), accounting & costs (`app/accounting.py`, `app/costs.py`), exchange rules (`app/exchange_rules.py`, `app/bracket_orders.py`), pattern & regime engines (`app/candlestick_patterns.py`, `app/regime.py`, `app/strategy_router.py`), intelligence (`app/news.py`, `app/news_archive.py`, `app/event_classifier.py`, `app/global_markets.py`, `app/market_intelligence.py`), and backtesting (`app/backtest.py`, `app/walk_forward.py`, `app/grid_search.py`).
- Key files: `app/engine.py`, `app/db.py`, `app/accounting.py`, `app/strategy_router.py`, `app/candlestick_patterns.py`, `app/execution.py`, `app/dashboard.py`, `app/version.py`.

**`app/intraday/` (Desk 1 — Intraday MIS):**
- Purpose: Self-contained Intraday cash/short trading desk enforcing NSE 09:30–14:45 IST entries and 15:10 IST square-off.
- Contains: `runner.py` (`IntradayDeskRunner`), `router.py` (`IntradayMultiStrategyRouter`), `orb_strategy.py`, `vwap_pullback.py`, `vwap.py`, `scanner.py`, `timing.py`, `execution.py`, `position_manager.py`.
- Key files: `app/intraday/runner.py`, `app/intraday/router.py`, `app/intraday/position_manager.py`, `app/intraday/execution.py`.

**`app/swing/` (Desk 2 — Swing CNC Delivery):**
- Purpose: Multi-day equity delivery desk (3–25 day holding, exempt from 15:10 IST square-off) with off-market AMO queueing.
- Contains: `runner.py` (`SwingDeskRunner`), `scanner.py` (`Stage2SwingScanner` / `SwingScanner`), `pullback_strategy.py`, `momentum_breakout.py`, `execution.py`, `position_manager.py`.
- Key files: `app/swing/runner.py`, `app/swing/scanner.py`, `app/swing/execution.py`, `app/swing/position_manager.py`.

**`app/fno/` (Desk 3 — Index Futures & Options):**
- Purpose: Weekly `NIFTY` and `BANKNIFTY` defined-risk credit spreads, Iron Condors, debit spreads, and candlestick-confirmed CE/PE option buying with a 2-second monitor thread.
- Contains: `runner.py` (`FnoDeskRunner`), `index_chain.py`, `sr_levels.py`, `iron_condor.py`, `debit_spreads.py`, `option_buying.py`, `execution.py`, `position_manager.py`.
- Key files: `app/fno/runner.py`, `app/fno/option_buying.py`, `app/fno/iron_condor.py`, `app/fno/position_manager.py`, `app/fno/execution.py`.

**`app/api/` (Flask REST Blueprints):**
- Purpose: Modular HTTP endpoints serving the SPA dashboard and operational control plane.
- Contains: `__init__.py` (`register_blueprints`), `auth.py` (`is_authorized`), `overview.py` (`/`, `/health`, `/api/state`), `ops.py` (`/api/auto-trading*`, `/api/kill-switch*`, `/api/logs`), `intraday.py` (`/api/desks/intraday/*`), `swing.py` (`/api/desks/swing/*`), `fno.py` (`/api/desks/fno/*`).
- Key files: `app/api/__init__.py`, `app/api/overview.py`, `app/api/ops.py`, `app/api/auth.py`.

**`app/broker/`, `app/data/`, `app/ops/`, `app/ml/`, `app/sleeves/`, `app/engine_v2/`:**
- Purpose:
  - `app/broker/`: Abstract broker contract (`base.py`), safety factory (`factory.py`), paper simulator (`paper.py`), and live adapters (`zerodha.py`, `angel.py`, `shoonya.py`).
  - `app/data/`: Data provider ABC (`provider.py`), synthetic generator (`demo_provider.py`), `yfinance` loader (`yfinance_provider.py`), NIFTY 500 wrapper (`nifty500_provider.py`), CSV cache (`cache.py`), manifest (`manifest.py`), validation (`validator.py`), store (`store.py`).
  - `app/ops/`: Operational safety (`instance_lock.py`, `kill_switch.py`, `protection_worker.py`, `alerts.py`, `retrainer.py`, `champion_challenger.py`).
  - `app/ml/`: Meta-labeling (`labeling.py`, `cross_validation.py`, `model.py`, `evaluator.py`).
  - `app/sleeves/` & `app/engine_v2/`: Systematic 4-sleeve portfolio backtesting (`momentum.py`, `trend.py`, `meanrev.py`, `premium.py`, `combined_portfolio.py`) and pure accounting `Ledger`/`PortfolioRiskManager`/`PaperForwardRunner`.

**`web/` (Frontend Dashboard):**
- Purpose: Decoupled Jinja2 + vanilla JS + Chart.js 5-tab trading terminal.
- Contains:
  - `web/templates/base.html`, `web/templates/components/` (`header.html`, `modal_kill_switch.html`), `web/templates/desks/` (`overview.html`, `intraday.html`, `swing.html`, `fno.html`, `risk.html`).
  - `web/static/css/` (`theme.css`, `desks.css`), `web/static/js/app.js`, `web/static/js/modules/` (`overview.js`, `intraday.js`, `swing.js`, `fno.js`, `risk.js`).
- Key files: `web/templates/base.html`, `web/static/js/app.js`.

**`config/`:**
- Purpose: Static and tunable JSON configuration files loaded at startup and on hot-reload.
- Contains: `config/default.json` (primary runtime config), `config/strategy.json` (4-sleeve specs, NSE contract lot schedules, statutory costs, holidays), `config/learning.json`, `config/market_holidays.json`.

**`scripts/`:**
- Purpose: Standalone maintenance, verification, database reset, and backtest CLI scripts.
- Contains: `preflight.py`, `run_backtest.py`, `run_safety_tests.py`, `seed_demo.py`, `update_universe.py`, `bump_version.py`, `install_hooks.py`, `monitor_status.py`, `code_audit_scanner.py`, `generate_audit_deliverables.py`, `sqlite_mcp.py`, `reset_to_1000.py`, `reset_to_10k.py`, `reset_to_100k.py`, `clean_fno_orders.py`, `widen_live_stops.py`, `check_spot.py`, `test_trade.py`, `test_10_trades.py`, `test_profit_trades.py`, `test_alloc_api.py`, `create_review_zip.py`.

**`tests/`:**
- Purpose: Automated pytest suite (82 test files) covering accounting invariants, exchange rules, desk strategies, shorting, kill switches, API routes, ML validation, and E2E integration.
- Key files: `tests/test_accounting.py`, `tests/test_strategy_router_and_intraday_expectancy.py`, `tests/test_fno_position_manager.py`, `tests/test_v71_accounting.py`, `tests/test_v10_runtime.py`.

**`data/`:**
- Purpose: Runtime state persistence, universe lists, and cached OHLCV bars.
- Contains: Active SQLite DB (`data/trader.db`), historical DB snapshots (`data/trader_archive_*.db`), `data/news_archive.db`, `data/manifest.db`, `data/dataset_manifest.json`, `data/nifty500.csv`, `data/ind_nifty500list.csv`, and 551 cached symbol CSVs under `data/cache/`.

## Key File Locations

**Entry Points:**
- `run.py`: Unified launcher (acquires `SingleInstanceLock`, starts `TradingEngine` daemon thread with all 3 desks enabled, serves Flask dashboard).
- `app/__main__.py`: Module launcher (`python -m app [--live]`), enforces `preflight()` check before starting engine and Flask server.
- `run_dashboard.py`: Starts only the Flask web UI (`app.dashboard:_load_runtime()`).
- `run_intraday.py`: Standalone Intraday MIS desk loop (`app/intraday/runner.py`).
- `run_swing.py`: Standalone Swing CNC desk loop (`app/swing/runner.py`).
- `run_fno.py`: Standalone F&O spreads desk loop (`app/fno/runner.py`).

**Configuration:**
- `config/default.json`: Primary runtime defaults (capital, risk limits, execution fees, desk toggles, dashboard auth).
- `app/config.py`: Loads `.env` + `config/default.json` and applies environment variable overrides (`LIVE_DATA`, `DATABASE_PATH`, `USE_CPP_SCANNER`, etc.).
- `config/strategy.json`: Multi-sleeve parameters, NSE lot size schedules, and event/holiday calendar.
- `app/version.py`: Single source of truth for `__version__` (`7.3.11`).

**Core Logic:**
- `app/engine.py`: `TradingEngine` orchestrator, `cycle()`, `snapshot()`, `FastEquityMonitor`, `run_forever()`.
- `app/db.py` & `app/schema.py`: SQLite WAL persistence and schema definitions.
- `app/accounting.py`: `portfolio_metrics()` and `is_long_option_position()`.
- `app/strategy_router.py` & `app/strategy_interface.py`: `DeskStrategyRouter` and `BaseDeskStrategy`.
- `app/candlestick_patterns.py`: `CandlestickAnalyzer` pattern & indicator engine.

**Testing:**
- `tests/`: All `test_*.py` pytest suites.
- `scripts/run_safety_tests.py`: Safety test runner script.

## Naming Conventions

**Files:**
- Python modules: `snake_case.py` (e.g., `position_manager.py`, `candlestick_patterns.py`, `orb_strategy.py`).
- Desk packages group symmetric roles across desks: `runner.py`, `execution.py`, `position_manager.py`, `scanner.py`.
- Test files: `test_<feature_or_phase>.py` under `tests/`.
- Web assets: `kebab-case` / `snake_case` matching desk names (`intraday.html` + `intraday.js` + `app/api/intraday.py`).
- Cached OHLCV CSVs: `<SYMBOL>_NS_<period>_<interval>.csv` (e.g., `data/cache/TITAN_NS_5d_5m.csv`).

**Directories:**
- Lowercase singular/short domain names: `app/intraday/`, `app/swing/`, `app/fno/`, `app/api/`, `app/ops/`, `app/broker/`, `app/data/`.

## Where to Add New Code

**New Strategy for an Existing Desk:**
- Implementation: Subclass `BaseDeskStrategy` (`app/strategy_interface.py`) inside the target desk package (`app/intraday/`, `app/swing/`, or `app/fno/`).
- Registration: Register in `DeskStrategyRouter._init_default_strategies()` (`app/strategy_router.py`) and wire into the desk's runner/router (`app/intraday/router.py`, `app/swing/runner.py`, or `app/fno/runner.py`).
- Tests: Add unit tests in `tests/test_<desk>_<strategy>.py`.

**New REST API Endpoint or Desk Tab:**
- Backend route: Add to the relevant blueprint in `app/api/` (`overview.py`, `ops.py`, `intraday.py`, `swing.py`, `fno.py`), or register a new blueprint in `app/api/__init__.py`. Guard state-mutating `POST` endpoints with `is_authorized()` from `app/api/auth.py`.
- Frontend view & logic: Add HTML partial under `web/templates/desks/`, include in `web/templates/base.html`, and add JS module under `web/static/js/modules/` dispatched from `web/static/js/app.js`.

**New Broker Adapter or Market Data Provider:**
- Broker: Subclass `AbstractBrokerAdapter` (`app/broker/base.py`) in `app/broker/<name>.py` and wire into `get_broker_adapter()` (`app/broker/factory.py`).
- Data provider: Subclass `MarketDataProvider` (`app/data/provider.py`) in `app/data/<name>_provider.py`.

**New Risk Rule or Cost Calculation:**
- Risk gates: Add composable gate classes to `app/risk_engine.py` and invoke in `RiskManager.approve()` (`app/risk.py`) or desk runners.
- Exchange/cost rules: Place tick/circuit helpers in `app/exchange_rules.py` and statutory fee logic in `app/costs.py`.

**Utilities & Operational Scripts:**
- Shared runtime helpers: Place in `app/` (e.g., `app/market_hours.py`, `app/indicators.py`).
- One-off CLI/maintenance scripts: Place in `scripts/`.

## Special Directories

**`data/` & `data/cache/`:**
- Purpose: Live/paper SQLite databases (`trader.db`, `news_archive.db`, `manifest.db`), lockfile (`engine.lock`), and historical CSV bar cache (`data/cache/`).
- Generated: Yes (runtime databases, lockfile, and downloaded market CSVs are created/updated dynamically).
- Committed: Seed/universe files (`data/nifty500.csv`, `data/ind_nifty500list.csv`) and snapshot data exist on disk; runtime DB/WAL/lock files are runtime artifacts and must never be edited concurrently while an engine holds `data/engine.lock`.

**`cpp/`:**
- Purpose: Native C++17 candidate ranker (`cpp/scanner.cpp`) invoked via subprocess when `use_cpp_scanner` is enabled (`app/scanner.py`).
- Generated: Compiled binary (`cpp/scanner.exe`) is generated by build toolchain; source `cpp/scanner.cpp` is committed.

**`logs/` & `reports/`:**
- Purpose: Rotating log files (`logs/`) and generated backtest/walk-forward output reports (`reports/`).
- Generated: Yes (runtime/script outputs).
- Committed: Excluded/runtime output artifacts.

---

*Structure analysis: 2026-12-06*
