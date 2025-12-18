"""
Option Trading Calculators for Option Buyers
Comprehensive calculators for strike selection, entry/exit, risk/reward, and Greeks
"""

from decimal import Decimal
from datetime import date, timedelta
import math


# ===========================================================================
# 1. STRIKE PRICE CALCULATOR
# ===========================================================================

def calculate_strikes(spot_price, signal_type, index="NIFTY"):
    """
    Calculate recommended strike prices for option buyers

    Args:
        spot_price: Current spot price
        signal_type: "BUY_CE" or "BUY_PE"
        index: "NIFTY", "BANKNIFTY", or "SENSEX"

    Returns:
        dict with atm, itm, otm, deep_otm strikes
    """
    spot = float(spot_price)

    # Determine strike interval based on index
    if index == "BANKNIFTY":
        interval = 100  # Bank Nifty strikes are in 100s
    elif index == "NIFTY":
        interval = 50   # Nifty strikes are in 50s
    else:  # SENSEX
        interval = 100

    # Round to nearest strike
    atm = round(spot / interval) * interval

    if signal_type == "BUY_CE":
        # For Call buyers
        itm = atm - interval      # 1 strike ITM (safer, higher premium)
        otm = atm + interval      # 1 strike OTM (recommended - better R:R)
        deep_otm = atm + (2 * interval)  # 2 strikes OTM (aggressive)
    else:  # BUY_PE
        # For Put buyers
        itm = atm + interval      # 1 strike ITM
        otm = atm - interval      # 1 strike OTM (recommended)
        deep_otm = atm - (2 * interval)  # 2 strikes OTM

    return {
        "atm_strike": int(atm),
        "itm_strike": int(itm),
        "otm_strike": int(otm),
        "deep_otm_strike": int(deep_otm),
        "spot_price": spot
    }


# ===========================================================================
# 2. ENTRY & EXIT CALCULATOR
# ===========================================================================

def calculate_entry_exit(pivot_levels, signal_type, estimated_premium=100):
    """
    Calculate entry zone, targets, and stop loss

    Args:
        pivot_levels: dict with P, R1, R2, S1, S2
        signal_type: "BUY_CE" or "BUY_PE"
        estimated_premium: Estimated option premium (default 100)

    Returns:
        dict with entry range, targets (T1, T2, T3), and stop loss
    """
    premium = float(estimated_premium)

    # Entry range: ±10% of estimated premium
    entry_min = premium * 0.9
    entry_max = premium * 1.1

    # Targets for option buyers
    target_1 = premium * 1.5   # 50% profit
    target_2 = premium * 2.0   # 100% profit (double)
    target_3 = premium * 3.0   # 200% profit (triple)

    # Stop loss: 25-30% loss
    stop_loss = premium * 0.70  # 30% max loss

    return {
        "entry_price_min": round(entry_min, 2),
        "entry_price_max": round(entry_max, 2),
        "target_1": round(target_1, 2),
        "target_2": round(target_2, 2),
        "target_3": round(target_3, 2),
        "stop_loss": round(stop_loss, 2),
    }


# ===========================================================================
# 3. RISK/REWARD CALCULATOR
# ===========================================================================

def calculate_risk_reward(entry_price, stop_loss, targets):
    """
    Calculate risk/reward metrics

    Args:
        entry_price: Entry premium
        stop_loss: Stop loss premium
        targets: list of target premiums [T1, T2, T3]

    Returns:
        dict with risk, rewards, and R:R ratios
    """
    entry = float(entry_price)
    sl = float(stop_loss)

    risk_amount = entry - sl

    rewards = []
    ratios = []

    for target in targets:
        t = float(target)
        reward = t - entry
        rewards.append(round(reward, 2))

        if risk_amount > 0:
            ratio = reward / risk_amount
            ratios.append(round(ratio, 2))
        else:
            ratios.append(0)

    return {
        "risk_amount": round(risk_amount, 2),
        "reward_t1": rewards[0] if len(rewards) > 0 else 0,
        "reward_t2": rewards[1] if len(rewards) > 1 else 0,
        "reward_t3": rewards[2] if len(rewards) > 2 else 0,
        "ratio_t1": ratios[0] if len(ratios) > 0 else 0,
        "ratio_t2": ratios[1] if len(ratios) > 1 else 0,
        "ratio_t3": ratios[2] if len(ratios) > 2 else 0,
    }


# ===========================================================================
# 4. EXPIRY RECOMMENDATION
# ===========================================================================

def recommend_expiry(signal_strength="MODERATE"):
    """
    Recommend expiry date based on signal strength

    Args:
        signal_strength: "STRONG", "MODERATE", or "WEAK"

    Returns:
        tuple (recommended_expiry_date, days_to_expiry)
    """
    today = date.today()

    # Find next Thursday (weekly expiry for Nifty/BankNifty)
    days_ahead = 3 - today.weekday()  # Thursday is 3
    if days_ahead <= 0:
        days_ahead += 7

    next_thursday = today + timedelta(days=days_ahead)

    if signal_strength == "STRONG":
        # For strong signals: current or next week
        recommended = next_thursday
        days = (recommended - today).days
    elif signal_strength == "MODERATE":
        # For moderate signals: next week
        recommended = next_thursday + timedelta(days=7)
        days = (recommended - today).days
    else:  # WEAK
        # For weak signals: monthly expiry (safer)
        # Find last Thursday of next month
        next_month = today.replace(day=28) + timedelta(days=4)
        last_day = (next_month.replace(day=1) - timedelta(days=1))

        # Find last Thursday
        days_back = (last_day.weekday() - 3) % 7
        monthly_expiry = last_day - timedelta(days=days_back)

        recommended = monthly_expiry
        days = (recommended - today).days

    return recommended, days


# ===========================================================================
# 5. SIMPLIFIED GREEKS ESTIMATOR
# ===========================================================================

def estimate_greeks(strike, spot, days_to_expiry, option_type="CE", iv=0.20):
    """
    Simplified Greeks estimation (not Black-Scholes, just approximations)

    Args:
        strike: Strike price
        spot: Spot price
        days_to_expiry: Days until expiry
        option_type: "CE" or "PE"
        iv: Implied Volatility (default 20%)

    Returns:
        dict with delta, theta, vega, gamma
    """
    moneyness = spot / strike if strike > 0 else 1.0
    time_factor = math.sqrt(days_to_expiry / 365) if days_to_expiry > 0 else 0.01

    # Delta approximation (0 to 1 for CE, -1 to 0 for PE)
    if option_type == "CE":
        if moneyness >= 1.02:  # ITM
            delta = 0.65 + (moneyness - 1) * 20
        elif moneyness <= 0.98:  # OTM
            delta = 0.35 - (1 - moneyness) * 20
        else:  # ATM
            delta = 0.50
        delta = max(0.05, min(0.95, delta))
    else:  # PE
        if moneyness >= 1.02:  # OTM for puts
            delta = -0.35 + (moneyness - 1) * 20
        elif moneyness <= 0.98:  # ITM for puts
            delta = -0.65 - (1 - moneyness) * 20
        else:  # ATM
            delta = -0.50
        delta = max(-0.95, min(-0.05, delta))

    # Theta approximation (time decay per day)
    # Higher for ATM, lower for OTM/ITM
    atm_factor = 1.0 - abs(moneyness - 1.0) * 5
    atm_factor = max(0.3, min(1.0, atm_factor))
    theta = -(spot * iv * atm_factor) / (2 * time_factor * 365)
    theta = max(-50, min(-5, theta))  # Reasonable range

    # Vega approximation (sensitivity to IV)
    vega = spot * time_factor * atm_factor * 0.5
    vega = max(5, min(100, vega))

    # Gamma approximation (delta acceleration)
    gamma = atm_factor / (spot * iv * time_factor)
    gamma = max(0.001, min(0.05, gamma))

    return {
        "delta": round(delta, 3),
        "theta": round(theta, 2),
        "vega": round(vega, 2),
        "gamma": round(gamma, 4),
    }


# ===========================================================================
# 6. CONFIDENCE SCORE CALCULATOR
# ===========================================================================

def calculate_confidence_score(reversal_data):
    """
    Calculate confidence score (0-100) based on multiple factors

    Args:
        reversal_data: dict with trend info, streak days, change, etc.

    Returns:
        int confidence score (0-100)
    """
    score = 50  # Base score

    # Factor 1: Streak strength (longer streak = more confident)
    streak_days = reversal_data.get("new_streak_days", 0)
    if streak_days >= 5:
        score += 20
    elif streak_days >= 3:
        score += 10
    elif streak_days >= 1:
        score += 5

    # Factor 2: Change magnitude (bigger change = more confident)
    change = abs(float(reversal_data.get("new_change", 0)))
    if change >= 500:
        score += 20
    elif change >= 200:
        score += 10
    elif change >= 100:
        score += 5

    # Factor 3: Momentum bias alignment
    momentum = reversal_data.get("momentum_bias", "NEUTRAL")
    to_trend = reversal_data.get("to_trend", "")

    if (momentum == "BUY_CE" and to_trend == "Bullish") or \
       (momentum == "BUY_PE" and to_trend == "Bearish"):
        score += 10  # Perfect alignment
    elif momentum == "NEUTRAL":
        score -= 10  # Conflicting signals

    # Cap score between 0 and 100
    return max(0, min(100, score))


# ===========================================================================
# 7. PCR (PUT-CALL RATIO) CALCULATOR
# ===========================================================================

def calculate_pcr(call_oi, put_oi):
    """
    Calculate Put-Call Ratio

    PCR > 1.0 = Bullish (more puts = expecting upside)
    PCR < 1.0 = Bearish (more calls = expecting downside)

    Args:
        call_oi: Total Call Open Interest
        put_oi: Total Put Open Interest

    Returns:
        float PCR value
    """
    if call_oi == 0:
        return 0

    pcr = put_oi / call_oi
    return round(pcr, 3)


# ===========================================================================
# 8. MAX PAIN CALCULATOR
# ===========================================================================

def calculate_max_pain(option_chain_data):
    """
    Calculate max pain strike (strike where max options expire worthless)

    Args:
        option_chain_data: list of dicts with strike, call_oi, put_oi

    Returns:
        int max pain strike price
    """
    if not option_chain_data:
        return None

    max_pain_strike = None
    min_pain_value = float('inf')

    for strike_data in option_chain_data:
        strike = strike_data['strike']

        # Calculate total pain at this strike
        total_pain = 0

        for other_strike in option_chain_data:
            other_strike_price = other_strike['strike']
            call_oi = other_strike.get('call_oi', 0)
            put_oi = other_strike.get('put_oi', 0)

            # Call pain (if spot > strike, call holders profit)
            if strike > other_strike_price:
                total_pain += call_oi * (strike - other_strike_price)

            # Put pain (if spot < strike, put holders profit)
            if strike < other_strike_price:
                total_pain += put_oi * (other_strike_price - strike)

        if total_pain < min_pain_value:
            min_pain_value = total_pain
            max_pain_strike = strike

    return max_pain_strike


# ===========================================================================
# 9. POSITION SIZE CALCULATOR
# ===========================================================================

def calculate_position_size(capital, risk_percent, entry_price, stop_loss, lot_size=1):
    """
    Calculate how many lots to trade based on risk management

    Args:
        capital: Total trading capital
        risk_percent: % of capital to risk (e.g., 2 for 2%)
        entry_price: Entry premium per share
        stop_loss: Stop loss premium
        lot_size: Lot size (Nifty=50, BankNifty=15, etc.)

    Returns:
        dict with recommended lots and total risk
    """
    capital = float(capital)
    entry = float(entry_price)
    sl = float(stop_loss)

    # Risk per share
    risk_per_share = entry - sl

    # Max capital to risk
    max_risk_amount = capital * (risk_percent / 100)

    # Total risk per lot
    risk_per_lot = risk_per_share * lot_size

    # Number of lots
    if risk_per_lot > 0:
        lots = int(max_risk_amount / risk_per_lot)
    else:
        lots = 0

    # Ensure at least 1 lot if capital allows
    if lots == 0 and capital >= (entry * lot_size):
        lots = 1

    return {
        "recommended_lots": lots,
        "total_risk": round(lots * risk_per_lot, 2),
        "total_investment": round(lots * entry * lot_size, 2),
        "risk_per_lot": round(risk_per_lot, 2)
    }


# ===========================================================================
# 10. WIN RATE CALCULATOR
# ===========================================================================

def calculate_win_rate(trades):
    """
    Calculate win rate from historical trades

    Args:
        trades: QuerySet or list of OptionTrade objects

    Returns:
        dict with win_rate, avg_profit, avg_loss, profit_factor
    """
    if not trades:
        return {
            "win_rate": 0,
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "avg_profit": 0,
            "avg_loss": 0,
            "profit_factor": 0
        }

    closed_trades = [t for t in trades if t.status in ["CLOSED", "TARGET_1_HIT", "TARGET_2_HIT", "TARGET_3_HIT", "STOPPED_OUT"]]

    if not closed_trades:
        return {"win_rate": 0, "total_trades": 0}

    wins = [t for t in closed_trades if t.is_winning]
    losses = [t for t in closed_trades if not t.is_winning]

    win_count = len(wins)
    loss_count = len(losses)
    total = len(closed_trades)

    win_rate = (win_count / total * 100) if total > 0 else 0

    avg_profit = sum([float(t.profit_loss) for t in wins]) / win_count if win_count > 0 else 0
    avg_loss = sum([abs(float(t.profit_loss)) for t in losses]) / loss_count if loss_count > 0 else 0

    profit_factor = (avg_profit * win_count) / (avg_loss * loss_count) if (avg_loss * loss_count) > 0 else 0

    return {
        "win_rate": round(win_rate, 2),
        "total_trades": total,
        "wins": win_count,
        "losses": loss_count,
        "avg_profit": round(avg_profit, 2),
        "avg_loss": round(avg_loss, 2),
        "profit_factor": round(profit_factor, 2)
    }
