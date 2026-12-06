---
last_mapped_commit: 8ed1340b0f5e0b189676e2feacc7d59423f318d5
last_mapped_at: 2026-12-06
---
# Coding Conventions

**Analysis Date:** 2026-12-06

## Naming Patterns

**Files & Modules:**
- Use `snake_case.py` for all Python modules across `app/`, `tests/`, and `scripts/` (e.g., `app/exchange_rules.py`, `app/strategy_interface.py`, `app/intraday/orb_strategy.py`).
- Place desk-specific logic inside dedicated subpackages: `app/intraday/`, `app/swing/`, `app/fno/`, and systematic research sleeves inside `app/sleeves/` and `app/engine_v2/`.
- Name standalone CLI entrypoints at the repository root `run_<target>.py` (`run.py`, `run_dashboard.py`, `run_intraday.py`, `run_swing.py`, `run_fno.py`).

**Classes & Protocols:**
- Use `PascalCase` for classes and dataclasses (e.g., `TradingEngine`, `PaperExecution`, `CostModel`, `StrategyConfig`, `DeskStrategyRouter`, `Ledger`, `Fill`, `Proposal`).
- Prefix abstract base classes with `Abstract` or `Base` (`AbstractBrokerAdapter` in `app/broker/base.py`, `BaseDeskStrategy` in `app/strategy_interface.py`, `BaseStrategy` in `app/pattern_strategies.py`).
- Name desk runners `<Desk>DeskRunner` (`IntradayDeskRunner`, `SwingDeskRunner`, `FnoDeskRunner`) and execution classes `<Desk>Execution` (`IntradayExecution`, `SwingExecution`, `FNOExecution`/`FnoExecution`).

**Functions & Variables:**
- Use `snake_case` for functions, methods, and variables (e.g., `round_to_tick`, `portfolio_metrics`, `load_strategy_config`, `evaluate_market_fitness`).
- Use `UPPER_SNAKE_CASE` for module-level constants (`IST`, `OPEN`, `CLOSE`, `PREOPEN`, `REQUIRED_SECTIONS`, `SCHEMA`).
- Prefix private helper functions and internal attributes with a single underscore (`_load_holidays`, `_slip`, `_validate`, `_conn`, `_local`).

**Database & Proposal Dictionaries:**
- Use uppercase canonical string literals for sides and product types: `action` in `("BUY", "SELL", "SHORT", "COVER")`, `side` in `("LONG", "SHORT", "SELL")`, `product_type` in `("INTRADAY", "SWING", "FNO")`.
- Key multi-sleeve positions by `(sleeve, symbol)` in both SQLite (`app/schema.py` `PRIMARY KEY (sleeve, symbol)`) and in-memory ledgers (`app/engine_v2/ledger.py`). Single-book desk positions default `sleeve="core"`.

## Code Style

**Formatting & Linting:**
- No `.prettierrc`, `pyproject.toml`, `ruff.toml`, `.flake8`, or `mypy.ini` configuration is enforced at the repo root; follow standard PEP 8 style with 4-space indentation and UTF-8 file encoding (`encoding="utf-8"` on all `open()` / `read_text()` / `write_text()` calls).
- Use `pathlib.Path` with `Path(__file__).resolve().parent` / `.parents[1]` for repo-relative path resolution instead of relative string paths (see `app/config.py`, `app/logger.py`, `app/strategy_config.py`).
- Use `typing` annotations (`Dict`, `Any`, `Optional`, `List`, `Tuple`, `Union`) on public interfaces, dataclasses, and v2/desk modules (`app/strategy_interface.py`, `app/exchange_rules.py`, `app/engine_v2/ledger.py`).

**Timezones & Daily Boundaries:**
- Always use `zoneinfo.ZoneInfo("Asia/Kolkata")` (`IST`) for Indian market hours, intraday timestamps, log timestamps, and daily PnL boundaries (`app/market_hours.py`, `app/logger.py`, `app/db.py`).
- Store persistence timestamps in UTC ISO-8601 (`datetime.now(timezone.utc).isoformat()` via `app/db.py` `now()`), and compute IST daily boundaries via `now_ist_date()` or SQLite `+330 minutes` offset (`app/db.py` `trades_today()`).

## Logging (`tradng_ai` Logger & `db.log`)

**Centralized Logger Hierarchy:**
- Initialize logging once at process entrypoints using `setup_logging(cfg=None, log_level=None, force=False)` from `app/logger.py` (see `run.py`).
- Retrieve module loggers via `get_logger(name)` from `app/logger.py` or `logging.getLogger("tradng_ai.<subpackage>")` (e.g., `app/broker/factory.py`). `get_logger("foo")` automatically namespaces under `tradng_ai.foo` and initializes handlers if `_INITIALIZED` is `False`.
- `tradng_ai` configures `propagate = False`, formats timestamps in IST (`ISTFormatter`), writes to console plus a rotating file `logs/trading.log` (`10 MB` max, 5 backups by default), and respects `LOG_LEVEL` env var overrides.

```python
from app.logger import get_logger

logger = get_logger("broker.factory")  # resolves to "tradng_ai.broker.factory"
logger.info("Operating in 100% paper simulation mode.")
```

**Dual Event Persistence (`db.log`):**
- Inside trading runners, execution engines, API endpoints, and risk gates that hold a `DB` instance, call `self.db.log(level, message, max_rows=2000)` (`app/db.py`).
- `db.log()` performs two actions:
  1. Pipes the message to `get_logger("db")` (mapping `"WARN"`/`"warn"` to `warning`).
  2. Inserts the row into the SQLite `events` table using `execute_with_retry()` (exponential backoff on `locked`/`busy` `OperationalError`) and prunes older rows beyond `max_rows`.

```python
# In execution / runner / API classes holding self.db:
self.db.log("WARN", f"ORDER REJECTED by exchange rules: {val['reason']}")
self.db.log("INFO", f"[Intraday Desk] Starting cycle at {now.strftime('%H:%M:%S')} IST")
```

- Always use `read_recent_logs(max_lines=150)` in `app/logger.py` when serving tail logs to the dashboard `/api/logs` endpoint (`app/api/ops.py`).

## Configuration Access

**Two-Tier Config Architecture:**
1. **Runtime & Execution Config (`config/default.json` + `.env`):**
   - Load via `load_config()` in `app/config.py`, which calls `load_dotenv(ROOT / ".env")`, reads `config/default.json`, and overlays typed environment variables (`STARTING_CAPITAL`, `TARGET_CAPITAL`, `LIVE_DATA`, `USE_CPP_SCANNER`, `ALLOW_SHORTS`, `DATABASE_PATH`, etc.).
   - Access nested keys defensively with `.get()` defaults so tests and runners can pass partial config dicts:
     ```python
     enforce_hours = (
         self.cfg.get("execution", {}).get("enforce_market_hours", False)
         or self.cfg.get("enforce_market_hours", False)
         or self.cfg.get("live_data", False)
     )
     ```
2. **Institutional Strategy & Statutory Schedule Config (`config/strategy.json`):**
   - Load via `load_strategy_config(path="config/strategy.json")` in `app/strategy_config.py`, returning a validated `StrategyConfig` object.
   - Follow **Rule 0** (`app/strategy_config.py`): do not hard-code contract lot sizes, STT effective-date schedules, or exchange holidays in code. Resolve them dynamically through `StrategyConfig`:
     - `cfg.get_lot_size("NIFTY", asof)` — temporal lookup over `lot_schedule`.
     - `cfg.get_stt_rate(segment, asof, side)` — temporal lookup over statutory STT changes (e.g., `2026-04-01` options/futures rate updates).
     - `cfg.assert_weekly_allowed(symbol)` — enforces exchange facts (raises `ValueError` for `BANKNIFTY` weekly options).

**Dynamic Runtime Settings in SQLite:**
- Persist operator-mutable settings (`auto_trading`, `capital_allocation`, `last_swing_held_date`) in the `system_settings` table via `db.get_setting()` / `db.set_setting()` (`app/db.py`), not in JSON files.

## Accounting & Strategy Interfaces

**Canonical Accounting (`app/accounting.py` & `app/engine_v2/ledger.py`):**
- Compute all live/paper portfolio metrics through `portfolio_metrics(account, positions, short_margin_pct=0.25)` in `app/accounting.py`.
  - Tolerate `None` or `{}` account dicts defensively (`account = account or {}`).
  - Distinguish F&O spread/condor margin deductions (`entry_cost` added back to `equity` as `fno_margin`) from directional long option buys (`is_long_option_position(p)`, valued via `long_value`).
  - Deduct `reserved_margin` (`entry_price * qty * short_margin_pct`) from `cash` when computing `available_cash`.
- Persist cash changes inside transactions using atomic SQL deltas (`UPDATE account SET cash = cash - ? WHERE id = 1`) rather than read-modify-write overwrites (`app/execution.py`, `app/intraday/execution.py`, `app/swing/execution.py`, `app/fno/execution.py`).
- For v2 systematic sleeves and backtests, route all fills through `Ledger.execute_fill(Fill(...))` in `app/engine_v2/ledger.py` and verify the conservation invariant with `ledger.assert_invariants()`:
  `cash + marked_entry_value == starting_capital + realized_pnl - open_entry_costs`.

**Multi-Desk Strategy Interface (`app/strategy_interface.py` & `app/strategy_router.py`):**
- All multi-desk strategies (F&O, Intraday, Swing) implement `BaseDeskStrategy` (`app/strategy_interface.py`):
  - `evaluate_market_fitness(self, context: Dict[str, Any]) -> float`: returns a suitability score clamped in `[0.0, 1.0]`.
  - `propose(self, target: str, context: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]`: returns a structured proposal dict or `None`.
- Register desk strategies in `DeskStrategyRouter` (`app/strategy_router.py`), which selects the highest-fitness strategy per desk (`route_fno`, `route_intraday`, `route_swing`) and logs the dispatch via `self.db.log(...)`.
- Standard proposal dictionary keys returned by `propose()` / `decide()` (`app/strategy.py`, `app/pattern_strategies.py`, `app/intraday/orb_strategy.py`, `app/swing/pullback_strategy.py`):
  `symbol`, `action` (`"BUY"`/`"SHORT"`), `side` (`"LONG"`/`"SHORT"`), `price`, `stop_loss`, `target`, `atr`, `confidence`, `strategy`, `reason` (plus optional `risk_reward`, `product_type`, `sector`).

**Pure V2 Sleeve & Simulation Contract (`app/engine_v2/simulate.py`, `app/sleeves/`):**
- Systematic sleeve `decide()` functions (`app/sleeves/momentum.py`, `app/sleeves/meanrev.py`, `app/sleeves/trend.py`) must remain pure and deterministic: no wall-clock `datetime.now()`, no network calls, and strict anti-lookahead slicing (`iloc[:-1]` when computing reference highs/lows, as in `app/pattern_strategies.py`).
- Produce `Proposal` dataclasses and pass them to `simulate_fill(proposal, next_bar, adtv20, cost_model, asof_date)` (`app/engine_v2/simulate.py`), which enforces next-open fills, ADTV participation caps (`<= 2%`), and `CostModel` deductions (`app/costs.py`).

## Exchange Rules & Tick Rounding

**Mandatory NSE/BSE Microstructure Normalization (`app/exchange_rules.py`):**
- Round every order entry price, slippage-adjusted fill price, stop-loss, and target price to the Indian 5-paise (`₹0.05`) tick grid using `round_to_tick(price, tick=0.05)` before persisting or placing orders.
  - Implementation uses `decimal.Decimal` with `ROUND_HALF_UP` to avoid IEEE-754 float drift (`1450.37 -> 1450.35`, `1450.38 -> 1450.40`). Non-positive or `None` prices return `0.0`.
- Validate orders prior to execution via `validate_order_microstructure(symbol, action, price, stop_loss=None, target=None, prev_close=None)` (`app/exchange_rules.py`):
  - Normalizes `price`, `stop_loss`, and `target` to `₹0.05` ticks.
  - Checks `is_circuit_locked(current_price, prev_close, band_pct=0.20, tolerance=0.002)`: rejects `BUY`/`LONG` orders near Upper Circuit and `SHORT`/`SELL` orders near Lower Circuit.
- Apply `round_to_tick` across all execution paths (`PaperExecution` in `app/execution.py`, `IntradayExecution` in `app/intraday/execution.py`, `SwingExecution` in `app/swing/execution.py`, `FNOExecution`/`FnoExecution` in `app/fno/execution.py`, and `simulate_fill` in `app/engine_v2/simulate.py`).

## Git Version Bumping Hook

**Single Source of Truth:**
- Maintain the canonical application version in two synchronized files:
  1. `VERSION` (plain text semver, e.g., `7.3.11`)
  2. `app/version.py` (`__version__ = "7.3.11"` and `VERSION = __version__`)
- All UI templates (`?v={{ version }}`, `PRO v{{ version }}`), API endpoints (`/health`, `/api/state`), and startup banners (`run.py`, `run_dashboard.py`) read `__version__` dynamically (`app/dashboard.py`, `.agents/rules/version_increment.md`).

**Pre-Commit Automation:**
- Enable the version-controlled hook directory once per clone via:
  ```bash
  python scripts/install_hooks.py
  ```
  This sets `git config core.hooksPath .githooks`.
- `.githooks/pre-commit` executes `python scripts/bump_version.py --stage` before every `git commit`:
  - Inspects `git diff --cached --name-only`; if `VERSION` or `app/version.py` is already staged (e.g., after a manual `--minor` or `--major` bump), skips double-bumping.
  - Otherwise increments the patch version, rewrites both `VERSION` and `app/version.py`, and stages them into the commit via `git add VERSION app/version.py`.
- Use `scripts/bump_version.py` flags for explicit bumps: `--patch` (default), `--minor`, `--major`, `--set <ver>`, `--check`.

## Error Handling & Concurrency

- **SQLite Concurrency:** `DB` (`app/db.py`) enables `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=30000`, `PRAGMA synchronous=NORMAL`, and per-thread connections via `threading.local()` (or a shared connection with `check_same_thread=False` for `:memory:`). Wrap contended writes in `db.execute_with_retry(fn, max_retries=5, base_delay=0.05)`.
- **Security & Fail-Closed Auth:** Dashboard mutating endpoints (`/api/auto-trading/toggle`, `/api/kill-switch/flatten`, etc. in `app/api/ops.py`) gate access with `is_authorized()` (`app/api/auth.py`), which validates bearer/header/cookie tokens via `hmac.compare_digest` and fails closed when `dashboard.fail_closed` is `true`.
- **Defensive Account & Paper-Only Guarantees:** Execution engines (`app/execution.py`, `app/intraday/execution.py`, `app/swing/execution.py`, `app/fno/execution.py`) execute `INSERT OR IGNORE INTO account ...` defensively inside transactions if the `account` row is missing, and `get_broker_adapter()` (`app/broker/factory.py`) overrides live brokers with `PaperBrokerAdapter` whenever `runtime.paper_only` defaults to `True`.

---

*Convention analysis: 2026-12-06*
