"""
Central market session utility for NSE India.
Used across templates (via context processor) and views.
"""

import datetime
import pytz

IST = pytz.timezone("Asia/Kolkata")

# NSE 2026 holidays (dates when exchange is closed on a weekday)
NSE_HOLIDAYS_2026 = {
    datetime.date(2026, 1, 26),  # Republic Day
    datetime.date(2026, 3, 2),  # Mahashivratri
    datetime.date(2026, 3, 25),  # Holi
    datetime.date(2026, 4, 2),  # Shri Ram Navami
    datetime.date(2026, 4, 14),  # Dr. B R Ambedkar Jayanti
    datetime.date(2026, 4, 18),  # Good Friday
    datetime.date(2026, 5, 1),  # Maharashtra Day
    datetime.date(2026, 6, 10),  # Id-ul-Adha (Bakri Id) — approx, NSE will confirm
    datetime.date(2026, 8, 15),  # Independence Day
    datetime.date(2026, 8, 27),  # Ganesh Chaturthi
    datetime.date(2026, 10, 2),  # Mahatma Gandhi Jayanti
    datetime.date(2026, 10, 20),  # Diwali Laxmi Pujan (Muhurat trading only)
    datetime.date(2026, 10, 21),  # Diwali Balipratipada
    datetime.date(2026, 11, 5),  # Gurunanak Jayanti
    datetime.date(2026, 12, 25),  # Christmas
}

# NSE 2025 holidays (for any lookback queries)
NSE_HOLIDAYS_2025 = {
    datetime.date(2025, 1, 26),  # Republic Day
    datetime.date(2025, 2, 26),  # Mahashivratri
    datetime.date(2025, 3, 14),  # Holi
    datetime.date(2025, 3, 31),  # Id-ul-Fitr (Ramadan Eid)
    datetime.date(2025, 4, 14),  # Dr. B R Ambedkar Jayanti
    datetime.date(2025, 4, 18),  # Good Friday
    datetime.date(2025, 5, 1),  # Maharashtra Day
    datetime.date(2025, 8, 15),  # Independence Day
    datetime.date(2025, 8, 27),  # Ganesh Chaturthi
    datetime.date(2025, 10, 2),  # Gandhi Jayanti
    datetime.date(2025, 10, 2),  # Diwali (Muhurat trading only)
    datetime.date(2025, 10, 24),  # Diwali Laxmi Pujan
    datetime.date(2025, 11, 5),  # Gurunanak Jayanti
    datetime.date(2025, 12, 25),  # Christmas
}

NSE_ALL_HOLIDAYS = NSE_HOLIDAYS_2025 | NSE_HOLIDAYS_2026


def is_nse_holiday(d: datetime.date) -> bool:
    """Exchange holiday? Delegates to marketdata.holidays (official Upstox
    calendar, cached; static verified list as fallback). The hand-typed
    NSE_HOLIDAYS_2025/2026 sets above are wrong for 2026 (10 holidays
    missing, 9 non-holidays listed) and are kept only for old importers."""
    from marketdata.holidays import is_market_holiday

    return is_market_holiday(d)


def is_trading_day(d: datetime.date) -> bool:
    """Returns True if NSE is open on this date."""
    return d.weekday() < 5 and not is_nse_holiday(d)


def get_market_session(now_ist: datetime.datetime = None) -> dict:
    """
    Returns comprehensive market session info.

    Returns dict:
      status: OPEN | PRE_OPEN | POST_CLOSE | CLOSED | WEEKEND | HOLIDAY
      label: human-readable status label
      emoji: icon string
      color: CSS color variable name (--green, --gold, --red, --blue)
      reason: reason string (holiday name, weekend, etc.)
      next_open: next opening date (datetime.date)
      minutes_to_open: int (negative if market is open)
      minutes_to_close: int (negative if market is closed)
      is_live: bool — True only when status == OPEN
      session_pct: 0-100 (% of trading day elapsed, 0 if not open)
    """
    if now_ist is None:
        now_ist = datetime.datetime.now(IST)

    today = now_ist.date()
    t = now_ist.time()

    # Time boundaries
    PRE_OPEN_START = datetime.time(9, 0)
    MARKET_OPEN = datetime.time(9, 15)
    MARKET_CLOSE = datetime.time(15, 30)
    POST_CLOSE_END = datetime.time(16, 0)

    is_weekend = today.weekday() >= 5
    is_holiday = is_nse_holiday(today)

    def _next_open(from_date: datetime.date) -> datetime.date:
        d = from_date + datetime.timedelta(days=1)
        for _ in range(14):
            if is_trading_day(d):
                return d
            d += datetime.timedelta(days=1)
        return d

    if is_weekend:
        day_name = "Saturday" if today.weekday() == 5 else "Sunday"
        next_open_date = _next_open(today)
        return {
            "status": "WEEKEND",
            "label": f"Weekend — {day_name}",
            "emoji": "🏖️",
            "color": "--blue",
            "reason": f"Market opens Monday {next_open_date.strftime('%d %b')}",
            "next_open": next_open_date,
            "minutes_to_open": None,
            "minutes_to_close": None,
            "is_live": False,
            "session_pct": 0,
        }

    if is_holiday:
        next_open_date = _next_open(today)
        from marketdata.holidays import holiday_name

        _hname = holiday_name(today)
        return {
            "status": "HOLIDAY",
            "label": f"Holiday · {_hname}" if _hname else "NSE Holiday",
            "emoji": "🎉",
            "color": "--blue",
            "reason": f"Market opens {next_open_date.strftime('%d %b %Y')}",
            "next_open": next_open_date,
            "minutes_to_open": None,
            "minutes_to_close": None,
            "is_live": False,
            "session_pct": 0,
        }

    # Weekday, not holiday — check time
    open_dt = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    close_dt = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
    total_mins = 375  # 9:15 to 15:30

    if t < PRE_OPEN_START:
        # Before 9 AM
        pre_open_dt = now_ist.replace(hour=9, minute=0, second=0, microsecond=0)
        diff_s = int((pre_open_dt - now_ist).total_seconds())
        return {
            "status": "CLOSED",
            "label": "Pre-market soon",
            "emoji": "🌅",
            "color": "--gold",
            "reason": f"Pre-open session starts at 9:00 AM",
            "next_open": today,
            "minutes_to_open": diff_s // 60,
            "minutes_to_close": None,
            "is_live": False,
            "session_pct": 0,
        }

    if PRE_OPEN_START <= t < MARKET_OPEN:
        diff_s = int((open_dt - now_ist).total_seconds())
        return {
            "status": "PRE_OPEN",
            "label": "Pre-open Session",
            "emoji": "⏳",
            "color": "--gold",
            "reason": f"Market opens at 9:15 AM IST",
            "next_open": today,
            "minutes_to_open": diff_s // 60,
            "minutes_to_close": None,
            "is_live": False,
            "session_pct": 0,
        }

    if MARKET_OPEN <= t <= MARKET_CLOSE:
        elapsed = int((now_ist - open_dt).total_seconds()) // 60
        remain = int((close_dt - now_ist).total_seconds())
        pct = min(100, int(elapsed / total_mins * 100))
        h, m = divmod(remain // 60, 60)
        if remain < 0:
            remain = 0
            pct = 100
        remain_label = f"{h}h {m}m" if h > 0 else f"{remain // 60}m"
        return {
            "status": "OPEN",
            "label": "Market Open",
            "emoji": "🟢",
            "color": "--green",
            "reason": f"Closes at 3:30 PM IST · {remain_label} left",
            "next_open": today,
            "minutes_to_open": 0,
            "minutes_to_close": remain // 60,
            "is_live": True,
            "session_pct": pct,
        }

    if MARKET_CLOSE < t <= POST_CLOSE_END:
        return {
            "status": "POST_CLOSE",
            "label": "Post-close Session",
            "emoji": "🔔",
            "color": "--gold",
            "reason": "Closing price session · futures still active",
            "next_open": _next_open(today),
            "minutes_to_open": None,
            "minutes_to_close": 0,
            "is_live": False,
            "session_pct": 100,
        }

    # After 4 PM
    next_open_date = _next_open(today)
    return {
        "status": "CLOSED",
        "label": "Market Closed",
        "emoji": "🔴",
        "color": "--red",
        "reason": f"Opens tomorrow {next_open_date.strftime('%d %b')} at 9:15 AM",
        "next_open": next_open_date,
        "minutes_to_open": None,
        "minutes_to_close": None,
        "is_live": False,
        "session_pct": 100,
    }


def get_next_weekly_expiry(index: str = "NIFTY") -> datetime.date:
    """Returns next weekly expiry date for the given index."""
    today = datetime.date.today()
    # NIFTY: Tuesday, SENSEX: Thursday, BANKNIFTY: monthly last Thursday
    target_weekday = 1 if index == "NIFTY" else 3  # Tue=1, Thu=3

    d = today
    for _ in range(10):
        d += datetime.timedelta(days=1)
        if d.weekday() == target_weekday and is_trading_day(d):
            return d
    return d


def get_previous_trading_day(from_date: datetime.date = None) -> datetime.date:
    """Returns the most recent trading day before (or on) from_date."""
    d = from_date or datetime.date.today()
    for _ in range(14):
        d -= datetime.timedelta(days=1)
        if is_trading_day(d):
            return d
    return d
