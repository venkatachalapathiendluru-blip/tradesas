"""Canonical NSE/BSE index-options expiry calendar + DTE (NIFTY/SENSEX/BANKNIFTY).

Single deterministic, side-effect-free source of truth for the option
expiry weekday/frequency rules, the NSE trading-holiday calendar used by
live expiry selection, and days-to-expiry (DTE) arithmetic.

WHY
---
Before this module the expiry rules + holiday set were hard-coded in
``optionchain.services._next_expiry/_expiry_list`` (the LIVE path every cached
expiry flows through) and re-implemented independently in at least six other
places (execution_engine._dte_from_expiry, night_engine, master_signal_engine,
signal_orchestrator, zero_dte_views, traps/market_utils, option_reversal,
backtest_engine).  Those copies drifted and some produced conflicting expiry
days / DTE.  This module is the single source; the live-path implementations
now delegate to it so a single change (e.g. lot-size-like rule updates) applies
everywhere.

ESTABLISHED PROJECT SEMANTICS (verified across every live code path — NOT
invented here):
  * NIFTY 50    : weekly, every TUESDAY   (weekday=1) — SEBI Oct 2024 move
  * SENSEX      : weekly, every THURSDAY  (weekday=3)
  * BANKNIFTY   : MONTHLY-only, last TUESDAY of the month (SEBI Oct 2024
                  discontinued weekly BankNifty options)
  * A scheduled expiry that falls on an NSE trading holiday -> the PREVIOUS
    trading day.
  * Holiday calendar source: the live path has always used the set formerly
    defined in ``optionchain.services._NSE_HOLIDAYS`` ("NSE official"
    2025/2026). Its single authoritative copy now lives here as NSE_HOLIDAYS.
  * DTE = calendar days from today to expiry; expiry day => 0; floor at 0
    (a past/parsing-failed expiry never returns a negative DTE).
  * When no expiry is available the project falls back to the next scheduled
    expiry weekday: (expiry_weekday - today.weekday()) % 7 or 7.

REMAINING PROJECT DIVERGENCES (deliberately NOT consolidated here — see
docs/audit/MBIE_CANONICAL_EXPIRY_2026-09-10.md):
  * marketdata.market_utils.NSE_HOLIDAYS_2025/2026 + get_next_weekly_expiry:
    a different partially-stale holiday list that rolls expiries FORWARD.
    Consumed only by the marketdata session banner + traps weekly-expiry label.
  * option_reversal/expiry_helper (+ option_utils.get_next_expiry_dates): still
    assume the pre-2024 NIFTY=Thursday / SENSEX=monthly calendar.
  * marketdata/backtest_engine._nse_expiries: uses the `holidays` library and
    intentionally floors DTE at 1 (offline historical backtest).
  * autotrade/futures_config.py: FUTURES (not options) expiry — the NSE index
    FUTURES calendar (Bank Nifty futures = monthly last Thursday) is a separate
    product domain.
"""

from __future__ import annotations

import calendar as _cal
from datetime import date, datetime, timedelta
from typing import List, Optional, Union

# ISO weekday (Mon=0 ... Sun=6). Matches marketdata.models.get_index_config()
# defaults AND optionchain.services.EXPIRY_WEEKDAY (SEBI Oct 2024).
EXPIRY_WEEKDAY = {
    "NIFTY": 1,       # Tuesday
    "SENSEX": 3,      # Thursday
    "BANKNIFTY": 1,   # Tuesday (monthly-only)
}

EXPIRY_FREQUENCY = {
    "NIFTY": "weekly",
    "SENSEX": "weekly",
    "BANKNIFTY": "monthly",
}


# Weekday-only NSE trading holidays.
# Single authoritative copy for LIVE expiry selection, moved verbatim from
# optionchain/services._NSE_HOLIDAYS ("NSE official" 2025/2026) so the two
# cannot drift. NOTE: marketdata/market_utils.NSE_HOLIDAYS_* is a DIFFERENT
# list used off the live expiry path (banner + traps) — reconcile manually.
NSE_HOLIDAYS: frozenset = frozenset(
    {
        # 2025 holidays
        date(2025, 2, 26),   # Mahashivratri
        date(2025, 3, 14),   # Holi
        date(2025, 3, 31),   # Id-Ul-Fitr (Ramadan Eid)
        date(2025, 4, 10),   # Shri Ram Navami
        date(2025, 4, 14),   # Dr. Baba Saheb Ambedkar Jayanti
        date(2025, 4, 18),   # Good Friday
        date(2025, 5, 1),    # Maharashtra Day
        date(2025, 8, 15),   # Independence Day
        date(2025, 8, 27),   # Ganesh Chaturthi
        date(2025, 10, 2),   # Gandhi Jayanti
        date(2025, 10, 24),  # Diwali Laxmi Pujan (Muhurat trading)
        date(2025, 10, 25),  # Diwali Balipratipada
        date(2025, 11, 5),   # Prakash Gurpurb / Guru Nanak Jayanti
        date(2025, 12, 25),  # Christmas
        # 2026 holidays (NSE official)
        date(2026, 1, 15),   # Maharashtra Municipal Election
        date(2026, 1, 26),   # Republic Day
        date(2026, 3, 3),    # Holi
        date(2026, 3, 26),   # Ram Navami
        date(2026, 3, 31),   # Mahavir Jayanti
        date(2026, 4, 3),    # Good Friday
        date(2026, 4, 14),   # Ambedkar Jayanti
        date(2026, 5, 1),    # Maharashtra Day
        date(2026, 5, 28),   # Bakri Id
        date(2026, 6, 26),   # Muharram
        date(2026, 9, 14),   # Ganesh Chaturthi
        date(2026, 10, 2),   # Gandhi Jayanti
        date(2026, 10, 20),  # Dussehra
        date(2026, 11, 8),   # Diwali Laxmi Pujan (Muhurat trading)
        date(2026, 11, 10),  # Diwali Balipratipada
        date(2026, 11, 24),  # Guru Nanak Jayanti
        date(2026, 12, 25),  # Christmas
    }
)


def _today() -> date:
    """Reference date for functions that default a ``today`` param."""
    return date.today()


def _norm_index(index: Optional[str]) -> str:
    """Normalise an index name; unknown indices fall back to NIFTY-like rules
    (matches the long-standing ``EXPIRY_WEEKDAY.get(idx, 1)`` behaviour)."""
    return (index or "NIFTY").upper()


# ── Calendar helpers ────────────────────────────────────────────────────────

def expiry_weekday(index: Optional[str]) -> int:
    """Scheduled expiry ISO weekday (Mon=0..Sun=6) for ``index``."""
    return EXPIRY_WEEKDAY.get(_norm_index(index), 1)


def expiry_frequency(index: Optional[str]) -> str:
    """'weekly' or 'monthly' for ``index``."""
    return EXPIRY_FREQUENCY.get(_norm_index(index), "weekly")


def is_nse_holiday(d: date) -> bool:
    """True if *d* is a weekend or an NSE trading holiday — the verified
    static list OR the live exchange calendar (marketdata.holidays), so a
    newly announced holiday also moves expiries without a code change."""
    if d.weekday() >= 5 or d in NSE_HOLIDAYS:
        return True
    try:
        from marketdata.holidays import is_market_holiday

        return is_market_holiday(d)
    except Exception:
        return False


def is_trading_day(d: date) -> bool:
    """True if *d* is a weekday and not an NSE trading holiday."""
    return not is_nse_holiday(d)


def prev_trading_day(d: date, max_lookback: int = 5) -> date:
    """If *d* is a holiday/weekend, walk backwards to the nearest trading day
    (max ``max_lookback`` days — covers long holiday bridges). Returns *d*
    unchanged if it is already a trading day."""
    for _ in range(max_lookback):
        if not is_nse_holiday(d):
            return d
        d -= timedelta(days=1)
    return d  # fallback (should never be reached for realistic calendars)


def last_weekday_of_month(year: int, month: int, weekday: int = 1) -> date:
    """Last ``weekday`` of the given month, adjusted for NSE holidays."""
    last_day = _cal.monthrange(year, month)[1]
    d = date(year, month, last_day)
    offset = (d.weekday() - weekday) % 7
    raw = d - timedelta(days=offset)
    return prev_trading_day(raw)


# ── Expiry selection ────────────────────────────────────────────────────────

def next_expiry(
    index: Optional[str],
    n: int = 0,
    today: Optional[date] = None,
) -> date:
    """Return the nth-next expiry for ``index`` (n=0 -> nearest upcoming, or
    today if today is the expiry day). Holiday-adjusted: a scheduled expiry on
    an NSE trading holiday returns the PREVIOUS trading day.

    ``today`` is the reference date (defaults to today) — needed when resolving
    backdated signals so the expiry is computed as of the signal's day.
    """
    today = today or _today()
    idx = _norm_index(index)

    # BANKNIFTY is monthly-only (SEBI Oct 2024): last Tuesday of the month.
    if idx == "BANKNIFTY":
        found: List[date] = []
        year, month = today.year, today.month
        while len(found) <= n:
            exp = last_weekday_of_month(year, month, weekday=1)
            if exp >= today:
                found.append(exp)
            month += 1
            if month > 12:
                month, year = 1, year + 1
        return found[n]

    # Weekly (NIFTY=Tuesday, SENSEX=Thursday)
    exp_wd = expiry_weekday(idx)
    days_ahead = (exp_wd - today.weekday()) % 7
    if days_ahead == 0:
        # Today IS the scheduled expiry weekday: n=0 -> today, n=1 -> +7d, ...
        raw = today + timedelta(weeks=n)
    else:
        # Next scheduled expiry is days_ahead away, then +n more weeks.
        raw = today + timedelta(days=days_ahead) + timedelta(weeks=n)
    # Shift to previous trading day if raw falls on a holiday.
    return prev_trading_day(raw)


def expiry_list(
    index: Optional[str],
    today: Optional[date] = None,
    count: int = 4,
) -> List[str]:
    """Next ``count`` expiry dates as upper-case ``%d-%b-%Y`` strings, ordered
    nearest first. Same selection rules as ``next_expiry``."""
    today = today or _today()
    if _norm_index(index) == "BANKNIFTY":
        results: List[str] = []
        year, month = today.year, today.month
        while len(results) < count:
            exp = last_weekday_of_month(year, month, weekday=1)
            if exp >= today:
                results.append(expiry_str(exp))
            month += 1
            if month > 12:
                month, year = 1, year + 1
        return results
    return [expiry_str(next_expiry(index, n, today=today)) for n in range(count)]


def expiry_str(d: date) -> str:
    """Format an expiry date the way the project carries it everywhere."""
    return d.strftime("%d-%b-%Y").upper()


def parse_expiry(expiry: Union[str, date, datetime, None]) -> Optional[date]:
    """Parse an expiry value into a :class:`date`, or None when missing/garbage.

    Accepts the project's canonical ``%d-%b-%Y`` string form (e.g.
    ``15-SEP-2026``) as well as already-parsed date/datetime objects."""
    if expiry is None:
        return None
    if isinstance(expiry, datetime):
        return expiry.date()
    if isinstance(expiry, date):
        return expiry
    if not isinstance(expiry, str) or not expiry.strip():
        return None
    try:
        return datetime.strptime(expiry.strip(), "%d-%b-%Y").date()
    except (ValueError, TypeError):
        return None


# ── Days-to-expiry (DTE) ────────────────────────────────────────────────────

def dte_to_expiry(exp: date, today: Optional[date] = None) -> int:
    """Calendar days from ``today`` to expiry ``exp``; expiry day -> 0; floor 0."""
    today = today or _today()
    return max((exp - today).days, 0)


def dte_from_expiry(
    expiry: Union[str, date, datetime, None],
    today: Optional[date] = None,
) -> Optional[int]:
    """DTE for the contract the cached ``expiry`` field refers to.

    Returns None when the expiry is missing/garbage (caller falls back to
    ``fallback_dte`` or marks provenance missing). Never negative.
    """
    exp = parse_expiry(expiry)
    if exp is None:
        return None
    return dte_to_expiry(exp, today=today)


def fallback_dte(index: Optional[str], today: Optional[date] = None) -> int:
    """DTE estimate when no concrete expiry is available: distance (in days) to
    the next scheduled expiry weekday, or 7 when today IS that weekday."""
    today = today or _today()
    exp_wd = expiry_weekday(index)
    return (exp_wd - today.weekday()) % 7 or 7