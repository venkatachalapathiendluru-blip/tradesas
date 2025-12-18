# Real-Time Adaptive Reliability Engine + Evolution Dashboard

## 🎯 System Overview

The Real-Time Adaptive Reliability Engine transforms the static Prediction Reliability Index (PRI) into a living, breathing system that:

- **Dynamically recalculates** PRI scores based on live market conditions
- **Tracks evolution** of reliability throughout the trading day
- **Visualizes trends** with interactive charts
- **Learns and adapts** to changing volatility and risk patterns

This system makes your Option Buyer Terminal **truly adaptive** - it thinks, learns, and explains itself in real-time.

---

## 🏗️ System Architecture

```
┌─────────────────────────────────────────────────────────┐
│                  Live Market Data                        │
│         (LTP, IV, Spot Price, Option Chain)              │
└─────────────────┬───────────────────────────────────────┘
                  │
                  ▼
┌─────────────────────────────────────────────────────────┐
│          Live Reliability Engine                         │
│   • Fetch market data (live or theoretical)             │
│   • Calculate adaptive confidence (IV adjustment)        │
│   • Compute live drawdown from LTP                       │
│   • Recalculate PRI with updated weights                │
└─────────────────┬───────────────────────────────────────┘
                  │
                  ▼
┌─────────────────────────────────────────────────────────┐
│         Reliability History (Time-Series DB)             │
│   Stores: PRI, LTP, IV, Drawdown, Timestamp              │
└─────────────────┬───────────────────────────────────────┘
                  │
                  ├──────────────┬──────────────┐
                  ▼              ▼              ▼
         ┌───────────────┐  ┌────────────┐  ┌──────────────┐
         │ Evolution API │  │ Trends API │  │ Buyer Terminal│
         │   (Charts)    │  │  (Widget)  │  │   (Live UI)   │
         └───────────────┘  └────────────┘  └──────────────┘
```

---

## 📊 Database Schema

### ReliabilityHistory Model

Tracks PRI evolution over time with comprehensive market data:

```python
class ReliabilityHistory(models.Model):
    signal = ForeignKey(OptionReversal)  # Link to signal

    # PRI Components
    pri = DecimalField()                  # Current PRI score (0-100)
    confidence_score = DecimalField()     # Adjusted confidence
    historical_success = DecimalField()   # Historical component

    # Market Data
    ltp = DecimalField()                  # Last Traded Price
    iv = DecimalField()                   # Implied Volatility %
    spot_price = DecimalField()           # Underlying price

    # Risk Metrics
    drawdown = DecimalField()             # Current drawdown %
    distance_from_entry = DecimalField()  # % from entry price

    # Change Tracking
    pri_change = DecimalField()           # PRI delta from last snapshot
    ltp_change_pct = DecimalField()       # LTP % change

    # Metadata
    timestamp = DateTimeField()           # When snapshot was taken
    snapshot_type = CharField()           # AUTO/MANUAL/EVENT/BACKFILL
```

**Key Features:**
- Indexed on `(signal, timestamp)` for fast queries
- Tracks both absolute values and changes
- Supports different snapshot types for analysis

---

## ⚙️ Live Reliability Engine

### Core Functions

#### `get_live_option_data(signal)`

Fetches current market data with intelligent fallback:

1. **First**: Try real OptionChain data from database
2. **Fallback**: Calculate theoretical premium from spot price
3. **Returns**: `{ltp, iv, spot_price, oi, source}`

```python
market_data = get_live_option_data(signal)
# Returns: {'ltp': 125.50, 'iv': 18.5, 'spot_price': 24550, 'source': 'LIVE'}
```

#### `calculate_adaptive_confidence(base_confidence, iv, spot_volatility)`

Adjusts confidence based on market conditions:

- **High IV (>30)**: Reduces confidence up to 20%
- **Very Low IV (<10)**: Reduces confidence 5%
- **High Spot Volatility (>2% daily)**: Reduces up to 15%

```python
adjusted_conf = calculate_adaptive_confidence(80, iv=35, spot_vol=2.5)
# 80% base → ~72% adjusted (due to high IV and volatility)
```

#### `calculate_live_drawdown(entry_price, current_ltp, signal_type)`

Calculates real-time drawdown:

```python
drawdown_pct, distance_pct = calculate_live_drawdown(100, 85, 'BUY_CE')
# Returns: (15.0, -15.0) - 15% drawdown, 15% below entry
```

#### `compute_live_reliability(signal, market_data, save_history=True)`

Main PRI calculation with updated weights:

```
Live PRI = (Historical × 35%) + (Adjusted Confidence × 35%) + (Risk Factor × 30%)
```

**Key Differences from Base PRI:**
- Historical weight: 40% → 35% (slightly reduced)
- Confidence weight: 40% → 35% (slightly reduced)
- Drawdown weight: 20% → 30% (increased) - **More reactive to risk**

---

## 🔄 Management Command

### `update_live_reliability`

Django management command for scheduled PRI updates.

#### Basic Usage

```bash
# Update all signals from last 7 days
python manage.py update_live_reliability

# Filter by index
python manage.py update_live_reliability --index NIFTY

# Look back different time period
python manage.py update_live_reliability --days 3

# Dry run (don't save to DB)
python manage.py update_live_reliability --dry-run

# Show trends after update
python manage.py update_live_reliability --show-trends

# Verbose output
python manage.py update_live_reliability --verbose
```

#### Example Output

```
⚡ Live Adaptive Reliability Engine
============================================================
🕐 Time: 2025-11-10 14:30:45
📊 Index: NIFTY
📅 Looking back: 7 days

🔄 Updating live PRI scores...
============================================================
✅ UPDATE COMPLETE
============================================================
Total Signals: 12
✅ Updated: 10
⏭️  Skipped: 2 (no market data)

📡 Data Sources:
  • Live API: 7
  • Theoretical: 3
  • No Data: 2

📈 PRI Movement:
  ↗️  Rising: 6
  ↘️  Declining: 3
  ➡️  Stable: 1

💹 Average PRI:
  Before: 68.50
  After:  71.20
  Change: +2.70 📈

============================================================
📊 RELIABILITY TRENDS (Last 24 Hours)
============================================================
Total Snapshots: 248
Unique Signals: 12
Average PRI: 70.5
Avg PRI Change: +1.8 📈

Trend Distribution:
  ↗️  Rising: 156 (62.9%)
  ↘️  Declining: 72 (29.0%)
  ➡️  Stable: 20 (8.1%)

💭 Market Sentiment: 🟢 Bullish - Most signals gaining reliability
```

### Scheduling with Cron

**Recommended Setup:**

```bash
# Update every 5 minutes during market hours (9:15 AM - 3:30 PM)
*/5 9-15 * * 1-5 cd /path/to/project && python manage.py update_live_reliability

# Full update with trends every hour
0 * * * 1-5 cd /path/to/project && python manage.py update_live_reliability --show-trends

# End-of-day comprehensive update
35 15 * * 1-5 cd /path/to/project && python manage.py update_live_reliability --verbose --show-trends
```

---

## 🌐 API Endpoints

### 1. Reliability Evolution API

**Endpoint**: `/option-reversals/api/reliability/evolution/<signal_id>/`

Returns complete PRI evolution timeline for a specific signal.

**Query Parameters:**
- `hours`: Hours to look back (default: 24)

**Example Request:**
```bash
curl "http://localhost:8000/option-reversals/api/reliability/evolution/571/?hours=12"
```

**Example Response:**
```json
{
  "signal_id": 571,
  "signal_info": {
    "index": "NIFTY",
    "type": "BUY_CE",
    "strike": 24500,
    "date": "2025-11-10",
    "confidence": 75.0
  },
  "timeline": [
    {
      "t": "2025-11-10T09:20:15",
      "pri": 68.5,
      "ltp": 120.50,
      "iv": 18.2,
      "dd": 0.0,
      "conf": 75.0,
      "hist": 65.0,
      "spot": 24480,
      "pri_change": null,
      "ltp_change": null,
      "trend": "STABLE",
      "trend_emoji": "➡️"
    },
    {
      "t": "2025-11-10T09:25:30",
      "pri": 71.2,
      "ltp": 135.75,
      "iv": 17.8,
      "dd": 0.0,
      "conf": 76.5,
      "hist": 65.0,
      "spot": 24520,
      "pri_change": 2.7,
      "ltp_change": 12.65,
      "trend": "RISING",
      "trend_emoji": "📈"
    }
    // ... more snapshots
  ],
  "summary": {
    "min_pri": 68.5,
    "max_pri": 78.3,
    "avg_pri": 73.2,
    "current_pri": 75.8,
    "pri_range": 9.8,
    "snapshots_count": 48,
    "ltp_range": 28.50,
    "volatility": "LOW"
  },
  "hours_back": 12
}
```

### 2. Live Reliability Trends API

**Endpoint**: `/option-reversals/api/reliability/trends/`

Returns aggregated PRI trends across all signals.

**Query Parameters:**
- `index`: Filter by index (NIFTY, BANKNIFTY, SENSEX)
- `hours`: Hours to look back (default: 24)

**Example Request:**
```bash
curl "http://localhost:8000/option-reversals/api/reliability/trends/?index=NIFTY&hours=1"
```

**Example Response:**
```json
{
  "total_snapshots": 248,
  "unique_signals": 12,
  "avg_pri": 70.5,
  "avg_pri_change": 1.8,
  "rising_count": 156,
  "declining_count": 72,
  "stable_count": 20,
  "rising_pct": 62.9,
  "declining_pct": 29.0,
  "stable_pct": 8.1
}
```

---

## 🎨 UI Components

### 1. Reliability Evolution Trends Widget

**Location**: Top of buyer terminal (after stats bar)

**Features:**
- Auto-updates every 2 minutes
- Shows rising/declining/stable signal counts
- Displays average PRI change with arrow indicator
- Color-coded for quick visual assessment

**HTML Structure:**
```html
<div id="trendsWidget">
  <h3>📊 Reliability Evolution (Last 1 Hour)</h3>
  <div class="grid grid-cols-3 gap-4">
    <div id="risingCount">12</div>     ↗️ Rising Signals
    <div id="decliningCount">5</div>   ↘️ Declining Signals
    <div id="avgPRIChange">+2.8</div>  📈 Avg PRI Change
  </div>
</div>
```

**JavaScript Update:**
```javascript
async function updateTrendsWidget() {
  const response = await fetch('/option-reversals/api/reliability/trends/');
  const data = await response.json();

  document.getElementById('risingCount').textContent = data.rising_count;
  document.getElementById('decliningCount').textContent = data.declining_count;
  document.getElementById('avgPRIChange').textContent =
    `${data.avg_pri_change > 0 ? '+' : ''}${data.avg_pri_change.toFixed(1)}`;
}

setInterval(updateTrendsWidget, 120000); // Every 2 minutes
```

### 2. PRI Evolution Chart (Collapsible)

**Location**: Below each trade card

**Features:**
- Interactive Plotly.js chart
- Triple-axis: PRI (main), LTP (secondary), Drawdown (secondary)
- Shows last 24 hours by default
- Dark mode support
- Lazy loading (loads only when expanded)

**Chart Configuration:**
```javascript
const priTrace = {
  x: timestamps,
  y: priValues,
  name: 'PRI Score',
  type: 'scatter',
  mode: 'lines+markers',
  line: { color: '#8b5cf6', width: 3 }
};

const ltpTrace = {
  x: timestamps,
  y: ltpValues,
  name: 'LTP (₹)',
  type: 'scatter',
  mode: 'lines',
  line: { color: '#10b981', width: 2, dash: 'dot' },
  yaxis: 'y2'
};

const ddTrace = {
  x: timestamps,
  y: ddValues,
  name: 'Drawdown (%)',
  type: 'scatter',
  fill: 'tozeroy',
  yaxis: 'y2'
};
```

### 3. Live PRI Refresh

**Feature**: Auto-updates PRI values without page reload

**Update Intervals:**
- Ticker data: Every 10 seconds
- Trends widget: Every 2 minutes
- PRI values: Every 5 minutes
- Full page refresh: Every 5 minutes (if idle)

---

## 📈 Usage Workflows

### Workflow 1: Intraday Monitoring

```bash
# Morning: Initial setup (9:00 AM)
python manage.py update_live_reliability --show-trends

# During market hours: Auto-update via cron (every 5 minutes)
# Cron: */5 9-15 * * 1-5 python manage.py update_live_reliability

# Manual check at lunch (12:30 PM)
python manage.py update_live_reliability --verbose --show-trends

# End of day analysis (3:35 PM)
python manage.py update_live_reliability --show-trends --detailed
```

### Workflow 2: Signal Analysis

```bash
# 1. Check specific signal evolution
curl "http://localhost:8000/option-reversals/api/reliability/evolution/571/?hours=6"

# 2. View in browser
# Open Option Buyer Terminal → Click signal card → Expand "Reliability Evolution"

# 3. Analyze trends
# Check trends widget for overall market sentiment
# Rising signals > 60% = Bullish reliability
# Declining signals > 60% = Bearish reliability
```

### Workflow 3: Post-Market Analysis

```python
from option_reversal.models import ReliabilityHistory
from datetime import date

# Get all snapshots for today
today_snapshots = ReliabilityHistory.objects.filter(
    timestamp__date=date.today()
).order_by('timestamp')

# Analyze PRI volatility
for snapshot in today_snapshots:
    print(f"{snapshot.signal.index} @ {snapshot.timestamp.strftime('%H:%M')}: "
          f"PRI {snapshot.pri} ({snapshot.trend_emoji})")
```

---

## 🧪 Testing

### Test 1: Management Command

```bash
# Test dry run
python manage.py update_live_reliability --dry-run --verbose

# Expected: No database changes, statistics displayed

# Test with specific index
python manage.py update_live_reliability --index NIFTY --show-trends

# Expected: Only NIFTY signals updated, trends shown
```

### Test 2: API Endpoints

```bash
# Test trends API
curl -s "http://localhost:8000/option-reversals/api/reliability/trends/" | jq

# Expected: JSON with trend statistics

# Test evolution API
curl -s "http://localhost:8000/option-reversals/api/reliability/evolution/571/" | jq

# Expected: JSON with timeline array and summary
```

### Test 3: UI Components

1. Open buyer terminal: `http://localhost:8000/option-reversals/`
2. Check trends widget loads with values
3. Expand any signal's "Reliability Evolution" section
4. Verify chart renders correctly
5. Check auto-refresh after 2 minutes

---

## 🔧 Configuration

### Adaptive PRI Weights

Modify in `live_reliability_engine.py`:

```python
LIVE_WEIGHT_HISTORICAL = 0.35  # Historical success weight
LIVE_WEIGHT_CONFIDENCE = 0.35  # Confidence weight
LIVE_WEIGHT_DRAWDOWN = 0.30    # Drawdown risk weight
```

### Confidence Adjustments

Modify in `calculate_adaptive_confidence()`:

```python
# IV penalty threshold
if iv > 30:  # Start reducing confidence above 30%
    iv_penalty = min((iv - 30) / 100, 0.20)  # Max 20% reduction

# Spot volatility penalty
if spot_volatility > 2:  # More than 2% daily moves
    vol_penalty = min(spot_volatility / 100, 0.15)  # Max 15% reduction
```

### Update Frequency

Modify cron schedule or JavaScript intervals:

```bash
# More frequent updates (every 2 minutes)
*/2 9-15 * * 1-5 python manage.py update_live_reliability

# Less frequent (every 10 minutes)
*/10 9-15 * * 1-5 python manage.py update_live_reliability
```

---

## 🚨 Troubleshooting

### Issue 1: No Market Data

**Symptom**: All signals skipped, "No Data" source count high

**Causes**:
- OptionChain table empty
- Signals missing strike prices
- No recent MarketRecord data

**Solutions**:
```bash
# Check OptionChain data
python manage.py shell -c "
from marketdata.models import OptionChain
print(f'OptionChain entries: {OptionChain.objects.count()}')
"

# Check signals have strikes
python manage.py shell -c "
from option_reversal.models import OptionReversal
signals_with_strikes = OptionReversal.objects.exclude(otm_strike__isnull=True).count()
print(f'Signals with strikes: {signals_with_strikes}')
"

# Solution: Populate strikes or use theoretical calculations
```

### Issue 2: Charts Not Loading

**Symptom**: "No historical data available yet" message

**Cause**: No ReliabilityHistory entries

**Solution**:
```bash
# Run live update to populate history
python manage.py update_live_reliability

# Verify history was created
python manage.py shell -c "
from option_reversal.models import ReliabilityHistory
print(f'History snapshots: {ReliabilityHistory.objects.count()}')
"
```

### Issue 3: Trends Widget Showing "--"

**Symptom**: Widget shows dashes instead of numbers

**Cause**: No snapshots in last hour, or API errors

**Solutions**:
1. Check browser console for JavaScript errors
2. Verify API endpoint works: `curl http://localhost:8000/option-reversals/api/reliability/trends/`
3. Run update command to create recent snapshots
4. Check API response in Network tab

---

## 📊 Performance Metrics

### Expected Performance

| Operation | Time | Notes |
|-----------|------|-------|
| Single PRI calculation | ~10ms | Including DB queries |
| Update 10 signals | ~200ms | With market data fetch |
| History snapshot save | ~5ms | Per snapshot |
| Evolution API response | ~50ms | 24h data, ~100 snapshots |
| Trends API response | ~30ms | Aggregation query |
| Chart render | ~200ms | First load with Plotly |

### Database Growth

| Period | Snapshots/Day | Storage |
|--------|--------------|---------|
| 10 signals, 5-min updates | ~1440 | ~150KB/day |
| 50 signals, 5-min updates | ~7200 | ~750KB/day |
| 100 signals, 2-min updates | ~21600 | ~2.2MB/day |

**Retention Strategy:**
```python
# Delete snapshots older than 30 days
from datetime import timedelta
from django.utils import timezone
from option_reversal.models import ReliabilityHistory

cutoff = timezone.now() - timedelta(days=30)
old_snapshots = ReliabilityHistory.objects.filter(timestamp__lt=cutoff)
deleted = old_snapshots.delete()
print(f"Deleted {deleted[0]} old snapshots")
```

---

## 🎯 Key Benefits

### 1. Real-Time Adaptation

**Before**: Static PRI calculated once
**After**: PRI updates every 5 minutes based on market conditions

**Example**:
- Signal starts with PRI 75
- IV spikes to 40% → PRI adjusts to 68
- LTP moves in favor → Drawdown reduces → PRI recovers to 72

### 2. Historical Learning

**Before**: No record of PRI changes
**After**: Complete timeline showing evolution

**Use Case**:
- Identify signals that consistently improve (rising PRI trend)
- Spot deteriorating signals early (declining PRI trend)
- Correlate PRI changes with market events

### 3. Visual Transparency

**Before**: Single number, no context
**After**: Interactive charts showing PRI, LTP, drawdown correlation

**Insight**:
- See how PRI reacts to price movements
- Understand risk-reward evolution
- Make informed exit decisions

### 4. Market Sentiment

**Before**: No aggregate view
**After**: Trends widget shows overall reliability momentum

**Strategy**:
- 60%+ rising signals → Market conditions improving
- 60%+ declining signals → Tighten stop losses
- Mixed signals → Individual analysis needed

---

## 🚀 Future Enhancements

### Phase 1: Enhanced Data Sources

- [ ] Integrate real-time option chain API
- [ ] Add Greece real-time tracking
- [ ] Include order book imbalance

### Phase 2: Machine Learning

- [ ] Train ML model on PRI evolution patterns
- [ ] Predict next PRI value
- [ ] Anomaly detection for unusual trends

### Phase 3: Advanced Analytics

- [ ] Correlation analysis (PRI vs market moves)
- [ ] Sector-wise reliability trends
- [ ] Optimal entry/exit timing based on PRI

### Phase 4: Alerts & Notifications

- [ ] Push notifications for PRI threshold breaches
- [ ] Email alerts for significant PRI drops
- [ ] Telegram/WhatsApp integration

---

## 📝 Summary

The Real-Time Adaptive Reliability Engine transforms your trading system from reactive to proactive:

✅ **Live Updates**: PRI adjusts every 5 minutes
✅ **Historical Tracking**: Complete evolution timeline
✅ **Visual Analytics**: Interactive Plotly charts
✅ **Trend Detection**: Aggregate market sentiment
✅ **Adaptive Weights**: More emphasis on live risk
✅ **API Access**: Programmatic integration
✅ **Automated Scheduling**: Cron-ready commands

**Your Option Buyer Terminal now BREATHES with the market.**

---

*Last Updated: 2025-11-10*
*Version: 1.0*
*Status: Production Ready*
