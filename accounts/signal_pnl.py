"""
The ONE place that defines a signal's displayed P&L.

Contract (documented in docs/archive/SIGNAL_LOG_AUDIT.md and
TRADEASSIST_PRO_OUTCOME_CONTRACT_AND_OPTION_IDENTITY_2026-09-17.md, unchanged since the
initial commit):

    entry   = midpoint of the planned entry range   (entry_lo + entry_hi) / 2
    exit    = TradeSignal.exit_price, i.e. whatever the resolver recorded as the
              resolution exit: the first live LTP seen at/above a target, the planned
              stop for a loss, the session close, or (replay) the level touched
    P&L %   = (exit - entry) / entry * 100, rounded to 1 decimal, same for CE and PE
              (both are long options, so the premium return is the signal's return)

A signal row is a market OBSERVATION against a plan, not a broker fill: TradeSignal owns no
actual-fill price (AutoTrade does). There is no quantity, margin or cost in this number; it
is the option-premium return per rupee of the planned entry. OPEN signals have no P&L.

This module only computes and presents that number. It does NOT decide how an exit price is
chosen (that is the resolver's convention) and it does not rewrite stored values.
"""
from __future__ import annotations

import math

# Existing display rule (Signal Log and History pages already apply it): a stored P&L whose
# magnitude exceeds this is treated as implausible for display and is shown as "-".
MAX_DISPLAY_PNL = 200.0


def _num(v):
    """float or None for anything that is not a finite number."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def entry_mid(entry_lo, entry_hi):
    """Planned entry price (range midpoint) or None if the range is missing / not positive."""
    lo, hi = _num(entry_lo), _num(entry_hi)
    if lo is None or hi is None:
        return None
    mid = (lo + hi) / 2
    return mid if mid > 0 else None


def signal_pnl_pct(entry_lo, entry_hi, exit_price):
    """Canonical P&L % for a resolved signal, or None when it cannot be computed
    (missing / non-positive entry range, missing or negative exit)."""
    mid = entry_mid(entry_lo, entry_hi)
    ex = _num(exit_price)
    if mid is None or ex is None or ex < 0:
        return None
    return round((ex - mid) / mid * 100, 1)


def display_pnl(pnl):
    """The value to show: None when missing or beyond the existing +/-200 display limit."""
    f = _num(pnl)
    if f is None or abs(f) > MAX_DISPLAY_PNL:
        return None
    return f


def displayable_pnls(values):
    """Floats of every stored P&L that passes the display rule; the population every
    average / total shown to users must be built from, so a table and its summary agree."""
    return [p for p in (display_pnl(v) for v in values) if p is not None]


def average_pnl(values):
    """Mean of the displayable P&Ls (1 decimal) or None when there are none."""
    ps = displayable_pnls(values)
    return round(sum(ps) / len(ps), 1) if ps else None


def pnl_basis(entry_lo, entry_hi, exit_price, stored_pnl=None):
    """Human-readable derivation for a tooltip, e.g.
    '(exit 410.4 - entry 130.85) / 130.85 = +213.6%  (hidden: over the 200% display limit)'."""
    mid = entry_mid(entry_lo, entry_hi)
    ex = _num(exit_price)
    if mid is None or ex is None:
        return "No exit price recorded"
    pnl = signal_pnl_pct(entry_lo, entry_hi, ex)
    text = f"(exit {ex:g} - entry {mid:.2f}) / {mid:.2f} = {pnl:+.1f}%" if pnl is not None else "No exit price recorded"
    if pnl is not None and display_pnl(stored_pnl if stored_pnl is not None else pnl) is None:
        text += "  (hidden: beyond the 200% display limit)"
    return text


# ── Points (premium points gained / lost) ────────────────────────────────────
# What traders say: "entered 100, target 155 → +55 points". Same entry as the
# P&L % above (range midpoint for signals; the actual fill for trades), so
# points and % always agree. Points are per unit of premium; × lot size = ₹.

def points(entry, price):
    """price − entry, rounded to 2 dp; None when either is missing / entry ≤ 0."""
    e, p = _num(entry), _num(price)
    if e is None or p is None or e <= 0 or p < 0:
        return None
    return round(p - e, 2)


def signal_points(entry_lo, entry_hi, price):
    """Points from a signal's planned entry (range midpoint) to ``price`` —
    its exit, a target or the stop."""
    return points(entry_mid(entry_lo, entry_hi), price)


def fmt_points(pts, unit=True):
    """'+55 pts' / '+12.5 pts' / '−20 pts' (true minus sign); '' for None."""
    if pts is None:
        return ""
    v = round(float(pts), 2)
    body = f"{abs(v):.2f}".rstrip("0").rstrip(".") or "0"
    sign = "+" if v > 0 else ("−" if v < 0 else "")
    return f"{sign}{body}{' pts' if unit else ''}"
