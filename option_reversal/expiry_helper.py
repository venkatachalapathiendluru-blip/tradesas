# option_reversal/expiry_helper.py
"""
Automatic Expiry Detection Helper

Compatibility helpers backed by the project's canonical options calendar.
"""

from datetime import date
from typing import Optional

from marketdata import expiry_calendar as calendar


def get_nearest_expiry(today: Optional[date] = None, index: str = "NIFTY") -> date:
    """Nearest canonical expiry, including today when it is expiry day."""
    return calendar.next_expiry(index, today=today)


def get_monthly_expiry(today: Optional[date] = None, index: str = "SENSEX") -> date:
    """Monthly selection using canonical weekday and holiday adjustment.

    Keep the legacy SENSEX default for callers explicitly requesting monthly.
    Nearest-expiry callers use the canonical weekly/monthly cadence instead.
    """
    today = today or date.today()
    year, month = today.year, today.month
    expiry = calendar.last_weekday_of_month(year, month, calendar.expiry_weekday(index))
    if expiry < today:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        expiry = calendar.last_weekday_of_month(year, month, calendar.expiry_weekday(index))
    return expiry


def get_next_n_expiries(
    index: str = "NIFTY", count: int = 6, start_date: Optional[date] = None
) -> list[date]:
    """
    Get next N expiry dates for given index.

    Args:
        index: NIFTY/SENSEX (weekly) or BANKNIFTY (monthly)
        count: Number of expiries to return
        start_date: Starting reference date

    Returns:
        List of expiry dates
    """
    today = start_date or date.today()
    return [calendar.next_expiry(index, n=n, today=today) for n in range(count)]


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


def is_expiry_day(check_date: Optional[date] = None, index: str = "NIFTY") -> bool:
    """Whether the date is a canonical, holiday-adjusted expiry for index."""
    check_date = check_date or date.today()
    return calendar.next_expiry(index, today=check_date) == check_date


def days_to_expiry(expiry_date: date, from_date: Optional[date] = None) -> int:
    """
    Calculate number of days until expiry.

    Args:
        expiry_date: The expiry date
        from_date: Starting date (defaults to today)

    Returns:
        Calendar days, floored at zero for a past expiry
    """
    return calendar.dte_to_expiry(expiry_date, today=from_date)


# Convenience function for views
def get_auto_expiry_for_view(
    request_expiry: Optional[str], index: str = "NIFTY"
) -> tuple[date, str]:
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

            expiry = datetime.strptime(request_expiry, "%Y-%m-%d").date()
        except (ValueError, TypeError):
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

    # Test SENSEX weekly
    sensex_expiry = get_nearest_expiry(index="SENSEX")
    print(f"\nSENSEX Next Expiry: {format_expiry_display(sensex_expiry)}")
    print(f"Days to expiry: {days_to_expiry(sensex_expiry)}")

    # Test next 3 expiries
    print(f"\nNext 3 NIFTY Expiries:")
    for i, exp in enumerate(get_next_n_expiries("NIFTY", 3), 1):
        print(f"  {i}. {format_expiry_display(exp)}")

    # Check if today is expiry
    print(f"\nIs today expiry day? {is_expiry_day()}")
