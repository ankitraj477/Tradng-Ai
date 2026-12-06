# Tradng-Ai

## What This Is

Tradng-Ai (v7.3.11) is a paper-only Indian NSE/BSE multi-desk quantitative trading engine and real-time web dashboard running on Python 3.12, Flask, and WAL-mode SQLite, built for deployment on an Oracle Cloud Linux VM. It operates three specialized trading desks—F&O (defined-risk spreads and candlestick CE/PE option buying), Swing (CNC delivery), and Intraday (MIS)—alongside a systematic four-sleeve research engine (`engine_v2`), starting with ₹10,000 paper capital targeting ₹50,000 under strict zero-lookahead, statutory cost, and risk/accounting invariants.

## Core Value

Deliver hardened, positive-expectancy multi-desk paper trading strategies that strictly enforce paper-only operation, zero-lookahead signals, accurate NSE statutory cost/margin accounting, and fail-closed risk and kill-switch protection.

## Requirements

### Validated

<!-- Inferred from existing brownfield codebase and test suite -->

- ✓ Decoupled multi-desk orchestrator (`TradingEngine`) coordinating `INTRADAY`, `SWING`, and `FNO` desks with product-type partitioning in SQLite WAL (`data/trader.db`) — existing v7.3.11
- ✓ Zero-lookahead `CandlestickAnalyzer` and multi-timeframe technical indicator library (`app/candlestick_patterns.py`, `app/indicators.py`, `app/multitimeframe.py`) — existing v7.3.11
- ✓ Paper-only execution guardrails (`runtime.paper_only`, `preflight()`, `AbstractBrokerAdapter` safety factory) preventing live broker order submission — existing v7.3.11
- ✓ Statutory NSE transaction cost model (`app/costs.py`) and `engine_v2` pure functional research sleeves (`app/sleeves/`, `app/engine_v2/`, `app/strategy_config.py`, `app/market_calendar.py`) — existing v7.3.11
- ✓ Single-instance process lock (`SingleInstanceLock`), `CentralKillSwitch` flatten/reset primitives, and 5-tab Flask + Jinja2 web dashboard — existing v7.3.11

### Active

<!-- Current v1.0 scope: Multi-desk hardening, technical debt resolution & live strategy profitability -->

- [ ] Fail-closed dashboard authentication, sanitized frontend rendering, and removal of committed tokens/secrets (`SEC-01`..`SEC-04`)
- [ ] Unified configuration/calendar loading, `(sleeve, symbol)` DB integrity, and lock-safe SQLite concurrency across all engine/monitor threads (`CORE-01`..`CORE-06`)
- [ ] Resilient market-data ingestion, wired `CentralKillSwitch.check_health()` watchdog, async RSS news cache, and production WSGI serving (`DATA-01`..`DATA-04`, `OPS-01`..`OPS-03`)
- [ ] Config-driven NSE F&O lot/expiry rules (`NIFTY=65`, Tuesday expiry) and realistic option-chain/Black-Scholes pricing & Greeks for defined-risk spreads and candlestick CE/PE buying (`FNO-01`..`FNO-05`)
- [ ] Hardened Swing CNC and Intraday MIS strategies with unified ADTV/statutory cost parity, zero-lookahead verification, and walk-forward/regime backtest validation (`STRAT-01`..`STRAT-05`)
- [ ] Live dashboard API parity (removing mock payloads and fixing chart/F&O field mismatches) plus end-to-end Oracle VM / Docker operational verification (`UI-01`..`UI-04`, `VER-01`..`VER-02`)

### Out of Scope

- Live/real-money broker order routing — strictly paper-only until multi-desk paper-forward validation passes (`STRATEGY_SPEC.md` & safety invariant)
- Equity leverage > 1.0x, equity shorting outside intraday MIS guardrails, or naked short options/futures — violates defined-risk portfolio invariant
- Curve-fitting strategy parameters or promising fixed returns to hit ₹50,000 — "Evidence first, capital never"; strategies must pass walk-forward and net-of-cost benchmarks
- ML meta-labeling (`app/ml/`) in live routing — deferred to v2 until baseline systematic/desk strategies pass acceptance gates
- Committing or modifying `data/trader.db`, `deploy.tar.gz`, or SSH keys in version control — operational security boundary

## Context

- **Brownfield Architecture:** `Tradng-Ai` currently maintains both the live multi-desk `TradingEngine` (`app/engine.py`, `app/intraday/`, `app/swing/`, `app/fno/`) and a parallel `engine_v2`/`sleeves` research framework (`app/engine_v2/`, `app/sleeves/`, `config/strategy.json`). Several critical divergences exist between `config/default.json` and `config/strategy.json` (e.g., NIFTY lot size `25` vs `65`, Thursday vs Tuesday expiry, mismatched 2026 holidays, missing 2027 coverage).
- **Technical Debt & Reliability Audit (`.planning/codebase/CONCERNS.md`):** Identified critical items blocking reliable unattended Oracle Cloud VM operation: committed default API token overriding `TRADING_AI_DASHBOARD_TOKEN`, unauthenticated `GET` endpoints, multi-thread SQLite write contention without `RLock`/retry, Werkzeug dev server in `cloud/tradng-ai.service` and `docker/Dockerfile`, unwired `CentralKillSwitch.check_health()`, synchronous RSS scraping blocking `cycle()`, sequential 500-symbol `yfinance` downloads starving fast monitors, hardcoded F&O pricing/mock API payloads, and frontend JSON key mismatches (`equity_history` vs `equity_curve`, `nifty_pcr` vs `fno_pcr`).
- **Testing State (`.planning/codebase/TESTING.md`):** 269 tests exist under `tests/` (`81` files), but `pytest` lacks `pytest.ini`/`conftest.py` (bare `pytest` collects `scripts/test_alloc_api.py` which fires a live HTTP request at import), and `tests/test_intraday_stop_breathing_room.py` fails outside NSE market hours (`09:15–15:30 IST`).

## Constraints

- **Paper-Only Invariant:** `runtime.paper_only` must remain enabled; no live broker SDK calls, no broker credentials in repo, no real-money execution (`STRATEGY_SPEC.md`).
- **Zero-Lookahead & Determinism:** All indicators, candlestick signals, and `decide()` functions must use strictly historical bars available at decision time; tests must use temp DB/cache paths and deterministic injected clocks.
- **Risk & Accounting Invariants:** Gross equity exposure ≤ 100%, per-trade risk bounded, portfolio heat ≤ 6%, daily loss -2% entry halt, drawdown ladder (-5% half size, -10% audited halt), positions uniquely keyed by `(sleeve, symbol)`, and `cash + marked_positions == starting_capital + realized_pnl - open_entry_costs`.
- **Single Source of Market Truth:** Lot sizes, expiry weekdays, holiday calendars, and statutory NSE cost rates (`0.15%` option-sell STT from `2026-04-01`, `0.1%` delivery STT, etc.) must load from validated config (`config/strategy.json` / unified loader) with `effective_from` dates—no hardcoded desk constants.
- **Target Platform:** Python 3.12 / Flask / SQLite WAL / optional C++17 scanner on Oracle Cloud Linux VM (`systemd` + WSGI) and Docker, while preserving Windows local dev/test compatibility.

## Key Decisions

| Decision | Rationale | Outcome |
|----------|-----------|---------|
| Enforce `SPEC > DOC` precedence for engine invariants, PIT universe, and cost/contract schemas | `STRATEGY_SPEC.md` defines verified 2026 NSE contract rules (`NIFTY=65`, Tuesday expiry) and strict anti-lookahead/accounting invariants | — Pending |
| Harden existing live multi-desk engine (`INTRADAY`, `SWING`, `FNO`) by converging config, calendar, cost, and DB contracts with `engine_v2`/`StrategyConfig` | Eliminates dual-architecture drift without throwing away working live desk infrastructure | — Pending |
| Prioritize security, SQLite concurrency, and market-data/kill-switch reliability before strategy tuning | Live profitability metrics are meaningless if state corrupts under lock contention, F&O uses hardcoded prices, or kill-switch checks never run | — Pending |
| Decouple WSGI HTTP workers (`gunicorn`/`waitress`) from `TradingEngine` process | Multi-worker WSGI serving would otherwise spawn duplicate trading engines against `data/trader.db` | — Pending |

---
*Last updated: 2026-12-06 after initial project & roadmap synthesis*
