## Conflict Detection Report

### BLOCKERS (0)

None.

### WARNINGS (0)

None.

### INFO (3)

[INFO] Auto-resolved: SPEC > DOC on historical universe and data storage
  Found: c:/Users/KIIT/Desktop/projects/Tradng-Ai/docs/DATA_LAYER.md (DOC) documents V5 NIFTY 500 CSV loading via scripts/update_universe.py (data/nifty500.csv) and caching under data/cache; c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md (SPEC) mandates point-in-time monthly NIFTY 200 snapshots under data/research/ via app/universe_pit.py and refuses seeding from today's constituent list.
  Note: Per precedence SPEC > DOC, STRATEGY_SPEC.md governs the systematic research universe and data/research/ store; docs/DATA_LAYER.md V5 workflow is preserved in context.md as operational background.

[INFO] Auto-resolved: SPEC > DOC on corporate-action price adjustment
  Found: c:/Users/KIIT/Desktop/projects/Tradng-Ai/docs/DATA_LAYER.md (DOC) records V5 using auto_adjust=False for raw OHLC and defers split/bonus/dividend normalization to a future data-quality phase; c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md (SPEC) requires split/bonus-adjusted daily OHLCV with an adjusted flag and corporate-action log in data/research/.
  Note: Per precedence SPEC > DOC, STRATEGY_SPEC.md governs the research dataset schema for Sleeves A, B, and C, fulfilling the explicit corporate-action normalization noted in docs/DATA_LAYER.md.

[INFO] Auto-resolved: SPEC > DOC on backtesting engine and validation protocol
  Found: c:/Users/KIIT/Desktop/projects/Tradng-Ai/docs/BACKTESTING.md (DOC) describes V4 event-driven bar-by-bar backtesting with current-bar decisions and walk-forward testing; c:/Users/KIIT/Desktop/projects/Tradng-Ai/STRATEGY_SPEC.md (SPEC) specifies pure decide() at daily close with next-open simulate_fill(), 2010-01-01+ validation (block bootstrap CIs, deflated Sharpe, +/-20% parameter robustness), and disabling legacy desks (app/fno/, app/swing/, app/intraday/).
  Note: Per precedence SPEC > DOC, STRATEGY_SPEC.md governs engine_v2 execution semantics and acceptance gates; docs/BACKTESTING.md anti-lookahead and cost-inclusion rules remain consistent and preserved in context.md.
