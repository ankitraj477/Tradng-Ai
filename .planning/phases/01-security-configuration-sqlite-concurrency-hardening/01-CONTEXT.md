# Phase 1: Security, Configuration & SQLite Concurrency Hardening - Context

**Gathered:** 2026-12-06
**Status:** Ready for planning

<domain>
## Phase Boundary

Deliver unified configuration and NSE holiday calendar loading across all entry points, thread-safe `(sleeve, symbol)` SQLite persistence and IST date accounting, reliable `pytest` isolation (`CORE-01`..`CORE-06`), and lightweight private-repo operational hygiene (`SEC-04`), calibrated for a private personal dashboard rather than a public multi-user web app.

</domain>

<decisions>
## Implementation Decisions

### Security & Access Boundary (Calibrated for Private Personal Use)
- **D-01:** Skip heavy login walls, `GET` endpoint authentication lockouts, and strict CSP/frontend rewrites (`SEC-01`, `SEC-02`, `SEC-03` waived/deferred for this private deployment) — user explicitly confirmed: *"we can skip the security part, this never gonna be public"* and chose friction-free direct browser access without a login modal.
- **D-02:** Retain basic operational repository hygiene (`SEC-04`): ensure `.dockerignore` and `.gitignore` exclude `*.key`, `deploy.tar.gz`, and `data/*.db`, and avoid tracking private keys or runtime database files in git, while keeping optional `TRADING_AI_DASHBOARD_TOKEN` env var precedence working cleanly in `app/api/auth.py` and `app/config.py`.

### Unified Configuration & Calendar (`CORE-01`, `CORE-02`)
- **D-03:** Standardize Swing CNC maximum holding period to **20 trading days** (reconciling `app/swing/position_manager.py` with `config/default.json`'s `max_hold_days: 20`).
- **D-04:** Consolidate 2026–2027 NSE market holidays into `MarketCalendar` (`config/strategy.json` / `app/market_calendar.py`) as the single authoritative source used by `app/market_hours.py` and `engine_v2`.
- **D-05:** Route all runtime entry points (`run.py`, `app/__main__.py`, `app/dashboard.py`, and standalone desk runners in `app/intraday/runner.py`, `app/swing/runner.py`, `app/fno/runner.py`) through `app/config.py:load_config()` and `SingleInstanceLock`.

### SQLite Concurrency, Retention & Account Safety (`CORE-03`..`CORE-05`)
- **D-06:** Keep **ALL closed `trades` forever** for lifetime audit and performance tracking; prune noisy `decisions` and `logs` older than **30 days** while supporting API pagination. — **Reversibility:** `costly` — requires retention policy helper and migration/pruning job without touching historical `trades` rows.
- **D-07:** Lock `DB.ensure_account()` so existing funded accounts in `data/trader.db` are never silently overwritten or reset by config reloads/restarts (only explicit scripts such as `scripts/reset_to_10k.py` may reset account capital). — **Reversibility:** `reversible` — local guard in `app/db.py`.
- **D-08:** Scope all `DB` position reads/updates/deletes and execution closes by `(sleeve, symbol)` / `product_type`, protect multi-statement SQLite write transactions with a process-wide `threading.RLock`, `DB.execute_with_retry()`, and `BEGIN IMMEDIATE`, remove redundant concurrent `positions.manage()` calls between `FastEquityMonitor` and `TradingEngine.run_forever()`, and align `DB.realized_pnl_today()` with IST date boundaries (`datetime(created_at, '+330 minutes')`).

### Test Hygiene (`CORE-06`)
- **D-09:** Add `pytest.ini` (scoping default test collection to `tests/`) and `tests/conftest.py`, fix time-of-day wall-clock sensitivity in `tests/test_intraday_stop_breathing_room.py`, and add a multi-thread SQLite contention test.

### the agent's Discretion
- Exact SQLite retry backoff timings, `RLock` placement inside `app/db.py`, and exact `pytest.ini` flags.

</decisions>

<canonical_refs>
## Canonical References

**Downstream agents MUST read these before planning or implementing.**

### Project Planning & Requirements
- `.planning/PROJECT.md` — System context, constraints, and ₹10,000 → ₹50,000 paper-trading boundary
- `.planning/REQUIREMENTS.md` — `SEC-04` and `CORE-01`..`CORE-06` requirement definitions
- `.planning/ROADMAP.md` — Phase 1 goal and acceptance criteria
- `STRATEGY_SPEC.md` — Spec-level accounting, `(sleeve, symbol)`, and `MarketCalendar` invariants

### Brownfield Codebase Analysis
- `.planning/codebase/CONCERNS.md` — Audit details on SQLite contention, dual config/calendars, `realized_pnl_today()`, and `pytest` wall-clock failures
- `.planning/codebase/ARCHITECTURE.md` — Multi-desk orchestration and thread topology (`TradingEngine`, `FastEquityMonitor`, `FnoFastMonitor`)
- `.planning/codebase/TESTING.md` — Existing pytest fixtures and offline provider patterns

### Key Implementation Files
- `app/config.py`, `config/default.json`, `config/strategy.json` — Dual config & holiday calendar files to unify
- `app/market_hours.py`, `app/market_calendar.py` — Session/holiday resolution modules
- `app/db.py`, `app/execution.py`, `app/swing/execution.py`, `app/swing/position_manager.py` — Position scoping, SQLite locking, account protection, and `max_hold_days`
- `app/engine.py`, `run.py`, `run_dashboard.py`, `app/__main__.py` — Entry points and monitor thread coordination

</canonical_refs>

<code_context>
## Existing Code Insights

### Reusable Assets
- `app/config.py:load_config()`: Env-aware config loader already parses `.env` and `config/default.json`
- `app/market_calendar.py:MarketCalendar`: Date-effective NSE holiday/expiry calendar used by `engine_v2`
- `app/db.py:DB.trades_today()`: Already uses IST shift (`+330 minutes`) — can serve as reference for fixing `realized_pnl_today()`

### Established Patterns
- SQLite WAL mode with `contextmanager` connections in `app/db.py`
- `product_type` (`INTRADAY`, `SWING`, `FNO`) + `(sleeve, symbol)` unique key on `positions`

### Integration Points
- `TradingEngine` in `app/engine.py` spawns `FastEquityMonitor` and `FnoDeskRunner`'s `FnoFastMonitor` concurrently with Flask HTTP requests

</code_context>

<specifics>
## Specific Ideas

- Dashboard stays immediately accessible without login prompts for private personal monitoring.
- Never prune historical `trades` rows so lifetime P&L and strategy win-rate analytics stay intact.

</specifics>

<deferred>
## Deferred Ideas

- `SEC-01`, `SEC-02`, `SEC-03` (Full login UI modal, `GET` route auth lockout, strict CSP / DOM refactor) — deferred unless the dashboard is later exposed on a public network/domain.

</deferred>

---

*Phase: 01-security-configuration-sqlite-concurrency-hardening*
*Context gathered: 2026-12-06*
