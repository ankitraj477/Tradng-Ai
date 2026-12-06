# Synthesized Context

Running notes extracted from classified `DOC` files, keyed by topic with source attribution.

## V4 Backtesting Rules and Anti-Lookahead Safeguards
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/docs/BACKTESTING.md
- notes:
  - V4 uses an event-driven bar-by-bar approach.
  - Indicators are computed only from historical bars.
  - A trade decision is made at the current bar using information available through that bar.
  - No future close/high/low is used to generate the same-bar signal.
  - Walk-forward testing keeps test windows separate from prior training windows.
  - Results must include slippage and fees.
  - *Precedence note (`SPEC > DOC`):* `STRATEGY_SPEC.md` (`SPEC`) specifies next-open fills after daily close decisions via pure `decide()` and `simulate_fill()`, plus `2010-01-01`+ block-bootstrap/deflated-Sharpe validation for `engine_v2`.

## V4 Data Caveats and Six-Step Validation Workflow
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/docs/BACKTESTING.md
- notes:
  - A backtest is not proof of future profitability. Free historical data may contain survivorship, corporate-action, timestamp, or completeness limitations. A serious experiment should record the data source and period for every run.
  - Required validation before trusting a strategy:
    1. Backtest.
    2. Walk-forward test.
    3. Compare with NIFTY 50 buy-and-hold.
    4. Test multiple market regimes.
    5. Paper trade prospectively.
    6. Only compare strategies after transaction costs.

## V5 NIFTY 500 Universe and Cache Workflow
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/docs/DATA_LAYER.md
- notes:
  - The current official NIFTY 500 page provides a downloadable constituent CSV. NIFTY 500 represents the top 500 companies based on full market capitalisation from the eligible universe. The index is reviewed periodically, so the system does not hard-code a permanent list.
  - Workflow:
    1. Download the current NIFTY 500 constituent CSV from the official NSE/Nifty Indices page.
    2. Run `python scripts/update_universe.py <file>`.
    3. The provider loads symbols from `data/nifty500.csv`.
    4. Market history is cached under `data/cache`.
    5. If fresh data cannot be obtained, the live engine validates the data and refuses to trade rather than silently using stale prices.
  - The repository's small CSV remains a development fixture; production/live mode should use an officially downloaded constituent file and record its effective date in the dataset manifest.
  - *Precedence note (`SPEC > DOC`):* `STRATEGY_SPEC.md` (`SPEC`) supersedes CSV universe seeding with dated point-in-time NIFTY 200 snapshots stored under `data/research/` via `app/universe_pit.py`.

## V5 Historical Data, Corporate Actions, and Survivorship Bias Warning
- source: c:/Users/KIIT/Desktop/projects/Tradng-Ai/docs/DATA_LAYER.md
- notes:
  - V5 uses `auto_adjust=False` so raw OHLC data is not silently transformed. Corporate-action-aware research must explicitly document whether adjusted or unadjusted prices are used. Do not mix the two in a backtest.
  - A future data-quality phase should ingest split/bonus/dividend events into a separate corporate-actions table and normalize historical datasets explicitly.
  - Survivorship warning: The current constituent file is the current universe. It must NOT be used as the historical universe for old backtests, because that creates survivorship bias. Historical backtests need date-effective constituent snapshots.
  - *Precedence note (`SPEC > DOC`):* `STRATEGY_SPEC.md` (`SPEC`) mandates split/bonus-adjusted daily OHLCV with an `adjusted` flag and corporate-action log under `data/research/` for Sleeves A, B, and C.
