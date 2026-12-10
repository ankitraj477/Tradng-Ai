import json
import time
import threading
from pathlib import Path

import pandas as pd

from .cache import MarketDataCache
from .manifest import DatasetManifest
from .provider import MarketDataProvider
from .validator import validate_history
from ..universe import Universe


class YFinanceProvider(MarketDataProvider):
    """
    Free public market-data provider using yfinance.

    Live-trading safety:
    - Only valid OHLCV data is accepted.
    - Live data must pass the freshness check.
    - Stale cached data is never silently used for live decisions.
    - Full-universe downloads are split into small chunks.
    - Every requested symbol gets a diagnostic classification.
    """

    def __init__(
        self,
        symbols=None,
        universe_file="data/nifty500.csv",
        cache=None,
        manifest=None,
        retries=2,
        max_age_seconds=420,
        min_fresh_data_coverage_pct=0.70,
        batch_size=50,
        batch_period="5d",
        batch_interval="5m",
        blocklist_file=None,
        delisted_threshold=3,
        blocklist_ttl_seconds=86400,
        rate_limit_cooldown_seconds=30.0,
    ):
        custom_symbols = symbols is not None
        if symbols is None:
            try:
                symbols = [
                    item.symbol
                    for item in Universe(
                        universe_file
                    ).load()
                ]
            except Exception:
                symbols = []

        self._symbols = list(symbols)
        # Scanner batch chunks serialize on _download_lock; single-symbol held quotes use _quote_lock
        # so protection stop/target lookups never queue behind a 500-symbol batch scan.
        self._download_lock = threading.RLock()
        self._quote_lock = threading.RLock()
        self._rate_lock = threading.RLock()
        self._consecutive_429 = 0
        self._circuit_open_until = 0.0
        self._rate_limit_cooldown_seconds = max(1.0, float(rate_limit_cooldown_seconds))
        self._delisted_threshold = max(1, int(delisted_threshold))
        self._blocklist_ttl_seconds = max(60.0, float(blocklist_ttl_seconds))
        self._unavailable_streaks = {}
        self._blocklist = {}
        if blocklist_file is not None:
            self._blocklist_path = Path(blocklist_file)
        elif not custom_symbols and universe_file:
            self._blocklist_path = Path(universe_file).parent / "symbol_blocklist.json"
        else:
            self._blocklist_path = None
        self._load_blocklist()

        self.cache = (
            cache or MarketDataCache()
        )

        self.manifest = (
            manifest or DatasetManifest()
        )

        self.retries = max(
            0,
            int(retries),
        )

        self.max_age_seconds = max(
            1,
            int(max_age_seconds),
        )

        self.min_fresh_data_coverage_pct = min(
            1.0,
            max(
                0.0,
                float(
                    min_fresh_data_coverage_pct
                ),
            ),
        )

        self.batch_size = max(
            1,
            int(batch_size),
        )

        self.batch_period = str(
            batch_period
        )

        self.batch_interval = str(
            batch_interval
        )

        self.last_batch_stats = (
            self._empty_batch_stats(0)
        )

    def symbols(self):
        return self._symbols

    # ======================================================
    # BATCH DIAGNOSTICS
    # ======================================================

    @staticmethod
    def _empty_batch_stats(
        requested
    ):
        return {
            "requested": int(
                requested
            ),
            "fresh_valid": 0,
            "stale": 0,
            "unavailable": 0,
            "invalid": 0,
            "blocklisted_skipped": 0,
            "rate_limited": False,
            "coverage_pct": 0.0,
            "coverage_ok": False,
            "timestamp": time.time(),
            "failed_symbols": [],
            "stale_symbols": [],
            "unavailable_symbols": [],
            "invalid_symbols": [],
        }

    def _load_blocklist(self):
        if not self._blocklist_path or not self._blocklist_path.exists():
            return
        try:
            data = json.loads(self._blocklist_path.read_text(encoding="utf-8"))
            now_ts = time.time()
            if isinstance(data, dict):
                self._blocklist = {
                    str(k): float(v)
                    for k, v in data.items()
                    if float(v) > now_ts
                }
        except Exception:
            self._blocklist = {}

    def _save_blocklist(self):
        if not self._blocklist_path:
            return
        try:
            self._blocklist_path.parent.mkdir(parents=True, exist_ok=True)
            now_ts = time.time()
            active = {k: v for k, v in self._blocklist.items() if v > now_ts}
            self._blocklist_path.write_text(json.dumps(active, indent=2), encoding="utf-8")
        except Exception:
            pass

    def active_blocklist(self):
        now_ts = time.time()
        with self._rate_lock:
            expired = [k for k, v in self._blocklist.items() if v <= now_ts]
            for k in expired:
                self._blocklist.pop(k, None)
            return set(self._blocklist.keys())

    @staticmethod
    def _is_rate_limit_error(exc):
        msg = str(exc or "").lower()
        return ("429" in msg) or ("too many requests" in msg) or ("rate limit" in msg)

    def _assert_circuit_closed(self):
        with self._rate_lock:
            remaining = self._circuit_open_until - time.time()
            if remaining > 0:
                raise RuntimeError(f"yfinance rate-limit circuit open ({remaining:.1f}s remaining)")

    def _record_download_success(self):
        with self._rate_lock:
            self._consecutive_429 = 0
            self._circuit_open_until = 0.0

    def _record_download_failure(self, exc):
        if not self._is_rate_limit_error(exc):
            return False
        with self._rate_lock:
            self._consecutive_429 += 1
            if self._consecutive_429 >= 2 or self.retries == 0:
                self._circuit_open_until = time.time() + self._rate_limit_cooldown_seconds
        return True

    def _record_failure(
        self,
        stats,
        symbol,
        kind,
    ):
        stats[kind] += 1
        stats[
            f"{kind}_symbols"
        ].append(symbol)

    # ======================================================
    # DATA NORMALIZATION
    # ======================================================

    @staticmethod
    def _normalize(df):
        if (
            df is None
            or df.empty
        ):
            return None

        required = {
            "Open",
            "High",
            "Low",
            "Close",
            "Volume",
        }

        # yfinance can return either:
        #
        # ('Ticker', 'Price')
        #
        # or:
        #
        # ('Price', 'Ticker')
        #
        # depending on the request/version.
        if isinstance(
            df.columns,
            pd.MultiIndex,
        ):
            flattened = []

            for column in df.columns:
                chosen = None

                for value in column:
                    value = str(value)

                    if value in required:
                        chosen = value
                        break

                flattened.append(
                    chosen
                    if chosen is not None
                    else str(
                        column[-1]
                    )
                )

            df = df.copy()
            df.columns = flattened

        else:
            df = df.copy()

            df.columns = [
                str(column)
                for column in df.columns
            ]

        if df.columns.duplicated().any():
            df = df.loc[:, ~df.columns.duplicated()]

        if not required.issubset(
            df.columns
        ):
            return None

        df = (
            df[
                [
                    "Open",
                    "High",
                    "Low",
                    "Close",
                    "Volume",
                ]
            ]
            .dropna()
            .copy()
        )

        if df.empty:
            return None

        if not isinstance(
            df.index,
            pd.DatetimeIndex,
        ):
            df.index = pd.to_datetime(
                df.index,
                errors="coerce",
            )

        df = df[
            ~df.index.isna()
        ].copy()

        if df.empty:
            return None

        # Normalize timestamps to UTC.
        if (
            getattr(
                df.index,
                "tz",
                None,
            )
            is None
        ):
            df.index = (
                df.index.tz_localize(
                    "UTC"
                )
            )
        else:
            df.index = (
                df.index.tz_convert(
                    "UTC"
                )
            )

        df = df.sort_index()

        return df

    def _validate(
        self,
        df,
        require_fresh=True,
        max_age_seconds=None,
    ):
        return validate_history(
            df,
            max_age_seconds=(
                max_age_seconds if max_age_seconds is not None else self.max_age_seconds
            ),
            require_fresh=(
                require_fresh
            ),
        )

    # ======================================================
    # SINGLE SYMBOL DOWNLOAD
    # ======================================================

    def _download(
        self,
        symbol,
        period,
        interval,
    ):
        self._assert_circuit_closed()
        with self._quote_lock:
            import yfinance as yf

            last_error = None

            for attempt in range(
                self.retries + 1
            ):
                try:
                    df = yf.download(
                        symbol,
                        period=period,
                        interval=interval,
                        auto_adjust=False,
                        progress=False,
                        threads=False,
                    )

                    if (
                        df is not None
                        and not df.empty
                    ):
                        self._record_download_success()
                        return df

                except Exception as exc:
                    last_error = exc
                    rate_limited = self._record_download_failure(exc)
                    if rate_limited and time.time() < self._circuit_open_until:
                        raise
                else:
                    rate_limited = False

                if (
                    attempt
                    < self.retries
                ):
                    delay = (0.5 * (2 ** attempt)) if (last_error is not None and self._is_rate_limit_error(last_error)) else (0.5 * (attempt + 1))
                    time.sleep(delay)

            if last_error is not None:
                raise last_error

            return None

    # ======================================================
    # SINGLE SYMBOL HISTORY
    # ======================================================

    def history(
        self,
        symbol,
        period="60d",
        interval="5m",
    ):
        """
        Return fresh live history.

        Stale cached data is NEVER used as a
        replacement for fresh live data.
        """
        is_daily_or_higher = str(interval).lower() in ("1d", "d", "1wk", "wk", "1mo", "mo", "1y")
        effective_max_age = 345600 if is_daily_or_higher else self.max_age_seconds

        try:
            df = self._download(
                symbol,
                period,
                interval,
            )

            df = self._normalize(
                df
            )

            if df is None:
                raise RuntimeError(
                    "empty or invalid "
                    f"live data for {symbol}"
                )

            ok, message = (
                self._validate(
                    df,
                    require_fresh=True,
                    max_age_seconds=effective_max_age,
                )
            )

            if not ok:
                raise RuntimeError(
                    "live data rejected "
                    f"for {symbol}: "
                    f"{message}"
                )

            self.cache.save(
                symbol,
                period,
                interval,
                df,
            )

            try:
                self.manifest.record(
                    "yfinance",
                    "ohlcv",
                    symbol,
                    df.index.min(),
                    df.index.max(),
                    len(df),
                    adjusted=False,
                )
            except Exception:
                pass

            if isinstance(getattr(self, "last_batch_stats", None), dict):
                self.last_batch_stats["timestamp"] = time.time()
            return df

        except Exception as exc:
            cached = self.cache.load(symbol, period, interval, max_age_seconds=effective_max_age)
            if cached is not None and not cached.empty:
                # BUG-007: Revalidate that cached frame satisfies freshness/coverage rules
                # and explicitly log a warning rather than silently serving stale data.
                try:
                    ok_cache, msg_cache = validate_history(
                        cached,
                        max_age_seconds=effective_max_age,
                        require_fresh=True,
                    )
                    if ok_cache:
                        import logging
                        logging.getLogger("tradng_ai.data").warning(
                            f"Live fetch failed for {symbol} ({exc}); using validated cache fallback."
                        )
                        return cached
                    else:
                        import logging
                        logging.getLogger("tradng_ai.data").warning(
                            f"Cache fallback for {symbol} failed validation: {msg_cache}"
                        )
                except Exception as val_exc:
                    import logging
                    logging.getLogger("tradng_ai.data").warning(
                        f"Cache fallback for {symbol} validation error ({val_exc})."
                    )
            raise RuntimeError(
                "no fresh live data "
                f"available for {symbol}: "
                f"{exc}"
            ) from exc

    # ======================================================
    # EXTRACT ONE SYMBOL FROM BATCH
    # ======================================================

    @staticmethod
    def _extract_symbol_frame(
        df,
        symbol,
    ):
        if (
            df is None
            or df.empty
        ):
            return None

        if isinstance(
            df.columns,
            pd.MultiIndex,
        ):
            for level in range(
                df.columns.nlevels
            ):
                values = {
                    str(value)
                    for value in (
                        df.columns
                        .get_level_values(
                            level
                        )
                    )
                }

                if symbol not in values:
                    continue

                try:
                    part = df.xs(
                        symbol,
                        axis=1,
                        level=level,
                    )

                    return part.copy()

                except (
                    KeyError,
                    IndexError,
                ):
                    continue

            return None

        # BUG FIX: If df.columns is flat (not MultiIndex), only return if symbol matches metadata.
        # NEVER blindly return df.copy() for arbitrary symbols to prevent cross-symbol contamination!
        if hasattr(df, "attrs") and df.attrs.get("symbol") == symbol:
            return df.copy()

        return None

    # ======================================================
    # CHUNK DOWNLOAD
    # ======================================================

    def _download_many_chunk(
        self,
        symbols,
        period,
        interval,
    ):
        self._assert_circuit_closed()
        with self._download_lock:
            import yfinance as yf

            last_error = None

            for attempt in range(
                self.retries + 1
            ):
                try:
                    df = yf.download(
                        symbols,
                        period=period,
                        interval=interval,
                        auto_adjust=False,
                        progress=False,
                        threads=True,
                        group_by="ticker",
                    )

                    if (
                        df is not None
                        and not df.empty
                    ):
                        self._record_download_success()
                        return df

                except Exception as exc:
                    last_error = exc
                    rate_limited = self._record_download_failure(exc)
                    if rate_limited and time.time() < self._circuit_open_until:
                        raise

                if (
                    attempt
                    < self.retries
                ):
                    delay = (0.5 * (2 ** attempt)) if (last_error is not None and self._is_rate_limit_error(last_error)) else (0.5 * (attempt + 1))
                    time.sleep(delay)

            if last_error is not None:
                raise last_error

            return None

    @staticmethod
    def _is_stale_failure(
        message
    ):
        return str(
            message
        ).startswith(
            "stale data:"
        )

    # ======================================================
    # BATCH HISTORY
    # ======================================================

    def history_many(
        self,
        symbols,
        period=None,
        interval=None,
    ):
        """
        Fetch many symbols using small yfinance chunks.

        Default live scanner request:

            5 days
            5 minute bars
            50 symbols per batch

        This is intentionally different from history(),
        because the scanner needs recent intraday bars rather
        than 60 days of data for every symbol on every cycle.

        No stale cache fallback is allowed.
        """

        raw_requested = list(
            dict.fromkeys(
                symbols or []
            )
        )

        blocked = self.active_blocklist()
        requested = [s for s in raw_requested if s not in blocked]
        skipped_count = len(raw_requested) - len(requested)

        period = str(
            period
            or self.batch_period
        )

        interval = str(
            interval
            or self.batch_interval
        )

        stats = (
            self._empty_batch_stats(
                len(requested)
            )
        )
        stats["blocklisted_skipped"] = skipped_count

        self.last_batch_stats = stats

        if not requested:
            stats["timestamp"] = time.time()
            stats[
                "coverage_pct"
            ] = 0.0 if raw_requested else 1.0

            stats[
                "coverage_ok"
            ] = not bool(raw_requested)

            return {}

        output = {}

        # --------------------------------------------------
        # PROCESS SMALL CHUNKS
        # --------------------------------------------------

        for start in range(
            0,
            len(requested),
            self.batch_size,
        ):
            chunk = requested[
                start:
                start + self.batch_size
            ]

            try:
                raw = (
                    self._download_many_chunk(
                        chunk,
                        period,
                        interval,
                    )
                )

            except Exception as chunk_exc:
                if self._is_rate_limit_error(chunk_exc) or "rate-limit circuit" in str(chunk_exc).lower():
                    stats["rate_limited"] = True
                # Entire failed chunk is considered
                # unavailable.
                #
                # We deliberately do not use cache here, and do NOT blocklist symbols on chunk transport errors.
                for symbol in chunk:
                    self._record_failure(
                        stats,
                        symbol,
                        "unavailable",
                    )

                continue

            # --------------------------------------------------
            # VALIDATE EVERY SYMBOL IN THE CHUNK
            # --------------------------------------------------
            chunk_unavailable = []
            chunk_had_data = False

            for symbol in chunk:

                try:
                    part = (
                        self._extract_symbol_frame(
                            raw,
                            symbol,
                        )
                    )

                    if (
                        part is None
                        or part.empty
                    ):
                        self._record_failure(
                            stats,
                            symbol,
                            "unavailable",
                        )
                        chunk_unavailable.append(symbol)

                        continue

                    normalized = (
                        self._normalize(
                            part
                        )
                    )

                    if (
                        normalized is None
                    ):
                        self._record_failure(
                            stats,
                            symbol,
                            "unavailable",
                        )
                        chunk_unavailable.append(symbol)

                        continue

                    ok, message = (
                        self._validate(
                            normalized,
                            require_fresh=True,
                        )
                    )

                    if not ok:

                        if (
                            self._is_stale_failure(
                                message
                            )
                        ):
                            self._record_failure(
                                stats,
                                symbol,
                                "stale",
                            )
                        else:
                            self._record_failure(
                                stats,
                                symbol,
                                "invalid",
                            )
                        chunk_had_data = True

                        continue

                    # --------------------------------------------------
                    # FRESH DATA ONLY
                    # --------------------------------------------------
                    chunk_had_data = True
                    self._unavailable_streaks.pop(symbol, None)

                    self.cache.save(
                        symbol,
                        period,
                        interval,
                        normalized,
                    )

                    try:
                        self.manifest.record(
                            "yfinance",
                            "ohlcv",
                            symbol,
                            normalized.index.min(),
                            normalized.index.max(),
                            len(normalized),
                            adjusted=False,
                        )
                    except Exception:
                        pass

                    output[
                        symbol
                    ] = normalized

                    stats[
                        "fresh_valid"
                    ] += 1

                except Exception:
                    self._record_failure(
                        stats,
                        symbol,
                        "unavailable",
                    )
                    chunk_unavailable.append(symbol)

            if chunk_had_data and chunk_unavailable:
                blocklist_updated = False
                with self._rate_lock:
                    for dead_sym in chunk_unavailable:
                        cnt = self._unavailable_streaks.get(dead_sym, 0) + 1
                        self._unavailable_streaks[dead_sym] = cnt
                        if cnt >= self._delisted_threshold:
                            self._blocklist[dead_sym] = time.time() + self._blocklist_ttl_seconds
                            blocklist_updated = True
                if blocklist_updated:
                    self._save_blocklist()

        # --------------------------------------------------
        # FINAL DIAGNOSTICS
        # --------------------------------------------------

        stats[
            "failed_symbols"
        ] = sorted(
            set(
                stats[
                    "stale_symbols"
                ]
            )
            |
            set(
                stats[
                    "unavailable_symbols"
                ]
            )
            |
            set(
                stats[
                    "invalid_symbols"
                ]
            )
        )

        stats[
            "coverage_pct"
        ] = (
            stats[
                "fresh_valid"
            ]
            / stats[
                "requested"
            ]
            if stats[
                "requested"
            ]
            else 1.0
        )

        stats[
            "coverage_ok"
        ] = (
            stats[
                "coverage_pct"
            ]
            >= self.min_fresh_data_coverage_pct
        )

        stats["timestamp"] = time.time()

        self.last_batch_stats = (
            stats
        )

        return output

    # ======================================================
    # QUOTE
    # ======================================================

    def quote(
        self,
        symbol,
    ):
        """
        Return the latest fresh 5-minute quote.

        Stale cached data is never returned.
        """

        df = self.history(
            symbol,
            period="5d",
            interval="5m",
        )

        if (
            df is None
            or df.empty
        ):
            raise RuntimeError(
                "no quote data "
                f"available for {symbol}"
            )

        timestamp = (
            df.index[-1]
        )

        if (
            getattr(
                timestamp,
                "tzinfo",
                None,
            )
            is None
        ):
            timestamp = (
                timestamp.tz_localize(
                    "UTC"
                )
            )
        else:
            timestamp = (
                timestamp.tz_convert(
                    "UTC"
                )
            )

        curr_price = float(df["Close"].iloc[-1])
        last_date = df.index[-1].date()
        today_bars = df[df.index.date == last_date]
        prev_day_bars = df[df.index.date < last_date]

        if not prev_day_bars.empty:
            prev_close = float(prev_day_bars["Close"].iloc[-1])
        else:
            prev_close = float(today_bars["Open"].iloc[0]) if not today_bars.empty else float(df["Open"].iloc[0])

        change_pct = round(((curr_price - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        day_open = float(today_bars["Open"].iloc[0]) if not today_bars.empty else float(df["Open"].iloc[-1])
        day_high = float(today_bars["High"].max()) if not today_bars.empty else float(df["High"].iloc[-1])
        day_low = float(today_bars["Low"].min()) if not today_bars.empty else float(df["Low"].iloc[-1])
        day_volume = float(today_bars["Volume"].sum()) if not today_bars.empty else float(df["Volume"].iloc[-1])

        return {
            "symbol": symbol,
            "price": curr_price,
            "open": day_open,
            "high": day_high,
            "low": day_low,
            "volume": day_volume,
            "change_pct": change_pct,
            "timestamp": (
                timestamp.to_pydatetime()
            ),
        }

    def option_chain(self, index_name: str, expiry: str = None):
        """Return live normalized NSE option chain snapshot for NIFTY / BANKNIFTY."""
        from ..fno.option_chain_feed import fetch_live_option_chain
        return fetch_live_option_chain(index_name=index_name, expiry=expiry)