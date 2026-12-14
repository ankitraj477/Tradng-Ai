import time
import threading

from .config import load_config
from .db import DB
from .market_hours import (
    market_open,
    market_phase,
    holiday_name,
    now_ist,
)
from .data.demo_provider import DemoProvider
from .data.nifty500_provider import Nifty500Provider
from .data.validator import validate_history
from .indicators import indicators
from .scanner import Scanner
from .ai_trader import AITrader
from .portfolio import PortfolioManager
from .risk import RiskManager
from .execution import PaperExecution
from .regime import detect
from .learning import LearningEngine
from .news import NewsProvider
from .event_classifier import EventClassifier
from .symbol_resolver import SymbolResolver
from .news_archive import NewsArchive
from .global_markets import GlobalMarketScanner
from .market_intelligence import MarketIntelligence
from .position_manager import PositionManager
from .selection import CandidateSelector
from .accounting import portfolio_metrics
from .runtime import preflight
from .intraday.timing import IntradayTimingManager
from .ops.kill_switch import CentralKillSwitch
from .ops.alerts import build_alert_manager


class TradingEngine:

    def __init__(self, live=False, cfg=None, db=None, provider=None):
        self.cfg = cfg or load_config()

        # live=True enables live MARKET DATA only.
        # Execution remains paper-only.
        self.cfg["live_data"] = (
            live or self.cfg.get("live_data", False)
        )

        self.db = db or DB(
            self.cfg.get("database_path", "data/trader.db")
        )

        self.db.ensure_account(
            self.cfg.get("capital", {}).get("starting", 100000.0),
            self.cfg.get("capital", {}).get("target", 5000000.0),
        )



        # --------------------------------------------------
        # DATA PROVIDER
        # --------------------------------------------------

        if provider is not None:
            self.provider = provider
        elif self.cfg.get("live_data"):
            market_cfg = self.cfg.get("market", {})

            self.provider = Nifty500Provider(
                max_age_seconds=market_cfg.get(
                    "live_data_max_age_seconds",
                    420,
                ),
                min_fresh_data_coverage_pct=market_cfg.get(
                    "min_fresh_data_coverage_pct",
                    0.70,
                ),
            )
        else:
            self.provider = DemoProvider()

        # --------------------------------------------------
        # NIFTY 500 UNIVERSE GUARD
        # --------------------------------------------------

        self.universe_ready = True
        self.universe_reason = "demo universe"

        if self.cfg["live_data"]:
            self.refresh_universe_guard()

        # --------------------------------------------------
        # CORE COMPONENTS
        # --------------------------------------------------

        market_cfg = self.cfg.get("market", {})
        if not isinstance(market_cfg, dict):
            market_cfg = {}

        self.scanner = Scanner(
            market_cfg.get("max_candidates", 20),
            self.cfg.get("use_cpp_scanner", False),
            self.cfg.get(
                "cpp_scanner_path",
                "",
            ),
        )

        self.learning = LearningEngine(
            self.db,
            self.cfg,
        )

        self.news_classifier = EventClassifier()
        self.symbol_resolver = SymbolResolver()
        self.news_archive = NewsArchive()
        self.news = NewsProvider(
            archive=self.news_archive,
            resolver=self.symbol_resolver,
            classifier=self.news_classifier,
            blocking_default=False,
        )

        self.global_scanner = GlobalMarketScanner(self.provider)

        self.intel = MarketIntelligence(
            self.news,
            self.cfg,
            global_scanner=self.global_scanner,
        )

        self.ai = AITrader(
            self.learning,
            self.cfg,
        )

        self.pm = PortfolioManager(
            self.db,
            self.cfg,
        )

        self.risk = RiskManager(
            self.db,
            self.cfg,
        )

        # Paper-only execution.
        self.exec = PaperExecution(
            self.db,
            self.cfg,
        )

        self.positions = PositionManager(
            self.db,
            self.exec,
            self.provider,
            self.cfg,
        )

        self.selector = CandidateSelector(
            self.learning,
            (self.cfg.get("risk") or {}).get(
                "max_sector_exposure_pct",
                0.40,
            ),
        )

        self.timing = IntradayTimingManager()

        self.alerts = build_alert_manager(self.cfg)
        self.kill_switch = CentralKillSwitch(
            self.db,
            self.exec,
            self.provider,
            self.cfg,
            alert_manager=self.alerts,
        )

        self.preflight = preflight(
            self.cfg,
            self.provider,
        )

        # BUG-006: Track whether we've done a catch-up close this session
        self._catch_up_done = False

        # Initialize the 3 decoupled trading desks
        from .intraday.runner import IntradayDeskRunner
        from .swing.runner import SwingDeskRunner
        from .fno.runner import FnoDeskRunner

        self.intraday_desk = IntradayDeskRunner(self.db, self.provider, self.cfg, news_archive=self.news_archive, risk_manager=self.risk)
        self.swing_desk = SwingDeskRunner(self.db, self.provider, self.cfg, news_archive=self.news_archive, risk_manager=self.risk)
        self.fno_desk = FnoDeskRunner(self.db, self.provider, self.cfg, risk_manager=self.risk)

    # ======================================================
    # UNIVERSE
    # ======================================================

    def refresh_universe_guard(self):
        """
        Re-check the NIFTY 500 universe.

        Live paper trading requires at least 450
        active constituents.
        """

        if not self.cfg["live_data"]:
            self.universe_ready = True
            self.universe_reason = (
                "demo universe"
            )
            return

        try:

            if hasattr(
                self.provider,
                "reload_universe",
            ):
                self.provider.reload_universe()

            if hasattr(
                self.provider,
                "universe",
            ):
                ok, count = (
                    self.provider.universe.validate(
                        450
                    )
                )
            else:
                ok, count = False, 0

            self.universe_ready = ok

            if ok:
                self.universe_reason = (
                    f"{count} NIFTY 500 "
                    "constituents loaded"
                )
            else:
                self.universe_reason = (
                    f"{count} constituents loaded; "
                    "need at least 450"
                )

        except Exception as exc:

            self.universe_ready = False

            self.universe_reason = repr(
                exc
            )

    # ======================================================
    # DYNAMIC CONFIG HOT-RELOAD
    # ======================================================

    def reload_config(self, new_cfg=None):
        """
        Dynamically reload configuration from disk on every cycle or from passed new_cfg.
        Allows tweaking risk caps, stop loss %, targets, and parameters without restarting.
        """
        try:
            live = self.cfg.get("live_data", False)
            existing_desks = dict(self.cfg.get("desks", {}))
            existing_exec = dict(self.cfg.get("execution", {}))
            if new_cfg is None:
                new_cfg = load_config()
            else:
                new_cfg = dict(new_cfg)
            new_cfg["live_data"] = live or new_cfg.get("live_data", False)
            self.cfg = new_cfg
            if hasattr(self, "ai") and self.ai:
                self.ai.cfg = self.cfg
            if hasattr(self, "risk") and self.risk:
                self.risk.cfg = self.cfg
            if hasattr(self, "pm") and self.pm:
                self.pm.cfg = self.cfg
            if hasattr(self, "exec") and self.exec:
                self.exec.cfg = self.cfg
                from .costs import CostModel
                self.exec._cost_model = CostModel(self.cfg)
            if hasattr(self, "positions") and self.positions:
                self.positions.cfg = self.cfg
            if hasattr(self, "intraday_desk") and self.intraday_desk:
                self.intraday_desk.cfg = self.cfg
            if hasattr(self, "swing_desk") and self.swing_desk:
                self.swing_desk.cfg = self.cfg
            if hasattr(self, "fno_desk") and self.fno_desk:
                self.fno_desk.cfg = self.cfg
                if self.cfg.get("desks", {}).get("enabled", False) and self.cfg.get("desks", {}).get("fno", False):
                    self.fno_desk.start_fast_monitor()
            if "capital" in new_cfg:
                self.db.ensure_account(
                    float(new_cfg["capital"].get("starting", 10000.0)),
                    float(new_cfg["capital"].get("target", 50000.0))
                )


        except Exception as exc:
            self.db.log("WARN", f"Dynamic config reload failed: {exc!r}")

    def get_capital_tier(self) -> int:
        """
        Determines current bootstrapping capital tier dynamically:
        - Tier 1: Initial Bootstrapping (Equity < starting + 25% of goal) -> 100% Intraday MIS.
        - Tier 2: Emerging Capital (25% to 62.5% of goal) -> Intraday MIS + Swing CNC breakouts.
        - Tier 3: Multi-Desk Scale (> 62.5% of goal) -> Full Intraday, Swing, and F&O Spreads.
        When desks.allow_all_tiers is enabled, returns Tier 3 to allow all multi-desk strategies on 10k capital.
        """
        try:
            cfg = getattr(self, "cfg", {}) or {}
            desks_cfg = cfg.get("desks", {}) if isinstance(cfg, dict) else {}
            if desks_cfg.get("allow_all_tiers", False):
                return 3
            acc = self.db.account()
            if not acc:
                return 3
            starting = float(acc.get("starting_capital", 10000.0) or 10000.0)
            if starting >= 50000.0:
                return 3
            target = float(acc.get("target_capital", 50000.0) or 50000.0)
            short_margin_pct = float((cfg.get("execution") or {}).get("short_margin_pct", 0.25))
            equity = float(portfolio_metrics(acc, self.db.positions(), short_margin_pct)["equity"])
            t2 = starting + (target - starting) * 0.25
            t3 = starting + (target - starting) * 0.625
            if equity < t2:
                return 1
            elif equity < t3:
                return 2
            return 3
        except Exception:
            return 3

    # ======================================================
    # LIVE DATA DIAGNOSTICS
    # ======================================================

    def _log_live_data_stats(self):
        """
        Log diagnostics produced by the latest
        live history_many() request.
        """

        if not self.cfg["live_data"]:
            return

        stats = getattr(
            self.provider,
            "last_batch_stats",
            None,
        )

        if not stats:
            return

        requested = int(
            stats.get(
                "requested",
                0,
            )
        )

        fresh = int(
            stats.get(
                "fresh_valid",
                0,
            )
        )

        stale = int(
            stats.get(
                "stale",
                0,
            )
        )

        unavailable = int(
            stats.get(
                "unavailable",
                0,
            )
        )

        invalid = int(
            stats.get(
                "invalid",
                0,
            )
        )

        coverage = float(
            stats.get(
                "coverage_pct",
                0.0,
            )
        )

        self.db.log(
            "INFO",
            "LIVE DATA: "
            f"requested={requested} "
            f"fresh={fresh} "
            f"stale={stale} "
            f"unavailable={unavailable} "
            f"invalid={invalid} "
            f"coverage={coverage * 100:.1f}%",
        )

    # ======================================================
    # FRESH DATA COVERAGE
    # ======================================================

    def _fresh_data_coverage_ok(self):
        """
        Check whether enough of the requested universe
        has fresh valid market data.

        This only controls NEW trades.
        Existing positions are managed separately.
        """

        if not self.cfg["live_data"]:
            return True, "demo data"

        stats = getattr(
            self.provider,
            "last_batch_stats",
            None,
        )

        if not stats:
            return (
                False,
                "no live-data batch diagnostics available",
            )

        requested = int(
            stats.get(
                "requested",
                0,
            )
        )

        fresh = int(
            stats.get(
                "fresh_valid",
                0,
            )
        )

        coverage = float(
            stats.get(
                "coverage_pct",
                0.0,
            )
        )

        minimum = float(
            self.cfg["market"].get(
                "min_fresh_data_coverage_pct",
                0.70,
            )
        )

        if requested <= 0:
            return (
                False,
                "live-data batch requested zero symbols",
            )

        if coverage < minimum:
            return (
                False,
                (
                    "fresh-data coverage below minimum: "
                    f"{fresh}/{requested} "
                    f"({coverage * 100:.1f}%) < "
                    f"{minimum * 100:.1f}%"
                ),
            )

        return True, "ok"

    # ======================================================
    # MARKET CONTEXT
    # ======================================================

    def market_context(self):

        try:

            market_cfg = self.cfg.get("market") or {}
            df = self.provider.history(
                "^NSEI",
                period=market_cfg.get(
                    "history_period",
                    "60d",
                ),
                interval="5m",
            )

            ok, msg = validate_history(
                df,
                market_cfg.get(
                    "data_max_age_seconds",
                    600,
                ),
            )

            if not ok:

                return {
                    "ok": False,
                    "reason": msg,
                    **detect(None),
                    "news_items": [],
                }

            x = indicators(df)

            if x.empty:

                return {
                    "ok": False,
                    "reason": (
                        "insufficient "
                        "indicator data"
                    ),
                    **detect(None),
                    "news_items": [],
                }

            metadata = (
                self.provider.metadata()
                if hasattr(
                    self.provider,
                    "metadata",
                )
                else {}
            )

            return {
                "ok": True,
                "reason": "ok",
                **self.intel.build(
                    x.iloc[-1].to_dict(),
                    metadata,
                ),
            }

        except Exception as exc:

            return {
                "ok": False,
                "reason": repr(exc),
                **detect(None),
                "news_items": [],
            }

    # ======================================================
    # ONE TRADING CYCLE
    # ======================================================

    def cycle(self):
        self.reload_config()

        # --------------------------------------------------
        # MARKET CLOSED
        # --------------------------------------------------
        #
        # IMPORTANT:
        # Check market status BEFORE requesting fresh
        # live 5-minute data.
        #
        # After NSE closes, yesterday's/latest session
        # candle will naturally become older than the
        # live freshness threshold.
        #
        # That is normal and must not be treated as a
        # live-data outage.
        # --------------------------------------------------

        if (
            self.cfg["live_data"]
            and not market_open()
        ):

            # BUG-006: Catch-up close — close any positions that survived past EOD
            if not self._catch_up_done and self.db.positions():
                closed = self.positions.catch_up_close()
                if closed > 0:
                    self.db.log("WARN", f"CATCH-UP CLOSE: Closed {closed} position(s) that survived past market close.")
                self._catch_up_done = True

            phase = market_phase()
            holiday = holiday_name()

            # Pre-market global cues & morning financial news scan
            global_info = self.global_scanner.scan_markets() if hasattr(self, "global_scanner") else {}
            global_sentiment = global_info.get("sentiment", "NEUTRAL")
            global_summary = global_info.get("summary", "")

            # Fetch pre-market breaking news non-blockingly across markets
            try:
                pre_news = self.news.recent(limit=30, blocking=False) if hasattr(self, "news") else []
            except TypeError:
                pre_news = self.news.recent(limit=30) if hasattr(self, "news") else []

            self.db.set_market(
                f"PRE-MARKET ({phase})" if phase == "PRE_OPEN" else "CLOSED",
                global_sentiment,
                None,
                True,
            )

            prep_msg = (
                f"Indian market {phase.lower()}: analysis/preparation cycle."
                + (f" Holiday={holiday}." if holiday else "")
                + (f" {global_summary}." if global_summary else "")
                + (f" [News]: Scanned {len(pre_news)} headlines." if pre_news else "")
            )
            self.db.log("INFO", prep_msg)

            self.db.log(
                "INFO",
                "Learning snapshot: "
                f"{self.learning.recommendation()}",
            )

            self.db.log(
                "INFO",
                "News items available: "
                "market closed",
            )

            # Trigger off-market swing AMO placement and F&O research (Gate 0: desks.enabled guard)
            desks_cfg = self.cfg.get("desks", {})
            if desks_cfg.get("enabled", False):
                if desks_cfg.get("swing", False):
                    try:
                        self.swing_desk.run_cycle()
                    except Exception as exc:
                        self.db.log("ERROR", f"Swing desk off-market cycle: {exc!r}")

                if desks_cfg.get("fno", False):
                    tier = self.get_capital_tier()
                    fno_positions = [p for p in self.db.positions() if str(p.get("product_type", "")).upper() == "FNO"]
                    if tier >= 3 or len(fno_positions) > 0:
                        try:
                            self.fno_desk.run_cycle()
                        except Exception as exc:
                            self.db.log("ERROR", f"F&O desk off-market cycle: {exc!r}")

            self.snapshot()
            self.db.set_last_cycle()
            return

        # Reset catch-up flag when market is open
        if self.cfg["live_data"] and market_open():
            self._catch_up_done = False

        # --------------------------------------------------
        # REVALIDATE LIVE UNIVERSE
        # --------------------------------------------------

        if self.cfg["live_data"]:
            self.refresh_universe_guard()

        # --------------------------------------------------
        # UNIVERSE KILL SWITCH
        # --------------------------------------------------

        if (
            self.cfg["live_data"]
            and not self.universe_ready
        ):

            self.db.log(
                "ERROR",
                "UNIVERSE KILL SWITCH: "
                f"{self.universe_reason}. "
                "Update data/nifty500.csv before "
                "live paper trading.",
            )

            self.snapshot()

            return

        # --------------------------------------------------
        # MARKET CONTEXT
        # --------------------------------------------------

        ctx = self.market_context()

        self.db.set_market(
            ctx["regime"],
            ctx["sentiment"],
            ctx["nifty"],
            ctx["ok"],
        )

        # --------------------------------------------------
        # DATA KILL SWITCH
        # --------------------------------------------------

        if (
            self.cfg["live_data"]
            and not ctx["ok"]
        ):

            self.db.log(
                "WARN",
                "DATA KILL SWITCH: "
                f"{ctx['reason']}",
            )

            self.snapshot()

            return

        # --------------------------------------------------
        # CENTRAL EMERGENCY KILL-SWITCH & HEALTH CHECK
        # --------------------------------------------------

        max_stale = float((self.cfg.get("market") or {}).get("data_max_age_seconds", 420))
        ist_now = now_ist()
        in_open_grace = (
            self.cfg.get("live_data")
            and ist_now.hour == 9
            and 15 <= ist_now.minute < 18
        )
        if not in_open_grace and (not self.cfg.get("live_data") or market_open()):
            health_ok, health_reason = self.kill_switch.check_health(max_stale_seconds=max_stale)
        else:
            health_ok, health_reason = True, "OPEN_GRACE_OR_CLOSED"
        tripped, kill_reason = self.kill_switch.is_tripped()
        if tripped or not health_ok:
            self.db.log(
                "ERROR",
                f"CENTRAL KILL-SWITCH ACTIVE: {kill_reason or health_reason}. Trading halted.",
            )
            self.snapshot()
            self.db.set_last_cycle()
            return

        # --------------------------------------------------
        # PORTFOLIO RISK GATE BEFORE ANY DESK EXECUTION
        # --------------------------------------------------
        allowed, why = self.risk.trading_allowed()

        # --------------------------------------------------
        # UNIFIED MULTI-DESK RUNNERS (INTRADAY & SWING)
        # Always manage existing positions; only open new entries when allowed by RiskManager.
        # --------------------------------------------------
        desks_cfg = self.cfg.get("desks", {})
        if desks_cfg.get("enabled", False):
            tier = self.get_capital_tier()
            if desks_cfg.get("intraday", False) and hasattr(self, "intraday_desk") and self.intraday_desk:
                try:
                    if allowed:
                        self.intraday_desk.run_cycle()
                    elif hasattr(self.intraday_desk, "position_manager") and self.intraday_desk.position_manager:
                        self.intraday_desk.position_manager.manage(dt=now_ist() if self.cfg.get("live_data") else None)
                except Exception as exc:
                    self.db.log("ERROR", f"Intraday desk cycle: {exc!r}")

            if desks_cfg.get("swing", False) and hasattr(self, "swing_desk") and self.swing_desk:
                if tier >= 2 and allowed:
                    try:
                        self.swing_desk.run_cycle()
                    except Exception as exc:
                        self.db.log("ERROR", f"Swing desk cycle: {exc!r}")
                else:
                    try:
                        if hasattr(self.swing_desk, "position_manager") and self.swing_desk.position_manager:
                            self.swing_desk.position_manager.manage()
                    except Exception as exc:
                        self.db.log("ERROR", f"Swing desk position manage: {exc!r}")

            if desks_cfg.get("fno", False) and hasattr(self, "fno_desk") and self.fno_desk:
                fno_positions = [p for p in self.db.positions() if str(p.get("product_type", "")).upper() == "FNO"]
                if tier >= 3 or len(fno_positions) > 0:
                    try:
                        if allowed:
                            self.fno_desk.run_cycle()
                        elif hasattr(self.fno_desk, "position_manager") and self.fno_desk.position_manager:
                            with self.fno_desk._lock:
                                self.fno_desk.position_manager.manage()
                    except Exception as exc:
                        self.db.log("ERROR", f"F&O desk cycle: {exc!r}")

        # --------------------------------------------------
        # SESSION TIMING & EOD SQUARE-OFF
        # --------------------------------------------------

        if self.cfg.get("live_data"):
            current_ist = now_ist()
            if self.timing.must_square_off(current_ist):
                self.positions.manage(current_ist)
                self.db.log(
                    "INFO",
                    f"EOD SQUARE-OFF ACTIVE: Time is {current_ist.strftime('%H:%M:%S')} IST; square-off enforced.",
                )
                self.snapshot()
                self.db.set_last_cycle()
                return

            is_hyper = bool(self.cfg.get("hyper_aggressive", False) or self.cfg.get("execution", {}).get("hyper_aggressive", False))
            if not self.timing.can_enter(current_ist, allow_midday=is_hyper):
                self.positions.manage(current_ist)
                phase = self.timing.get_phase(current_ist)
                self.db.log(
                    "INFO",
                    f"SESSION TIMING GATE: Entry blocked during phase {phase} ({current_ist.strftime('%H:%M:%S')} IST).",
                )
                self.snapshot()
                self.db.set_last_cycle()
                return

        # Existing positions are always handled separately.
        self.positions.manage(now_ist() if self.cfg.get("live_data") else None)

        if not allowed:

            self.db.log(
                "WARN",
                f"TRADING BLOCKED: {why}",
            )

            self.snapshot()
            self.db.set_last_cycle()

            return

        # Skip redundant 500-symbol legacy equity scan when Intraday Desk is active or has 0% allocation
        alloc_now = self.db.get_capital_allocation()
        if desks_cfg.get("enabled", False) and (desks_cfg.get("intraday", False) or float(alloc_now.get("intraday", 0.0)) <= 0.0):
            self.snapshot()
            self.db.set_last_cycle()
            return

        # --------------------------------------------------
        # CANDIDATE SCAN
        # --------------------------------------------------

        account = self.db.account()

        candidates = self.scanner.scan(
            self.provider,
            account["cash"],
        )

        # Scanner uses provider.history_many().
        # The provider should have populated last_batch_stats.
        if self.cfg["live_data"]:

            self._log_live_data_stats()

            coverage_ok, coverage_reason = (
                self._fresh_data_coverage_ok()
            )

            if not coverage_ok:

                self.db.log(
                    "WARN",
                    "FRESH-DATA COVERAGE GATE: "
                    f"{coverage_reason}. "
                    "No new trades.",
                )

                self.snapshot()

                return

        # --------------------------------------------------
        # ENRICH CANDIDATES
        # --------------------------------------------------

        enriched = [
            self.intel.enrich(
                candidate,
                ctx,
            )
            for candidate in candidates
        ]

        if not enriched:

            self.db.log(
                "INFO",
                "No candidates.",
            )

            self.snapshot()

            return

        # --------------------------------------------------
        # AI PROPOSALS
        # --------------------------------------------------

        proposals = []

        for candidate in enriched[
            :min(20, len(enriched))
        ]:

            proposal = self.ai.propose(
                candidate,
                ctx["regime"],
                ctx["sentiment"],
            )

            proposal["score"] = candidate.get(
                "score",
                0,
            )

            decision = "PENDING"
            qty = 0

            if proposal["action"] in {
                "BUY",
                "SHORT",
            }:

                qty = self.pm.size(
                    proposal,
                    size_multiplier=ctx.get("size_multiplier", 1.0),
                )

                # BUG-009: Pass regime context to risk gate
                decision = self.risk.approve(
                    proposal,
                    qty,
                    regime_ctx=ctx,
                )

                if decision == "APPROVE":
                    proposals.append(
                        (
                            proposal,
                            qty,
                        )
                    )

            # Persist every AI decision.
            self.db.add_decision(
                {
                    **proposal,
                    "risk_decision": decision,
                }
            )

        # --------------------------------------------------
        # PORTFOLIO-AWARE SELECTION
        # --------------------------------------------------

        if proposals:
            if not self.db.is_auto_trading_enabled():
                self.db.log(
                    "INFO",
                    "Auto-trading PAUSED. Background analysis and news monitoring active; order execution suspended.",
                )
            else:
                ranked_inputs = []

                for proposal, qty in proposals:

                    ranked_inputs.append(
                        {
                            **proposal,
                            "best_strategy":
                                proposal["strategy"],
                            "qty": qty,
                            "current_price":
                                proposal["price"],
                        }
                    )

                ranked = self.selector.rank(
                    ranked_inputs,
                    self.db.positions(),
                    ctx["regime"],
                    self.pm.metrics()["equity"],
                )

                for chosen in ranked:
                    proposal, qty = next(
                        (
                            item
                            for item in proposals
                            if item[0]["symbol"]
                            == chosen["symbol"]
                        ),
                        (None, 0),
                    )
                    if not proposal or qty <= 0:
                        continue
                    ok = self.exec.buy(proposal, qty, ctx["regime"]) if proposal["action"] == "BUY" else self.exec.short(proposal, qty, ctx["regime"])
                    if ok:
                        self.db.log(
                            "INFO",
                            "Selected paper trade: "
                            f"{proposal['symbol']} "
                            f"x{qty} "
                            f"strategy="
                            f"{proposal['strategy']}",
                        )
                        break

        # --------------------------------------------------
        # POST-TRADE POSITION PROTECTION
        # --------------------------------------------------

        self.positions.manage()

        # --------------------------------------------------
        # ACCOUNT SNAPSHOT
        # --------------------------------------------------

        self.snapshot()

        # BUG-031: Record heartbeat
        self.db.set_last_cycle()

    # ======================================================
    # ACCOUNT SNAPSHOT
    # ======================================================

    def snapshot(self):

        account = self.db.account()

        positions = self.db.positions()

        metrics = portfolio_metrics(
            account,
            positions,
            (self.cfg.get("execution") or {}).get(
                "short_margin_pct",
                0.25,
            ),
        )

        current_peak = float(account.get("peak_value", 0) or 0)
        unrealized = float(metrics.get("long_unrealized", 0.0) + metrics.get("short_unrealized", 0.0))
        if current_peak > 0 and metrics["equity"] > 1.5 * current_peak and unrealized > 0.5 * current_peak:
            self.db.log(
                "WARN",
                f"Equity valuation spike detected: ₹{metrics['equity']:.2f} vs current peak ₹{current_peak:.2f}. "
                "Holding peak value unchanged to prevent corrupted risk baseline."
            )
            peak = current_peak
        else:
            peak = max(current_peak, metrics["equity"])

        self.db.update_peak_only(peak)

        self.db.add_equity(
            metrics["equity"],
            (
                metrics["equity"]
                - account["starting_capital"]
            ),
        )

    # ======================================================
    # CONTINUOUS FAST POSITION TRACKER (INTRADAY & SWING)
    # ======================================================

    def start_fast_equity_monitor(self):
        """Start dedicated 3-second continuous thread for Intraday & Swing price tracking and trailing stops."""
        if not hasattr(self, "_equity_monitor_thread") or self._equity_monitor_thread is None or not self._equity_monitor_thread.is_alive():
            self._equity_monitor_stop = threading.Event()
            self._equity_monitor_thread = threading.Thread(target=self._fast_equity_loop, name="FastEquityMonitor", daemon=True)
            self._equity_monitor_thread.start()

    def _fast_equity_loop(self):
        while hasattr(self, "_equity_monitor_stop") and not self._equity_monitor_stop.is_set():
            try:
                if self.db.positions():
                    if not self.cfg["live_data"] or market_open():
                        now_dt = now_ist() if self.cfg.get("live_data") else None
                        self.positions.manage(now_dt)
                        desks_cfg = self.cfg.get("desks", {})
                        if desks_cfg.get("enabled", False):
                            if desks_cfg.get("swing", False):
                                self.swing_desk.position_manager.manage()
            except Exception as exc:
                try:
                    self.db.count_exception("protection")
                    self.db.log("ERROR", f"FastEquityMonitor protection error: {exc!r}")
                except Exception:
                    pass
            time.sleep(3)

    # ======================================================
    # 24/7 ENGINE LOOP
    # ======================================================

    def run_forever(self):

        next_decision = time.time()
        next_health_check = 0.0
        if hasattr(self.news, "start_background_worker"):
            self.news.start_background_worker()
        self.start_fast_equity_monitor()
        if hasattr(self, "fno_desk") and self.fno_desk and self.cfg.get("desks", {}).get("enabled", False) and self.cfg.get("desks", {}).get("fno", False):
            self.fno_desk.start_fast_monitor()

        while True:

            decision_interval = max(
                30,
                int(
                    self.cfg[
                        "market"
                    ].get(
                        "decision_interval_minutes",
                        1,
                    )
                    * 60
                ),
            )

            protection_interval = max(
                1,
                int(
                    self.cfg[
                        "market"
                    ].get(
                        "protection_interval_seconds",
                        5,
                    )
                ),
            )

            now = time.time()

            if now >= next_health_check:
                try:
                    ist_wd = now_ist()
                    wd_open_grace = (
                        self.cfg.get("live_data")
                        and ist_wd.hour == 9
                        and 15 <= ist_wd.minute < 18
                    )
                    if not wd_open_grace and (not self.cfg.get("live_data") or market_open()):
                        self.kill_switch.check_health(
                            max_stale_seconds=float((self.cfg.get("market") or {}).get("data_max_age_seconds", 420))
                        )
                except Exception as exc:
                    self.db.count_exception("protection")
                    self.db.log("ERROR", f"Watchdog health check: {exc!r}")
                next_health_check = now + 30.0

            # --------------------------------------------------
            # FULL AI DECISION CYCLE
            # --------------------------------------------------

            if now >= next_decision:

                try:

                    self.cycle()

                except Exception as exc:
                    # BUG-029: Count cycle exceptions
                    self.db.count_exception("scanner")
                    self.db.log(
                        "ERROR",
                        repr(exc),
                    )

                next_decision = (
                    int(time.time())
                    // decision_interval
                    + 1
                ) * decision_interval

            # --------------------------------------------------
            # FAST POSITION PROTECTION LOOP
            # --------------------------------------------------

            else:

                try:

                    if self.db.positions():
                        if not self.cfg["live_data"] or market_open():
                            self.positions.manage(now_ist() if self.cfg.get("live_data") else None)
                            desks_cfg = self.cfg.get("desks", {})
                            if desks_cfg.get("enabled", False):
                                if desks_cfg.get("swing", False):
                                    self.swing_desk.position_manager.manage()
                                if desks_cfg.get("fno", False):
                                    with self.fno_desk._lock:
                                        self.fno_desk.position_manager.manage()

                except Exception as exc:
                    self.db.count_exception("protection")
                    self.db.log(
                        "ERROR",
                        "Protection loop: "
                        f"{exc!r}",
                    )

            sleep_for = min(
                protection_interval,
                max(
                    1,
                    next_decision
                    - time.time(),
                ),
            )

            time.sleep(
                sleep_for
            )


if __name__ == "__main__":
    import argparse
    import sys
    from .logger import setup_logging
    from .ops.instance_lock import SingleInstanceLock

    parser = argparse.ArgumentParser(description="Tradng-Ai Autonomous Trading Engine Daemon")
    parser.add_argument("--live", action="store_true", help="use live market data provider")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = parser.parse_args()

    setup_logging(log_level=args.log_level)
    lock = SingleInstanceLock()
    if not lock.acquire():
        print("[WARNING] Another Tradng-Ai engine is already running. Exiting duplicate instance.")
        sys.exit(0)

    engine = TradingEngine(live=args.live)
    engine.run_forever()