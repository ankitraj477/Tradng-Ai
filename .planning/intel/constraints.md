# Synthesized Constraints

Extracted from classified `SPEC` documents (`STRATEGY_SPEC.md`).

## Paper-Only Operating Rules and Agent Constraints
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: nfr
- content:
  - Paper trading only: no broker order code, no credentials, no leverage above 1.0x equity, no naked short options.
  - No return target is promised ("Evidence first, capital never").
  - Execute one milestone at a time (`M0`–`M7`); stop and report at each acceptance gate; do not skip gates; failed gates require rejection or redesign without loosening gates.
  - Every rate, lot size, expiry rule, and threshold must live in `config/strategy.json` with an `effective_from` date; nothing hard-coded.
  - Signals use only data available at decision time (daily sleeves decide after the close, fill at the next open).
  - Every module ships with tests using temp paths and an injected clock.
  - Never print or commit secrets; do not touch `deploy.tar.gz`, `data/*.db`, or the SSH key.

## Gate 0 Prerequisites
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: protocol
- content:
  Must be completed before any sleeve work (`M0`):
  1. Auth fail-closed and no public bind without a token (`R2-001`); remove or restrict the firewall-open rule.
  2. Disable `app/fno/`, `app/swing/`, and `app/intraday/` desks behind `desks.enabled=false` without deleting yet (`R2-002`, `R2-003`, `R2-004`).
  3. Add `.dockerignore` at repo root; remove `deploy.tar.gz` and DB files from git (`R2-007`, `R2-008`).
  4. `ensure_account` must not reset silently (`R2-009`); archive `data/trader.db` and start a clean paper account.
  5. Key positions by `(sleeve, symbol)` with weighted average entry and cumulative entry cost (`R2-006`).
  6. Enforce one risk path: every order proposal goes through `RiskManager.approve` (`R2-005`).

## Config Schema and Verified Market Facts
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: schema
- content:
  - `config/strategy.json` loaded by one validated loader that rejects missing keys; values carry `effective_from` dates.
  - Contract & expiry keys (verified 2026-10-23; re-verify before use):
    - `contracts.NIFTY.lot`: `65` from Jan 2026 series (was `75`).
    - `contracts.BANKNIFTY.lot`: `30`, monthly expiry only (no weekly).
    - `contracts.NIFTY.expiry_weekday`: `TUE` (weekly on Tuesday since 2025-09-01; monthly = last Tuesday; holiday moves expiry to previous trading day).
  - Cost keys:
    - `costs.stt.delivery`: `0.1%` both sides.
    - `costs.stt.intraday`: `0.025%` sell side.
    - `costs.stt.option_sell`: `0.15%` of premium on sell side (from 2026-04-01; was `0.1%`).
    - `costs.stt.future_sell`: `0.05%` sell side (from 2026-04-01; was `0.02%`).
    - `costs.*` (brokerage, exchange transaction, SEBI, GST, stamp, DP): `TODO_VERIFY` — load from broker/exchange schedules.

## Research Data Layer Schema and Validation
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: schema
- content:
  - Storage: Parquet or DuckDB under `data/research/` (`app/data/store.py` extended; `app/universe_pit.py` replacing CSV seeding with dated snapshots).
  - Required datasets:
    1. Daily OHLCV, split/bonus-adjusted, with `adjusted` flag and corporate-action log (NIFTY 200 members + Nifty 50 + NIFTYBEES or index series, 2009-01 to date) for Sleeves A, B, C.
    2. Point-in-time constituents: dated monthly NIFTY 200 membership snapshots including removed names (refuse to seed from today's list) for Sleeves A, C.
    3. Daily ADTV20 in INR for Sleeves A, C.
    4. Daily India VIX for Sleeves A, D.
    5. Daily EOD NIFTY option-chain snapshots (expiry, strike, type, bid, ask, last, IV, OI, volume, underlying) for Sleeve D.
    6. Event calendar config (RBI MPC dates, Union Budget, index rebalance) for Sleeves C, D.
    7. Official multi-year holiday calendar (engine refuses to run if the year is not covered) for all sleeves.
  - Validation tests: no gaps beyond holidays, no non-positive prices, monotonic dates, adjusted-close continuity across splits.

## Shared Engine, Ledger, Fill, and Ownership Contract
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: api-contract
- content:
  - `Proposal` dataclass: `(sleeve: str, symbol: str, side: str, target_weight: float|None, qty: int|None, stop: float|None, reason: str, asof: date)` decided at close of `asof`.
  - Pure decision signature: `decide(sleeve_cfg, history_asof, portfolio_state, calendar) -> list[Proposal]` (pure, no I/O, no wall-clock) exported by `app/sleeves/{momentum,trend,meanrev,premium}.py`.
  - Live and backtest share `decide()` and `simulate_fill()` (`app/engine_v2/{simulate,ledger,risk}.py`, reusing and fixing `app/costs.py` rates).
  - Fills: next trading day open.
  - Slippage: `max(5 bps, 0.1 * order_value/ADTV * 10000 bps)` per side, capped; reject orders above 2% of ADTV.
  - Ledger: cash updates are deltas inside one transaction; invariant `cash + marked positions == start + realized - open entry costs`.
  - Ownership isolation: a symbol held by Sleeve A cannot be opened by Sleeve C.

## Sleeve A Specification: Cross-Sectional Momentum
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: protocol
- content:
  - Core sleeve, ~40% risk budget (`app/sleeves/momentum.py`).
  - Universe: PIT NIFTY 200 at rebalance date; eligible if ADTV20 >= `min_adtv_cr` (default 10 crore INR), price >= 50, history >= 260 days.
  - Score: `MOM = (P[t-21] / P[t-252] - 1) / sigma252` (annualised stdev of daily returns over 252 days).
  - Selection: top `N=20`; existing holdings kept while rank <= `keep_rank=30`.
  - Weights: `w_i` proportional to `1/sigma126_i`, cap 8%, normalised so `sum(w) = E`.
  - Regime exposure `E`: `1.0` if Nifty 50 close >= SMA200 else `0.5` (`bear_exposure`).
  - Rebalance: first trading day after month end (signals at prior close, fills at open); skip trades with `|delta w| < 1%`.
  - Risk exit: daily close below `highest_close_since_entry - 2.5 * ATR20` -> exit next open.
  - Robustness grid (not for optimisation): lookback 126/189/252, N 15/20/30, keep_rank 25/30/40, bear_exposure 0.25/0.5/0.75.

## Sleeve B Specification: Index Trend
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: protocol
- content:
  - ~20% risk budget (`app/sleeves/trend.py`).
  - Instrument: NIFTYBEES (or Nifty 50 series for research), long-only.
  - Entry: close > highest close of previous 55 days (excluding today) -> buy next open.
  - Exit: close < lowest close of previous 20 days -> sell next open.
  - Size: `w = clamp(sigma_target / sigma20, 0, 1)` with `sigma_target = 10%` annualised, recomputed weekly.
  - Role: drawdown control, not alpha; judged on risk reduction.

## Sleeve C Specification: Short-Term Mean Reversion
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: protocol
- content:
  - ~15% risk budget (`app/sleeves/meanrev.py`).
  - Universe: same as Sleeve A, excluded if earnings or event date falls within +/-3 trading days (if no event data, log `event_data_missing` and trade at half size).
  - RSI2: Wilder RSI period 2 (`100` when average loss is 0, `0` when average gain is 0, never NaN).
  - Entry: `close > SMA200` and `RSI2 < 10` and `close < SMA5`; rank by lowest RSI2; fill free slots only.
  - Exit: `RSI2 > 60` or `close > SMA5` or 5 trading days elapsed, at next open.
  - Stop: close below `entry - 2 * ATR14` -> exit next open.
  - Size: risk 0.5% of equity per trade (`0.005 * equity / (2 * ATR14)` shares), notional cap 8% of equity, max 10 positions.
  - Robustness grid: RSI threshold 5/10/15, exit RSI 50/60/70, max hold 3/5/7.

## Sleeve D Specification: Defined-Risk NIFTY Iron Condors
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: protocol
- content:
  - <= 25% risk budget (`app/sleeves/premium.py`). Do not build until option-chain snapshots exist; otherwise mark `DISABLED` and fail closed.
  - Cycle: monthly expiry (last Tuesday) with 30-45 DTE; one iron condor per cycle, max 2 open.
  - Entry filters (all must pass): 252-day IV rank >= 50; ATM IV30 - realised vol 20d > 0; India VIX 5-day change <= +20%; no event in next 3 trading days; no open position in same expiry.
  - Structure: sell call and put with |delta| nearest 0.12 (allowed 0.10-0.16); buy wings `W` points further out (from config; try 50/100/150).
  - Risk rule: `max_loss = (W - net_credit) * lot <= 1%` of `option_notional_equity` (paper default 10,00,000 INR); `net_credit / W >= 0.15`.
  - Pricing/fills: mark at mid; entry and exit fills cross half the quoted spread per leg.
  - Exits (first to trigger): debit to close <= 50% of credit; debit >= 2x credit; any short strike |delta| >= 0.30; DTE <= 3. No rolling, no adjustments, no expiry-day holding.
  - Costs per leg: STT = `0.0015 * premium * qty` on every SELL transaction + config charges; margin approximated as `max_loss` (compare vs broker margin calculator before real use).
  - Prohibited: naked short, averaging down, selling more lots after a loss.

## Portfolio Risk Controls and Kill Switch
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: nfr
- content:
  - Gross equity exposure <= 100% of equity; no leverage.
  - Per-trade risk (to stop): 0.5-1.0% equity (Sleeve A uses weights; Sleeve C 0.5%; Sleeve D <= 1% of option notional).
  - Portfolio heat <= 6% of equity; sector cap <= 25% of equity per sector.
  - Daily loss -2% halts new entries for rest of the day.
  - Drawdown ladder: -5% halves new position sizes (`x0.5`); -10% halts new entries until an audited manual reset.
  - Sleeve drift switch: disable a sleeve if last 30 closed trades' mean is below backtest 5th-percentile bootstrap mean; log and alert.
  - Data outage: stale or missing data for any held symbol > 15 minutes (intraday) or > 1 session (daily) -> alert and block new entries.
  - Kill switch: `check_health` must be called each cycle; flatten uses explicit, logged prices.
  - Unused risk budget stays in cash (or configured liquid-fund yield).

## Required Automated Tests
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: protocol
- content:
  13 required tests (temp paths + injected clock; each must exist before a gate passes):
  1. No look-ahead (+1 bar shift + deliberately leaky control caught).
  2. Cost tests (delivery STT 100 INR on 1,00,000 INR buy; option sell STT example; ledger reconciliation).
  3. Calendar tests (last Tuesday of month; holiday moves expiry to previous trading day; refuse uncovered years).
  4. Contract tests (lot size lookup by effective date; BANKNIFTY weekly raises).
  5. RSI2 (all-up = 100, all-down = 0, no NaN).
  6. Momentum (5-stock hand-computed fixture, rank buffer keeps holdings, 8% cap, sum = E).
  7. PIT universe (removed stock appears before removal date and not after).
  8. Ledger invariants (property test over random trade sequences).
  9. Ownership (two sleeves proposing same symbol -> one position).
  10. Risk ladder (-5% halves size; -10% blocks entries; reset requires audited command).
  11. Live/backtest parity (identical bars -> identical proposals and fills).
  12. Sleeve D (1% rule violation skipped; delta-breach and DTE exits fire; no expiry-day holding).
  13. Determinism (same inputs -> same outputs; no wall-clock or network in `decide()`).

## Milestones, Validation Protocol, Acceptance Gates, Out-of-Scope, and Open Items
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md
- type: protocol
- content:
  - Milestones: `M0` (Gate 0 prerequisites), `M1` (Data layer + PIT universe + calendar + `config/strategy.json`), `M2` (Shared engine, cost model, ledger, risk layer — tests 2,3,8,9,10,11,13), `M3` (Sleeve A backtest + report), `M4` (Sleeves B & C backtests + reports), `M5` (Combined portfolio backtest + correlation matrix), `M6` (Paper-forward >= 60 trading days for A/B/C), `M7` (Sleeve D with chain snapshots, >= 6 paper cycles).
  - Validation protocol: period `2010-01-01` to latest with warm-up; costs & slippage always on; fixed parameters; baselines (Nifty 50 B&H net, equal-weight NIFTY 200 monthly, Nifty200 Momentum 30, matched random entries); block bootstrap (20-day blocks) 95% CIs; deflated Sharpe; +/-20% parameter robustness (net Sharpe >= 70% of base and positive).
  - Acceptance gates:
    - Sleeve A: net Sharpe >= Nifty 50 B&H Sharpe + 0.15 or net CAGR >= +2%/yr over it; max DD <= 35%; positive net expectancy in >= 2 of 3 sub-periods (2010-14, 2015-19, 2020-26); robustness passes.
    - Sleeve B: max DD <= 70% of B&H; CAGR >= 70% of B&H.
    - Sleeve C: >= 300 trades; net expectancy > 0 with bootstrap CI > 0; profit factor >= 1.3; worst trade <= 3R; avg hold <= 5 days; robustness passes.
    - Sleeve D: >= 60 monthly-cycle equivalents of chain history (or state unaccepted); net expectancy > 0 with CI; worst single-cycle loss <= 1.2% of option notional; paper-forward >= 6 cycles.
    - Combined: max DD <= 20% target; every sleeve individually accepted; no sleeve > 50% of total risk; costs < 30% of gross profit.
  - Reports: `reports/<sleeve>_<date>.md` generated by one script.
  - Out of scope until M5 passes: ML meta-labeling, news/event classifiers, intraday ORB, F&O futures/naked options, shorting stocks, any live execution.
  - Open items to verify before go-live: broker/exchange/SEBI/GST/stamp/DP charges schedule; NIFTY/BANKNIFTY lot sizes & expiry rules at time of use; margin for defined-risk spreads; availability/licensing of option-chain history; ASM/GSM and event data sources.
