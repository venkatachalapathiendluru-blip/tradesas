# option_reversal/option_utils.py
"""
Utility functions for option expiry calculation and premium fetching
"""

from datetime import datetime, timedelta, date
from decimal import Decimal
from marketdata.models import OptionChain, MarketRecord
from typing import List, Dict, Optional, Tuple
import math


def get_next_expiry_dates(index: str, count: int = 6) -> List[date]:
    """
    Get next N expiry dates for an index
    NIFTY & BANKNIFTY: Weekly expiries (every Thursday)
    SENSEX: Monthly expiries (last Thursday of month)

    Args:
        index: NIFTY, BANKNIFTY, or SENSEX
        count: Number of expiries to return

    Returns:
        List of expiry dates
    """
    today = datetime.now().date()
    expiries = []

    if index in ["NIFTY", "BANKNIFTY"]:
        # Weekly expiries - every Thursday
        current_date = today
        while len(expiries) < count:
            # Find next Thursday
            days_until_thursday = (3 - current_date.weekday()) % 7
            if days_until_thursday == 0 and current_date <= today:
                days_until_thursday = 7

            next_thursday = current_date + timedelta(days=days_until_thursday)
            expiries.append(next_thursday)
            current_date = next_thursday + timedelta(days=1)

    elif index == "SENSEX":
        # Monthly expiries - last Thursday of month
        current_date = today
        while len(expiries) < count:
            # Move to next month
            if current_date.month == 12:
                next_month = current_date.replace(year=current_date.year + 1, month=1, day=1)
            else:
                next_month = current_date.replace(month=current_date.month + 1, day=1)

            # Find last Thursday of the month
            last_day = (next_month - timedelta(days=1))
            # Go back to find last Thursday
            days_back = (last_day.weekday() - 3) % 7
            last_thursday = last_day - timedelta(days=days_back)

            if last_thursday > today and last_thursday not in expiries:
                expiries.append(last_thursday)

            current_date = next_month

    return sorted(expiries)[:count]


def get_nearest_expiry(index: str) -> date:
    """Get the nearest expiry date for an index"""
    expiries = get_next_expiry_dates(index, count=1)
    return expiries[0] if expiries else datetime.now().date()


def fetch_option_premium(index: str, expiry_date: date, strike: float, option_type: str) -> Optional[Decimal]:
    """
    Fetch real option premium from OptionChain table

    Args:
        index: NIFTY, BANKNIFTY, or SENSEX
        expiry_date: Expiry date
        strike: Strike price
        option_type: 'CE' or 'PE'

    Returns:
        Premium value or None if not found
    """
    try:
        option_chain = OptionChain.objects.filter(
            index=index,
            expiry_date=expiry_date,
            strike_price=Decimal(str(strike))
        ).first()

        if option_chain:
            if option_type == 'CE':
                return option_chain.call_ltp
            elif option_type == 'PE':
                return option_chain.put_ltp
    except Exception as e:
        print(f"Error fetching option premium: {e}")

    return None


def calculate_theoretical_premium(
    spot_price: float,
    strike: float,
    days_to_expiry: int,
    option_type: str,
    volatility: float = 15.0
) -> Decimal:
    """
    Calculate theoretical option premium using simplified Black-Scholes approximation

    Args:
        spot_price: Current spot price
        strike: Strike price
        days_to_expiry: Days until expiry
        option_type: 'CE' or 'PE'
        volatility: Implied volatility percentage (default 15%)

    Returns:
        Theoretical premium
    """
    # Intrinsic value
    if option_type == 'CE':
        intrinsic = max(spot_price - strike, 0)
    else:  # PE
        intrinsic = max(strike - spot_price, 0)

    # Time value (simplified calculation)
    # Time value decreases with days to expiry and distance from ATM
    time_to_expiry = days_to_expiry / 365.0

    # Moneyness (how far from ATM)
    moneyness = abs(spot_price - strike) / spot_price

    # Simplified time value calculation
    time_value = (volatility / 100) * spot_price * math.sqrt(time_to_expiry) * (1 - moneyness)
    time_value = max(time_value, 0)

    # For deep OTM, reduce time value significantly
    if moneyness > 0.03:  # More than 3% away
        time_value *= 0.5

    # For very close to expiry, reduce time value
    if days_to_expiry <= 3:
        time_value *= (days_to_expiry / 3)

    total_premium = intrinsic + time_value

    # Minimum premium
    min_premium = 5 if days_to_expiry > 0 else intrinsic
    total_premium = max(total_premium, min_premium)

    return Decimal(str(round(total_premium, 2)))


def get_option_premium_with_fallback(
    index: str,
    expiry_date: date,
    strike: float,
    option_type: str,
    spot_price: float
) -> Decimal:
    """
    Get option premium - try real data first, fallback to theoretical calculation

    Args:
        index: NIFTY, BANKNIFTY, or SENSEX
        expiry_date: Expiry date
        strike: Strike price
        option_type: 'CE' or 'PE'
        spot_price: Current spot price

    Returns:
        Option premium
    """
    # Try to fetch real premium first
    real_premium = fetch_option_premium(index, expiry_date, strike, option_type)

    if real_premium and real_premium > 0:
        return real_premium

    # Fallback to theoretical calculation
    days_to_expiry = (expiry_date - datetime.now().date()).days
    days_to_expiry = max(days_to_expiry, 0)

    return calculate_theoretical_premium(
        spot_price=spot_price,
        strike=strike,
        days_to_expiry=days_to_expiry,
        option_type=option_type,
        volatility=15.0  # Default IV
    )


def calculate_entry_target_sl_with_expiry(
    index: str,
    expiry_date: date,
    strike: float,
    option_type: str,
    spot_price: float,
    trend: str
) -> Dict[str, Decimal]:
    """
    Calculate entry, targets, and stop loss based on expiry

    Args:
        index: NIFTY, BANKNIFTY, or SENSEX
        expiry_date: Selected expiry date
        strike: Strike price
        option_type: 'CE' or 'PE'
        spot_price: Current spot price
        trend: 'Bullish' or 'Bearish'

    Returns:
        Dict with entry_min, entry_max, target_1, target_2, target_3, stop_loss
    """
    # Get current premium
    base_premium = get_option_premium_with_fallback(
        index, expiry_date, strike, option_type, spot_price
    )

    base_premium = float(base_premium)

    # Entry zone: -10% to +10% of current premium
    entry_min = Decimal(str(round(base_premium * 0.90, 2)))
    entry_max = Decimal(str(round(base_premium * 1.10, 2)))

    # Targets based on entry
    target_1 = Decimal(str(round(base_premium * 1.50, 2)))  # +50%
    target_2 = Decimal(str(round(base_premium * 2.00, 2)))  # +100%
    target_3 = Decimal(str(round(base_premium * 2.50, 2)))  # +150%

    # Stop loss: -30% to -40% based on days to expiry
    days_to_expiry = (expiry_date - datetime.now().date()).days

    if days_to_expiry <= 3:
        sl_percentage = 0.50  # Tighter SL for near expiry
    elif days_to_expiry <= 7:
        sl_percentage = 0.60
    else:
        sl_percentage = 0.70

    stop_loss = Decimal(str(round(base_premium * sl_percentage, 2)))

    return {
        'entry_min': entry_min,
        'entry_max': entry_max,
        'target_1': target_1,
        'target_2': target_2,
        'target_3': target_3,
        'stop_loss': stop_loss,
        'current_premium': Decimal(str(base_premium))
    }


def format_expiry_for_display(expiry_date: date) -> str:
    """
    Format expiry date for display

    Args:
        expiry_date: Expiry date

    Returns:
        Formatted string like "12-Dec-2024 (5 days)"
    """
    days_remaining = (expiry_date - datetime.now().date()).days

    formatted_date = expiry_date.strftime("%d-%b-%Y")

    if days_remaining == 0:
        days_text = "Today"
    elif days_remaining == 1:
        days_text = "Tomorrow"
    else:
        days_text = f"{days_remaining} days"

    return f"{formatted_date} ({days_text})"
