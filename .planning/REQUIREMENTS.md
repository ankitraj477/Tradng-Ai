# Requirements: Tradng-Ai

**Defined:** 2026-12-06
**Core Value:** Deliver hardened, positive-expectancy multi-desk paper trading strategies that strictly enforce paper-only operation, zero-lookahead signals, accurate NSE statutory cost/margin accounting, and fail-closed risk and kill-switch protection.

## v1 Requirements

Requirements for v1.0 multi-desk live strategy hardening, production reliability, and technical debt resolution. Every requirement maps to exactly one roadmap phase.

### Security & Access Control

- [ ] **SEC-01**: Remove the hardcoded default dashboard token from `config/default.json` and `web/static/js/app.js`, enforce `TRADING_AI_DASHBOARD_TOKEN` environment variable precedence in `app/api/auth.py` and `app/config.py`, and prompt the operator for a token in the UI when unauthenticated.
- [ ] **SEC-02**: Protect sensitive `GET` endpoints (`/api/state`, `/api/account`, `/api/positions`, `/api/orders`, `/api/trades`, `/api/logs`, `/api/kill-switch`, `/api/capital-allocation`) behind `is_authorized()` or loopback-only binding, and replace `?token=` query-string authentication with a `POST` login endpoint issuing `HttpOnly; SameSite=Strict` cookies.
- [ ] **SEC-03**: Replace raw `innerHTML` DOM construction in `web/static/js/modules/overview.js` and `web/static/js/modules/fno.js` with safe `textContent`/DOM node builders, tighten CSP in `app/dashboard.py` to remove `'unsafe-inline'` and `'unsafe-eval'`, and vendor `Chart.js` locally or enforce SRI `integrity` attributes.
- [ ] **SEC-04**: Move `ssh-key-2026-09-15.key` out of the repository root, add a root `.dockerignore` excluding `deploy.tar.gz`, `data/*.db`, and `*.key`, and ensure no private keys, `deploy.tar.gz`, or database binaries are tracked in git.

### Core Configuration, Calendar & Persistence

- [ ] **CORE-01**: Route all entry points (`run.py`, `app/__main__.py`, `app/dashboard.py`, and standalone desk runners in `app/intraday/runner.py`, `app/swing/runner.py`, `app/fno/runner.py`) through `app/config.py:load_config()`, unify `SingleInstanceLock` and runtime overrides, and resolve the `max_hold_days` vs `max_holding_days` config key mismatch in `app/swing/position_manager.py`.
- [ ] **CORE-02**: Consolidate `app/market_hours.py` and `config/market_holidays.json` with `app/market_calendar.py` and `config/strategy.json` so date-effective rules, 2026 NSE holidays (reconciling May/Nov dates), and 2027 holiday coverage share one validated calendar source.
- [ ] **CORE-03**: Scope all `DB` position queries, updates, and deletes (`update_position_atr`, `update_current_price`, `update_stop`, `update_target`, `update_stop_and_target`, `update_position_stops`, `PaperExecution.close`, `SwingExecution.close`) by `(sleeve, symbol)` / `product_type`, and persist tick-rounded `sl`/`tp` values in `SwingExecution.buy()`.
- [ ] **CORE-04**: Protect all multi-statement SQLite write transactions with a process-wide `threading.RLock`, `DB.execute_with_retry()`, and `BEGIN IMMEDIATE` duplicate-symbol checks, and remove redundant concurrent `positions.manage()` / `swing_desk.position_manager.manage()` calls between `FastEquityMonitor` and `TradingEngine.run_forever()`.
- [ ] **CORE-05**: Fix `DB.realized_pnl_today()` IST date-boundary comparison to match `trades_today()` (`datetime(created_at, '+330 minutes')`), prevent silent account resets in `DB.ensure_account()`, and add retention pruning/pagination for `orders`, `trades`, `decisions`, and `news_archive`.
- [ ] **CORE-06**: Add `pytest.ini` (scoping default test discovery to `tests/`) and `tests/conftest.py` (`sys.path` setup), fix wall-clock dependency in `tests/test_intraday_stop_breathing_room.py`, and add a multi-thread SQLite contention stress test across simultaneous engine/monitor/API writers.

### Market Data, Risk & Kill-Switch Reliability

- [x] **DATA-01**: Decouple held-position quote lookups from the 500-symbol scanner `_download_lock` in `YFinanceProvider`, add exponential backoff/circuit-breaker handling for HTTP 429 throttling, and respect daily `effective_max_age` in cache fallbacks during transient `yfinance` outages.
- [x] **DATA-02**: Maintain an active/delisted symbol health blocklist for `data/nifty500.csv` so dead Yahoo tickers do not false-trip the 70% fresh-data coverage gate, and route `IntradayDeskRunner` and `SwingDeskRunner` through fresh-data staleness validation before entry scanning.
- [x] **DATA-03**: Move synchronous RSS feed fetching in `app/news.py` off the main `TradingEngine.cycle()` thread into a background TTL-cached worker so external feed timeouts never stall trading cycles.
- [x] **DATA-04**: Populate `timestamp` in `YFinanceProvider._empty_batch_stats()`, invoke `CentralKillSwitch.check_health()` in every cycle/watchdog loop, route all order proposals through `RiskManager.approve`, track protection-loop exceptions via `count_exception("protection")`, and wire an out-of-band `AlertSink` (e.g., webhook/Telegram/email) for kill-switch and stale-data alerts.

### Production Runtime & WSGI Serving

- [x] **OPS-01**: Add a production WSGI server (`gunicorn` on Linux/Docker, `waitress` compatible on Windows) to `requirements.txt`, update `cloud/tradng-ai.service` and `docker/Dockerfile` to run WSGI (`app.dashboard:get_app()`), and decouple the `TradingEngine` daemon process from multi-worker HTTP serving so workers never spawn duplicate engines.
- [x] **OPS-02**: Persist engine heartbeat and health telemetry (`last_cycle_at`, `data_ok`, `exception_counts`) in SQLite so `/health` and `/api/health` report accurate state across split dashboard/WSGI processes.
- [x] **OPS-03**: Add automated tests for `YFinanceProvider` rate-limit/lock-isolation behavior, `check_health()` staleness tripping, and SQLite-backed cross-process `/health` reporting.

### F&O Desk Strategy & Pricing Realism

- [x] **FNO-01**: Route `app/fno/index_chain.py` and F&O desk runners through `StrategyConfig` (`config/strategy.json`) and `MarketCalendar` for date-effective contract lots (`NIFTY=65`, `BANKNIFTY=30` monthly only), Tuesday weekly / last-Tuesday monthly expiry with holiday fallback, and updated statutory option-sell STT (`0.15%` effective `2026-04-01`).
- [x] **FNO-02**: Replace hardcoded F&O credits (`45.0`/`110.0`), constant PCR (`1.02`), and linear ATR option-premium heuristics (`app/fno/iron_condor.py`, `app/fno/option_buying.py`, `app/fno/position_manager.py`) with live NSE/broker option-chain snapshot fetching and Black-Scholes IV pricing fallback for strike selection, bid/ask spread slippage, OI-based PCR, and mark-to-market Greeks.
- [x] **FNO-03**: Unify F&O spread and long CE/PE cash/margin accounting in `app/fno/execution.py` and `app/accounting.py` so `max_loss` margin locking, `fno_margin` valuation, and round-trip net P&L strictly preserve accounting invariants without naked short exposure.
- [x] **FNO-04**: Harden defined-risk Iron Condor / debit spreads and `CandlestickAnalyzer`-driven CE/PE option buying with zero-lookahead signal bars, IV-rank / VIX / event-calendar filters, DTE ≤ 3 and delta-breach exits, and ₹10,000 → ₹50,000 capital-tier sizing guardrails.
- [x] **FNO-05**: Add automated tests verifying date-effective F&O contract/expiry lookups, Black-Scholes/option-chain pricing and spread slippage, F&O accounting invariants, zero-lookahead candlestick CE/PE signals, and defined-risk max-loss enforcement.

### Swing CNC & Intraday MIS Strategy Hardening & Validation

- [x] **STRAT-01**: Unify statutory NSE cost and ADTV slippage modeling (`app/costs.py` + `engine_v2` ADTV slippage and 2% ADTV rejection) and `MinimumMoveGate` across `IntradayExecution`, `SwingExecution`, and `PaperExecution`.
- [x] **STRAT-02**: Harden Intraday MIS strategies (`ORB`, `VWAP Pullback`, `20-Candle Momentum`, `RSI-2 Mean Reversion`) and strategy routing with strict zero-lookahead bar alignment, `09:30–14:45 IST` entry gating, `15:10 IST` square-off, and portfolio heat (≤ 6%) / sector cap (≤ 25%) enforcement.
- [x] **STRAT-03**: Harden Swing CNC strategies (`Stage2SwingScanner`, `SwingPullbackStrategy`, `MomentumBreakout`) with event/corporate-action guards, AMO fill validation, and alignment with `engine_v2` systematic equity sleeves (`Momentum`, `Index Trend`, `Mean Reversion`) for ₹10,000–₹50,000 capital scaling.
- [x] **STRAT-04**: Run walk-forward and multi-regime validation (`2010-01-01`+ or cached NSE history with NIFTY 50 B&H baseline, net-of-cost metrics, block-bootstrap CIs, and ±20% parameter robustness) for active live strategies/sleeves, publishing `reports/<strategy>_<date>.md` and disabling any negative-expectancy sub-strategy.
- [x] **STRAT-05**: Add automated zero-lookahead tests (+1 bar shift + deliberately leaky positive control caught), `paper_only` runtime checks, and live/backtest parity tests across Swing, Intraday, and `engine_v2` pipelines.

### Dashboard Wiring, API Parity & Paper-Forward Verification

- [ ] **UI-01**: Fix `/api/state` vs frontend field mismatches in `web/static/js/modules/overview.js` (`equity_curve` vs `equity_history`) and `web/static/js/modules/fno.js` (`fno_pcr` vs `nifty_pcr`, live `netDelta` rendering, signed `netTheta` formatting).
- [ ] **UI-02**: Replace static mock payloads in `app/api/fno.py` (`active_spreads`, `greeks`), `app/api/swing.py` (`candidates`), and `app/api/intraday.py` (`strategy_radar`) with live SQLite positions, scanner candidates, and computed portfolio Greeks.
- [ ] **UI-03**: Align `total_capital` and `allocated_capital` calculations across `/api/desks/fno/state`, `/api/desks/intraday/state`, `/api/desks/swing/state`, and `/api/state` using `app/accounting.py:portfolio_metrics()`.
- [ ] **UI-04**: Guard `fetchState()` polling in `web/static/js/app.js` with `AbortController` / an in-flight mutex and offload heavy `equity_curve`, `news`, and historical `trades` queries from the 2-second poll path.
- [ ] **VER-01**: Add automated Flask API and browser/UI regression tests verifying live desk endpoint schemas, zero mock payloads, capital-allocation parity, chart/F&O rendering, and `GET`/`POST` authorization.
- [ ] **VER-02**: Execute an end-to-end multi-desk paper-trading dry run and Oracle Cloud VM / Docker verification checklist covering systemd service startup, WSGI serving, `/health`, kill-switch flatten/reset, paper-only preflight, and daily report generation.

## v2 Requirements

Deferred to a future milestone after v1.0 multi-desk paper hardening and prospective paper-forward validation pass.

### Live Broker & Feed Integration

- **BRK-01**: Wire `AbstractBrokerAdapter` (`ZerodhaKiteAdapter`, `AngelSmartApiAdapter` with scrip-master `symboltoken` resolution, `ShoonyaBrokerAdapter`) into execution engines with order-book and position reconciliation when `paper_only` is disabled.
- **BRK-02**: Integrate licensed broker WebSocket market-data and option-chain streaming (Kite Ticker / SmartAPI) to replace `yfinance` polling.

### Advanced Alpha & Scaling

- **ML-01**: Integrate `app/ml/model.py` Triple-Barrier meta-labeling with Purged Walk-Forward CV into live candidate filtering after baseline desk acceptance gates pass.
- **SCAL-01**: Migrate persistence from single-node SQLite to PostgreSQL/TimescaleDB and Redis queues if multi-node scaling is required.

## Out of Scope

| Feature | Reason |
|---------|--------|
| Real-money / live broker execution | Prohibited until multi-desk paper-forward validation passes (`paper_only` safety invariant) |
| Equity leverage > 1.0x or naked short options | Violates defined-risk capital preservation rules in `STRATEGY_SPEC.md` |
| Curve-fitting parameters to promise ₹50,000 returns | "Evidence first, capital never" — strategies must prove net expectancy out-of-sample |
| Committing `data/trader.db`, `deploy.tar.gz`, or SSH keys | Security and operational hygiene boundary |

## Traceability

Which phases cover which requirements.

| Requirement | Phase | Status |
|-------------|-------|--------|
| SEC-01 | Phase 1 | Skipped / Deferred |
| SEC-02 | Phase 1 | Skipped / Deferred |
| SEC-03 | Phase 1 | Skipped / Deferred |
| SEC-04 | Phase 1 | Skipped / Deferred |
| CORE-01 | Phase 1 | Skipped / Deferred |
| CORE-02 | Phase 1 | Skipped / Deferred |
| CORE-03 | Phase 1 | Skipped / Deferred |
| CORE-04 | Phase 1 | Skipped / Deferred |
| CORE-05 | Phase 1 | Skipped / Deferred |
| CORE-06 | Phase 1 | Skipped / Deferred |
| DATA-01 | Phase 2 | Complete |
| DATA-02 | Phase 2 | Complete |
| DATA-03 | Phase 2 | Complete |
| DATA-04 | Phase 2 | Complete |
| OPS-01 | Phase 2 | Complete |
| OPS-02 | Phase 2 | Complete |
| OPS-03 | Phase 2 | Complete |
| FNO-01 | Phase 3 | Complete |
| FNO-02 | Phase 3 | Complete |
| FNO-03 | Phase 3 | Complete |
| FNO-04 | Phase 3 | Complete |
| FNO-05 | Phase 3 | Complete |
| STRAT-01 | Phase 4 | Pending |
| STRAT-02 | Phase 4 | Pending |
| STRAT-03 | Phase 4 | Pending |
| STRAT-04 | Phase 4 | Pending |
| STRAT-05 | Phase 4 | Pending |
| UI-01 | Phase 5 | Pending |
| UI-02 | Phase 5 | Pending |
| UI-03 | Phase 5 | Pending |
| UI-04 | Phase 5 | Pending |
| VER-01 | Phase 5 | Pending |
| VER-02 | Phase 5 | Pending |

**Coverage:**
- v1 requirements: 33 total
- Mapped to phases: 33
- Unmapped: 0 ✓

---
*Requirements defined: 2026-12-06*
*Last updated: 2026-12-06 after initial roadmap mapping*
