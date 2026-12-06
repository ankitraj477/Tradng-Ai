# Phase 1: Security, Configuration & SQLite Concurrency Hardening - Discussion Log

> **Audit trail only.** Do not use as input to planning, research, or execution agents.
> Decisions are captured in CONTEXT.md — this log preserves the alternatives considered.

**Date:** 2026-12-06
**Phase:** 1-Security, Configuration & SQLite Concurrency Hardening
**Areas discussed:** Security & Access Boundary, Unified Calendar & Swing Config, SQLite Retention & Account Protection

---

## Security & Access Boundary

**User's choice:** "we can skip the security part, this never gonna be public" → Confirmed: Skip heavy auth walls; keep loopback/direct UI access + basic `.dockerignore`/`.gitignore` key hygiene only.
**Notes:** `SEC-01`, `SEC-02`, and `SEC-03` deferred for private single-operator deployment; `SEC-04` key/DB/archive repo hygiene retained.

---

## Unified Calendar & Swing Hold Config

| Option | Description | Selected |
|--------|-------------|----------|
| Standardize on 20 days + `config/strategy.json` calendar | Align `swing/position_manager.py` to `config/default.json` (`max_hold_days: 20`) and unify 2026-2027 NSE holidays into `MarketCalendar` | ✓ |
| Standardize on 25 days + `config/strategy.json` calendar | Keep 25 days and update `config/default.json` | |
| You decide | Agent chooses safest default | |

**User's choice:** Standardize on 20 days + `config/strategy.json` calendar.

---

## SQLite Retention & Account Protection

| Option | Description | Selected |
|--------|-------------|----------|
| Keep ALL trades forever; prune noisy decisions/logs (>30 days) + lock `ensure_account()` | Preserve lifetime trade audit log while bounding high-volume telemetry tables and preventing accidental account resets | ✓ |
| Prune old decisions, logs AND orders >90 days; lock `ensure_account()` | Broader 90-day cutoff including historical orders | |
| You decide | Agent chooses safest audit-preserving default | |

**User's choice:** Keep ALL trades forever; prune noisy decisions/logs (>30 days) + lock `ensure_account()`.

---

## the agent's Discretion

- Exact SQLite retry backoff intervals, `threading.RLock` placement in `app/db.py`, and `pytest.ini` configuration details.

## Deferred Ideas

- Full web login UI, `GET` endpoint authentication lockouts, and strict CSP rewrites (`SEC-01`–`SEC-03`) — deferred unless ever exposed publicly.
