---
last_mapped_commit: 8ed1340b0f5e0b189676e2feacc7d59423f318d5
last_mapped_at: 2026-12-06
---
<!-- refreshed: 2026-12-06 -->
<Architecture>
**Analysis Date:** 2026-12-06

## System Overview

Tradng-Ai (v7.3.11) is a multi-desk paper-trading and quantitative research platform for Indian NSE equities and index derivatives (`NIFTY`, `BANKNIFTY`). A single orchestrator (`TradingEngine`) coordinates a legacy core equity loop alongside three decoupled product-specific trading desks (`INTRADAY`, `SWING`, `FNO`), fast background protection threads, a shared SQLite WAL state store, and a modular Flask + Jinja2 web dashboard.

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                        Entry Points & Web Layer                            │
│  `run.py` / `app/__main__.py` ──▶ `app/dashboard.py` (`create_app`)        │
│  Blueprints: `app/api/overview.py`, `app/api/ops.py`, `app/api/intraday.py`│
│              `app/api/swing.py`, `app/api/fno.py`  ◀── `web/static/js/`    │
└───────────────────────────────┬──────────────────────────┬─────────────────┘
                                │ reads/writes state       │ spawns daemon
                                ▼                          ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                   Orchestrator & Background Monitors                       │
│  `app/engine.py` (`TradingEngine.run_forever`, `cycle`, `snapshot`)        │
│  ├── Main Loop: `cycle()` (every `decision_interval_minutes`)              │
│  │              + Protection loop (every `protection_interval_seconds`)    │
│  ├── `FastEquityMonitor` thread (3s loop in `app/engine.py`)               │
│  └── `FnoFastMonitor` thread (2s loop in `app/fno/runner.py`)              │
└───────────┬──────────────────────────┬─────────────────────────┬───────────┘
            │                          │                         │
            ▼                          ▼                         ▼
┌───────────────────────┐  ┌───────────────────────┐  ┌──────────────────────┐
│  Intraday Desk (MIS)  │  │   Swing Desk (CNC)    │  │   F&O Desk (FNO)     │
│ `app/intraday/`       │  │ `app/swing/`          │  │ `app/fno/`           │
│ `IntradayDeskRunner`  │  │ `SwingDeskRunner`     │  │ `FnoDeskRunner`      │
│ `IntradayMultiStrategy│  │ `Stage2SwingScanner`  │  │ `IronCondorStrategy` │
│  Router` + ORB/VWAP   │  │ `SwingPullbackStrategy│  │ `OptionBuyingStrategy│
│ `IntradayExecution`   │  │ `SwingExecution`      │  │ `FNOExecution`       │
│ 15:10 IST square-off  │  │ AMO + 25-day hold     │  │ 50% TP / Thu expiry  │
└───────────┬───────────┘  └───────────┬───────────┘  └──────────┬───────────┘
            │                          │                         │
            └──────────────────────────┼─────────────────────────┘
                                       ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                Shared Core Services, Risk, Cost & Persistence              │
│  `app/strategy_router.py` (`DeskStrategyRouter`) · `app/candlestick_patterns.py`
│  `app/accounting.py` · `app/costs.py` (`CostModel`) · `app/exchange_rules.py`
│  `app/risk.py` · `app/risk_engine.py` · `app/ops/kill_switch.py`          │
│  `app/data/` (`DemoProvider`, `Nifty500Provider`, `YFinanceProvider`)      │
│  `app/db.py` (`DB` on SQLite WAL `data/trader.db`)                         │
└────────────────────────────────────────────────────────────────────────────┘
```

## Component Responsibilities

| Component | Responsibility | File |
|-----------|----------------|------|
| Process Lock | Prevents concurrent engine instances against `data/trader.db` | `app/ops/instance_lock.py` |
| Engine Orchestrator | Runs main decision cycle, fast equity monitor, and desk dispatch | `app/engine.py` |
| Intraday Desk | MIS scanning, multi-strategy routing, 15:10 IST square-off | `app/intraday/runner.py` |
| Swing Desk | Stage-2 pullback scanning, off-market AMO queueing, multi-day holds | `app/swing/runner.py` |
| F&O Desk | Index option spreads & CE/PE buying, 2s S/R & theta decay loop | `app/fno/runner.py` |
| Strategy Router | Scores and dispatches `BaseDeskStrategy` implementations per desk | `app/strategy_router.py` |
| Candlestick Engine | Zero-lookahead OHLCV pattern recognition with ATR/RVOL/RSI/EMA | `app/candlestick_patterns.py` |
| Core Paper Execution | Legacy/core `PaperExecution` with OCO brackets and tick rounding | `app/execution.py` |
| Accounting | Equity, reserved margin, and `is_long_option_position()` valuation | `app/accounting.py` |
| Regulatory Costs | Statutory NSE STT, stamp duty, SEBI, exchange, GST, DP charges | `app/costs.py` |
| Risk & Kill Switch | Drawdown, portfolio heat, sector caps, and emergency flattening | `app/risk.py`, `app/ops/kill_switch.py` |
| Persistence | Thread-local SQLite WAL access, migrations, orders, equity curve | `app/db.py`, `app/schema.py` |
| Web Server & API | Flask app factory, CSP headers, auth, and 5 REST blueprints | `app/dashboard.py`, `app/api/__init__.py` |
| Market Data | Demo synthetic provider and live `yfinance` NIFTY 500 provider | `app/data/demo_provider.py`, `app/data/nifty500_provider.py` |

## Pattern Overview

**Overall:** Decoupled Multi-Desk Orchestrator over Shared Transactional SQLite State

**Key Characteristics:**
- **Product-Type Isolation:** All open positions and closed trades share the `positions` and `trades` tables in `data/trader.db` (`app/schema.py`), partitioned strictly by `product_type` (`INTRADAY`, `SWING`, `FNO`) and `sleeve` (`core` default). Each desk's position manager filters solely by its `product_type`.
- **Dual-Speed Execution Model:** Signal generation and universe scans run on slow decision intervals (`decision_interval_minutes` in `TradingEngine.run_forever`), while stop-loss, trailing target expansion, S/R breach defense, and EOD square-off run continuously in sub-5-second loops (`FastEquityMonitor` at 3s in `app/engine.py`, `FnoFastMonitor` at 2s in `app/fno/runner.py`).
- **Paper-Only Safety Boundary:** Execution defaults strictly to virtual cash accounting (`PaperExecution`, `IntradayExecution`, `SwingExecution`, `FNOExecution`). Pluggable broker adapters exist under `app/broker/` (`ZerodhaKiteAdapter`, `AngelSmartApiAdapter`, `ShoonyaBrokerAdapter`), gated behind `runtime.paper_only` in `app/broker/factory.py`.
- **Two Coexisting Architecture Generations:** Live runtime uses `TradingEngine` + decoupled desks (`app/intraday/`, `app/swing/`, `app/fno/`). Systematic research/backtest modules (`app/sleeves/` and `app/engine_v2/`) implement pure functional multi-sleeve simulation (`Ledger`, `PortfolioRiskManager`, `simulate_fill`) without mutating `data/trader.db`.

## Layers

**Presentation & REST API Layer:**
- Purpose: Renders the 5-tab SPA dashboard (`overview`, `intraday`, `swing`, `fno`, `risk`) and exposes JSON polling endpoints plus authorized control-plane mutations.
- Location: `app/dashboard.py`, `app/api/`, `web/templates/`, `web/static/`
- Contains: Flask blueprints (`overview_bp`, `ops_bp`, `intraday_bp`, `swing_bp`, `fno_bp`), constant-time token auth (`app/api/auth.py`), Jinja2 templates, and polling JS modules (`web/static/js/app.js` polls `/api/state` every 2000 ms).
- Depends on: `app/db.py`, `app/accounting.py`, `app/ops/kill_switch.py`, `app/market_hours.py`, `app/fno/index_chain.py`.
- Used by: External browser clients and health probes (`/health`, `/api/health`, `/api/status`).

**Orchestration & Desk Runner Layer:**
- Purpose: Manages lifecycle, config hot-reload, capital-tier gating, kill switches, and scheduling across desks.
- Location: `app/engine.py`, `app/intraday/runner.py`, `app/swing/runner.py`, `app/fno/runner.py`
- Contains: `TradingEngine`, `IntradayDeskRunner`, `SwingDeskRunner`, `FnoDeskRunner`, and standalone CLI runners (`run_intraday_standalone`, `run_swing_standalone`, `run_fno_standalone`).
- Depends on: Market data providers, risk/timing gates, strategy routers, desk scanners, and desk execution engines.
- Used by: Entry-point launchers (`run.py`, `app/__main__.py`, `run_intraday.py`, `run_swing.py`, `run_fno.py`).

**Strategy & Signal Analysis Layer:**
- Purpose: Evaluates price-action, technical indicators, multi-timeframe alignment, candlestick patterns, and market regimes to emit structured proposals.
- Location: `app/strategy_router.py`, `app/strategy_interface.py`, `app/candlestick_patterns.py`, `app/ai_trader.py`, `app/strategies.py`, `app/intraday/` (`orb_strategy.py`, `vwap_pullback.py`, `router.py`), `app/swing/` (`scanner.py`, `pullback_strategy.py`, `momentum_breakout.py`), `app/fno/` (`iron_condor.py`, `option_buying.py`, `debit_spreads.py`, `sr_levels.py`).
- Contains: `BaseDeskStrategy` subclasses, `DeskStrategyRouter`, `IntradayMultiStrategyRouter`, `CandlestickAnalyzer`, `AITrader`.
- Depends on: `app/indicators.py`, `app/multitimeframe.py`, `app/intraday/vwap.py`, `app/fno/index_chain.py`, `app/data/` providers.
- Used by: Desk runners and `TradingEngine.cycle()`.

**Execution, Risk & Exchange Microstructure Layer:**
- Purpose: Enforces NSE rules (₹0.05 tick rounding, circuit band checks), statutory fee deduction, OCO bracket tracking, portfolio heat limits, and position lifecycle management.
- Location: `app/execution.py`, `app/intraday/execution.py`, `app/intraday/position_manager.py`, `app/swing/execution.py`, `app/swing/position_manager.py`, `app/fno/execution.py`, `app/fno/position_manager.py`, `app/bracket_orders.py`, `app/exchange_rules.py`, `app/costs.py`, `app/risk.py`, `app/risk_engine.py`, `app/accounting.py`.
- Contains: Desk-specific execution and position-manager classes, `CostModel`, `BracketOrderManager`, `MinimumMoveGate`, `PortfolioHeatLimiter`, `CentralKillSwitch`.
- Depends on: `app/db.py`, `app/market_hours.py`.
- Used by: Desk runners, fast monitor threads, and `CentralKillSwitch.flatten_portfolio()`.

**Data, Intelligence & Persistence Layer:**
- Purpose: Abstracts market data (synthetic demo vs. live `yfinance` NIFTY 500 with CSV caching and staleness validation), news/global sentiment enrichment, and SQLite persistence.
- Location: `app/db.py`, `app/schema.py`, `app/data/`, `app/news.py`, `app/news_archive.py`, `app/event_classifier.py`, `app/global_markets.py`, `app/market_intelligence.py`, `app/scanner.py`, `cpp/scanner.cpp`.
- Contains: `DB`, `MarketDataProvider` (`DemoProvider`, `YFinanceProvider`, `Nifty500Provider`), `MarketDataCache`, `DatasetManifest`, `Scanner` (optional C++ `cpp/scanner.exe` subprocess).
- Depends on: Local filesystem (`data/trader.db`, `data/nifty500.csv`, `data/cache/*.csv`, `data/news_archive.db`), external Yahoo Finance/RSS feeds when live.
- Used by: All layers above.

## Data Flow

### Primary Trading Cycle (`TradingEngine.cycle()`)

1. `TradingEngine.run_forever()` checks `time.time() >= next_decision` (`app/engine.py:1120`) and invokes `self.cycle()`.
2. `cycle()` calls `self.reload_config()` (`app/engine.py:567`), preserving runtime `desks` and `execution` overrides while reloading `config/default.json`.
3. **Market-Closed Branch:** If `live_data` is true and `not market_open()`, executes `positions.catch_up_close()` once per session, scans global markets and news, runs off-market `swing_desk.run_cycle()` (queuing AMOs) and `fno_desk.run_cycle()` (if `tier >= 3` or F&O positions exist), writes `snapshot()`, and returns (`app/engine.py:585-654`).
4. **Safety Gates (Market Open):**
   - `refresh_universe_guard()` requires ≥ 450 NIFTY 500 symbols (`app/engine.py:664-686`).
   - `market_context()` fetches `^NSEI` 5m history and evaluates `MarketIntelligence.build()` + `regime.detect()` (`app/engine.py:490-560`, `692-718`).
   - `CentralKillSwitch.is_tripped()` halts all trading if tripped (`app/engine.py:724-731`).
5. **Decoupled Desk Dispatch:** When `cfg["desks"]["enabled"]` is true (`app/engine.py:737-758`):
   - `intraday_desk.run_cycle()` scans top 50 universe symbols (`IntradayScanner`), evaluates `IntradayMultiStrategyRouter` (ORB, VWAP Pullback, 20-Candle Momentum, RSI-2 Mean Reversion), filters against `NewsArchive` and regime gates, sizes by `capital_allocation["intraday"]`, and executes via `IntradayExecution`.
   - `swing_desk.run_cycle()` (if `get_capital_tier() >= 2`) increments daily `days_held`, fills pending `SWING` AMOs, scans Stage-2 20-EMA pullbacks (`Stage2SwingScanner`), and opens CNC delivery trades or AMOs via `SwingExecution`.
6. **Core Equity Pipeline:** Checks `IntradayTimingManager` (`09:30–14:45 IST` entry, `15:10 IST` square-off), `RiskManager.trading_allowed()`, runs `Scanner.scan()` (Python or `cpp/scanner.exe`), enriches with `MarketIntelligence`, scores via `AITrader.propose()`, sizes via `PortfolioManager`, gates via `RiskManager.approve()`, ranks via `CandidateSelector`, executes top pick via `PaperExecution`, and dispatches `fno_desk.run_cycle()` (`app/engine.py:764-996`).
7. **Snapshot & Heartbeat:** `self.snapshot()` computes `portfolio_metrics()` (`app/accounting.py`), guards `peak_value` against >1.5x spikes, persists `equity_curve`, and records `db.set_last_cycle()` (`app/engine.py:1002-1048`).

### Fast Position Protection & F&O Monitor Flow

1. `FastEquityMonitor` (`app/engine.py:1054-1074`) runs every 3 seconds: calls `self.positions.manage(now_dt)` (`IntradayPositionManager`) and `self.swing_desk.position_manager.manage()` (`SwingPositionManager`).
2. `TradingEngine.run_forever()` also runs a fallback protection loop every `protection_interval_seconds` (2s in `config/default.json`) calling Intraday, Swing, and F&O position managers (`app/engine.py:1144-1164`).
3. `FnoFastMonitor` (`app/fno/runner.py:36-76`) runs every 2 seconds under `self._lock`:
   - Evaluates `FnoPositionManager.manage()` (expiry square-off, S1/R1 support/resistance defense, theta decay + delta/gamma premium modeling, +25%/+40% trailing locks for short spreads, +35%/+55% trailing locks for long CE/PE options, 50% target exit).
   - Fills pending `FNO` AMOs on market open.
   - Throttles new `IronCondorStrategy` + `OptionBuyingStrategy` (using `CandlestickAnalyzer`) entry scans to once every 15 seconds (`_last_entry_scan_ts`).

### Accounting Invariants

- **Long Cash Equities (`INTRADAY` / `SWING`) & Long Options (`FNO` CE/PE):** On entry, `cash` is decremented by `price * qty + entry_cost` (`app/execution.py:57`, `app/swing/execution.py:114`, `app/fno/execution.py:206`). On exit, `cash` is incremented by `exit_price * qty - exit_cost` (`app/execution.py:164`, `app/swing/execution.py:173`, `app/fno/execution.py:302`).
- **Short Equity (`INTRADAY` SHORT):** Only `entry_cost` is deducted from `cash`; margin (`notional * short_margin_pct`, default `0.25`) is dynamically reserved in `available_cash = max(0.0, cash - reserved_margin)` (`app/accounting.py:31-49`, `app/execution.py:108`).
- **Short F&O Spreads / Condors:** `margin_req` (`max_loss`) is deducted from `cash` on entry (`app/fno/execution.py:105`); `portfolio_metrics()` adds `fno_margin` (`entry_cost`) back into `equity` (`app/accounting.py:35-41`). On exit, `margin_req + net_pnl` is returned to `cash` (`app/fno/execution.py:281`).
- **Multi-Sleeve Simulation Invariant (`app/engine_v2/ledger.py`):** Maintains `cash + marked_positions == starting_capital + realized_pnl - open_entry_costs` keyed by `(sleeve, symbol)`.

### State Management

- **Primary Operational Store:** SQLite WAL database at `data/trader.db` (configurable via `DATABASE_PATH`). Tables defined in `app/schema.py` and `app/db.py:migrate()`: `account`, `positions` (PK `(sleeve, symbol)`), `trades`, `decisions`, `market_state`, `equity_curve` (capped at 2000 rows), `stop_updates` (capped at 5000 rows), `orders`, `events` (capped at 2000 rows), plus dynamically created `daily_state`, `system_settings`, and `bracket_orders`.
- **Thread-Local Connections:** `DB.conn()` (`app/db.py:44-55`) stores one persistent `sqlite3.Connection` per OS thread via `threading.local()` with `PRAGMA journal_mode=WAL`, `busy_timeout=30000`, and `synchronous=NORMAL` (or a shared connection for `:memory:`).

## Key Abstractions

**`BaseDeskStrategy` & `DeskStrategyRouter`:**
- Purpose: Uniform interface for regime-fitness scoring (`evaluate_market_fitness(context) -> float`) and proposal generation (`propose(target, context)`).
- Examples: `app/strategy_interface.py`, `app/strategy_router.py`, `app/fno/iron_condor.py`, `app/fno/option_buying.py`, `app/fno/debit_spreads.py`, `app/intraday/orb_strategy.py`, `app/intraday/vwap_pullback.py`, `app/swing/pullback_strategy.py`, `app/swing/momentum_breakout.py`.
- Pattern: Strategy + Registry/Router. Note that `DeskStrategyRouter` provides unified routing, while `IntradayDeskRunner` currently instantiates `IntradayMultiStrategyRouter` (`app/intraday/router.py`), `SwingDeskRunner` directly instantiates `SwingPullbackStrategy`, and `FnoDeskRunner` directly instantiates `IronCondorStrategy` + `OptionBuyingStrategy`.

**`MarketDataProvider`:**
- Purpose: Pluggable data source contract (`symbols()`, `history(symbol, period, interval)`, `quote(symbol)`).
- Examples: `app/data/provider.py`, `app/data/demo_provider.py`, `app/data/yfinance_provider.py`, `app/data/nifty500_provider.py`.
- Pattern: Abstract Base Class + Template Method (`Nifty500Provider` extends `YFinanceProvider` with local `Universe` loading).

**`CandlestickAnalyzer`:**
- Purpose: Stateless quantitative candle pattern detector evaluating 1-, 2-, and 3-bar formations (Engulfing, Hammer/Dragonfly Doji, Shooting Star/Gravestone Doji, Marubozu, Morning/Evening Star, Piercing/Dark Cloud, Three White Soldiers/Black Crows) combined with ATR(14), RVOL(20), EMA(9/21), and RSI(14).
- Examples: `app/candlestick_patterns.py`, consumed by `app/fno/option_buying.py` and `app/swing/scanner.py`.

**`AbstractBrokerAdapter` & `get_broker_adapter`:**
- Purpose: Uniform broker execution abstraction (`connect`, `place_order`, `cancel_order`, `get_positions`, `get_orders`, `get_margins`, `get_ltp`).
- Examples: `app/broker/base.py`, `app/broker/factory.py`, `app/broker/paper.py`, `app/broker/zerodha.py`, `app/broker/angel.py`, `app/broker/shoonya.py`.
- Pattern: Adapter + Safety-First Factory (forces `PaperBrokerAdapter` whenever `runtime.paper_only` is true or broker connection fails).

## Entry Points

**Unified Engine + Dashboard (`run.py` / `app/__main__.py`):**
- Location: `run.py`, `app/__main__.py`
- Triggers: CLI (`python run.py [--live] [--port 5000]` or `python -m app [--live]`). Docker CMD runs `python -m app --live` (`docker/Dockerfile`).
- Responsibilities: Acquires `SingleInstanceLock`, instantiates `TradingEngine`, starts `engine.run_forever` in a daemon thread, and serves `create_app(...)` via Flask on `APP_HOST`:`APP_PORT` (default `5000`). Note: `app/__main__.py` enforces `preflight()` unless `REQUIRE_PREFLIGHT=false`; `run.py` forces `desks.enabled/intraday/swing/fno = True` and `execution.trailing_stop_atr = 2.8`.

**Standalone Desk Runners:**
- Location: `run_intraday.py` (`app/intraday/runner.py`), `run_swing.py` (`app/swing/runner.py`), `run_fno.py` (`app/fno/runner.py`)
- Triggers: CLI for isolated desk debugging (`python run_intraday.py`, `python run_swing.py`, `python run_fno.py`).
- Responsibilities: Always bind `DemoProvider` and `data/trader.db` and loop `run_cycle()` at desk-specific sleep intervals (5s Intraday, 15s Swing, 10s F&O).

**Dashboard-Only Server:**
- Location: `run_dashboard.py`, `app/dashboard.py`
- Triggers: `python run_dashboard.py` or `python -m app.dashboard` or WSGI via `app.dashboard:get_app()`.
- Responsibilities: Initializes `DB` and Flask app without starting `TradingEngine` background trading loops.

## Architectural Constraints

- **Threading & Concurrency:** `run.py` runs up to 4 concurrent writers against `data/trader.db`: the Flask HTTP thread, `TradingEngine.run_forever()`, `FastEquityMonitor` (3s), and `FnoFastMonitor` (2s). SQLite concurrency relies on WAL mode, 30s `busy_timeout`, and `FnoDeskRunner._lock` (`threading.Lock`). `IntradayPositionManager` and `SwingPositionManager` do not share a mutex between `FastEquityMonitor` and `TradingEngine.run_forever()`'s protection loop, so both must remain idempotent when reading/closing positions.
- **Single-Instance Guard:** `SingleInstanceLock` (`app/ops/instance_lock.py`) uses `msvcrt.locking` (Windows) or `fcntl.flock` (POSIX) on `data/engine.lock`. Never run multiple engine processes against the same `data/trader.db`.
- **Timezone Discipline:** All market hours (`09:15–15:30 IST`), EOD square-off (`15:10 IST`), F&O expiry (`Thursday 15:15 IST`), and daily P&L boundaries (`now_ist_date()` in `app/db.py`, `trades_today()` offset `+330 minutes`) must use `Asia/Kolkata` (`IST`), while persisted timestamps (`opened_at`, `created_at`) are stored in UTC ISO-8601.
- **Process-Local Runtime Telemetry:** `DB._last_cycle_at`, `DB._data_ok`, and `DB._exception_counts` (`app/db.py:40-42`) are in-memory attributes on the `DB` instance; `/health` only sees live heartbeat updates when Flask runs in the same process as `TradingEngine`.
- **Global Mutable `CFG`:** `create_app()` and `TradingEngine` share dict references; `TradingEngine.reload_config()` mutates `self.cfg` and propagates the reference to desks and risk/execution singletons.

## Anti-Patterns

### Bypassing `DB.execute_with_retry()` in Execution Writes

**What happens:** `PaperExecution`, `IntradayExecution`, `SwingExecution`, `FNOExecution`, and `SwingPositionManager` open raw `with self.db.conn() as c:` transactions directly rather than wrapping writes in `self.db.execute_with_retry(...)`, while only `DB.log()` uses `execute_with_retry()`.
**Why it's wrong:** Under simultaneous writes from `FastEquityMonitor`, `FnoFastMonitor`, and `TradingEngine.cycle()`, a transient `sqlite3.OperationalError: database is locked` exceeding `busy_timeout` is not retried and aborts the order or position close.
**Do this instead:** Route multi-table position/account mutations through a shared retry helper using `DB.execute_with_retry()` (`app/db.py:57-67`).

### Case-Mismatch Import in Kill-Switch F&O Flattening

**What happens:** `CentralKillSwitch.flatten_portfolio()` (`app/ops/kill_switch.py:128-129`) imports `FNOExecution` (`from ..fno.execution import FNOExecution`) which works because `app/fno/execution.py` defines `class FNOExecution` and aliases `FnoExecution = FNOExecution`, whereas `IntradayExecution` in `flatten_portfolio()` falls back to `self.execution.close(...)` (`PaperExecution`) instead of `IntradayExecution`, and `SwingExecution.close()` filters `WHERE symbol=? AND UPPER(product_type)='SWING'` (`app/swing/execution.py:136`) while `DELETE FROM positions WHERE symbol=?` (`app/swing/execution.py:172`) omits the `product_type`/`sleeve` predicate.
**Why it's wrong:** Deleting by `symbol` alone without `(sleeve, symbol)` or `product_type` can delete another desk's or sleeve's row if the same symbol exists in multiple sleeves/products.
**Do this instead:** Always scope position updates and deletes by `(sleeve, symbol)` or `product_type` (matching `DB.delete_position(symbol, sleeve)` in `app/db.py:300-305`).

### Hardcoded Placeholder Data in Desk State Blueprints

**What happens:** `app/api/swing.py` (`/api/desks/swing/state` and `/candidates`, lines 71-76, 110-115) and `app/api/fno.py` (`/api/desks/fno/state`, lines 58-83) return static hardcoded `candidates`, `active_spreads`, and `greeks` dictionaries alongside live `positions` and `trades` from SQLite.
**Why it's wrong:** Desk-specific UI tabs display static sample spreads/candidates rather than reflecting live scanned candidates or actual open F&O spreads in `db.positions_by_product("FNO")`.
**Do this instead:** Derive `active_spreads`, `greeks`, and `candidates` from live `db` state and scanner/chain outputs, as `/api/state` in `app/api/overview.py` does for positions and orders.

## Error Handling

**Strategy:** Defensive Fail-Safe Isolation with Exception Counting

**Patterns:**
- **Sub-loop Containment:** `TradingEngine.cycle()` wraps each desk call (`intraday_desk.run_cycle()`, `swing_desk.run_cycle()`, `fno_desk.run_cycle()`) in `try/except`, logging errors to `events` so a failure in one desk never halts the others (`app/engine.py:740-758`, `992-996`).
- **Telemetry Counters:** Main cycle errors increment `db.count_exception("scanner")` (`app/engine.py:1128`), and quote failures in `IntradayPositionManager` increment `db.count_exception("protection")` (`app/intraday/position_manager.py:131`), surfaced on `/health`.
- **Fail-Safe Price Sanity Guards:** `IntradayPositionManager` and `SwingPositionManager` reject single-tick >25% crashes/surges as corrupt ticks (`app/intraday/position_manager.py:175`, `app/swing/position_manager.py:61`), and `FNOPositionManager` refuses stop-loss evaluation when live index spot is unconfirmed (`app/fno/position_manager.py:81-84`).
- **Log Throttling:** Quote outages and stale-data warnings in `IntradayPositionManager`, `SwingPositionManager`, and `FnoDeskRunner` use per-symbol timestamp maps (`_last_err`, `_last_stale_warn`, `_last_cash_warn_ts`) to avoid flooding `events`.

## Cross-Cutting Concerns

**Logging:** Rotating file logger + stdout console + SQLite `events` table (`app/logger.py`, `app/db.py:118-142`), exposed via `GET /api/logs`.
**Validation:** Input data quality checks (`app/data/validator.py`), exchange tick & circuit checks (`app/exchange_rules.py`), cost-vs-move viability (`MinimumMoveGate` in `app/risk_engine.py`), and JSON request type validation in API endpoints (`app/api/ops.py`, `app/api/overview.py`).
**Authentication:** Constant-time token validation (`hmac.compare_digest`) in `app/api/auth.py` (`is_authorized()`), checking `Authorization: Bearer`, `X-API-Token`, `?token=`, or `tradng_token` cookie against `dashboard.token` / `TRADING_AI_DASHBOARD_TOKEN`. Enforced on state-mutating endpoints (`POST /api/auto-trading/toggle`, `POST /api/kill-switch/flatten`, `POST /api/kill-switch/reset`, `POST /api/capital-allocation`) with `dashboard.fail_closed: true` in `config/default.json`.

---

*Architecture analysis: 2026-12-06*
