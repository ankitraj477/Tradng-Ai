---
last_mapped_commit: 8ed1340b0f5e0b189676e2feacc7d59423f318d5
last_mapped_at: 2026-12-06
---
# External Integrations

**Analysis Date:** 2026-12-06

## APIs & External Services

**Market Data Providers:**
- **Yahoo Finance (`yfinance`)** - Primary live market data source for NSE equities (`<SYMBOL>.NS`), Indian indices (`^NSEI`, `^NSEBANK`, `^BSESN`, `^INDIAVIX`), and global benchmarks (`^GSPC`, `^IXIC`, `^N225`, `^HSI`).
  - Implementation: `app/data/yfinance_provider.py` (`YFinanceProvider`) and `app/data/nifty500_provider.py` (`Nifty500Provider`), orchestrated by `app/global_markets.py` and `app/fno/index_chain.py`.
  - Behavior: Uses `yf.download(..., auto_adjust=False, progress=False, threads=False)` under an `RLock` with retry/backoff (`retries=2`) and 50-symbol batch chunking (`download_many`). Enforces freshness (`live_data_max_age_seconds: 420` for intraday 5m bars, `345600` for daily+ bars) and minimum coverage (`min_fresh_data_coverage_pct: 0.70`); falls back to `data/cache/*.csv` only if cached bars pass `validate_history` freshness checks. `IndexChainManager` (`app/fno/index_chain.py`) applies a 5-second spot cache and falls back from `quote()` to `history(period="2d", interval="5m")`.
  - Auth: None (public Yahoo Finance endpoints).
- **NSE Constituent Universe CSV (Offline Import)** - Universe list normalized from NSE's official NIFTY 500 CSV (`data/ind_nifty500list.csv` -> `data/nifty500.csv`) via `scripts/update_universe.py`, appending `.NS` suffixes for Yahoo Finance resolution. No direct runtime HTTP calls to `nseindia.com` are made.
- **Demo / Synthetic Provider (`DemoProvider`)** - Default offline data source (`app/data/demo_provider.py`) when `LIVE_DATA=false` and `--live` is omitted; generates deterministic OHLCV data for 14 symbols with refreshed UTC timestamps.

**Broker Execution Adapters (`app/broker/`):**
- **Paper Simulator (`PaperBrokerAdapter`)** - Default and enforced execution adapter (`app/broker/paper.py`, selected by `app/broker/factory.py` whenever `runtime.paper_only` is true or `BROKER_TYPE=paper`). Validates 5-paise tick rounding and microstructure rules (`app/exchange_rules.py`) and persists simulated fills in SQLite (`orders` table).
- **Shoonya / Finvasia (`ShoonyaBrokerAdapter`)** - Optional zero-brokerage live adapter (`app/broker/shoonya.py`) connecting to `https://api.shoonya.com/NorenWSText/` and `wss://api.shoonya.com/NorenWSTextWS/`.
  - SDK/Client: `NorenRestApiPy` + `pyotp` (optional dynamic imports; falls back to `PaperBrokerAdapter` if missing or login fails).
  - Auth env vars: `SHOONYA_USER_ID`, `SHOONYA_PASSWORD`, `SHOONYA_TOTP_KEY`, `SHOONYA_VENDOR_CODE`, `SHOONYA_API_SECRET`.
- **Zerodha Kite Connect (`ZerodhaKiteAdapter`)** - Optional live adapter (`app/broker/zerodha.py`).
  - SDK/Client: `kiteconnect` (optional dynamic import).
  - Auth env vars: `ZERODHA_API_KEY`, `ZERODHA_ACCESS_TOKEN`.
- **Angel One SmartAPI (`AngelSmartApiAdapter`)** - Optional live adapter (`app/broker/angel.py`).
  - SDK/Client: `smartapi-python` (`SmartConnect`) + `pyotp` (optional dynamic import).
  - Auth env vars: `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PASSWORD`, `ANGEL_TOTP_KEY`.
- Note: `TradingEngine` (`app/engine.py`) and `cloud/DEPLOYMENT.md` treat runtime execution as paper-only (`paper_only: True` reported by `/health`), so live broker adapters require explicit `BROKER_TYPE` and disabling `paper_only` to activate.

**News RSS Feeds (`app/news.py`):**
- Fetches Indian and global financial headlines over HTTPS via `urllib.request.urlopen(..., timeout=5)` and parses entries with `feedparser` (`NewsProvider.FEEDS`):
  - Google News Finance (`https://news.google.com/rss/search?q=Indian%20stock%20market&hl=en-IN&gl=IN&ceid=IN:en`)
  - Economic Times Markets (`https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms`)
  - Moneycontrol Top News (`https://www.moneycontrol.com/rss/MCtopnews.xml`, uses `curl/7.81.0` User-Agent to bypass Cloudflare 403 blocks)
  - Livemint Markets (`https://www.livemint.com/rss/markets`)
  - Global Markets Overview (`https://news.google.com/rss/search?q=global+markets+OR+wall+street+OR+asia+markets&hl=en-IN&gl=IN&ceid=IN:en`)
- Matches titles against NIFTY 500 symbols/company names (`app/symbol_resolver.py`), classifies event type/sentiment/materiality (`app/event_classifier.py`), and persists deduplicated items in `data/news_archive.db`.

**Frontend External CDNs (`web/templates/base.html`):**
- `https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js` (Chart.js canvas library)
- `https://fonts.googleapis.com` / `https://fonts.gstatic.com` (`Inter` and `JetBrains Mono` fonts)
- Permitted explicitly in the Flask `Content-Security-Policy` header in `app/dashboard.py`.

## Data Storage

**Databases (SQLite 3 in WAL mode):**
- **Primary Trading Ledger (`data/trader.db`)** - Configured via `DATABASE_PATH` (`app/config.py`), managed by `app/db.py` (`DB` class with `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=30000`, `PRAGMA synchronous=NORMAL`, thread-local connections, and exponential-backoff retry on `OperationalError`).
  - Core tables (`app/schema.py` & `app/db.py` migrations): `account`, `positions` (composite PK `(sleeve, symbol)`), `trades`, `decisions`, `market_state`, `equity_curve`, `stop_updates`, `orders`, `events`, `daily_state`, `system_settings`.
  - Read-only MCP inspection bridge: `scripts/sqlite_mcp.py` exposes `read_query` (SELECT/EXPLAIN/inspection PRAGMA only), `list_tables`, and `describe_table` over `?mode=ro` SQLite URI.
- **News Archive (`data/news_archive.db`)** - Managed by `app/news_archive.py` (`NewsArchive`); stores SHA-256 deduplicated RSS items in `news_archive` table with UTC ISO-8601 timestamps.
- **Dataset Manifest (`data/manifest.db`)** - Managed by `app/data/manifest.py` (`DatasetManifest`); records ingested OHLCV source, symbol, date range, row count, and adjustment flag in `manifest` table.
- **Research Store (`data/research/research.db`)** - Managed by `app/data/store.py` (`MarketDataStore`); stores `daily_bars` (with ADTV20 calculation), `india_vix`, and `corporate_actions` tables for systematic backtesting.

**File Storage:**
- Local filesystem only:
  - `data/cache/*.csv` - Per-symbol OHLCV CSV cache keyed by `{symbol}_{period}_{interval}.csv` (`app/data/cache.py`).
  - `data/nifty500.csv` & `data/ind_nifty500list.csv` - Constituent universe files.
  - `data/engine.lock` - OS advisory lockfile (`app/ops/instance_lock.py`).
  - `logs/trading.log` - Rotating text logs (`10 MB` x `5` backups, `app/logger.py`).

**Caching:**
- Disk CSV cache (`MarketDataCache` in `app/data/cache.py`) for OHLCV data, gated by `max_age_seconds`.
- In-memory 5-second TTL spot price cache (`IndexChainManager._spot_cache` in `app/fno/index_chain.py`).
- No Redis, Memcached, or external cache service is used.

## Authentication & Identity

**Dashboard & Control-Plane Auth (`app/api/auth.py`):**
- Token-based authorization (`is_authorized()`) using constant-time comparison (`hmac.compare_digest`).
- Token lookup order: `cfg["dashboard"]["token"]` (`config/default.json`) or `TRADING_AI_DASHBOARD_TOKEN` env var.
- Client credential transport: `Authorization: Bearer <token>` header, `X-API-Token` header, `?token=` query parameter, or `tradng_token` cookie (client-side `localStorage` key `tradng_dashboard_token` in `web/static/js/app.js`).
- `dashboard.fail_closed: true` in `config/default.json` rejects mutating POST requests (`401 Unauthorized`) if no configured token is present.

**Protected Mutating Endpoints:**
- `POST /api/auto-trading/toggle` (`app/api/ops.py`)
- `POST /api/kill-switch/flatten` (`app/api/ops.py`)
- `POST /api/kill-switch/reset` (`app/api/ops.py`)
- `POST /api/capital-allocation`, `POST /api/allocation`, `POST /api/capital/allocation` (`app/api/ops.py`, `app/api/overview.py`)

**Unauthenticated Read Endpoints:**
- UI & Health: `GET /`, `GET /health`, `GET /api/health`, `GET /api/status` (`app/api/overview.py`)
- Portfolio & Engine State: `GET /api/state`, `GET /api/orders`, `GET /api/account`, `GET /api/positions`, `GET /api/trades`, `GET /api/equity`, `GET /api/runtime`, `GET /api/learning`, `GET /api/capital-allocation`, `GET /api/allocation`, `GET /api/capital/allocation` (`app/api/overview.py`, `app/api/ops.py`)
- Operational Telemetry: `GET /api/auto-trading`, `GET /api/kill-switch`, `GET /api/logs` (`app/api/ops.py`)
- Desk Blueprints:
  - Intraday (`/api/desks/intraday`): `GET /state`, `GET /positions`, `GET /trades` (`app/api/intraday.py`)
  - Swing (`/api/desks/swing`): `GET /state`, `GET /positions`, `GET /candidates` (`app/api/swing.py`)
  - F&O (`/api/desks/fno`): `GET /state`, `GET /positions`, `GET /chain` (`app/api/fno.py`)
- Frontend updates via 2-second HTTP polling (`setInterval(fetchState, 2000)` in `web/static/js/app.js`); no WebSocket or SSE endpoints are exposed by Flask.

## Monitoring & Observability

**Error Tracking:**
- No external error-tracking SaaS (no Sentry, Datadog, or Rollbar).
- Engine tracks per-subsystem exception counts (`scanner`, `news`, `protection`) and last cycle heartbeat in `DB` (`app/db.py`), surfaced via `GET /health`.

**Logs & Alerts:**
- `app/logger.py`: Rotating file logger (`logs/trading.log`, 10 MB max, 5 backups) + stdout stream formatted in IST (`Asia/Kolkata`), plus SQLite `events` table retention (`max_rows=2000`) via `DB.log()`.
- `app/ops/alerts.py`: `AlertManager` with 900-second per-`(level, category)` throttling; currently ships only `MemoryAlertSink` (in-memory diagnostic list, no Slack/Telegram/email webhook sinks implemented).

## CI/CD & Deployment

**Hosting & Process Management:**
- **Oracle Cloud VM (Ubuntu/Debian or Oracle Linux/RHEL)** - Automated via `cloud/setup_oracle_vm.sh`:
  - Installs Python 3 / 3.12, `venv`, `git`, `curl`, firewall rules (`ufw`/`iptables`/`firewall-cmd` opening TCP `5000`).
  - Creates `.venv` and installs `requirements.txt`.
  - Installs systemd unit `/etc/systemd/system/tradng-ai.service` (matching `cloud/tradng-ai.service`) running `<APP_DIR>/.venv/bin/python run.py --live` with `Restart=always`, `RestartSec=5`, `APP_HOST=0.0.0.0`, `APP_PORT=5000`, `PYTHONUNBUFFERED=1`.
- **Docker / Docker Compose** - `docker/Dockerfile` (`python:3.12-slim`, non-root `trader` user, `HEALTHCHECK` against `http://127.0.0.1:5000/health`) and `docker/docker-compose.yml` (binds `127.0.0.1:5000:5000`, mounts `../data:/app/data`, sets `LIVE_DATA=true`).

**CI Pipeline:**
- None detected (no `.github/workflows/`, `.gitlab-ci.yml`, or Jenkinsfile). Local quality gate via `.githooks/pre-commit` (installable via `scripts/install_hooks.py`).

## Environment Configuration

**Required / Key Env Vars (`.env.example`, `app/config.py`, `app/broker/factory.py`, `app/api/auth.py`):**
- Runtime & DB: `APP_HOST`, `APP_PORT`, `DATABASE_PATH`, `LIVE_DATA`, `REQUIRE_PREFLIGHT`, `LOG_LEVEL`
- Strategy & Risk: `STARTING_CAPITAL`, `TARGET_CAPITAL`, `DECISION_INTERVAL_MINUTES`, `DATA_MAX_AGE_SECONDS`, `LIVE_DATA_MAX_AGE_SECONDS`, `MIN_FRESH_DATA_COVERAGE_PCT`, `MAX_CANDIDATES`, `MAX_POSITION_RISK_PCT`, `EMERGENCY_DRAWDOWN_PCT`, `ALLOW_SHORTS`
- C++ Scanner: `USE_CPP_SCANNER`, `CPP_SCANNER_PATH`
- Auth: `TRADING_AI_DASHBOARD_TOKEN` (overrides `dashboard.token` in `config/default.json`)
- Optional Live Brokers: `BROKER_TYPE`, `ZERODHA_API_KEY`, `ZERODHA_ACCESS_TOKEN`, `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PASSWORD`, `ANGEL_TOTP_KEY`, `SHOONYA_USER_ID`, `SHOONYA_PASSWORD`, `SHOONYA_TOTP_KEY`, `SHOONYA_VENDOR_CODE`, `SHOONYA_API_SECRET`

**Secrets Location:**
- `.env` (gitignored; currently not present in workspace root—only `.env.example` exists) for local overrides, and `config/default.json` (`dashboard.token`).
- An SSH key file (`ssh-key-2026-09-15.key`) is present at the repository root for Oracle VM access (contents not inspected; excluded from version control/documentation).

## Webhooks & Callbacks

**Incoming:**
- None (no external broker or third-party webhooks).

**Outgoing:**
- None (outbound calls are pull-based: `yfinance` market downloads and `urllib.request` RSS feed fetches; no outbound webhook dispatchers).

---

*Integration audit: 2026-12-06*
