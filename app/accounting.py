
def is_long_option_position(p: dict) -> bool:
    """
    Return True when an FNO position is a directional Long CE/PE option or Long Debit Spread
    (side LONG/BUY with upward profit target, valued via mark-to-market long_value rather than short spread fno_margin).
    """
    if str(p.get("product_type", "")).upper() != "FNO":
        return False
    side = str(p.get("side", "SELL")).upper()
    if side not in ("LONG", "BUY"):
        return False
    entry = float(p.get("entry_price") or 0.0)
    target = float(p.get("target") or 0.0)
    # Any spread with target < entry represents a credit/theta decay structure, not a directional debit position
    if target > 0 and entry > 0 and target < entry:
        return False
    strat = str(p.get("strategy") or "").lower()
    if "iron condor" in strat or "bull put" in strat or "bear call" in strat:
        return False
    return True


def portfolio_metrics(account, positions, short_margin_pct=0.25):
    account = account or {}
    cash = float(account.get("cash", 0) or 0)
    long_value = sum(float(p["qty"]) * float(p["current_price"]) for p in positions if str(p.get("side", "")).upper() in ("LONG", "BUY"))
    short_notional = sum(float(p["qty"]) * float(p["current_price"]) for p in positions if str(p.get("side", "")).upper() in ("SHORT", "SELL"))
    def _spread_unrealized(p):
        gross = (float(p["entry_price"]) - float(p["current_price"])) * float(p["qty"])
        if str(p.get("product_type", "")).upper() == "FNO" and not is_long_option_position(p):
            ec = p.get("entry_cost")
            if ec is not None and float(ec) > 0:
                return max(-float(ec), gross)
        return gross

    short_unrealized = sum(
        _spread_unrealized(p)
        for p in positions if str(p.get("side", "")).upper() in ("SHORT", "SELL")
    )
    long_unrealized = sum((float(p["current_price"]) - float(p["entry_price"])) * float(p["qty"])
                        for p in positions if str(p.get("side", "")).upper() in ("LONG", "BUY"))
    # Exclude FNO spreads (already deducted in full via margin_required -> entry_cost) from stock short margin reserve
    reserved_margin = sum(
        float(p["entry_price"]) * float(p["qty"]) * short_margin_pct
        for p in positions
        if str(p.get("side", "")).upper() == "SHORT" and str(p.get("product_type", "")).upper() != "FNO"
    )
    # For FNO credit spreads/condors, max_loss margin was deducted directly from cash on open.
    # For FNO directional LONG option buys / debit spreads, current market value is already included in long_value.
    fno_margin = sum(
        (float(p["entry_cost"]) if p.get("entry_cost") is not None else 2500.0)
        for p in positions
        if str(p.get("product_type", "")).upper() == "FNO"
        and str(p.get("side", "SELL")).upper() not in ("LONG", "BUY")
        and not is_long_option_position(p)
    )
    equity = cash + long_value + short_unrealized + fno_margin
    gross = long_value + short_notional
    net = long_value - short_notional
    return {
        "cash": cash, "equity": equity, "long_value": long_value,
        "short_notional": short_notional, "long_unrealized": long_unrealized,
        "short_unrealized": short_unrealized, "reserved_margin": reserved_margin,
        "fno_margin": fno_margin,
        "gross_exposure": gross, "net_exposure": net,
        "available_cash": max(0.0, cash - reserved_margin)
    }

