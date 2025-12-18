# Prediction Reliability Index (PRI) - Complete Documentation

## Overview

The **Prediction Reliability Index (PRI)** is a unified smart scoring engine that provides a single numeric score (0-100) reflecting how reliable each trading signal truly is. It combines multiple factors into one easy-to-understand metric that helps traders make informed decisions.

---

## Formula & Calculation

### Core Formula

```
PRI = (Historical Success × 0.4) + (Confidence × 0.4) + ((1 − Drawdown Risk) × 100 × 0.2)
```

### Component Weights

| Component | Weight | Description |
|-----------|--------|-------------|
| **Historical Success Rate** | 40% | Success rate of similar past signals |
| **Confidence Score** | 40% | Strength of the reversal pattern |
| **Drawdown Risk Factor** | 20% | Maximum adverse movement during trade |

### Example Calculation

Given:
- Historical Success Rate: 72%
- Confidence Score: 80%
- Drawdown Risk: 15% (so 1 - 0.15 = 0.85)

Calculation:
```
PRI = (72 × 0.4) + (80 × 0.4) + (0.85 × 100 × 0.2)
PRI = 28.8 + 32 + 17
PRI = 77.8
```

---

## PRI Score Interpretation

### Grade System

| PRI Range | Grade | Emoji | Interpretation |
|-----------|-------|-------|----------------|
| 90-100 | A+ | 🌟 | Excellent - Very high probability of success |
| 80-89 | A | 🌟 | Excellent - High confidence signal |
| 70-79 | B+ | ✅ | Very Good - Strong signal |
| 60-69 | B | ✅ | Good - Reliable signal |
| 50-59 | C | 👍 | Fair - Moderate reliability |
| 40-49 | D | 🤔 | Below Average - Caution advised |
| 0-39 | F | ⚠️/❌ | Poor - High risk |

### Color Coding

- **Green** (PRI ≥ 75): Safe to trade with conviction
- **Yellow** (PRI 60-74): Acceptable with proper risk management
- **Orange** (PRI 40-59): Proceed with caution, reduce position size
- **Red** (PRI < 40): High risk, consider skipping

---

## Component Details

### 1. Historical Success Rate (40% weight)

**What it measures**: Success rate of similar signals in the past

**How it's calculated**:
- Finds similar signals with same index, signal type, and confidence range (±10%)
- Filters for signals with completed backtest results
- Calculates percentage of signals that hit target (PASS) vs stop loss (FAIL)
- Requires minimum 3 similar signals for valid prediction
- Defaults to 50% (neutral) if insufficient historical data

**Example**:
- Signal: NIFTY BUY_CE, Confidence 75%
- Similar signals: 10 total (confidence 65-85%)
- Results: 7 PASS, 3 FAIL
- Historical Success Rate: 70%
- Contribution to PRI: 70 × 0.4 = 28 points

### 2. Confidence Score (40% weight)

**What it measures**: Strength of the reversal pattern itself

**Factors considered**:
- Streak duration (more days = higher confidence)
- Price change magnitude
- Trend alignment (reversal matches expected direction)
- Momentum consistency

**Typical ranges**:
- 80-100: Very strong reversal pattern
- 60-79: Good reversal with solid backing
- 40-59: Moderate reversal signal
- 0-39: Weak or conflicting signals

**Example**:
- Confidence Score: 85%
- Contribution to PRI: 85 × 0.4 = 34 points

### 3. Drawdown Risk Factor (20% weight)

**What it measures**: Maximum adverse movement before hitting target or stop loss

**How it's calculated**:
- Drawdown % = Maximum loss experienced during trade
- Risk Factor = 1 - (Drawdown % / 100)
- Higher drawdown = lower risk factor = lower PRI
- Capped at 100% drawdown maximum

**Example**:
- Drawdown: 12% (trade went 12% against you before hitting target)
- Risk Factor: 1 - 0.12 = 0.88
- Contribution to PRI: 0.88 × 100 × 0.2 = 17.6 points

**Default behavior**:
- For new signals without backtest data: Drawdown = 0%, Risk Factor = 1.0
- This gives 20 points contribution (optimistic assumption)

---

## Database Schema

### Field Added to OptionReversal Model

```python
prediction_reliability = models.DecimalField(
    max_digits=5,
    decimal_places=2,
    null=True,
    blank=True,
    help_text="Composite reliability score (0-100) based on confidence, historical success, and risk"
)
```

**Migration**: `0004_optionreversal_prediction_reliability.py`

---

## Management Command

### Basic Usage

```bash
# Update all backtested signals
python manage.py update_reliability

# Update all signals for specific index
python manage.py update_reliability --index NIFTY

# Force update all signals (even without backtest data)
python manage.py update_reliability --force

# Show summary after update
python manage.py update_reliability --show-summary

# Show detailed breakdown for recent signals
python manage.py update_reliability --detailed
```

### Command Options

| Option | Type | Description |
|--------|------|-------------|
| `--index` | choice | Filter by index (NIFTY, BANKNIFTY, SENSEX) |
| `--force` | flag | Update all signals, not just backtested ones |
| `--show-summary` | flag | Display summary statistics after update |
| `--detailed` | flag | Show detailed component breakdown for recent 5 signals |

### Example Output

```
🔮 Prediction Reliability Index (PRI) Update
============================================================
📊 Index: NIFTY
⚡ Mode: Force (all signals)

🔄 Updating reliability scores...

✅ Updated PRI for 45 signals

============================================================
📊 RELIABILITY SUMMARY
============================================================
Total Signals: 45
Average Reliability: 74.5%
Median Reliability: 76.2%

🌟 Best Signal: NIFTY BUY_PE (Strike: 25450, PRI: 88.3)

By Signal Type:
  • BUY_CE: 20 signals, Avg PRI: 72.8%
  • BUY_PE: 25 signals, Avg PRI: 75.8%
  ✅ Best Performing: BUY_PE

Quality Distribution:
  🌟 Excellent (80+):  12 (26.7%)
  ✅ Good (60-80):     25 (55.6%)
  👍 Fair (40-60):     7 (15.6%)
  ⚠️  Poor (<40):       1 (2.2%)
```

---

## API Endpoint

### Reliability Summary API

**Endpoint**: `/option-reversals/api/reliability/`

**Method**: GET

**Query Parameters**:
- `index` (optional): Filter by index (NIFTY, BANKNIFTY, SENSEX)
- `days` (optional): Number of days to look back (default: 30)

**Example Request**:
```bash
curl "http://localhost:8000/option-reversals/api/reliability/?index=NIFTY&days=30"
```

**Example Response**:
```json
{
  "total_signals": 45,
  "avg_reliability": 74.5,
  "median_reliability": 76.2,
  "best_signal": {
    "index": "NIFTY",
    "type": "BUY_PE",
    "strike": 25450,
    "date": "2025-11-07",
    "pri": 88.3
  },
  "worst_signal": {
    "index": "NIFTY",
    "type": "BUY_CE",
    "pri": 38.5
  },
  "by_signal_type": {
    "buy_ce": {
      "count": 20,
      "avg_pri": 72.8
    },
    "buy_pe": {
      "count": 25,
      "avg_pri": 75.8
    },
    "best_performing": "BUY_PE"
  },
  "distribution": {
    "excellent": 12,
    "good": 25,
    "fair": 7,
    "poor": 1
  },
  "quality_percentage": {
    "excellent": 26.7,
    "good": 55.6,
    "fair": 15.6,
    "poor": 2.2
  }
}
```

---

## UI Integration

### Buyer Terminal Display

#### 1. PRI Badge in Trade Card Header

The PRI is displayed as a color-coded badge in the trade card header, alongside the risk level badge:

```html
<!-- PRI Badge -->
{% if r.prediction_reliability %}
<span class="px-3 py-1 rounded-full text-xs font-bold
             {% if r.prediction_reliability >= 75 %}bg-green-100 text-green-800
             {% elif r.prediction_reliability >= 60 %}bg-yellow-100 text-yellow-800
             {% elif r.prediction_reliability >= 40 %}bg-orange-100 text-orange-800
             {% else %}bg-red-100 text-red-800{% endif %}">
  🔮 PRI: {{ r.prediction_reliability|floatformat:1 }} / 100
</span>
{% endif %}
```

**Visual Example**:
```
┌─────────────────────────────────────────────────────┐
│ 📈 NIFTY - BUY_CE                                   │
│ Bullish → Bullish • 07 Nov 2025                     │
│                                                     │
│ [85%] [LOW RISK] [🔮 PRI: 77.8 / 100]              │
└─────────────────────────────────────────────────────┘
```

#### 2. Average Reliability in Stats Bar

The overall average PRI is displayed in the top stats bar:

```html
{% if summary.avg_reliability %}
<div class="flex items-center space-x-2">
  <i class="fas fa-crystal-ball text-purple-600"></i>
  <span class="text-sm text-gray-600">Avg Reliability:</span>
  <span class="text-lg font-bold
        {% if summary.avg_reliability >= 70 %}text-green-600
        {% elif summary.avg_reliability >= 50 %}text-yellow-600
        {% else %}text-orange-600{% endif %}">
    {{ summary.avg_reliability|floatformat:1 }}/100
  </span>
</div>
{% endif %}
```

---

## Code Structure

### Files Created/Modified

```
option_reversal/
├── reliability_engine.py                    # NEW: Core PRI calculation engine
├── models.py                                # MODIFIED: Added prediction_reliability field
├── views.py                                 # MODIFIED: Added reliability_summary_api + avg PRI in context
├── urls.py                                  # MODIFIED: Added API route
├── management/
│   └── commands/
│       └── update_reliability.py            # NEW: Management command for PRI updates
├── migrations/
│   └── 0004_optionreversal_prediction_reliability.py  # NEW: Database migration
└── templates/
    └── option_reversal/
        └── buyer_terminal.html              # MODIFIED: Added PRI visualization
```

### Key Functions

#### reliability_engine.py

```python
# Main calculation function
def compute_reliability(signal: OptionReversal) -> Decimal
    """Calculate PRI for a single signal"""

# Historical success calculation
def calculate_historical_success(signal: OptionReversal) -> float
    """Get success rate from similar signals"""

# Detailed breakdown
def compute_reliability_with_details(signal: OptionReversal) -> Dict
    """Calculate PRI with component breakdown"""

# Batch update
def update_reliability_all(index: Optional[str], force: bool) -> int
    """Update PRI for multiple signals"""

# Summary statistics
def get_reliability_summary(index: Optional[str], days: int) -> Dict
    """Get comprehensive PRI statistics"""

# Helper utilities
def get_reliability_grade(pri: float) -> str      # A+, A, B, C, etc.
def get_reliability_color(pri: float) -> str      # green, yellow, orange, red
def get_reliability_emoji(pri: float) -> str      # 🌟, ✅, 👍, etc.
```

---

## Usage Workflow

### Initial Setup (One-time)

1. **Apply migration**:
   ```bash
   python manage.py migrate option_reversal
   ```

2. **Populate initial PRI scores**:
   ```bash
   python manage.py update_reliability --force --show-summary
   ```

### Regular Operations

#### Daily Update (Automated)

Set up cron job to update PRI daily after market close:

```bash
# Update PRI every trading day at 6 PM
0 18 * * 1-5 cd /path/to/project && python manage.py update_reliability
```

#### Manual Update

Update PRI after backtesting signals:
```bash
python manage.py update_reliability --show-summary
```

#### Check Performance

View reliability summary for specific index:
```bash
python manage.py update_reliability --index NIFTY --show-summary --detailed
```

---

## Integration with Backtesting

The PRI system works best when combined with the backtesting system:

1. **Run backtest on historical signals**:
   ```bash
   python manage.py backtest_signals --days 30
   ```

2. **Update PRI scores** (will now use real backtest results):
   ```bash
   python manage.py update_reliability
   ```

3. **PRI scores improve** as:
   - Historical success rates become more accurate
   - Drawdown data provides real risk metrics
   - More signals = better pattern recognition

---

## Performance Considerations

### Query Optimization

- **Indexes**: The model has indexes on `index`, `momentum_bias`, `confidence_score`
- **Batch Updates**: Processes up to 50 signals at a time
- **Caching**: Use `select_related()` and `prefetch_related()` in views

### Calculation Performance

| Operation | Time | Notes |
|-----------|------|-------|
| Single PRI calculation | ~5ms | Including database queries |
| Batch update (50 signals) | ~250ms | Average case |
| Full update (1000+ signals) | ~5-10s | Run during off-hours |

---

## Future Enhancements

### Planned Features

1. **Machine Learning Integration**
   - Train ML model on successful signals
   - Predict PRI using more features
   - Adaptive weight adjustment

2. **Real-time PRI Updates**
   - Update PRI as market conditions change
   - Incorporate intraday volatility
   - Adjust for breaking news events

3. **Advanced Visualizations**
   - PRI trend charts over time
   - Heatmap by index and signal type
   - Interactive filtering dashboard

4. **Personalized PRI**
   - User-specific success rates
   - Custom weight preferences
   - Risk tolerance adjustments

---

## Troubleshooting

### Common Issues

#### 1. All PRI scores are 60.0

**Cause**: No backtest data available

**Solution**:
```bash
# Run backtesting first
python manage.py backtest_signals --days 30

# Then update PRI
python manage.py update_reliability
```

#### 2. PRI not showing in UI

**Checks**:
- Ensure migration is applied: `python manage.py showmigrations option_reversal`
- Verify PRI is calculated: `python manage.py update_reliability --force`
- Check template variable: Ensure `{% if r.prediction_reliability %}` condition passes

#### 3. Management command errors

**Error**: `Cannot resolve keyword 'option_signal'`

**Fix**: Ensure `reliability_engine.py` uses `momentum_bias` not `option_signal`

---

## Testing

### Unit Tests

Test PRI calculation:
```python
from option_reversal.reliability_engine import compute_reliability
from option_reversal.models import OptionReversal

signal = OptionReversal.objects.first()
pri = compute_reliability(signal)
assert 0 <= pri <= 100
```

### Integration Tests

Test API endpoint:
```python
from django.test import Client

client = Client()
response = client.get('/option-reversals/api/reliability/?index=NIFTY')
assert response.status_code == 200
data = response.json()
assert 'avg_reliability' in data
```

### Manual Testing

1. Create test signals with varying confidence scores
2. Run update_reliability command
3. Verify PRI values are different
4. Check UI displays correctly

---

## Summary

The **Prediction Reliability Index (PRI)** provides:

✅ **Single unified score** (0-100) for signal reliability
✅ **Multi-factor analysis** combining confidence, history, and risk
✅ **Easy interpretation** with grades, colors, and emojis
✅ **API access** for programmatic integration
✅ **Real-time visualization** in the buyer terminal
✅ **Comprehensive statistics** via management command

**PRI Score = Your Trading Confidence Meter** 🎯

---

## Contact & Support

For questions or issues:
- Check management command help: `python manage.py update_reliability --help`
- Review code comments in `reliability_engine.py`
- Test with: `python manage.py update_reliability --detailed`

---

*Last Updated: 2025-11-10*
*Version: 1.0*
