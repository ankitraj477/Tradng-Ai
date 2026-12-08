# Roadmap: Tradng-Ai

## Overview

Tradng-Ai v1.0 transforms the existing multi-desk paper-trading platform into a hardened, production-reliable system ready for unattended 24/7 execution on an Oracle Cloud Linux VM. The journey starts by locking down dashboard security, unifying configuration and NSE holiday calendars, and eliminating SQLite concurrency races; next hardens live market data, kill-switch health checks, and WSGI serving; then replaces synthetic F&O pricing with config-driven NSE contract rules and option-chain/Black-Scholes valuation; validates Swing CNC and Intraday MIS strategies against zero-lookahead and walk-forward net-of-cost benchmarks; and concludes by wiring live desk telemetry into the 5-tab dashboard and verifying end-to-end paper-forward operations.

## Phases

- [x] **Phase 1: Security, Configuration & SQLite Concurrency Hardening** *(Skipped by user decision — deferred)*
- [x] **Phase 2: Resilient Market Data, Kill-Switch & WSGI Production Serving** - Decouple held-quote fetches from scanner locks, wire kill-switch health checks and async news caching, and serve cleanly via WSGI.
- [x] **Phase 3: F&O Desk Strategy & Pricing Realism** - Enforce config-driven NIFTY/BANKNIFTY lots and Tuesday expiries, replace hardcoded option premiums/Greeks, and harden defined-risk spreads and candlestick CE/PE buying.
- [x] **Phase 4: Swing CNC & Intraday MIS Strategy Hardening & Validation** - Unify ADTV/statutory cost parity across desks, verify zero-lookahead behavior, and validate strategies via walk-forward and regime backtests.
- [x] **Phase 5: Live Dashboard Wiring, API Parity & Paper-Forward Verification** - Remove mock API payloads and frontend field mismatches, optimize polling, and verify end-to-end Oracle VM / Docker paper trading readiness.

## Phase Details

### Phase 1: Security, Configuration & SQLite Concurrency Hardening *(Skipped)*
**Status**: Skipped by user decision (`2026-12-06`). Deferred items tracked in `STATE.md`.
**Depends on**: Nothing (first phase)
**Requirements**: SEC-01, SEC-02, SEC-03, SEC-04, CORE-01, CORE-02, CORE-03, CORE-04, CORE-05, CORE-06
**Plans**: 0 plans (skipped)

### Phase 2: Resilient Market Data, Kill-Switch & WSGI Production Serving
**Goal**: The engine survives Yahoo Finance throttling, delisted symbols, and external RSS stalls while enforcing live `CentralKillSwitch` health gates and running behind a multi-worker-safe WSGI server.
**Depends on**: Nothing (Phase 1 skipped by user)
**Requirements**: DATA-01, DATA-02, DATA-03, DATA-04, OPS-01, OPS-02, OPS-03
**Success Criteria** (what must be TRUE):
  1. Held-position stop/target protection continues evaluating fresh quotes even while full-universe 500-symbol `yfinance` scans run or encounter HTTP 429 rate limits, and stale/delisted CSV tickers do not false-trip the 70% fresh-data gate.
  2. External RSS feed outages or timeouts never block `TradingEngine.cycle()`, and `CentralKillSwitch.check_health()` automatically blocks new entries and dispatches an out-of-band alert when data goes stale or protection exceptions spike.
  3. Production entry points (`cloud/tradng-ai.service`, `docker/Dockerfile`) serve Flask via a WSGI server (`gunicorn`/`waitress`) decoupled from the single `TradingEngine` daemon, and `/health` reports accurate persisted heartbeat and exception metrics across processes.
**Plans**: TBD

### Phase 3: F&O Desk Strategy & Pricing Realism
**Goal**: The F&O desk prices, sizes, and marks defined-risk NIFTY/BANKNIFTY spreads and candlestick CE/PE option trades using verified NSE contract schedules and live option-chain or Black-Scholes valuation with intact cash/margin accounting.
**Depends on**: Phase 2
**Requirements**: FNO-01, FNO-02, FNO-03, FNO-04, FNO-05
**Success Criteria** (what must be TRUE):
  1. F&O contract selection and execution load date-effective lots (`NIFTY=65`, `BANKNIFTY=30` monthly only), Tuesday expiries with holiday shift, and `0.15%` option-sell STT from `config/strategy.json` and `MarketCalendar`.
  2. Defined-risk Iron Condors/debit spreads and `CandlestickAnalyzer` CE/PE option-buying setups compute entry prices, spread slippage, OI PCR, and mark-to-market Greeks from option-chain snapshots or Black-Scholes IV fallback—never hardcoded `45.0`/`110.0` or `1.02` constants.
  3. Open and closed F&O positions enforce defined-risk `max_loss` caps, DTE ≤ 3 and delta-breach exits, and strict `cash + marked_positions == start + realized - open_entry_costs` accounting invariants verified by automated tests.
**Plans**: TBD

### Phase 4: Swing CNC & Intraday MIS Strategy Hardening & Validation
**Goal**: Swing CNC and Intraday MIS strategies execute with identical statutory NSE + ADTV slippage costs, zero-lookahead signal integrity, and documented walk-forward net-of-cost evidence against NIFTY 50 buy-and-hold.
**Depends on**: Phase 2
**Requirements**: STRAT-01, STRAT-02, STRAT-03, STRAT-04, STRAT-05
**Success Criteria** (what must be TRUE):
  1. `IntradayExecution`, `SwingExecution`, `PaperExecution`, and `engine_v2` apply unified NSE statutory costs, ADTV-proportional slippage (rejecting orders > 2% ADTV), and `MinimumMoveGate` filtering.
  2. Intraday MIS strategies (`ORB`, `VWAP Pullback`, `20-Candle Momentum`, `RSI-2 Mean Reversion`) and Swing CNC strategies (`Stage2SwingScanner`, `SwingPullbackStrategy`, `MomentumBreakout`) enforce zero-lookahead bar boundaries, `15:10 IST` intraday square-off, portfolio heat (≤ 6%), and sector caps (≤ 25%) sized for ₹10,000–₹50,000 capital.
  3. Walk-forward and multi-regime backtest reports (`reports/<strategy>_<date>.md`) prove positive net-of-cost expectancy and parameter robustness for enabled strategies, while negative-expectancy sub-strategies are disabled and deliberate look-ahead positive-control tests fail as expected.
**Plans**: TBD

### Phase 5: Live Dashboard Wiring, API Parity & Paper-Forward Verification
**Goal**: Operators view accurate, real-time multi-desk positions, equity curves, candidates, and F&O Greeks in the 5-tab dashboard with zero mock payloads, and confirm end-to-end paper-trading readiness for Oracle Cloud VM / Docker deployment.
**Depends on**: Phase 3, Phase 4
**Requirements**: UI-01, UI-02, UI-03, UI-04, VER-01, VER-02
**Success Criteria** (what must be TRUE):
  1. The Overview equity curve renders live SQLite `equity_curve` data, the F&O tab renders live `fno_pcr`, `netDelta`, signed `netTheta`, and actual DB spreads/Greeks, and Swing/Intraday tabs show real scanner candidates and strategy radar state with zero hardcoded mock payloads.
  2. Desk endpoints (`/api/desks/fno/state`, `/api/desks/intraday/state`, `/api/desks/swing/state`) and `/api/state` report identical `total_capital` and `allocated_capital` from `portfolio_metrics()`, and UI polling uses `AbortController` without overlapping heavy queries.
  3. Automated API/UI regression tests and an end-to-end multi-desk paper-trading dry run verify WSGI serving, `/health`, kill-switch flatten/reset, paper-only preflight, and daily report generation.
**Plans**: TBD
**UI hint**: yes

## Progress

**Execution Order:**
Phases execute in numeric order starting at Phase 2 (Phase 1 skipped by user; Phases 3 and 4 both depend on Phase 2 and can execute sequentially or in parallel).

| Phase | Plans Complete | Status | Completed |
|-------|----------------|--------|-----------|
| 1. Security, Configuration & SQLite Concurrency Hardening | 0/0 | Skipped | 2026-12-06 |
| 2. Resilient Market Data, Kill-Switch & WSGI Production Serving | 1/1 | Complete | 2026-12-06 |
| 3. F&O Desk Strategy & Pricing Realism | 1/1 | Complete | 2026-12-06 |
| 4. Swing CNC & Intraday MIS Strategy Hardening & Validation | 1/1 | Complete | 2026-12-09 |
| 5. Live Dashboard Wiring, API Parity & Paper-Forward Verification | 1/1 | Complete | 2026-12-09 |
