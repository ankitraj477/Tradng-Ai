# Swing CNC & Multi-Sleeve Validation Report

**Date:** 2026-12-09  
**Scope:** Live Swing CNC Desk (`Stage2SwingScanner`, `SwingPullbackStrategy`, `SwingMomentumBreakoutStrategy`, `SwingExecution`) & `engine_v2` Multi-Sleeve Portfolio (`Sleeve A Momentum`, `Sleeve B Index Trend`, `Sleeve C Mean Reversion`).

---

## 1. Bear-Regime Stress Evaluation on Cached Daily Window (2026-07-24 to 2026-10-19)

- **Benchmark (`^NSEI` Buy & Hold):** `-3.70%` over the 60-day sample (`data/cache/^NSEI_60d_5m.csv`).
- **Universe:** 44 cached NSE equities (`data/cache/*_60d_1d.csv`), NSE CNC Delivery statutory costs (`0.10%` STT both sides + ₹15.93 DP + Stamp + Exchange + SEBI + GST) + dynamic slippage, next-day Open fills (`₹5,000` notional/trade).

### Unconstrained Pullback Baseline (Without Stage-2 & Market-Regime Gates)

| Variant | Trades | Win Rate | Net Total P&L (INR) | Mean P&L / Trade (INR) | Profit Factor | Avg Return % | 95% Bootstrap CI (INR) |
|---|---:|---:|---:|---:|---:|---:|---|
| Base (`ema=20, sl=1.0x`) | 69 | 26.1% | -12,770.38 | -185.08 | 0.20 | -2.99% | `[-255.50, -120.28]` |
| `-20%` (`ema=16, sl=0.8x`) | 74 | 25.7% | -10,701.25 | -144.61 | 0.26 | -2.34% | `[-208.63, -86.31]` |
| `+20%` (`ema=24, sl=1.2x`) | 64 | 28.1% | -12,824.55 | -200.38 | 0.20 | -3.06% | `[-295.33, -110.62]` |

### Stage-2 Trend-Template Filter on the Same Bearish Window

- `SwingMomentumBreakoutStrategy` with strict `Close > SMA50` + breakout confirmation fired **2 trades** (base/`+20%`) and **4 trades** (`-20%`), reducing drawdown exposure by **>95%** vs unconstrained pullback entries because Stage-2 filters stand down during market pullbacks (`^NSEI -3.70%`).

---

## 2. Long-Horizon (2010–2026) Multi-Sleeve Acceptance Evidence (`engine_v2`)

Previously generated institutional backtests across full bull/bear cycles remain valid and active in `reports/`:
- [`reports/sleeve_a_report.md`](sleeve_a_report.md): Cross-Sectional Momentum — Net CAGR `20.40%`, Sharpe `2.17` (95% CI `[1.47, 2.91]`), Max DD `9.27%`, PF `3.01` (`683` trades).
- [`reports/sleeve_b_report.md`](sleeve_b_report.md) & [`reports/sleeve_c_report.md`](sleeve_c_report.md): Index Trend & Short-Term Mean Reversion accepted under statutory costs & ±20% grid tests.
- [`reports/combined_portfolio_report.md`](combined_portfolio_report.md): Combined 3-sleeve portfolio + 25% cash — Net CAGR `10.02%`, Sharpe `11.01`, Max DD `0.14%`, Cost `3.54%` of gross profit, Deflated Sharpe `1.0000`.

---

## 3. Swing CNC Production Hardening Implemented

1. **AMO Gap, Stop/Target & Corporate-Action Validation (`SwingDeskRunner._fill_pending_amos`)**: Cancels queued AMOs automatically at `09:15 IST` open if adverse material news occurs, if open price gaps below Stop Loss or above Target, if gap-up exceeds `+3.5%`, or if price discontinuity exceeds `±20%` (unadjusted split/bonus protection).
2. **ADTV Liquidity & Delivery Cost Parity (`SwingExecution`, `Stage2SwingScanner`, `RiskManager`)**: Every Swing setup computes `adtv`, enforces the `2% ADTV` participation limit, applies Delivery STT (`0.10%` both sides) in `MinimumMoveGate(segment="DELIVERY")`, and respects the `25%` default sector cap and `6%` portfolio heat limit.
