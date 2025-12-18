# Trade Plans - Near-Expiry Trade Prediction System

## Overview

The Trade Plans module automatically generates trade predictions for NIFTY weekly expiries based on market intelligence, pattern matching, and historical backtesting.

## Features

- **Automatic Plan Generation**: Creates trade plans when market conditions are favorable
- **Pattern Matching**: Finds similar historical setups and calculates success rates
- **Confidence Scoring**: Multi-factor scoring system (trend, volume, backtest, volatility)
- **Risk Management**: Automatic lot sizing based on confidence and account risk
- **Multi-tier Targets**: T1 (30%), T2 (50%), T3 (100%) profit targets
- **Wait Time Estimation**: Predicts when entry conditions will be met
- **Beginner-Friendly UI**: Clear explanations and visual indicators
- **Pattern Insights Dashboard**: Analyze historical candlestick patterns and their performance

## Confidence Scoring

The confidence score (0-100) is calculated using weighted factors:

```
confidence_score = (
    0.35 * trend_alignment_score +      # Multi-TF trend alignment
    0.20 * volume_confirmation_score +  # Volume above average
    0.25 * backtest_success_rate +      # Historical pattern success
    0.10 * volatility_factor +          # Not too high/low volatility
    0.10 * structure_score              # Market structure alignment
)
```

### Confidence Buckets

- **HIGH** (>=70%): Strong signal, consider full position
- **MEDIUM** (45-69%): Moderate signal, reduce position size
- **LOW** (<45%): Weak signal, avoid or paper trade

## Lot Sizing

Suggested lots are calculated based on:

1. **Confidence Factor**: `max(1, floor(base_lot * (confidence / 50)))`
2. **Risk Limit**: `max_risk / (entry_premium * lot_size * sl_pct)`
3. **Maximum Cap**: Never exceeds `max_lots` setting

## Configuration

Access settings at `/market-intelligence/trade-plans/settings/`

### Risk Settings

| Setting | Default | Description |
|---------|---------|-------------|
| Base Lots | 1 | Starting lot count |
| Max Lots | 5 | Maximum lots per trade |
| Risk Per Trade | 2% | Max account risk per trade |
| Account Size | ₹100,000 | For lot calculation |

### Trade Parameters

| Setting | Default | Description |
|---------|---------|-------------|
| Stop Loss | 25% | Default SL percentage |
| Target | 40% | Default target percentage |
| Entry Window | 15 min | Time window to enter |
| Max VIX | 25 | Skip if VIX above this |

### Filters

| Setting | Default | Description |
|---------|---------|-------------|
| Min Confidence | 35 | Minimum score to generate plan |
| Skip First N Min | 15 | Avoid market opening |
| Max Days to Expiry | 7 | Only near-expiry trades |

## API Endpoints

### List Plans
```
GET /market-intelligence/trade-plans/api/trade-plans/
Query params: instrument, status, confidence, date_from, date_to
```

### Get Latest Pending Plan
```
GET /market-intelligence/trade-plans/api/trade-plans/latest/?instrument=NIFTY
```

### Execute Plan
```
POST /market-intelligence/trade-plans/api/trade-plans/{id}/execute/
Body: {"entry_price": 100.00, "quantity": 2}
```

### Dismiss Plan
```
POST /market-intelligence/trade-plans/api/trade-plans/{id}/dismiss/
Body: {"reason": "Market conditions changed"}
```

### Generate Plan Manually
```
POST /market-intelligence/trade-plans/api/trade-plans/generate/
Body: {"instrument": "NIFTY", "force": true}
```

### Get Statistics
```
GET /market-intelligence/trade-plans/api/trade-plans/stats/?instrument=NIFTY&days=30
```

### Generate Historical Plans
```
POST /market-intelligence/trade-plans/api/trade-plans/generate_past_plans/
Body: {
    "days": 30,
    "instrument": "NIFTY"
}

# Or with specific date range
Body: {
    "start_date": "2024-01-01",
    "end_date": "2024-01-31",
    "instrument": "NIFTY"
}

Response: {
    "detail": "Historical plans generated successfully",
    "created": 15,
    "skipped": 0,
    "total_historical": 150,
    "stats": {
        "instrument": "NIFTY",
        "date_range": "2024-01-01 to 2024-01-31",
        "total_plans": 15,
        "wins": 9,
        "losses": 6,
        "win_rate": 60.0
    }
}
```

## Management Commands

### Generate Plans (Worker)
```bash
# Run once
python manage.py market_to_tradeplan_worker --once --instrument NIFTY

# Run continuously (every 2 minutes)
python manage.py market_to_tradeplan_worker --interval 120
```

### Monitor Active Trades
```bash
# Run once
python manage.py tradeplan_monitor --once

# Run continuously (every 30 seconds)
python manage.py tradeplan_monitor --interval 30
```

### Run Backtests
```bash
python manage.py backtest_trade_plans --lookback 730 --sample 500 --instrument NIFTY
```

### Generate Historical Plans (Backfill)
```bash
# Generate plans for last 30 days
python manage.py generate_past_trade_plans --days 30 --instrument NIFTY

# Generate plans for specific date range
python manage.py generate_past_trade_plans \
    --start-date 2024-01-01 \
    --end-date 2024-01-31 \
    --instrument NIFTY
```

## Safety Rules

1. **No Auto-Execute for LOW confidence** (unless `force_auto_low=True`)
2. **VIX Threshold**: Skip plan generation if VIX > max_vix_threshold
3. **Entry Window**: Plans expire if not executed within window
4. **Lot Limits**: Never exceed max_lots setting
5. **Feature Toggle**: Can disable entire system via settings

## Trade Result Analysis

After trade closes, the system records:

- **WIN**: Target hit before SL
- **LOSS**: Stop loss triggered
- **BREAKEVEN**: Closed near entry
- **EXPIRED_WORTHLESS**: Option expired worthless

### Failure Reason Detection

- False breakout (reversal within X minutes)
- Shock reversal (large wick)
- High IV / time decay
- Partial execution / slippage

## Database Models

### TradePlan
Main trade plan with all prediction details, targets, and results.

### TradeExecution
Tracks actual entry/exit with P&L calculation.

### TradePlanSettings
Singleton configuration for risk and filter parameters.

## Integration

The module integrates with:

- `marketdata.models.MarketRecord` - Price data
- `marketdata.models_indicators.OptionBuyerSafetyScore` - Safety signals
- `marketdata.models_indicators.VIXIndicator` - Volatility check
- `marketdata.models_indicators.MarketStructure` - Trend/breakout detection

## Historical Trade Plan Backfill

The Historical Backfill feature allows you to generate trade plans for past dates using existing historical data. This is useful for:

- **Backtesting Strategy**: Test plan generation logic against historical data
- **Pattern Analysis**: Identify which market conditions produce highest success rates
- **Performance Validation**: Verify confidence scoring accuracy over time
- **Data Enrichment**: Build a comprehensive dataset of historical plans with actual outcomes

### How It Works

1. **Historical Data Loading**: For each day in the lookback period, the system loads:
   - MarketRecord (all timeframes)
   - OptionChain data
   - SniperLevel breakout bands
   - FiiDiiRecord institutional flow
   - CandlestickPattern detections
   - VIX, Safety Score, Market Structure

2. **Plan Generation**: Uses the same `TradePlanGenerator` logic but in "historical mode":
   - `predicted_at` = historical timestamp (10:00 AM on that date)
   - `expiry_date` = nearest weekly expiry for that date
   - `status` = "HISTORICAL"
   - `plan_origin` = "HISTORICAL"

3. **Result Computation**: Automatically determines WIN/LOSS/BREAKEVEN using future historical data:
   - Simulates option price movement based on spot price changes
   - Checks if SL or target was hit before expiry
   - Records `result`, `result_reason`, and `final_pnl_pct`

4. **Duplicate Prevention**: Skips creating a new plan if one already exists for that date+instrument+strike

### CLI Usage

```bash
# Generate plans for last 30 days (default)
python manage.py generate_past_trade_plans --days 30 --instrument NIFTY

# Generate plans for specific date range
python manage.py generate_past_trade_plans \
    --start-date 2024-01-01 \
    --end-date 2024-01-31 \
    --instrument NIFTY

# Generate for last 90 days
python manage.py generate_past_trade_plans --days 90 --instrument BANKNIFTY
```

### API Usage

```bash
# Using curl
curl -X POST http://localhost:8000/market-intelligence/trade-plans/api/trade-plans/generate_past_plans/ \
  -H "Content-Type: application/json" \
  -d '{"days": 30, "instrument": "NIFTY"}'

# Using httpie
http POST localhost:8000/market-intelligence/trade-plans/api/trade-plans/generate_past_plans/ \
  days=30 instrument=NIFTY
```

### Analyzing Results

After generating historical plans, analyze patterns that produce highest success:

```python
from trade_plans.models import TradePlan
from django.db.models import Avg, Count

# Overall win rate for historical plans
historical = TradePlan.objects.filter(plan_origin="HISTORICAL")
wins = historical.filter(result="WIN").count()
losses = historical.filter(result="LOSS").count()
win_rate = (wins / (wins + losses)) * 100 if (wins + losses) > 0 else 0

print(f"Historical Win Rate: {win_rate:.2f}%")

# Win rate by confidence bucket
for bucket in ["HIGH", "MEDIUM", "LOW"]:
    plans = historical.filter(confidence_bucket=bucket)
    bucket_wins = plans.filter(result="WIN").count()
    bucket_losses = plans.filter(result="LOSS").count()
    bucket_rate = (bucket_wins / (bucket_wins + bucket_losses)) * 100 if (bucket_wins + bucket_losses) > 0 else 0
    print(f"{bucket}: {bucket_rate:.2f}% ({bucket_wins}W/{bucket_losses}L)")

# Best performing patterns
from django.db.models import Q

breakout_plans = historical.filter(
    Q(market_context__breakout="UP") | Q(market_context__breakout="DOWN")
).exclude(market_context__breakout="NONE")

breakout_wins = breakout_plans.filter(result="WIN").count()
breakout_total = breakout_plans.filter(Q(result="WIN") | Q(result="LOSS")).count()
breakout_rate = (breakout_wins / breakout_total) * 100 if breakout_total > 0 else 0

print(f"Breakout Plans Win Rate: {breakout_rate:.2f}%")
```

### Typical Use Cases

1. **Initial Setup**: Generate 90 days of historical plans to build baseline metrics
2. **Weekly Review**: Generate past week's plans to compare predicted vs actual
3. **Strategy Tuning**: Adjust confidence weights and re-run historical generation
4. **Pattern Discovery**: Identify market conditions with >70% success rate

### Important Notes

- Historical plans use `status="HISTORICAL"` and `plan_origin="HISTORICAL"` to distinguish from live plans
- Result computation uses simplified option pricing (delta ~0.5 for ATM)
- Weekends are automatically skipped
- Plans are only generated if sufficient historical data exists
- Existing plans are never overwritten

## Running Tests

```bash
# Run all trade plan tests
python manage.py test trade_plans

# Run only historical backfill tests
python manage.py test trade_plans.tests_historical
```
## Scheduling the Near-Expiry Engine (Recommended Setup)

To ensure the Near-Expiry Trade Plan Engine runs correctly, the
`market_to_tradeplan_worker` must execute **after each Market Intelligence Engine (MIE) cycle**.

### Market Hours
Runs only during:
**09:15 AM – 03:30 PM IST**, Monday–Friday.

### Option 1 — Cron (django-crontab)
Install:
    pip install django-crontab

Add to settings.py:
    CRONJOBS = [
        # Run MIE every minute
        ('*/1 9-15 * * 1-5', 'dashboard.cron.update_market_intelligence'),

        # Run plan generator 2 minutes after MIE
        ('*/2 9-15 * * 1-5', 'trade_plans.cron.run_tradeplan_worker'),
    ]

Load cron:
    python manage.py crontab add

Check:
    python manage.py crontab show

### Option 2 — systemd (recommended for production)

Create service:
/etc/systemd/system/tradeplan-worker.service
------------------------------------------------
[Unit]
Description=Near Expiry Trade Plan Worker
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/path/to/project
ExecStart=/usr/bin/python3 manage.py market_to_tradeplan_worker --interval 120
Restart=always

[Install]
WantedBy=multi-user.target
------------------------------------------------

Enable:
    sudo systemctl enable tradeplan-worker
    sudo systemctl start tradeplan-worker

### Option 3 — Run both engines manually (development)

Run MIE:
    python manage.py update_market_intelligence --interval 60

Run Near-Expiry Worker:
    python manage.py market_to_tradeplan_worker --interval 120

Run Trade Monitor:
    python manage.py tradeplan_monitor --interval 30

This ensures:
- MIE updates → provides trend, structure, safety, VIX
- Worker reads fresh data → generates plans
- Monitor executes & tracks trades

---

## Pattern Insights Dashboard

The Pattern Insights module provides comprehensive analysis of candlestick patterns detected over time, helping you understand which patterns work best and when.

### Features

- **Pattern Performance Statistics**: View success rates, confidence levels, and frequency for each pattern type
- **Daily Pattern Detection**: See all patterns detected each day with expandable details
- **Tendency Analysis**: Understand if a pattern is likely to produce bullish or bearish follow-through
- **Visual Analytics**: Color-coded success rates, progress bars, and emoji indicators
- **Filtering**: Filter by date range (7, 15, 30, 60, 90 days) and instrument

### Access

**Web Dashboard**:
```
http://127.0.0.1:8000/market-intelligence/pattern-insights/
```

**API Endpoint**:
```
GET /market-intelligence/api/pattern-insights/?days=30&instrument=NIFTY
```

### API Response Format

```json
{
  "days": [
    {
      "date": "2025-01-10",
      "patterns": [
        {
          "pattern": "Bullish Engulfing",
          "timeframe": "15m",
          "confidence": 68.0,
          "recommendation": "TAKE",
          "reaction_direction": "rise",
          "reaction_magnitude": 1.2,
          "success": true,
          "notes": "Strong bullish engulf at support",
          "emoji": "📈"
        }
      ]
    }
  ],
  "pattern_counts": {
    "Bullish Engulfing": {
      "count": 6,
      "success_rate": 66.67,
      "reversal_rate": 83.33,
      "avg_confidence": 68.5,
      "tendency": "Likely bullish follow-through next time",
      "emoji": "📈",
      "latest_5_rise": 4,
      "latest_5_fall": 1
    }
  },
  "total_patterns": 45,
  "date_range": {
    "start": "2024-12-01",
    "end": "2025-01-01"
  },
  "instrument": "NIFTY"
}
```

### Pattern Statistics

For each pattern type, the dashboard shows:

1. **Count**: Total occurrences in the selected period
2. **Success Rate**: Percentage of patterns where `success=True`
   - 🟢 Green (>60%): High reliability
   - 🟡 Yellow (40-60%): Moderate reliability
   - 🔴 Red (<40%): Low reliability
3. **Average Confidence**: Mean confidence score across all occurrences
4. **Tendency**: Based on latest 5 occurrences
   - Majority rise → "Likely bullish follow-through next time"
   - Majority fall → "Likely reversal next time"
   - Mixed → "Mixed signals - wait for confirmation"

### Usage Examples

**View last 30 days of NIFTY patterns**:
```bash
curl "http://localhost:8000/market-intelligence/api/pattern-insights/?days=30&instrument=NIFTY"
```

**Filter for high-success patterns**:
```python
from trade_plans.pattern_insights_api import pattern_insights_api
from django.test import RequestFactory

factory = RequestFactory()
request = factory.get('/api/pattern-insights/', {'days': 60, 'instrument': 'NIFTY'})
response = pattern_insights_api(request)
data = response.data

# Filter patterns with >70% success rate
high_success = {
    name: stats 
    for name, stats in data['pattern_counts'].items() 
    if stats['success_rate'] > 70
}
```

### Pattern Emojis

Each pattern type has a visual emoji indicator:

- 🎯 Doji
- 🔨 Hammer
- ⭐ Shooting Star
- 📈 Bullish Engulfing
- 📉 Bearish Engulfing
- 🌅 Morning Star
- 🌆 Evening Star
- ⬆️ Three White Soldiers
- ⬇️ Three Black Crows
- 🤰 Harami
- 🗡️ Piercing Line
- ☁️ Dark Cloud Cover
- 🧍 Hanging Man
- 🔧 Inverted Hammer

### Integration with Trade Plans

Pattern insights help improve trade plan generation by:

1. **Identifying Reliable Patterns**: Focus on patterns with high success rates
2. **Understanding Context**: See when patterns work best (timeframe, market conditions)
3. **Avoiding False Signals**: Skip patterns with low historical success
4. **Timing Entries**: Use tendency analysis to anticipate market direction

### Testing

Run tests for Pattern Insights:

```bash
python manage.py test trade_plans.tests_pattern_insights
```

Tests cover:
- API response structure
- Pattern grouping by date
- Statistics computation
- Success rate formula
- Instrument filtering
- Tendency calculation
- View rendering
