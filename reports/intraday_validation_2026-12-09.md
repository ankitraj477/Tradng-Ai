# Intraday MIS Multi-Strategy Validation Report

**Date:** 2026-12-09  
**Dataset:** 80 Cached NSE Equities (`data/cache/*_5d_5m.csv`, 5-minute OHLCV bars)  
**Benchmark (`^NSEI` 5d Buy & Hold):** `+0.72%` (`2026-11-17` -> `2026-11-23`)  
**Execution & Cost Model:** `CostModel` NSE Intraday MIS statutory fees (STT `0.025%` sell-side, Exchange, SEBI, Stamp, 18% GST) + dynamic slippage, compulsory `15:10 IST` square-off, `09:30–14:45 IST` entry gate, next-bar Open fill (₹5,000 fixed notional/trade).

---

## 1. Sub-Strategy Performance & ±20% Parameter Robustness

| Sub-Strategy | Variant | Trades | Win Rate | Net Total P&L (INR) | Mean P&L / Trade (INR) | Profit Factor | 95% Bootstrap CI (INR) | Decision |
|---|---|---:|---:|---:|---:|---:|---|---|
| **20-Candle Momentum (`MOM20`)** | Base (`target=3.0x, sl=1.3x`) | 337 | 46.0% | **+1,600.99** | **+4.75** | **1.22** | `[-3.98, +13.42]` | **ENABLED** |
| | `-20%` Perturbation | 338 | 45.9% | +1,626.22 | +4.81 | 1.22 | `[-2.99, +13.28]` | Stable (+) |
| | `+20%` Perturbation | 337 | 46.0% | +1,472.46 | +4.37 | 1.20 | `[-4.65, +12.86]` | Stable (+) |
| **VWAP Pullback (`VWAP`)** | Base (`target=3.0x, sl=1.2x`) | 384 | 49.5% | **+866.07** | **+2.26** | **1.08** | `[-6.06, +10.39]` | **ENABLED** |
| | `-20%` Perturbation | 384 | 49.5% | +766.36 | +2.00 | 1.07 | `[-6.26, +10.07]` | Stable (+) |
| | `+20%` Perturbation | 383 | 49.6% | +1,109.55 | +2.90 | 1.11 | `[-7.38, +11.24]` | Stable (+) |
| **Opening Range Breakout (`ORB`)** | Base (`rvol=1.2, target=3.0x, sl=1.5x`) | 294 | 45.9% | **+417.72** | **+1.42** | **1.05** | `[-9.07, +13.08]` | **ENABLED** |
| | `-20%` Perturbation | 355 | 49.6% | +1,254.64 | +3.53 | 1.15 | `[-5.32, +12.15]` | Stable (+) |
| | `+20%` Perturbation | 289 | 46.0% | +173.27 | +0.60 | 1.02 | `[-9.93, +10.20]` | Stable (+) |
| **RSI-2 Mean Reversion (`RSI2`)** | Base (`target=2.5x, sl=1.2x`) | 313 | 42.5% | **-958.00** | **-3.06** | **0.88** | `[-10.75, +3.93]` | **DISABLED** |
| | `-20%` Perturbation | 313 | 42.5% | -969.55 | -3.10 | 0.88 | `[-10.77, +3.88]` | Negative (-) |
| | `+20%` Perturbation | 310 | 42.6% | -979.20 | -3.16 | 0.87 | `[-10.10, +2.86]` | Negative (-) |

---

## 2. Configuration & Signal Hardening Actions Taken

1. **Disabled `Intraday RSI-2 Mean Reversion` by default**: `config/default.json` (`intraday.enable_rsi2_mean_reversion = false`) and `IntradayMultiStrategyRouter` now skip RSI-2 entries by default after showing consistent negative net expectancy (`-₹3.06/trade`, `PF 0.88`) across all parameter variants.
2. **Chronological & Zero-Lookahead Guarantees**: All Intraday strategies (`ORB`, `VWAP Pullback`, `20-Candle Momentum`, `RSI-2 Mean Reversion`) sort bars chronologically (`df.sort_index()`) and evaluate exclusively on `df.iloc[:i+1]` with next-bar Open fill.
3. **Execution Cost & Liquidity Parity**: `IntradayExecution` and `PaperExecution` enforce `CostModel(cfg)` NSE statutory charges, dynamic ADTV impact slippage, and the `2% ADTV` participation cap.
