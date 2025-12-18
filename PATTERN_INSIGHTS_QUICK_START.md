# Pattern Insights - Quick Start Guide

## 🚀 Access the Dashboard

**Web Interface**:
```
http://127.0.0.1:8000/market-intelligence/pattern-insights/
```

**API Endpoint**:
```
http://127.0.0.1:8000/market-intelligence/pattern-insights/api/?days=30&instrument=NIFTY
```

## 📊 What You'll See

### Pattern Performance Cards
Each pattern shows:
- 📈 **Success Rate** - Color-coded (Green >60%, Yellow 40-60%, Red <40%)
- 🎯 **Average Confidence** - Mean confidence across all occurrences
- 📊 **Count** - Total times detected
- 🔮 **Tendency** - Likely direction based on latest 5 occurrences

### Daily Pattern Sections
- Click any date to expand/collapse
- See all patterns detected that day
- View timeframe, confidence, recommendation
- Check reaction (↑ rise, ↓ fall, → sideways)
- See success/failure status

## 🔧 Filters

**Date Range**:
- 7 Days
- 15 Days
- 30 Days (default)
- 60 Days
- 90 Days

**Instrument**:
- NIFTY
- BANKNIFTY
- SENSEX

## 📱 API Usage

### Basic Request
```bash
curl "http://localhost:8000/market-intelligence/pattern-insights/api/?days=30&instrument=NIFTY"
```

### Python Example
```python
import requests

response = requests.get(
    'http://localhost:8000/market-intelligence/pattern-insights/api/',
    params={'days': 30, 'instrument': 'NIFTY'}
)

data = response.json()

# Get high-success patterns
for pattern, stats in data['pattern_counts'].items():
    if stats['success_rate'] > 70:
        print(f"{stats['emoji']} {pattern}: {stats['success_rate']}%")
```

## 🎯 Pattern Emojis Reference

| Pattern | Emoji | Type |
|---------|-------|------|
| Doji | 🎯 | Reversal |
| Hammer | 🔨 | Bullish |
| Shooting Star | ⭐ | Bearish |
| Bullish Engulfing | 📈 | Bullish |
| Bearish Engulfing | 📉 | Bearish |
| Morning Star | 🌅 | Bullish |
| Evening Star | 🌆 | Bearish |
| Three White Soldiers | ⬆️ | Bullish |
| Three Black Crows | ⬇️ | Bearish |
| Harami | 🤰 | Reversal |
| Piercing Line | 🗡️ | Bullish |
| Dark Cloud Cover | ☁️ | Bearish |
| Hanging Man | 🧍 | Bearish |
| Inverted Hammer | 🔧 | Bullish |

## 💡 How to Use

### 1. Identify Reliable Patterns
Look for patterns with:
- ✅ Success rate >60% (green)
- ✅ High occurrence count (>10)
- ✅ Consistent tendency

### 2. Understand Context
Check:
- Which timeframes work best (5m, 15m, 30m, 1h)
- What market conditions favor the pattern
- Historical reaction magnitude

### 3. Make Trading Decisions
Use insights to:
- Focus on high-probability setups
- Avoid low-performing patterns
- Time entries based on tendency
- Set realistic expectations

### 4. Integrate with Trade Plans
When a trade plan is generated:
1. Check if it's based on a reliable pattern
2. Verify the pattern's historical success rate
3. Confirm the tendency matches the plan direction
4. Adjust position size based on pattern reliability

## 🔍 Example Workflow

### Morning Routine
1. Open Pattern Insights dashboard
2. Filter for last 7 days
3. Identify which patterns appeared recently
4. Note high-success patterns for the day

### During Trading
1. When a pattern is detected, check its stats
2. If success rate >60%, consider the signal
3. If success rate <40%, be cautious
4. Use tendency to confirm direction

### End of Day
1. Review patterns that appeared today
2. Note which ones worked/failed
3. Update your pattern watchlist
4. Plan for tomorrow based on tendencies

## 📈 Success Rate Interpretation

| Rate | Color | Action |
|------|-------|--------|
| >70% | 🟢 Green | High confidence - take the trade |
| 60-70% | 🟢 Green | Good - consider full position |
| 40-60% | 🟡 Yellow | Moderate - reduce position size |
| 30-40% | 🔴 Red | Low - paper trade only |
| <30% | 🔴 Red | Very low - avoid |

## 🎓 Understanding Tendency

**"Likely bullish follow-through next time"**
- Latest 5 occurrences mostly showed rise
- Next time this pattern appears, expect upward movement
- Good for CE (Call) trades

**"Likely reversal next time"**
- Latest 5 occurrences mostly showed fall
- Next time this pattern appears, expect downward movement
- Good for PE (Put) trades

**"Mixed signals - wait for confirmation"**
- Latest 5 occurrences split between rise/fall
- Pattern is unreliable currently
- Wait for additional confirmation before trading

## 🛠️ Troubleshooting

**No patterns showing?**
- Check if CandlestickPattern data exists in database
- Try a longer date range (60 or 90 days)
- Verify instrument filter is correct

**Statistics seem wrong?**
- Ensure pattern `success` field is populated
- Check `reaction_direction` is set
- Verify date range includes enough data

**Page not loading?**
- Confirm URL is correct
- Check Django server is running
- Verify URL routing is configured

## 📚 Learn More

- Full documentation: `trade_plans/README.md` (Pattern Insights section)
- Implementation details: `PATTERN_INSIGHTS_IMPLEMENTATION.md`
- Tests: `trade_plans/tests_pattern_insights.py`

## 🎯 Quick Tips

1. **Focus on consistency**: Patterns with 10+ occurrences are more reliable
2. **Check multiple timeframes**: A pattern working on 15m might not work on 5m
3. **Use with other indicators**: Combine pattern insights with trend, VIX, safety score
4. **Track your own results**: Keep a log of which patterns work for you
5. **Update regularly**: Pattern performance changes with market conditions

---

**Ready to explore?** Open the dashboard now:
```
http://127.0.0.1:8000/market-intelligence/pattern-insights/
```

🎉 **Happy pattern hunting!**
