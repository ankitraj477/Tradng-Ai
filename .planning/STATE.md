---
gsd_state_version: "1.0"
milestone: v1.0
current_phase: 2
current_phase_name: Resilient Market Data, Kill-Switch & WSGI Production Serving
status: ready
stopped_at: Phase 1 skipped by user; ready for Phase 2
last_updated: "2026-12-06T17:58:00.000Z"
last_activity: 2026-12-06
last_activity_desc: Skipped Phase 1 by user request and moved focus to Phase 2
state_head: 629779d
progress:
  total_phases: 5
  completed_phases: 1
  total_plans: 0
  completed_plans: 0
---

# Project State

## Project Reference

See: .planning/PROJECT.md (updated 2026-12-06)

**Core value:** Deliver hardened, positive-expectancy multi-desk paper trading strategies that strictly enforce paper-only operation, zero-lookahead signals, accurate NSE statutory cost/margin accounting, and fail-closed risk and kill-switch protection.
**Current focus:** Phase 2 — Resilient Market Data, Kill-Switch & WSGI Production Serving

## Current Position

Phase: 2 of 5 (Resilient Market Data, Kill-Switch & WSGI Production Serving)
Plan: 0 of 0 in current phase
Status: Ready to discuss / plan Phase 2
Last activity: 2026-12-06 — Skipped Phase 1 by user request; moved focus to Phase 2

Progress: [██░░░░░░░░] 20%

## Performance Metrics

**Velocity:**
- Total plans completed: 0
- Average duration: - min
- Total execution time: 0.0 hours

**By Phase:**

| Phase | Plans | Total | Avg/Plan |
|-------|-------|-------|----------|
| - | - | - | - |

**Recent Trend:**
- Last 5 plans: -
- Trend: -

*Updated after each plan completion*

## Accumulated Context

### Decisions

- `SPEC > DOC` precedence applies (`STRATEGY_SPEC.md` governs NSE contract rules, PIT research universe, and accounting/anti-lookahead invariants).
- Harden live multi-desk engine (`INTRADAY`, `SWING`, `FNO`) by converging config, calendar, cost, and `(sleeve, symbol)` DB contracts with `engine_v2`/`StrategyConfig`.
- Decouple WSGI HTTP workers (`gunicorn`/`waitress`) from `TradingEngine` daemon to prevent duplicate engines against `data/trader.db`.

### Pending Todos

None yet.

### Blockers/Concerns

- `data/trader.db`, `deploy.tar.gz`, and SSH private keys must never be modified/committed in git; `ssh-key-2026-09-15.key` in repo root needs removal/relocation in Phase 1 (`SEC-04`).
- `tests/test_intraday_stop_breathing_room.py` currently fails outside NSE market hours (`09:15–15:30 IST`), and bare `pytest` collects `scripts/test_alloc_api.py` (`CORE-06`).

## Deferred Items

| Category | Item | Status | Deferred At | Milestone |
|----------|------|--------|-------------|-----------|
| Security | `SEC-01`–`SEC-04` (dashboard auth, XSS/CSP tightening, key/repo hygiene) | Skipped by user | 2026-12-06 | v1.0 |
| Core Reliability | `CORE-01`–`CORE-06` (SQLite RLock/retry, IST P&L fix, unified config/calendar, pytest hygiene) | Skipped with Phase 1 | 2026-12-06 | v1.0 |

## Session Continuity

Last session: 2026-12-06T17:58:00.000Z
Stopped at: Phase 1 skipped by user; ready for Phase 2
Resume file: None
