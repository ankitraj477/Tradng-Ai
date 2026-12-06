---
last_mapped_commit: 8ed1340b0f5e0b189676e2feacc7d59423f318d5
last_mapped_at: 2026-12-06
---
</Testing Patterns>
<Codebase Concerns>
**Analysis Date:** 2026-12-06

## Tech Debt

**Flask Development Server Used in Production & Service Units:**
- Issue: Every web entry point (`run.py:62`, `run_dashboard.py:16`, `app/dashboard.py:106`, `app/__main__.py:20`) invokes Flask's built-in single-process Werkzeug development server (`app.run(...)`), and `requirements.txt` contains no production WSGI server (such as `gunicorn` or `waitress`). Both `cloud/tradng-ai.service:9` and `docker/Dockerfile:23` launch this dev server directly.
- Files: `run.py`, `run_dashboard.py`, `app/dashboard.py`, `app/__main__.py`, `cloud/tradng-ai.service`, `docker/Dockerfile`, `requirements.txt`
- Impact: Poor request concurrency under dashboard polling, lack of worker process supervision/graceful reloads, and Werkzeug warnings/instability under reverse proxies or concurrent clients.
- Fix approach: Add `gunicorn` (Linux/Docker) or `waitress` (Windows-compatible) to `requirements.txt`, expose a clean WSGI factory (`app.dashboard:get_app()`), and decouple the trading engine process from the WSGI web workers so multi-worker HTTP serving does not spawn duplicate trading engines.

**Divergent Dual Engine Architectures (`TradingEngine` v1 Multi-Desk vs `engine_v2` / `sleeves`):**
- Issue: Two parallel trading architectures coexist in `app/`: the live multi-desk engine (`app/engine.py`, `app/intraday/`, `app/swing/`, `app/fno/`) and the four-sleeve institutional backtest/paper-forward engine (`app/engine_v2/`, `app/sleeves/`, `config/strategy.json`, `app/strategy_config.py`). They maintain separate config schemas (`config/default.json` vs `config/strategy.json`), separate cost models/fallbacks, separate calendar modules (`app/market_hours.py` + `config/market_holidays.json` vs `app/market_calendar.py` + `config/strategy.json`), and separate lot/expiry rules.
- Files: `app/engine.py`, `app/engine_v2/paper_forward.py`, `app/sleeves/combined_portfolio.py`, `config/default.json`, `config/strategy.json`, `app/market_hours.py`, `app/market_calendar.py`
- Impact: Fixes or regulatory updates applied to `config/strategy.json` (e.g., NIFTY lot size `65` effective `2026-01-01`, Tuesday expiry weekday, 2027 holiday coverage) do not propagate to live desks (`app/fno/index_chain.py` still hardcodes `NIFTY: 25`, `BANKNIFTY: 15`, and Thursday expiry).
- Fix approach: Consolidate `config/default.json` and `config/strategy.json` loaders, route `app/market_hours.py` and `app/fno/index_chain.py` through `MarketCalendar` and `StrategyConfig`, and deprecate or unify duplicate `IntradayExecutionEngine` (`app/intraday/execution.py:7`) vs `PaperExecution` (`app/execution.py`).

**Synthetic / Hardcoded F&O Pricing & Mock API Payloads:**
- Issue: F&O option pricing, Greeks, PCR, and several desk API panels return hardcoded/heuristic constants rather than live NSE option chain data or Black-Scholes valuation:
  - `app/fno/index_chain.py:12-20, 32-43, 95-104` hardcodes `LOT_SIZES = {"NIFTY": 25, "BANKNIFTY": 15}`, hardcodes Thursday expiry (`weekday == 3`) instead of Tuesday, and returns a constant `1.02` from `estimate_pcr()`.
  - `app/fno/iron_condor.py:78, 84` hardcodes `est_credit = 45.0` (NIFTY) and `110.0` (BANKNIFTY) regardless of DTE, strike distance, or IV.
  - `app/fno/option_buying.py:84-95` estimates option premiums via a linear ATR heuristic clamped to `[45, 90]` (NIFTY) and `[85, 175]` (BANKNIFTY).
  - `app/fno/position_manager.py:162-242, 318-347` marks open spreads and long options using algebraic decay/delta approximations rather than real option ticks.
  - `app/api/fno.py:57-83` returns hardcoded mock `active_spreads` (`"24500 CE (Buy @ 142.50)"`) and static `greeks` (`"net_delta": "+0.28"`).
  - `app/api/swing.py:70-76, 108-116` returns a static 4-stock `candidates` list (`BEL.NS`, `HAL.NS`, `TRENT.NS`, `DIXON.NS`), and `app/api/intraday.py:82-86` returns a static `strategy_radar`.
- Files: `app/fno/index_chain.py`, `app/fno/iron_condor.py`, `app/fno/option_buying.py`, `app/fno/position_manager.py`, `app/api/fno.py`, `app/api/swing.py`, `app/api/intraday.py`
- Impact: Paper F&O P&L, margin, and dashboard Greeks/spread cards do not reflect actual market option chain pricing, skew, or NSE lot/expiry schedules.
- Fix approach: Integrate live option chain feeds (broker API or NSE option chain endpoint with caching) or Black-Scholes IV pricing for mark-to-market, wire `app/api/fno.py` and `app/api/swing.py` to live DB/scanner state, and read lot sizes/expiry weekdays from `config/strategy.json`.

**Unused / Disconnected Broker Adapters & Incomplete SmartAPI Payload:**
- Issue: `app/broker/factory.py`, `app/broker/zerodha.py`, `app/broker/angel.py`, and `app/broker/shoonya.py` implement broker gateways, but none of the execution classes (`app/execution.py`, `app/intraday/execution.py`, `app/swing/execution.py`, `app/fno/execution.py`) invoke `get_broker_adapter()`. In addition, `app/broker/angel.py:155` sets `"symboltoken": ""` (empty string) in `placeOrder`, and optional broker SDKs (`kiteconnect`, `smartapi-python`, `pyotp`) are absent from `requirements.txt`.
- Files: `app/broker/factory.py`, `app/broker/zerodha.py`, `app/broker/angel.py`, `app/broker/shoonya.py`, `requirements.txt`
- Impact: Switching from paper mode to a live broker is non-functional without wiring an execution adapter and resolving Angel One instrument symbol tokens.
- Fix approach: Route order submission through `AbstractBrokerAdapter` in execution modules when `paper_only` is disabled, implement Angel One scrip master symbol-token lookup, and document optional broker extras separately.

**Unwired Health Check & Unused Isolated Worker:**
- Issue: `CentralKillSwitch.check_health()` (`app/ops/kill_switch.py:67-99`) is never called by `TradingEngine.cycle()` (`app/engine.py`), and lines `88-90` read `last_batch_stats.get("timestamp")` which `YFinanceProvider._empty_batch_stats()` (`app/data/yfinance_provider.py:106-123`) never populates. Similarly, `IsolatedProtectionWorker` (`app/ops/protection_worker.py`) is only used in tests, not in `run.py` or `app/engine.py`.
- Files: `app/ops/kill_switch.py`, `app/data/yfinance_provider.py`, `app/ops/protection_worker.py`, `app/engine.py`
- Impact: Automated staleness/DB-latency kill-switch trips do not trigger in the live `TradingEngine` loop.
- Fix approach: Add a `timestamp` epoch field to `YFinanceProvider._empty_batch_stats()` and invoke `self.kill_switch.check_health()` periodically from a dedicated watchdog or main cycle.

**Configuration & Standalone Runner Inconsistencies:**
- Issue:
  - `run_fno_standalone()` (`app/fno/runner.py:276-289`), `run_intraday_standalone()` (`app/intraday/runner.py:198-211`), `run_swing_standalone()` (`app/swing/runner.py:207-220`), and `_load_runtime()` (`app/dashboard.py:74-87`) read `config/default.json` directly instead of calling `app/config.py:load_config()`, bypassing `.env` and environment variable overrides (`STARTING_CAPITAL`, `DATABASE_PATH`, `LIVE_DATA`, etc.).
  - Standalone runners hardcode `DemoProvider` (`MockProvider`) and bypass `SingleInstanceLock`.
  - `app/swing/position_manager.py:78` looks up `cfg["swing"]["max_holding_days"]`, whereas `config/default.json:84` defines `"max_hold_days": 20`.
  - `app/__main__.py` (used by `docker/Dockerfile:23`) skips `SingleInstanceLock` and does not apply the `desks` / `trailing_stop_atr` overrides that `run.py:45-52` applies.
- Files: `app/config.py`, `app/dashboard.py`, `app/fno/runner.py`, `app/intraday/runner.py`, `app/swing/runner.py`, `app/swing/position_manager.py`, `config/default.json`, `run.py`, `app/__main__.py`
- Impact: Running via `docker/Dockerfile` (`python -m app`), `run_dashboard.py`, or standalone desk scripts yields different config values, DB paths, and locking behavior than `run.py`.
- Fix approach: Centralize config loading via `load_config()`, unify `run.py` and `app/__main__.py`, align `max_hold_days` vs `max_holding_days`, and acquire `SingleInstanceLock` (or explicit `--live` flag) in standalone desk runners.

## Known Bugs

**Timezone Boundary Mismatch in `DB.realized_pnl_today()`:**
- Symptoms: Realized P&L for trades closed between 00:00 IST and 05:30 IST (or late UTC evening vs IST date) is misattributed to the wrong day.
- Files: `app/db.py:217-224` vs `app/db.py:395-412`
- Trigger: `realized_pnl_today()` compares `now_ist_date()` against `substr(created_at, 1, 10)` where `created_at` is stored in UTC (`now()` uses `timezone.utc`), unlike `trades_today()` which correctly shifts `datetime(created_at, '+330 minutes')`.
- Workaround: Use `trades_today()` summation instead of `realized_pnl_today()`.

**Dashboard Frontend Chart & F&O KPI Field Mismatches:**
- Symptoms: Overview equity curve chart remains empty; F&O tab Net Delta always displays `+0.00`, Net Theta prepends `+` even when negative, and PCR always falls back to `1.15`.
- Files: `web/static/js/modules/overview.js:247`, `app/api/overview.py:280, 286`, `web/static/js/modules/fno.js:16, 54, 57, 72`
- Trigger: `overview.js:247` reads `data.equity_history` while `/api/state` returns `equity_curve` (`app/api/overview.py:286`); `fno.js:57` reads `data.nifty_pcr` while `/api/state` returns `fno_pcr` (`app/api/overview.py:280`); `fno.js:16` never updates `netDelta`.
- Workaround: None in UI; data exists under the alternate JSON keys.

**Desk Blueprint `total_capital` / `allocated_capital` Miscalculation:**
- Symptoms: `/api/desks/fno/state`, `/api/desks/intraday/state`, and `/api/desks/swing/state` report different `allocated_capital` than `/api/state` whenever multiple desks hold positions or short/F&O spreads are open.
- Files: `app/api/fno.py:51, 55`, `app/api/intraday.py:55`, `app/api/swing.py:60`
- Trigger: Each desk endpoint computes `total_capital = cash + sum(p.get("market_value", 0) for p in all_positions)` before `market_value` is populated on non-desk positions, and ignores `short_unrealized` and F&O `fno_margin` (`portfolio_metrics()` in `app/accounting.py:22-50`).
- Workaround: Read portfolio equity from `/api/state` (`overview.py`).

**`DB` Position Update Methods Ignore `sleeve` Composite Key:**
- Symptoms: Updating price, ATR, stop-loss, or target for a symbol present in multiple sleeves overwrites all sleeves' rows for that symbol.
- Files: `app/db.py:167-216, 300-305`, `app/execution.py:120, 134, 162`, `app/swing/position_manager.py:50`
- Trigger: `DB.migrate()` creates `UNIQUE INDEX idx_positions_sleeve_symbol ON positions(sleeve, symbol)`, but `update_position_atr`, `update_current_price`, `update_stop`, `update_target`, `update_stop_and_target`, `update_position_stops`, and `PaperExecution.close` filter solely by `WHERE symbol=?`.
- Workaround: `IntradayDeskRunner`, `SwingDeskRunner`, and `PaperExecution` check for existing symbols across all sleeves before entry, though without transactional locking.

**Holiday Calendar Drift & Missing 2027 Coverage in Live Calendar:**
- Symptoms: Live market-hours checks (`app/market_hours.py`) and F&O/strategy calendars disagree on 2026 holiday dates and lack 2027 coverage.
- Files: `config/market_holidays.json`, `config/strategy.json:54-116`, `app/market_hours.py:63-77`
- Trigger: `config/market_holidays.json` lists `"2026-05-28": "Bakri Id"` and `"2026-11-10": "Diwali (Bali Pratipada)"`, whereas `config/strategy.json` lists `"2026-05-27"` and `"2026-11-09"`. Moreover, `config/market_holidays.json` has zero entries for 2027, causing `validate_calendar_coverage()` warnings starting `2027-01-01`.
- Workaround: Manually update `config/market_holidays.json` before 2027.

**Failing Time-Dependent Unit Test & Pytest Collection Error in `scripts/`:**
- Symptoms:
  - Running `python -m pytest` without a path argument fails during collection on `scripts/test_alloc_api.py:7`, which performs a live `requests.post("http://127.0.0.1:5000/api/capital-allocation")` at module import time.
  - Running `.venv/Scripts/python.exe -m pytest tests -q` fails `tests/test_intraday_stop_breathing_room.py::test_intraday_stop_breathing_room_enforcement` (1 failed, 268 passed) outside NSE market hours because `IntradayDeskRunner.run_cycle()` defaults `enforce_market_hours` to `True` (`app/intraday/runner.py:41`) and the test omits `"execution": {"enforce_market_hours": False}`.
- Files: `scripts/test_alloc_api.py`, `tests/test_intraday_stop_breathing_room.py`, `app/intraday/runner.py`
- Trigger: Running bare `pytest` or running `pytest tests` outside 09:15–15:30 IST Mon–Fri.
- Workaround: Run `.venv/Scripts/python.exe -m pytest tests` during market hours or pass `testpaths = tests` in a `pytest.ini`.

**Cross-Process Health / Heartbeat Desync in Split Dashboard Mode:**
- Symptoms: When running `run_dashboard.py` alongside `run.py` or standalone runners, `/health` (`app/api/overview.py:83-108`) reports `last_cycle_at: null`, `exceptions: {scanner: 0, news: 0, protection: 0}`, and `data_ok: True` regardless of engine state.
- Files: `app/db.py:39-42, 367-381`, `app/api/overview.py:85-106`, `run_dashboard.py`
- Trigger: `_last_cycle_at`, `_data_ok`, and `_exception_counts` are stored as Python instance attributes on `DB`, not persisted in SQLite.
- Workaround: Run the unified `run.py` single-process launcher rather than `run_dashboard.py`.

## Security Considerations

**Committed Default Token & Precedence Inversion (`config/default.json`, `app/api/auth.py`, `app/static/js/app.js`):**
- Risk: A static default API/control token is committed in `config/default.json:97-100` (`"fail_closed": true`) and embedded in plaintext client JavaScript (`web/static/js/app.js:126`). Worse, `app/api/auth.py:15-18` evaluates `cfg.get("dashboard", {}).get("token") or os.environ.get("TRADING_AI_DASHBOARD_TOKEN", "")`, so the committed token in `config/default.json` overrides `TRADING_AI_DASHBOARD_TOKEN` even when an operator sets a strong secret in `.env` or environment variables.
- Files: `config/default.json`, `app/api/auth.py`, `app/config.py`, `app/dashboard.py`, `web/static/js/app.js`
- Current mitigation: `hmac.compare_digest` prevents timing side-channels (`app/api/auth.py:36`); `docker/docker-compose.yml:8` binds host port to `127.0.0.1:5000`.
- Recommendations: Remove the hardcoded token from `config/default.json` and `web/static/js/app.js`, make `TRADING_AI_DASHBOARD_TOKEN` take precedence over `config/default.json` in `app/api/auth.py` and `app/config.py`, and prompt the operator for a token in the UI instead of shipping a fallback literal.

**Unauthenticated Read & Log Endpoints Exposed on `0.0.0.0`:**
- Risk: `run.py:62` and `cloud/tradng-ai.service:13` bind Flask to `0.0.0.0:5000`. While `POST` control routes check `is_authorized()`, all `GET` endpoints—including `/api/state`, `/api/account`, `/api/positions`, `/api/orders`, `/api/trades`, `/api/logs` (up to 500 log lines), `/api/kill-switch`, and `/api/capital-allocation`—have no authentication check.
- Files: `app/api/overview.py`, `app/api/ops.py`, `app/api/intraday.py`, `app/api/swing.py`, `app/api/fno.py`, `run.py`, `cloud/tradng-ai.service`
- Current mitigation: None on `GET` endpoints; relies on network firewall or `docker-compose.yml` loopback binding (`127.0.0.1:5000`).
- Recommendations: Gate sensitive `GET` routes (`/api/logs`, `/api/state`, `/api/orders`, `/api/account`) behind `is_authorized()` or bind `run.py` / `cloud/tradng-ai.service` to `127.0.0.1` behind an authenticated TLS reverse proxy.

**Token Accepted in URL Query String & Stored in Non-HttpOnly Cookie / `localStorage`:**
- Risk: `app/api/auth.py:28` accepts `?token=...` query parameters, and `web/static/js/app.js:118-122` persists URL tokens into `localStorage` and `document.cookie` (non-`HttpOnly`, missing `Secure` flag). Query-string tokens leak into browser history, proxy access logs, and `Referer` headers.
- Files: `app/api/auth.py`, `web/static/js/app.js`
- Current mitigation: `SameSite=Strict` on cookie and `Referrer-Policy: strict-origin-when-cross-origin` header (`app/dashboard.py:57`).
- Recommendations: Deprecate `?token=` query authentication and switch to a login form posting to a session endpoint that issues an `HttpOnly; SameSite=Strict; Secure` cookie.

**Weak CSP & Unescaped `innerHTML` Rendering:**
- Risk: `app/dashboard.py:58-60` sets a Content Security Policy allowing `'unsafe-inline' 'unsafe-eval'` and third-party CDNs without Subresource Integrity (SRI) hashes (`web/templates/base.html:18`). Meanwhile, `web/static/js/modules/overview.js:286-347` and `web/static/js/modules/fno.js:108` build DOM nodes using `innerHTML` with raw backend strings (`exit_reason`, `strategy`, `symbol`).
- Files: `app/dashboard.py`, `web/templates/base.html`, `web/static/js/modules/overview.js`, `web/static/js/modules/fno.js`
- Current mitigation: None for `innerHTML`; CSP allows inline scripts and eval.
- Recommendations: Replace `innerHTML` string interpolation with `textContent` / DOM creation helpers, add SRI `integrity` attributes to CDN scripts (or vendor `Chart.js` locally in `web/static/`), and tighten CSP to remove `'unsafe-inline'` and `'unsafe-eval'`.

**Private Key Artifact Present in Repository Root:**
- Risk: A private key file (`ssh-key-2026-09-15.key`) resides directly in the project root directory. Although `*.key` is listed in `.gitignore:11`, `.dockerignore:9`, and `docker/.dockerignore:2`, storing SSH private keys inside the source workspace risks accidental inclusion in manual tarballs (`deploy.tar.gz`), backups, or IDE syncs.
- Files: `.gitignore`, `.dockerignore`, `docker/.dockerignore` (key file in workspace root)
- Current mitigation: Excluded by `.gitignore` and `.dockerignore`.
- Recommendations: Move deployment SSH keys out of the repository working tree into `~/.ssh/` with restrictive OS file permissions.

## Performance Bottlenecks

**Sequential 500-Symbol `yfinance` Downloads Holding Global `_download_lock`:**
- Problem: Every 1-minute cycle (`config/default.json:52`), `TradingEngine.cycle()` calls `Scanner.scan()`, which calls `YFinanceProvider.history_many(provider.symbols())` across ~500 symbols in 10 sequential 50-symbol chunks (`app/data/yfinance_provider.py:627-644`) while holding `self._download_lock` (`threading.RLock()`). Each cycle writes ~500 CSV cache files (`app/data/cache.py:17-20`) and updates `data/dataset_manifest.json`.
- Files: `app/data/yfinance_provider.py`, `app/scanner.py`, `app/data/cache.py`, `app/engine.py`
- Cause: Single synchronous `RLock` wraps both multi-chunk batch downloads (`_download_many_chunk`) and single-symbol quote/history fetches (`_download`), and `yfinance` rate limits/timeouts on 500 NSE tickers serialize behind that lock.
- Improvement path: Decouple quote lookups for held positions from the full-universe scanner lock, scan a rotating/liquid tier subset (e.g., NIFTY 100/200) more frequently while refreshing the full 500-symbol universe less often, and migrate disk cache from 500 individual CSVs to SQLite or Parquet.

**Aggressive 2-Second Dashboard Polling Without Caching or Push:**
- Problem: `web/static/js/app.js:13` polls `GET /api/state` every 2000ms without aborting slow/in-flight requests. Every poll queries SQLite across `account`, `positions`, `trades` (x4), `orders`, `pending_orders`, `decisions`, `market_state`, `equity_curve` (up to 2,000 rows), and `NewsArchive` (`news_archive.db`) (`app/api/overview.py:111-290`).
- Files: `web/static/js/app.js`, `app/api/overview.py`
- Cause: Full-state JSON serialization every 2 seconds instead of incremental updates or SSE/WebSockets.
- Improvement path: Guard `fetchState()` with an `AbortController` / in-flight mutex, move heavy read-mostly sections (`equity_curve`, `news`, historical `trades`) to lower-frequency or on-demand endpoints, or implement Server-Sent Events (SSE).

**Synchronous RSS Feed Scraping Inside Cycle Path:**
- Problem: `NewsProvider.recent()` (`app/news.py:46-114`) synchronously fetches 5 external RSS feeds with 5-second timeouts (up to 25 seconds blocking) during off-market cycles (`app/engine.py:606`) and `MarketIntelligence`.
- Files: `app/news.py`, `app/engine.py`
- Cause: Sequential `urllib.request.urlopen` calls on the main engine loop thread.
- Improvement path: Move RSS fetching to a background timer thread with cached TTL so market-cycle execution never stalls on external news portals.

## Fragile Areas

**Multi-Thread SQLite Write Contention & Unprotected Concurrent Position Management:**
- Files: `app/db.py`, `app/engine.py`, `app/fno/runner.py`, `app/execution.py`, `app/intraday/execution.py`, `app/swing/execution.py`, `app/fno/execution.py`
- Why fragile:
  - Up to 4 concurrent loops read/write `data/trader.db` simultaneously in `run.py`: `TradingEngine.run_forever()` main loop (`app/engine.py:1087`), `FastEquityMonitor` thread every 3s (`app/engine.py:1054-1074`), `FnoFastMonitor` thread every 2s (`app/fno/runner.py:49-76`), and Flask request handlers (`app/dashboard.py`).
  - `FastEquityMonitor` (`app/engine.py:1067-1071`) and `TradingEngine.run_forever()` protection loop (`app/engine.py:1150-1156`) BOTH invoke `self.positions.manage()` and `self.swing_desk.position_manager.manage()` concurrently without a mutex, risking duplicate stop-loss/close attempts on the same symbol.
  - `DB.execute_with_retry()` (`app/db.py:57-67`) is only called by `DB.log()`, leaving all position/order/account/trade writes exposed to `sqlite3.OperationalError: database is locked` under contention spikes, and duplicate-symbol checks (`any(p["symbol"] == sym ...)`) occur outside the SQLite write transaction (TOCTOU race).
- Safe modification: Wrap all multi-statement SQLite write transactions (`with self.conn() as c:`) in a process-wide `threading.RLock` + `execute_with_retry`, move duplicate-symbol checks inside `BEGIN IMMEDIATE` transactions, and remove the redundant `positions.manage()` / `swing_desk.position_manager.manage()` calls from either `FastEquityMonitor` or `run_forever()`.
- Test coverage: `tests/test_v71_hardening.py` tests basic concurrency, but there is no stress test simulating simultaneous `FastEquityMonitor`, `FnoFastMonitor`, and `TradingEngine.cycle()` execution against a single file-backed SQLite DB.

**Yahoo Finance Data Fragility & Static Unfiltered Universe (`data/nifty500.csv`):**
- Files: `data/nifty500.csv`, `app/universe.py`, `app/data/yfinance_provider.py`, `app/engine.py`
- Why fragile:
  - `data/nifty500.csv` is a static list containing symbols that can be delisted, suspended, renamed, or sparsely traded on Yahoo Finance (e.g., `HEG.NS`, `ICICIPRULIFE.NS` are present in `data/nifty500.csv` alongside 500+ tickers; `yfinance` returns empty frames, 404/delisted errors, or HTTP 429 rate-limit blocks when polled every 60 seconds).
  - `TradingEngine.cycle()` enforces `min_fresh_data_coverage_pct = 0.70` (`app/engine.py:460-482`) across all ~500 symbols; if Yahoo Finance throttles or >30% of the static CSV fails/stales, the core engine's `FRESH-DATA COVERAGE GATE` halts new core entries (`app/engine.py:829-840`), while `IntradayDeskRunner` and `SwingDeskRunner` run *before* that gate (`app/engine.py:738-758`) and ignore `last_batch_stats` completely.
  - `YFinanceProvider.history()` (`app/data/yfinance_provider.py:367-368`) checks `effective_max_age = 345600` (4 days) for daily data, but its cache fallback (`app/data/yfinance_provider.py:407-416`) always uses `self.max_age_seconds` (420s), rejecting valid daily cached data during transient `yfinance` outages.
  - `MarketDataStore` / `PointInTimeUniverse` (`app/universe_pit.py`) exists for survivorship-bias-free research, whereas live trading relies solely on `data/nifty500.csv`.
- Safe modification: Maintain an active/delisted symbol health blocklist, validate `data/nifty500.csv` periodically against NSE constituent feeds, and add exponential backoff/circuit-breaker on Yahoo Finance HTTP 429 responses.
- Test coverage: `tests/test_live_data.py` mocks `yfinance` responses; real Yahoo Finance rate-limiting and partial-delisting scenarios are not exercised in automated tests.

**F&O Margin & Accounting Coupling Across Desks:**
- Files: `app/fno/execution.py`, `app/accounting.py`, `app/execution.py`, `app/intraday/execution.py`
- Why fragile: `FNOExecution.open_spread()` (`app/fno/execution.py:82-106`) deducts `margin_req` directly from `account.cash` while also computing `reserved` from `side == 'SHORT'`, and `PaperExecution.close()` / `SwingExecution.close()` delete `WHERE symbol=?` without checking `product_type` or `sleeve`. `SwingExecution.buy()` (`app/swing/execution.py:108`) inserts unrounded `proposal.get("stop_loss")` and `proposal.get("target")` rather than the tick-rounded `sl` and `tp` computed on lines 51–52.
- Safe modification: Unify margin accounting and position CRUD helpers in `DB` keyed by `(sleeve, symbol)` and always persist tick-rounded `sl`/`tp`.
- Test coverage: `tests/test_audit_comprehensive_fixes.py` covers isolated F&O and intraday accounting, but cross-desk concurrent trades on the same underlying symbol are untested.

**Silent Exception Swallowing in Protection & DB Logging Loops:**
- Files: `app/engine.py:1072-1073`, `app/db.py:131-132, 141-142`, `app/fno/runner.py:71-75`, `app/ops/kill_switch.py:43-45`
- Why fragile: `_fast_equity_loop()` (`app/engine.py:1072`) has a bare `except Exception: pass` with zero logging or `count_exception("protection")` tracking; `DB.log()` silently drops SQLite write failures.
- Safe modification: Log protection-loop errors with rate limiting and increment `self.db.count_exception("protection")`.

## Scaling Limits

**Single-Node SQLite & Single-Instance Process Lock:**
- Current capacity: Single host running `run.py` with one SQLite database (`data/trader.db`) and local CSV cache (`data/cache/`).
- Limit: `SingleInstanceLock` (`app/ops/instance_lock.py`) restricts execution to one engine process; SQLite single-writer locking and sequential `yfinance` 500-ticker polling saturate around a single 500-symbol universe on a 60s cadence.
- Scaling path: Migrate persistence to PostgreSQL/TimescaleDB for multi-worker concurrency, replace `yfinance` polling with a WebSocket broker feed (Kite Ticker / SmartAPI WebSocket), and separate market-data ingestion from strategy workers via Redis/message queues.

**Fixed `data/` History Retention & Unbounded `orders` / `trades` / `news_archive` Growth:**
- Current capacity: `events` is capped at `2000` rows (`app/db.py:118`), `stop_updates` at `5000` (`app/db.py:175`), and `equity_curve` at `2000` (`app/db.py:338`), but `trades`, `orders`, `decisions`, `bracket_orders`, and `news_archive` (`app/news_archive.py`) have no retention pruning.
- Limit: Long-running 24/7 deployments accumulate unbounded `orders`, `decisions`, and `news_archive.db` rows, slowing `/api/state` and `DB` queries.
- Scaling path: Add indexed pagination/archival on `decisions`, `orders`, and `news_archive`, and avoid returning full `equity_curve` (2,000 points) on every 2-second `/api/state` poll.

## Dependencies at Risk

**`yfinance==0.2.65` (Unofficial Yahoo Finance Scraper):**
- Risk: Yahoo Finance is an unofficial, rate-limited public endpoint prone to breaking schema changes (e.g., MultiIndex column flips handled in `app/data/yfinance_provider.py:165-190`), HTTP 429 throttling, and missing/delayed NSE intraday bars.
- Impact: Total halt of live market context (`DATA KILL SWITCH`) and scanner (`FRESH-DATA COVERAGE GATE`) during market hours.
- Migration plan: Implement a `MarketDataProvider` backed by a licensed Indian broker data feed (Zerodha Kite Connect historical/WebSocket API or Angel One SmartAPI market data).

**Pinned `Flask==3.1.2` Without WSGI Server & Unlisted Optional Dependencies:**
- Risk: `requirements.txt` pins only 8 runtime packages and omits a production WSGI server (`gunicorn`/`waitress`) as well as `pytest` (testing) and broker SDKs (`kiteconnect`, `smartapi-python`, `pyotp`).
- Impact: Fresh environment installs from `requirements.txt` cannot run the test suite (`python -m pytest` fails with `No module named pytest` outside `.venv`) or serve behind a multi-worker WSGI server.
- Migration plan: Add `requirements-dev.txt` (or `pyproject.toml` optional extras) for `pytest` and broker SDKs, and include `gunicorn` / `waitress` in `requirements.txt`.

## Missing Critical Features

**Live Broker Execution Integration & Order Reconciliation:**
- Problem: Despite `app/broker/` adapters (`zerodha.py`, `angel.py`, `shoonya.py`), `TradingEngine` and the 3 desk runners are paper-only (`PaperExecution`, `IntradayExecution`, `SwingExecution`, `FNOExecution`) with no order-status reconciliation loop against broker order books or position sync.
- Blocks: Transitioning any desk from paper simulation to live capital execution.

**Live NSE Option Chain / Greeks Feed:**
- Problem: No real option chain fetcher exists for strike premiums, bid-ask spreads, OI-based PCR, or implied volatility (`app/fno/index_chain.py`, `app/fno/iron_condor.py`, `app/fno/option_buying.py`).
- Blocks: Accurate F&O spread pricing, slippage modeling, and real-time option risk/Greeks tracking.

**Automated Pre-Trade & Live-Data Alerting Sink:**
- Problem: `app/ops/alerts.py` implements `AlertManager` with only `MemoryAlertSink`; no email, Slack, or Telegram `AlertSink` is wired to `TradingEngine`, `CentralKillSwitch`, or `IntradayPositionManager` quote-outage detection.
- Blocks: Out-of-band operator notification during unattended cloud runs (`cloud/tradng-ai.service`).

## Test Coverage Gaps

**Wall-Clock Dependent Test & Missing `pytest` Configuration:**
- What's not tested: Deterministic time mocking in `tests/test_intraday_stop_breathing_room.py`, and clean `pytest` root execution isolation from `scripts/test_*.py`.
- Files: `tests/test_intraday_stop_breathing_room.py`, `scripts/test_alloc_api.py`, `scripts/test_profit_trades.py`
- Risk: CI or developer `pytest` runs fail outside NSE hours (`09:15–15:30 IST`) or crash during collection on `scripts/`.
- Priority: High

**Multi-Thread SQLite Contention & Lock-Convoy Stress Tests:**
- What's not tested: Concurrent execution of `TradingEngine.cycle()`, `_fast_equity_loop`, `FnoDeskRunner._fast_loop`, and Flask `/api/*` requests against a real file-backed SQLite database.
- Files: `app/db.py`, `app/engine.py`, `app/fno/runner.py`
- Risk: `sqlite3.OperationalError: database is locked`, duplicate position closes, or TOCTOU duplicate-entry races go undetected until live market hours.
- Priority: High

**Live `YFinanceProvider` Network Failure, Rate-Limit & Multi-Symbol Contamination Edge Cases:**
- What's not tested: Real HTTP 429 rate-limit backoff, delisted symbol handling in `data/nifty500.csv`, and `_download_lock` starvation under slow batch downloads.
- Files: `app/data/yfinance_provider.py`, `tests/test_live_data.py`
- Risk: Fast stop-loss monitors stall behind 500-symbol scanner downloads during market volatility.
- Priority: High

**Frontend Dashboard End-to-End & Security Regression Tests:**
- What's not tested: Automated UI/API verification of `web/static/js/` modules (`overview.js`, `fno.js`, `app.js`) against actual `/api/state` payloads (which currently misses the `equity_curve` vs `equity_history` and `fno_pcr` vs `nifty_pcr` mismatches) and authentication enforcement on `GET` endpoints.
- Files: `web/static/js/app.js`, `web/static/js/modules/overview.js`, `web/static/js/modules/fno.js`, `app/api/overview.py`
- Risk: Silent UI regressions (blank charts, stale fallback numbers) and accidental secret/token exposure in client JS.
- Priority: Medium

---

*Concerns audit: 2026-12-06*
