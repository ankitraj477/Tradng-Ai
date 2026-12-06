---
last_mapped_commit: 8ed1340b0f5e0b189676e2feacc7d59423f318d5
last_mapped_at: 2026-12-06
---
# Technology Stack

**Analysis Date:** 2026-12-06

## Languages

**Primary:**
- Python 3.12 (`3.12.4` in `.venv`) - Core trading engine (`app/engine.py`), multi-desk runners (`app/intraday/`, `app/swing/`, `app/fno/`), research/backtesting sleeves (`app/sleeves/`, `app/engine_v2/`), quantitative ML meta-labeling (`app/ml/`), SQLite persistence (`app/db.py`), broker adapters (`app/broker/`), and Flask REST API (`app/dashboard.py`, `app/api/`).

**Secondary:**
- C++ (C++17 standard) - Optional high-speed market candidate ranker in `cpp/scanner.cpp`, compiled to `cpp/scanner.exe` (Windows) or `cpp/scanner` (Linux) using `g++ -O3 -std=c++17` (MinGW `g++.exe` on Windows dev, `g++`/`gcc-c++` on Linux). Disabled by default (`"use_cpp_scanner": false` in `config/default.json`).
- JavaScript (ES6+ / Vanilla JS) - Modular client-side dashboard controller (`web/static/js/app.js`) and desk-specific UI modules (`web/static/js/modules/overview.js`, `intraday.js`, `swing.js`, `fno.js`, `risk.js`).
- HTML5 / Jinja2 & CSS3 - Server-rendered multi-desk dashboard templates (`web/templates/base.html`, `web/templates/desks/*.html`, `web/templates/components/*.html`) and stylesheets (`web/static/css/theme.css`, `web/static/css/desks.css`).
- Bash / Shell - Oracle Cloud VM provisioning script (`cloud/setup_oracle_vm.sh`) and Git pre-commit hook (`.githooks/pre-commit`).

## Runtime

**Environment:**
- Python `3.12.4` (local `.venv` and `python:3.12-slim` container base in `docker/Dockerfile`).
- No `pyproject.toml`, `setup.py`, or `package.json` is used; project version is tracked in `VERSION` (`7.3.11`) and exposed via `app/version.py`.
- Timezone handling uses Python stdlib `zoneinfo.ZoneInfo("Asia/Kolkata")` backed by `tzdata` (`>=2024.1` in `requirements.txt`) for IST market-hour boundaries (`app/market_hours.py`, `app/db.py`, `app/logger.py`).

**Package Manager:**
- `pip` (`26.2.1` in `.venv`) with pinned dependencies in `requirements.txt`.
- Lockfile: Missing (no `poetry.lock`, `uv.lock`, or `requirements.lock`; `requirements.txt` pins exact versions for core runtime packages except `tzdata>=2024.1`).

## Frameworks

**Core:**
- `Flask==3.1.2` (with `Werkzeug==3.1.8`, `Jinja2==3.1.6`) - Serves the multi-desk web dashboard and modular REST API blueprints (`app/dashboard.py`, `app/api/__init__.py`).
- `pandas==2.3.2` & `numpy==2.3.3` - Vectorized OHLCV time-series processing, technical indicators (`app/indicators.py`), walk-forward backtesting (`app/walk_forward.py`, `app/sleeves/`), and pure-NumPy L2-regularized logistic regression meta-labeling (`app/ml/model.py`, no scikit-learn dependency).
- `yfinance==0.2.65` (with transitive `curl_cffi==0.16.3`, `beautifulsoup4==4.15.0`, `peewee==4.5.1`) - Public market data ingestion for NSE equities (`.NS` suffix) and global/Indian indices (`app/data/yfinance_provider.py`).

**Frontend Visualization & Typography (CDN):**
- `Chart.js` `4.4.1` (`https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js`) - Equity curve and performance canvas charts loaded in `web/templates/base.html`.
- Google Fonts (`Inter` and `JetBrains Mono`) - Loaded in `web/templates/base.html`.

**Testing:**
- `pytest==9.1.1` (installed in `.venv`, not listed in `requirements.txt`) - Unit, integration, accounting invariant, and operational test suite under `tests/`.

**Build/Dev:**
- Docker & Docker Compose (`docker/Dockerfile`, `docker/docker-compose.yml`) - Containerized runtime based on `python:3.12-slim` running as non-root `trader` user.
- `g++` (C++17) - Optional compilation of `cpp/scanner.cpp` (`g++ -O3 -std=c++17 cpp/scanner.cpp -o cpp/scanner.exe`).
- `sqlite3` (Python stdlib) - Embedded WAL-mode SQLite databases (`data/trader.db`, `data/news_archive.db`, `data/manifest.db`, `data/research/research.db`).

## Key Dependencies

**Critical (`requirements.txt`):**
- `Flask==3.1.2` - Web server, Jinja2 template rendering, and JSON API endpoints (`app/dashboard.py`, `app/api/*.py`).
- `pandas==2.3.2` - OHLCV DataFrame normalization, indicator calculations, and CSV universe/cache loading (`app/data/yfinance_provider.py`, `app/data/cache.py`, `scripts/update_universe.py`).
- `numpy==2.3.3` - Array math, synthetic demo price generation (`app/data/demo_provider.py`), and custom gradient-descent meta-labeling classifier (`app/ml/model.py`).
- `yfinance==0.2.65` - Free Yahoo Finance OHLCV downloader for NIFTY 500 stocks and benchmark indices (`app/data/yfinance_provider.py`, `app/data/nifty500_provider.py`).
- `python-dotenv==1.1.1` - Loads `.env` overrides into environment variables at startup (`app/config.py`).
- `requests==2.32.5` - HTTP client for scripts/API verification (`scripts/test_alloc_api.py`) and transitive HTTP operations.
- `feedparser==6.0.12` - Parses financial RSS/Atom news feeds (`app/news.py`).
- `tzdata>=2024.1` - IANA timezone database required on Windows for `ZoneInfo("Asia/Kolkata")` (`app/market_hours.py`, `app/db.py`, `app/logger.py`).

**Optional Runtime Dependencies (Dynamic Imports):**
- `kiteconnect` - Imported dynamically in `app/broker/zerodha.py` for Zerodha Kite Connect v3 live order routing.
- `smartapi-python` (`from smartapi import SmartConnect`) and `pyotp` - Imported dynamically in `app/broker/angel.py` for Angel One SmartAPI live execution with TOTP 2FA.
- `NorenRestApiPy` (`from NorenRestApiPy.NorenApi import NorenApi`) and `pyotp` - Imported dynamically in `app/broker/shoonya.py` for Finvasia Shoonya zero-brokerage execution.

## Configuration

**Environment:**
- `.env.example` documents supported environment overrides loaded via `python-dotenv` in `app/config.py`:
  - Server/DB: `APP_HOST`, `APP_PORT`, `DATABASE_PATH`
  - Capital & Risk: `STARTING_CAPITAL`, `TARGET_CAPITAL`, `MAX_POSITION_RISK_PCT`, `EMERGENCY_DRAWDOWN_PCT`, `ALLOW_SHORTS`
  - Market & Scanner: `LIVE_DATA`, `USE_CPP_SCANNER`, `CPP_SCANNER_PATH`, `MAX_CANDIDATES`, `DECISION_INTERVAL_MINUTES`, `DATA_MAX_AGE_SECONDS`, `LIVE_DATA_MAX_AGE_SECONDS`, `MIN_FRESH_DATA_COVERAGE_PCT`
  - Operations & Auth: `REQUIRE_PREFLIGHT`, `LOG_LEVEL`, `TRADING_AI_DASHBOARD_TOKEN`, `BROKER_TYPE` (plus broker-specific credential env vars when live broker adapters are enabled).

**Application Config Files (`config/`):**
- `config/default.json` - Primary runtime config for capital (`10000.0` starting / `50000.0` target), desk capital allocation (`intraday: 40.0`, `swing: 30.0`, `fno: 30.0`), risk limits, Indian statutory execution cost rates (STT, SEBI fee, exchange txn fee, GST, stamp duty, DP charges), market timing, intelligence, learning, swing/F&O parameters, and dashboard fail-closed auth settings.
- `config/strategy.json` - Validated by `app/strategy_config.py` (`StrategyConfig`); defines date-effective contract lot schedules (`NIFTY`, `BANKNIFTY`), temporal statutory cost schedules (e.g., 2026-04-01 STT changes), supported calendar years (`2010`-`2027`), and four systematic sleeves (`A`, `B`, `C`, `D`).
- `config/learning.json` - Bounds for adaptive strategy weight updates (`minimum_trades_before_adaptation: 20`, `min_weight: 0.5`, `max_weight: 1.5`, immutable risk/execution rules).
- `config/market_holidays.json` - NSE holiday calendar mapping ISO dates (`YYYY-MM-DD`) to holiday names for `app/market_hours.py` / `app/market_calendar.py`.

**Build & Entry Points:**
- Unified multi-desk engine + dashboard: `run.py` (enforces `SingleInstanceLock` via `app/ops/instance_lock.py`, starts `TradingEngine` in a daemon thread, and serves Flask on `APP_HOST:APP_PORT`).
- Module entry point: `app/__main__.py` (`python -m app [--live] [--log-level ...]`) with preflight checks (`app/runtime.py`).
- Isolated desk runners: `run_intraday.py`, `run_swing.py`, `run_fno.py`, and standalone UI server `run_dashboard.py`.
- Container build: `docker/Dockerfile` and `docker/docker-compose.yml` (mounts `../data:/app/data`, binds `127.0.0.1:5000:5000`, runs `python -m app --live` with `/health` healthcheck).

## Platform Requirements

**Development:**
- Windows or Linux with Python 3.12+ and virtual environment (`.venv`).
- `tzdata` installed for `Asia/Kolkata` timezone resolution on Windows.
- Optional MinGW `g++` (`C:\MinGW\bin\g++.exe` detected) if compiling `cpp/scanner.cpp` to `cpp/scanner.exe`.
- `pytest` installed in `.venv` for running `tests/`.

**Production:**
- Linux VM (Ubuntu/Debian or Oracle Linux/RHEL) provisioned via `cloud/setup_oracle_vm.sh` and managed by systemd (`cloud/tradng-ai.service`), OR Docker container (`docker/Dockerfile` / `docker/docker-compose.yml`).
- Persistent filesystem storage for `data/` (SQLite WAL files and OHLCV CSV cache) and `logs/` (`logs/trading.log` rotating 10 MB x 5 backups via `app/logger.py`).
- Single-instance OS file lock (`data/engine.lock` via `msvcrt.locking` on Windows / `fcntl.flock` on POSIX in `app/ops/instance_lock.py`).

---

*Stack analysis: 2026-12-06*
