# trade_plans/daily_insights_api.py
"""
Daily Trading Insights API
Provides day-wise market analysis, traps, and actionable trading insights
"""

from datetime import date, timedelta, time as dt_time
from collections import defaultdict
from typing import Dict, List

from django.db.models import Avg, Max, Min, Count
from rest_framework.decorators import api_view
from rest_framework.response import Response

from marketdata.models import (
    MarketRecord, CandlestickPattern, MarketTrap, 
    SniperLevel, FiiDiiRecord
)

# Try to import optional models
try:
    from marketdata.models import OptionBuyerSafetyScore
except ImportError:
    OptionBuyerSafetyScore = None
from trade_plans.models import TradePlan


def analyze_daily_traps(target_date: date, instrument: str = "NIFTY") -> Dict:
    """
    Analyze how market trapped traders on a specific day
    """
    traps = {
        "trap_detected": False,
        "trap_type": None,
        "trap_description": "",
        "how_to_avoid": "",
        "victims": []
    }
    
    # Check MarketTrap model
    market_trap = MarketTrap.objects.filter(date=target_date).first()
    if market_trap and market_trap.trap_detected:
        traps["trap_detected"] = True
        traps["trap_type"] = market_trap.trap_type
        traps["trap_description"] = market_trap.description or "Market created a false signal"
        
    # Check for false breakouts
    sniper_levels = SniperLevel.objects.filter(
        index=instrument,
        date=target_date
    ).first()
    
    if sniper_levels:
        # Get intraday data
        records = MarketRecord.objects.filter(
            index=instrument,
            date=target_date
        ).exclude(interval="1d").order_by("hour")
        
        if records.exists():
            day_high = max(float(r.high) for r in records)
            day_low = min(float(r.low) for r in records)
            day_open = float(records.first().open)
            day_close = float(records.last().close)
            
            # False breakout above resistance
            if day_high > sniper_levels.resistance and day_close < sniper_levels.resistance:
                traps["trap_detected"] = True
                traps["trap_type"] = "BULL_TRAP"
                traps["trap_description"] = f"Market broke above {sniper_levels.resistance} but closed below it"
                traps["how_to_avoid"] = "Wait for candle close above resistance before entering CE"
                traps["victims"].append("CE buyers who entered on breakout")
            
            # False breakdown below support
            elif day_low < sniper_levels.support and day_close > sniper_levels.support:
                traps["trap_detected"] = True
                traps["trap_type"] = "BEAR_TRAP"
                traps["trap_description"] = f"Market broke below {sniper_levels.support} but closed above it"
                traps["how_to_avoid"] = "Wait for candle close below support before entering PE"
                traps["victims"].append("PE buyers who entered on breakdown")
    
    # Check for pattern failures
    patterns = CandlestickPattern.objects.filter(
        record__index=instrument,
        record__date=target_date,
        success=False
    )
    
    if patterns.exists():
        failed_patterns = [p.pattern_type for p in patterns]
        if not traps["trap_detected"]:
            traps["trap_detected"] = True
            traps["trap_type"] = "PATTERN_FAILURE"
        traps["trap_description"] += f" Failed patterns: {', '.join(failed_patterns)}"
        traps["victims"].extend([f"{p} traders" for p in failed_patterns])
    
    return traps


def get_daily_market_summary(target_date: date, instrument: str = "NIFTY") -> Dict:
    """
    Get comprehensive daily market summary
    """
    summary = {
        "date": target_date.isoformat(),
        "instrument": instrument,
        "price_action": {},
        "market_sentiment": {},
        "key_levels": {},
        "patterns": [],
        "traps": {},
        "fii_dii": {},
        "vix": None,
        "safety_score": None,
        "trade_plans": [],
        "lessons_learned": [],
        "today_strategy": []
    }
    
    # Price action
    records = MarketRecord.objects.filter(
        index=instrument,
        date=target_date
    ).exclude(interval="1d").order_by("hour")
    
    if records.exists():
        day_open = float(records.first().open)
        day_close = float(records.last().close)
        day_high = max(float(r.high) for r in records)
        day_low = min(float(r.low) for r in records)
        
        summary["price_action"] = {
            "open": day_open,
            "high": day_high,
            "low": day_low,
            "close": day_close,
            "change": day_close - day_open,
            "change_pct": ((day_close - day_open) / day_open * 100) if day_open else 0,
            "range": day_high - day_low,
            "range_pct": ((day_high - day_low) / day_open * 100) if day_open else 0,
            "trend": "BULLISH" if day_close > day_open else "BEARISH" if day_close < day_open else "NEUTRAL"
        }
    
    # Sniper levels
    sniper = SniperLevel.objects.filter(index=instrument, date=target_date).first()
    if sniper:
        summary["key_levels"] = {
            "resistance": float(sniper.resistance),
            "support": float(sniper.support),
            "pivot": float(sniper.pivot) if sniper.pivot else None,
            "breakout_direction": sniper.breakout_direction,
            "breakout_confirmed": sniper.breakout_confirmed
        }
    
    # Patterns
    patterns = CandlestickPattern.objects.filter(
        record__index=instrument,
        record__date=target_date
    ).order_by("-confidence")
    
    summary["patterns"] = [
        {
            "pattern": p.pattern_type,
            "timeframe": p.timeframe,
            "confidence": p.confidence,
            "recommendation": p.trade_recommendation,
            "success": p.success,
            "reaction": p.reaction_direction,
            "notes": p.notes
        }
        for p in patterns
    ]
    
    # Traps
    summary["traps"] = analyze_daily_traps(target_date, instrument)
    
    # FII/DII
    fii_dii = FiiDiiRecord.objects.filter(date=target_date).first()
    if fii_dii:
        summary["fii_dii"] = {
            "fii_net": float(fii_dii.fii_net),
            "dii_net": float(fii_dii.dii_net),
            "total_net": float(fii_dii.fii_net + fii_dii.dii_net),
            "bias": "BULLISH" if (fii_dii.fii_net + fii_dii.dii_net) > 0 else "BEARISH"
        }
    
    # VIX (if available)
    # Note: VIX data might be in MarketRecord or separate model
    # For now, we'll skip it if not available
    
    # Safety Score (if model exists)
    if OptionBuyerSafetyScore:
        try:
            safety = OptionBuyerSafetyScore.objects.filter(
                index=instrument,
                timestamp__date=target_date
            ).order_by("-timestamp").first()
            if safety:
                summary["safety_score"] = {
                    "score": safety.overall_score,
                    "verdict": safety.verdict,
                    "suggested_side": safety.suggested_side
                }
        except Exception:
            pass
    
    # Trade Plans
    plans = TradePlan.objects.filter(
        instrument=instrument,
        predicted_at__date=target_date
    )
    summary["trade_plans"] = [
        {
            "side": p.side,
            "strike": p.strike,
            "confidence": float(p.confidence_score),
            "result": p.result,
            "reason": p.reason_text
        }
        for p in plans
    ]
    
    # Generate lessons learned
    summary["lessons_learned"] = generate_lessons(summary)
    
    # Generate today's strategy
    summary["today_strategy"] = generate_today_strategy(summary, target_date)
    
    return summary


def generate_lessons(day_summary: Dict) -> List[str]:
    """Generate lessons learned from the day"""
    lessons = []
    
    # Trap lessons
    if day_summary["traps"].get("trap_detected"):
        trap_type = day_summary["traps"]["trap_type"]
        if trap_type == "BULL_TRAP":
            lessons.append("⚠️ Bull trap occurred - Always wait for candle close confirmation before entering CE")
        elif trap_type == "BEAR_TRAP":
            lessons.append("⚠️ Bear trap occurred - Always wait for candle close confirmation before entering PE")
        
        if day_summary["traps"].get("how_to_avoid"):
            lessons.append(f"💡 {day_summary['traps']['how_to_avoid']}")
    
    # Pattern lessons
    failed_patterns = [p for p in day_summary["patterns"] if p["success"] is False]
    if failed_patterns:
        patterns_list = ", ".join([p["pattern"] for p in failed_patterns])
        lessons.append(f"❌ Failed patterns: {patterns_list} - Be cautious with these patterns")
    
    successful_patterns = [p for p in day_summary["patterns"] if p["success"] is True]
    if successful_patterns:
        patterns_list = ", ".join([p["pattern"] for p in successful_patterns])
        lessons.append(f"✅ Successful patterns: {patterns_list} - These patterns worked well")
    
    # Volatility lessons
    if day_summary["price_action"].get("range_pct", 0) > 2:
        lessons.append("📊 High volatility day - Use wider stop losses and smaller position sizes")
    
    # FII/DII lessons
    if day_summary["fii_dii"]:
        if abs(day_summary["fii_dii"]["total_net"]) > 1000:
            bias = day_summary["fii_dii"]["bias"]
            lessons.append(f"💰 Strong institutional {bias.lower()} flow - Follow the smart money")
    
    return lessons


def generate_today_strategy(day_summary: Dict, analysis_date: date) -> List[str]:
    """Generate actionable strategy for today based on yesterday's analysis"""
    strategy = []
    
    # Check if this is for today
    if analysis_date == date.today() - timedelta(days=1):
        strategy.append("📅 Based on yesterday's market action:")
        
        # Trend continuation/reversal
        if day_summary["price_action"]:
            trend = day_summary["price_action"]["trend"]
            change_pct = day_summary["price_action"]["change_pct"]
            
            if abs(change_pct) > 1:
                if trend == "BULLISH":
                    strategy.append("📈 Strong bullish close yesterday - Look for CE opportunities on dips")
                    strategy.append("⚠️ Avoid PE unless clear reversal signals appear")
                elif trend == "BEARISH":
                    strategy.append("📉 Strong bearish close yesterday - Look for PE opportunities on bounces")
                    strategy.append("⚠️ Avoid CE unless clear reversal signals appear")
        
        # Key levels strategy
        if day_summary["key_levels"]:
            resistance = day_summary["key_levels"]["resistance"]
            support = day_summary["key_levels"]["support"]
            strategy.append(f"🎯 Watch {support} support and {resistance} resistance")
            strategy.append(f"   - CE above {resistance} with confirmation")
            strategy.append(f"   - PE below {support} with confirmation")
            strategy.append(f"   - Range trading between levels")
        
        # Trap avoidance
        if day_summary["traps"].get("trap_detected"):
            strategy.append("🚨 Market trapped traders yesterday - Be extra cautious today")
            strategy.append("   - Wait for 15-30 min after breakout before entering")
            strategy.append("   - Use smaller position sizes")
            strategy.append("   - Keep tight stop losses")
        
        # Pattern-based strategy
        successful_patterns = [p for p in day_summary["patterns"] if p["success"] is True]
        if successful_patterns:
            for pattern in successful_patterns[:2]:  # Top 2
                strategy.append(f"✅ If {pattern['pattern']} appears today, consider {pattern['recommendation']}")
        
        # VIX-based strategy
        if day_summary["vix"]:
            if day_summary["vix"] > 20:
                strategy.append("⚡ High VIX - Expect volatility, use wider stops")
            elif day_summary["vix"] < 12:
                strategy.append("😴 Low VIX - Market may be range-bound")
        
        # FII/DII strategy
        if day_summary["fii_dii"]:
            bias = day_summary["fii_dii"]["bias"]
            strategy.append(f"💼 Institutional bias: {bias} - Align trades with this direction")
    
    return strategy


@api_view(['GET'])
def daily_insights_api(request):
    """
    GET /market-intelligence/api/daily-insights/?date=2025-01-10&instrument=NIFTY&days=7
    
    Returns comprehensive daily trading insights
    """
    # Get parameters
    date_str = request.GET.get('date')
    instrument = request.GET.get('instrument', 'NIFTY')
    days = int(request.GET.get('days', 7))
    
    # Parse date or use today
    if date_str:
        target_date = date.fromisoformat(date_str)
    else:
        target_date = date.today()
    
    # Get insights for multiple days
    daily_insights = []
    for i in range(days):
        day = target_date - timedelta(days=i)
        summary = get_daily_market_summary(day, instrument)
        daily_insights.append(summary)
    
    return Response({
        "insights": daily_insights,
        "total_days": len(daily_insights),
        "instrument": instrument
    })
