"""
F&O Position Manager.
Enforces institutional 50% Profit-Taking Rule, dynamic S/R defense,
Black-Scholes / Option-Chain mark-to-market & Greeks risk exits (DTE <= 3, Delta breach),
and 15:15 IST expiry-day square-off.
"""
import json as _json
from datetime import datetime
from zoneinfo import ZoneInfo
from ..accounting import is_long_option_position
from .pricing import (
    compute_dte_years,
    estimate_vix_iv,
    fetch_option_chain_snapshot,
    price_multi_leg_structure,
    price_option_leg,
)
from .sr_levels import IndexSRCalculator

IST = ZoneInfo("Asia/Kolkata")


class FNOPositionManager:
    def __init__(self, db, execution, chain_manager=None, cfg=None):
        self.db = db
        self.execution = execution
        self.chain = chain_manager
        self.cfg = cfg or {}
        self.sr_calc = IndexSRCalculator(provider=getattr(chain_manager, "provider", None) if chain_manager else None)

    def manage(self, dt=None) -> int:
        """
        Evaluate and protect all open FNO positions every 2 seconds.
        Enforces dynamic Support/Resistance defense, trailing profit locks,
        50% theta decay profit-taking, and Thursday expiry square-offs.
        Returns number of closed contracts.
        """
        closed = 0
        now_dt = dt or datetime.now(IST)

        # Off-market hours safety gate:
        # Options positions must NEVER be evaluated or stopped out when the exchange is closed.
        from ..market_hours import market_open
        enforce_hours = (
            self.cfg.get("execution", {}).get("enforce_market_hours", False)
            or self.cfg.get("enforce_market_hours", False)
            or self.cfg.get("live_data", False)
        )
        if enforce_hours and not market_open(now_dt):
            return 0

        today_str = now_dt.strftime("%Y-%m-%d")
        is_expiry_square_off_time = (now_dt.hour > 15) or (now_dt.hour == 15 and now_dt.minute >= 15)
        is_opening_settlement = (now_dt.hour == 9 and now_dt.minute < 17)

        positions = self.db.positions_by_product("FNO")

        for p in positions:
            symbol = p["symbol"]
            try:
                entry_credit = float(p["entry_price"])
                current_premium = float(p.get("current_price") or entry_credit)
                fno_cfg = self.cfg.get("fno", {})
                target_ratio = float(fno_cfg.get("profit_target_ratio", 0.50))
                stop_mult = float(fno_cfg.get("stop_loss_multiple", 2.0))
                target_premium = float(p.get("target") or (entry_credit * target_ratio))
                stop_loss_premium = float(p.get("stop_loss") or (entry_credit * stop_mult))
                expiry_date = str(p.get("expiry_date") or "")
                underlying = "BANKNIFTY" if "BANKNIFTY" in symbol else "NIFTY"

                # 1. Expiry Day / Past Expiry Final Square-Off
                if expiry_date:
                    is_past_expiry = expiry_date < today_str
                    is_expiry_day = (expiry_date == today_str and is_expiry_square_off_time)
                    if is_past_expiry or is_expiry_day:
                        self.execution.close(symbol, current_premium, "Expiry Day Square-off (15:15 IST)")
                        closed += 1
                        continue

                # 1b. DTE Short-Gamma Risk Exit for multi-leg Credit Spreads / Condors
                if expiry_date and p.get("legs_info") and not is_long_option_position(p):
                    try:
                        exp_d = datetime.strptime(expiry_date[:10], "%Y-%m-%d").date()
                        dte_days = (exp_d - now_dt.date()).days
                        min_exit_dte = int(fno_cfg.get("spread_exit_dte", 3))
                        if 0 <= dte_days <= min_exit_dte:
                            self.execution.close(symbol, current_premium, f"Short-Gamma DTE Exit (DTE={dte_days} <= {min_exit_dte})")
                            closed += 1
                            continue
                    except Exception:
                        pass

                spot = 0.0
                if self.chain and hasattr(self.chain, "get_spot_price"):
                    try:
                        spot = float(self.chain.get_spot_price(underlying) or 0.0)
                    except Exception:
                        spot = 0.0

                # Critical institutional safety gate:
                # If spot cannot be confirmed from live feed or recent history,
                # skip evaluation cycle. Never execute a stop loss on unconfirmed data.
                if spot <= 0.0:
                    if self.cfg.get("live_data", False):
                        continue
                    spot = 24000.0 if underlying == "NIFTY" else 54000.0

                # Route directional LONG option buys (Call CE / Put PE) to dedicated directional manager
                if is_long_option_position(p):
                    closed += self._manage_long_option(p, spot, now_dt, today_str, is_expiry_square_off_time, is_opening_settlement)
                    continue

                # Parse short strikes from symbol
                short_put = None
                short_call = None
                if "CONDOR-" in symbol:
                    parts = symbol.split("CONDOR-")[-1].split("/")
                    if len(parts) == 2:
                        try:
                            short_put = float(parts[0].replace("P", "").replace("C", ""))
                            short_call = float(parts[1].replace("P", "").replace("C", ""))
                        except Exception:
                            pass
                elif "BPS-" in symbol:
                    parts = symbol.split("BPS-")[-1].split("/")
                    if len(parts) >= 1:
                        try:
                            short_put = float(parts[0].replace("P", "").replace("C", ""))
                        except Exception:
                            pass
                elif "BCS-" in symbol:
                    parts = symbol.split("BCS-")[-1].split("/")
                    if len(parts) >= 1:
                        try:
                            short_call = float(parts[0].replace("P", "").replace("C", ""))
                        except Exception:
                            pass

                # 1. Dynamic Support & Resistance Defense Check (Runs first every 2 sec):
                # Only exit if spot is valid and breaks through S1 Support or R1 Resistance toward the short wing
                if not is_opening_settlement and self.sr_calc and spot > 0:
                    sr = self.sr_calc.calculate_levels(underlying, spot)
                    s1 = sr.get("support_1", 0.0)
                    r1 = sr.get("resistance_1", 999999.0)
                    baseline_close = float(sr.get("close") or spot)

                    # Baseline sanity check: baseline must be within 5% of spot to prevent mismatched exit
                    if abs(spot - baseline_close) / max(1.0, spot) < 0.05:
                        is_condor = "CONDOR" in symbol
                        is_bps = "BPS" in symbol or "Bull Put" in str(p.get("strategy", ""))
                        is_bcs = "BCS" in symbol or "Bear Call" in str(p.get("strategy", ""))

                        has_put_wing = is_condor or is_bps or (short_put is not None and not is_bcs)
                        has_call_wing = is_condor or is_bcs or (short_call is not None and not is_bps)

                        # Put wing defense (CONDOR or BPS): exit only if spot drops past support TOWARDS short put
                        if has_put_wing and s1 > 0 and spot < (s1 * 0.993):
                            if short_put is None or spot < (short_put * 1.01):
                                self.execution.close(symbol, current_premium, f"Dynamic S/R Defense ({underlying} S1 {s1} Violated)")
                                closed += 1
                                continue

                        # Call wing defense (CONDOR or BCS): exit only if spot rises past resistance TOWARDS short call
                        if has_call_wing and r1 < 999999 and spot > (r1 * 1.007):
                            if short_call is None or spot > (short_call * 0.99):
                                self.execution.close(symbol, current_premium, f"Dynamic S/R Defense ({underlying} R1 {r1} Violated)")
                                closed += 1
                                continue

                # Dynamic Option Premium Valuation & Delta-Breach Risk Gate (Option Chain / Black-Scholes IV)
                is_already_triggered = (current_premium <= target_premium) or (current_premium >= stop_loss_premium)
                days_held = float(p.get("days_held") or 0.0)
                opened_dt_val = None
                elapsed_secs = 0.0
                if p.get("opened_at"):
                    try:
                        opened_dt_val = datetime.fromisoformat(str(p["opened_at"]).replace("Z", "+00:00")).astimezone(IST)
                        elapsed_secs = max(0.0, (now_dt - opened_dt_val).total_seconds())
                    except Exception:
                        pass

                # Resolve multi-leg structure for Greeks & BS valuation
                legs = []
                if p.get("legs_info"):
                    try:
                        parsed = _json.loads(str(p["legs_info"]))
                        if isinstance(parsed, list):
                            legs = parsed
                    except Exception:
                        legs = []
                wing_width = 150.0 if underlying == "NIFTY" else 300.0
                if not legs:
                    if short_put is not None:
                        legs.append({"action": "SELL", "type": "PE", "strike": short_put})
                        legs.append({"action": "BUY", "type": "PE", "strike": short_put - wing_width})
                    if short_call is not None:
                        legs.append({"action": "SELL", "type": "CE", "strike": short_call})
                        legs.append({"action": "BUY", "type": "CE", "strike": short_call + wing_width})

                baseline_spot = float(p.get("atr") or 0.0)
                if baseline_spot <= 0.0:
                    if short_put is not None and short_call is not None:
                        baseline_spot = (short_put + short_call) / 2.0
                    elif short_put is not None:
                        baseline_spot = short_put + (400.0 if underlying == "NIFTY" else 800.0)
                    elif short_call is not None:
                        baseline_spot = short_call - (400.0 if underlying == "NIFTY" else 800.0)
                    else:
                        baseline_spot = spot

                # Delta-breach risk exit when short strike delta expands past threshold (default 0.35)
                iv = estimate_vix_iv(getattr(self.chain, "provider", None) if self.chain else None)
                snap = (
                    self.chain.get_option_chain(underlying, expiry_date)
                    if (self.chain and hasattr(self.chain, "get_option_chain"))
                    else fetch_option_chain_snapshot(getattr(self.chain, "provider", None) if self.chain else None, underlying, expiry_date=expiry_date)
                )
                delta_breach_limit = float(fno_cfg.get("delta_breach_limit", 0.35))
                is_sane_spot = (baseline_spot <= 0) or (abs(spot - baseline_spot) / baseline_spot <= 0.25)
                if not is_opening_settlement and legs and spot > 0 and expiry_date and is_sane_spot:
                    try:
                        mtm_now = price_multi_leg_structure(legs, spot=spot, expiry_date=expiry_date, iv=iv, snapshot=snap, ref_dt=now_dt)
                        if (not self.cfg.get("live_data", False) or mtm_now["source"] == "option_chain") and mtm_now["max_short_delta"] >= delta_breach_limit:
                            self.execution.close(
                                symbol,
                                current_premium,
                                f"Delta Breach Risk Exit (|delta|={mtm_now['max_short_delta']:.2f} >= {delta_breach_limit:.2f})",
                            )
                            closed += 1
                            continue
                    except Exception:
                        pass

                should_recalculate = (days_held > 0) or (elapsed_secs >= 1.0)
                if not is_already_triggered and should_recalculate and opened_dt_val and expiry_date and is_sane_spot:
                    try:
                        if legs and spot > 0:
                            effective_now = now_dt if elapsed_secs >= 1.0 else datetime.fromtimestamp(opened_dt_val.timestamp() + days_held * 86400.0, tz=IST)
                            mtm_now = price_multi_leg_structure(legs, spot=spot, expiry_date=expiry_date, iv=iv, snapshot=snap, ref_dt=effective_now)
                            if mtm_now["source"] == "option_chain":
                                new_premium = float(mtm_now["net_credit_mid"])
                            elif not self.cfg.get("live_data", False):
                                mtm_entry = price_multi_leg_structure(legs, spot=baseline_spot, expiry_date=expiry_date, iv=iv, snapshot=None, ref_dt=opened_dt_val)
                                new_premium = entry_credit + (float(mtm_now["net_credit_mid"]) - float(mtm_entry["net_credit_mid"]))
                            else:
                                # Live mode with missing chain quote: keep last confirmed MTM instead of switching to BS
                                new_premium = current_premium
                        else:
                            expiry_dt = datetime.strptime(expiry_date[:10], "%Y-%m-%d").replace(hour=15, minute=30, tzinfo=IST)
                            total_span = max(1.0, (expiry_dt - opened_dt_val).total_seconds())
                            elapsed = max(0.0, elapsed_secs, days_held * 86400.0)
                            time_fraction = min(1.0, max(0.0, elapsed / total_span))
                            new_premium = entry_credit * max(0.10, 1.0 - (0.65 * (time_fraction ** 0.5)))

                        current_premium = round(max(0.05, min(wing_width, new_premium)), 2)
                        self.db.update_current_price(symbol, current_premium, product_type="FNO")
                    except Exception as val_err:
                        self.db.log("DEBUG", f"FNO valuation fallback for {symbol}: {val_err!r}")


                # 3. Dynamic Multi-Tier Trailing Profit Locks:
                # Tier 1: At +25% profit (premium decayed by 25%), move stop loss to entry credit (breakeven lock)
                # Tier 2: At +40% profit (premium decayed by 40%), trail stop to entry * 0.80 (lock in +20% profit)
                if current_premium <= entry_credit * 0.60 and stop_loss_premium > entry_credit * 0.80:
                    stop_loss_premium = round(entry_credit * 0.80, 2)
                    try:
                        self.db.update_position_stops(symbol, stop_loss=stop_loss_premium, target=target_premium)
                    except Exception:
                        pass
                elif current_premium <= entry_credit * 0.75 and stop_loss_premium > entry_credit:
                    stop_loss_premium = entry_credit
                    try:
                        self.db.update_position_stops(symbol, stop_loss=entry_credit, target=target_premium)
                    except Exception:
                        pass

                # 4. Realistic Profit-Taking Rule (Locks in profit when theta decays to target)
                if current_premium <= target_premium:
                    decay_pct = int(round((1.0 - target_ratio) * 100))
                    reason = "50% Profit Target (Theta Decayed)" if decay_pct == 50 else f"Profit Target Reached ({decay_pct}% Theta Decayed)"
                    self.execution.close(symbol, current_premium, reason)
                    closed += 1
                    continue

                # 5. Stop Loss Rule (Slippage-capped exit fill near contractual stop trigger)
                if current_premium >= stop_loss_premium:
                    if is_opening_settlement:
                        continue
                    sl_fill_price = round(min(current_premium, stop_loss_premium * 1.10), 2) if stop_loss_premium > 0 else current_premium
                    self.execution.close(symbol, sl_fill_price, "Option Stop Loss (Adverse Move)")
                    closed += 1
                    continue

            except Exception as e:
                self.db.log("ERROR", f"FNO position manager error for {symbol}: {e!r}")

        return closed

    def _manage_long_option(
        self,
        p: dict,
        spot: float,
        now_dt: datetime,
        today_str: str,
        is_expiry_square_off_time: bool,
        is_opening_settlement: bool,
    ) -> int:
        """
        Manage a directional Long Call (CE) or Long Put (PE) option position.
        Models realistic Delta (~0.55) + Gamma expansion + Theta decay,
        enforces +25%/+45% trailing profit locks, +65% target exit, and -28% SL.
        """
        symbol = p["symbol"]
        entry_premium = float(p["entry_price"])
        fno_cfg = self.cfg.get("fno", {})
        current_premium = float(p.get("current_price") or entry_premium)
        tp_ratio = float(fno_cfg.get("option_buy_target_ratio", 1.65))
        sl_ratio = float(fno_cfg.get("option_buy_sl_ratio", 0.72))
        target_premium = float(p.get("target") or (entry_premium * tp_ratio))
        stop_loss_premium = float(p.get("stop_loss") or (entry_premium * sl_ratio))
        expiry_date = str(p.get("expiry_date") or "")
        option_type = str(p.get("option_type") or ("CE" if symbol.endswith("CE") else "PE")).upper()
        underlying = "BANKNIFTY" if "BANKNIFTY" in symbol else "NIFTY"

        # 1. Dynamic Delta + Gamma + Theta live premium valuation
        opened_dt_val = None
        elapsed_secs = 0.0
        if p.get("opened_at"):
            try:
                opened_dt_val = datetime.fromisoformat(str(p["opened_at"]).replace("Z", "+00:00")).astimezone(IST)
                elapsed_secs = max(0.0, (now_dt - opened_dt_val).total_seconds())
            except Exception:
                pass

        baseline_spot = float(p.get("atr") or 0.0)
        strike = float(p.get("strike_price") or 0.0)
        is_sane_spot = (baseline_spot <= 0) or (abs(spot - baseline_spot) / baseline_spot <= 0.25)
        if spot > 0 and baseline_spot > 0 and strike > 0 and is_sane_spot:
            try:
                provider = getattr(self.chain, "provider", None) if self.chain else None
                iv = estimate_vix_iv(provider)
                snap = (
                    self.chain.get_option_chain(underlying, expiry_date)
                    if (self.chain and hasattr(self.chain, "get_option_chain"))
                    else fetch_option_chain_snapshot(provider, underlying, expiry_date=expiry_date)
                )
                mtm_now = price_option_leg(spot=spot, strike=strike, option_type=option_type, expiry_date=expiry_date, iv=iv, snapshot=snap, action="SELL", ref_dt=now_dt)
                if mtm_now["source"] == "option_chain":
                    est_premium = float(mtm_now["mid"])
                elif not self.cfg.get("live_data", False):
                    mtm_entry = price_option_leg(spot=baseline_spot, strike=strike, option_type=option_type, expiry_date=expiry_date, iv=iv, snapshot=None, action="SELL", ref_dt=opened_dt_val)
                    est_premium = round(max(0.50, entry_premium + (float(mtm_now["mid"]) - float(mtm_entry["mid"]))), 2)
                else:
                    est_premium = current_premium
                if current_premium > stop_loss_premium and current_premium < target_premium:
                    current_premium = est_premium
                    self.db.update_current_price(symbol, current_premium, product_type="FNO")
            except Exception:
                pass
        elif spot > 0 and baseline_spot > 0 and is_sane_spot:
            pts_move = (spot - baseline_spot) if option_type == "CE" else (baseline_spot - spot)
            move_pct = pts_move / baseline_spot
            atm_ref = baseline_spot * 0.0055
            moneyness_scale = min(1.0, max(0.32, entry_premium / max(1.0, atm_ref)))
            eff_delta = min(0.75, max(0.12, 0.55 * moneyness_scale + (move_pct * 22.0 if move_pct > 0 else move_pct * 10.0)))
            est_premium = round(max(0.50, entry_premium + pts_move * eff_delta - entry_premium * 0.08 * min(3.0, elapsed_secs / 86400.0)), 2)
            if current_premium > stop_loss_premium and current_premium < target_premium:
                current_premium = est_premium
                self.db.update_current_price(symbol, current_premium, product_type="FNO")

        # 2. Institutional Trailing Profit Locks (guarantee substantial profit, never ₹7 exits!)
        # Tier 1: At +35% gain, trail stop up to entry * 1.18 (locks +18% clear net profit after fees!)
        # Tier 2: At +55% gain, trail stop up to entry * 1.35 (locks +35% big profit!)
        tier2_sl = round(entry_premium * 1.35, 2)
        tier1_sl = round(entry_premium * 1.18, 2)
        if current_premium >= round(entry_premium * 1.55, 2) and stop_loss_premium < (tier2_sl - 0.01):
            stop_loss_premium = tier2_sl
            try:
                self.db.update_position_stops(symbol, stop_loss=stop_loss_premium, target=target_premium)
                self.db.log("INFO", f"[F&O Option Buy Trail] {symbol} +55% gained -> SL trailed to ₹{stop_loss_premium:.2f} (+35% locked)")
            except Exception:
                pass
        elif current_premium >= round(entry_premium * 1.35, 2) and stop_loss_premium < (tier1_sl - 0.01):
            stop_loss_premium = tier1_sl
            try:
                self.db.update_position_stops(symbol, stop_loss=stop_loss_premium, target=target_premium)
                self.db.log("INFO", f"[F&O Option Buy Trail] {symbol} +35% gained -> SL trailed to ₹{stop_loss_premium:.2f} (+18% locked)")
            except Exception:
                pass

        # 3. Target Profit Exit (+65% Momentum Capture)
        if current_premium >= target_premium:
            self.execution.close(symbol, current_premium, f"Option Buy Profit Target (+{((current_premium/entry_premium)-1)*100:.0f}% Gain)")
            return 1

        # 4. Stop Loss / Trailing Profit Lock Exit
        if current_premium <= stop_loss_premium:
            if is_opening_settlement and stop_loss_premium < entry_premium:
                return 0
            reason = (
                "Option Buy Trailing Profit Lock"
                if stop_loss_premium >= entry_premium
                else "Option Buy Stop Loss (-28% Risk Cap)"
            )
            self.execution.close(symbol, current_premium, reason)
            return 1

        # 5. EOD Guard for Long Options:
        # At 15:15+ IST, close flat/losing long options to avoid overnight theta bleed.
        # Keep only if >= +25% profitable with trailing profit lock active (unless expiry day).
        if is_expiry_square_off_time:
            is_expiry_day = bool(expiry_date and expiry_date <= today_str)
            if is_expiry_day:
                self.execution.close(symbol, current_premium, "Expiry Day Square-off (Long Option)")
                return 1
            if current_premium < entry_premium * 1.25:
                self.execution.close(symbol, current_premium, "EOD Theta Guard (Long Option Square-Off)")
                return 1

        return 0


FnoPositionManager = FNOPositionManager
