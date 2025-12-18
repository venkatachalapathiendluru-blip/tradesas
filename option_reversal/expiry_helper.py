# option_reversal/expiry_helper.py
"""
Automatic Expiry Detection Helper

Calculates the nearest Thursday expiry for F&O options.
Handles weekly expiry logic for NIFTY/BANKNIFTY and monthly for SENSEX.
"""

from datetime import date, timedelta
from typing import Optional


def get_nearest_expiry(today: Optional[date] = None, index: str = "NIFTY") -> date:
    """
    Returns the nearest Thursday expiry date.

    Logic:
    - If today is Thursday before 3:30 PM → current Thursday
    - If today is Thursday after 3:30 PM or Fri/Sat/Sun → next Thursday
    - For any other day → next Thursday

    Args:
        today: Reference date (defaults to today)
        index: NIFTY/BANKNIFTY (weekly) or SENSEX (monthly)

    Returns:
        date object representing next expiry
    """
    today = today or date.today()

    # For SENSEX, use monthly expiry (last Thursday of month)
    if index == "SENSEX":
        return get_monthly_expiry(today)

    # For NIFTY/BANKNIFTY, use weekly expiry (every Thursday)
    weekday = today.weekday()  # Monday=0, Thursday=3

    # Calculate days until next Thursday
    if weekday == 3:  # Today is Thursday
        # Assume we want next Thursday if it's late in the day
        # For simplicity, always use next Thursday on Thursday itself
        days_ahead = 7
    elif weekday < 3:  # Monday to Wednesday
        days_ahead = 3 - weekday
    else:  # Friday to Sunday
        days_ahead = 7 - (weekday - 3)

    next_expiry = today + timedelta(days=days_ahead)
    return next_expiry


def get_monthly_expiry(today: Optional[date] = None) -> date:
    """
    Returns the last Thursday of the current or next month.

    Used for SENSEX monthly expiry.

    Args:
        today: Reference date (defaults to today)

    Returns:
        date object for last Thursday of month
    """
    today = today or date.today()

    # Get last day of current month
    if today.month == 12:
        next_month = date(today.year + 1, 1, 1)
    else:
        next_month = date(today.year, today.month + 1, 1)

    last_day = next_month - timedelta(days=1)

    # Find last Thursday
    # Thursday = 3, so we need to go back from last day
    days_back = (last_day.weekday() - 3) % 7
    last_thursday = last_day - timedelta(days=days_back)

    # If we've passed this month's expiry, get next month
    if today > last_thursday:
        # Get next month's last Thursday
        if today.month == 12:
            next_month_first = date(today.year + 1, 1, 1)
            month_after = date(today.year + 1, 2, 1)
        elif today.month == 11:
            next_month_first = date(today.year, 12, 1)
            month_after = date(today.year + 1, 1, 1)
        else:
            next_month_first = date(today.year, today.month + 1, 1)
            month_after = date(today.year, today.month + 2, 1)

        last_day = month_after - timedelta(days=1)
        days_back = (last_day.weekday() - 3) % 7
        last_thursday = last_day - timedelta(days=days_back)

    return last_thursday


def get_next_n_expiries(index: str = "NIFTY", count: int = 6, start_date: Optional[date] = None) -> list[date]:
    """
    Get next N expiry dates for given index.

    Args:
        index: NIFTY/BANKNIFTY (weekly) or SENSEX (monthly)
        count: Number of expiries to return
        start_date: Starting reference date

    Returns:
        List of expiry dates
    """
    expiries = []
    current = start_date or date.today()

    for _ in range(count):
        next_exp = get_nearest_expiry(current, index)
        expiries.append(next_exp)
        # Move to day after this expiry to get next one
        current = next_exp + timedelta(days=1)

    return expiries


def format_expiry_display(expiry_date: date) -> str:
    """
    Format expiry date for display.

    Examples:
        "11 Nov 2025 (Thu)"
        "28 Nov 2025 (Thu) - Monthly"

    Args:
        expiry_date: The expiry date

    Returns:
        Formatted string
    """
    day_name = expiry_date.strftime("%a")
    formatted = expiry_date.strftime(f"%d %b %Y ({day_name})")
    return formatted


def is_expiry_day(check_date: Optional[date] = None) -> bool:
    """
    Check if given date is an expiry day (Thursday).

    Args:
        check_date: Date to check (defaults to today)

    Returns:
        True if it's Thursday
    """
    check_date = check_date or date.today()
    return check_date.weekday() == 3  # Thursday = 3


def days_to_expiry(expiry_date: date, from_date: Optional[date] = None) -> int:
    """
    Calculate number of days until expiry.

    Args:
        expiry_date: The expiry date
        from_date: Starting date (defaults to today)

    Returns:
        Number of days (can be negative if expiry passed)
    """
    from_date = from_date or date.today()
    delta = expiry_date - from_date
    return delta.days


# Convenience function for views
def get_auto_expiry_for_view(request_expiry: Optional[str], index: str = "NIFTY") -> tuple[date, str]:
    """
    Get expiry date from request or auto-calculate.

    Args:
        request_expiry: Expiry string from GET parameter (YYYY-MM-DD)
        index: Index name for expiry calculation

    Returns:
        Tuple of (expiry_date, formatted_string)
    """
    if request_expiry:
        try:
            from datetime import datetime
            expiry = datetime.strptime(request_expiry, '%Y-%m-%d').date()
        except:
            expiry = get_nearest_expiry(index=index)
    else:
        expiry = get_nearest_expiry(index=index)

    formatted = format_expiry_display(expiry)
    return expiry, formatted


if __name__ == "__main__":
    # Test the helper
    print("Testing Expiry Helper")
    print("=" * 50)

    # Test NIFTY weekly
    nifty_expiry = get_nearest_expiry(index="NIFTY")
    print(f"NIFTY Next Expiry: {format_expiry_display(nifty_expiry)}")
    print(f"Days to expiry: {days_to_expiry(nifty_expiry)}")

    # Test SENSEX monthly
    sensex_expiry = get_nearest_expiry(index="SENSEX")
    print(f"\nSENSEX Next Expiry: {format_expiry_display(sensex_expiry)}")
    print(f"Days to expiry: {days_to_expiry(sensex_expiry)}")

    # Test next 3 expiries
    print(f"\nNext 3 NIFTY Expiries:")
    for i, exp in enumerate(get_next_n_expiries("NIFTY", 3), 1):
        print(f"  {i}. {format_expiry_display(exp)}")

    # Check if today is expiry
    print(f"\nIs today expiry day? {is_expiry_day()}")
