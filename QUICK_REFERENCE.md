# 📋 Option Buyer Safety System - Quick Reference

## 🚀 Quick Setup (3 Commands)

```bash
# 1. Install dependencies
pip install pandas numpy djangorestframework requests

# 2. Run migrations
python manage.py makemigrations marketdata && python manage.py migrate

# 3. Update data
python manage.py update_safety_indicators --index=NIFTY
```

## 🌐 URLs

| Purpose | URL |
|---------|-----|
| **Safety Dashboard** | http://127.0.0.1:8000/marketdata/safety/ |
| **API Dashboard** | http://127.0.0.1:8000/api/safety-dashboard/?index=NIFTY |
| **Latest Score** | http://127.0.0.1:8000/api/safety-engine/latest/?index=NIFTY |

## 📊 API Quick Reference

```bash
# Get complete dashboard data
curl http://127.0.0.1:8000/api/safety-dashboard/?index=NIFTY | jq

# Get latest safety score
curl http://127.0.0.1:8000/api/safety-engine/latest/?index=NIFTY | jq

# Trigger update
curl -X POST http://127.0.0.1:8000/api/safety-engine/update/ \
     -H "Content-Type: application/json" \
     -d '{"index": "NIFTY"}'

# Get individual indicators
curl http://127.0.0.1:8000/api/atr/latest/?index=NIFTY | jq
curl http://127.0.0.1:8000/api/vix/latest/ | jq
curl http://127.0.0.1:8000/api/oi/latest/?index=NIFTY | jq
curl http://127.0.0.1:8000/api/iv/latest/?index=NIFTY | jq
curl http://127.0.0.1:8000/api/structure/latest/?index=NIFTY | jq
```

## 🎯 Verdict Cheat Sheet

| Score | Verdict | Action |
|-------|---------|--------|
| 85-100 | ✅ SAFE_CALL/PUT | **TAKE TRADE** (Low Risk) |
| 70-84 | ✅ SAFE_CALL/PUT | **TAKE TRADE** (Medium Risk) |
| 50-69 | ⚠️ NEUTRAL | **WAIT** for better setup |
| 30-49 | ❌ UNSAFE | **AVOID** trading |
| 0-29 | ❌ UNSAFE | **STAY OUT** completely |

## 🔑 Key Safety Rules

### ✅ SAFE TO BUY When:
- ATR >70% of average (HIGH volatility)
- VIX RISING or HIGH (premiums expanding)
- PCR >1.3 (Bullish) or <0.7 (Bearish)
- IV STABLE or RISING (no crush)
- Clear UPTREND or DOWNTREND

### ❌ AVOID BUYING When:
- ATR <-30% vs average (LOW volatility)
- VIX FALLING >10% (IV crush risk)
- PCR ~1.0 (neutral, no direction)
- IV CRUSH detected
- CONSOLIDATION/RANGE-BOUND

## 🛠️ Management Commands

```bash
# Update single index (verbose output)
python manage.py update_safety_indicators --index=NIFTY --verbose

# Update all indices
python manage.py update_safety_indicators --all

# Run test suite
python test_safety_system.py

# Check system
python manage.py check
```

## 📈 Scoring Weights

| Indicator | Weight | Importance |
|-----------|--------|------------|
| **ATR** | 25% | Volatility is key |
| **VIX** | 25% | Premium indicator |
| **OI/PCR** | 20% | Smart money |
| **IV** | 20% | Crush detection |
| **Structure** | 10% | Trend confirmation |

## 🎨 Dashboard Features

| Feature | Description |
|---------|-------------|
| **Hero Score** | Large 0-100 safety score with color coding |
| **Verdict Badge** | Clear SAFE/UNSAFE status |
| **5 Indicator Cards** | ATR, VIX, OI, IV, Structure details |
| **AI Reasoning** | Detailed explanation of verdict |
| **Factors Lists** | Positive signals vs Risk factors |
| **Update Button** | Manual data refresh |
| **Theme Toggle** | Dark/Light mode switch |

## 📁 Key Files

| File | Purpose |
|------|---------|
| `models_indicators.py` | Database models |
| `safety_calculations.py` | Calculation logic |
| `safety_engine.py` | Scoring engine |
| `data_fetcher.py` | NSE data fetcher |
| `api_views.py` | REST API |
| `safety_dashboard.html` | UI template |
| `safety_dashboard.js` | UI JavaScript |

## 🔄 Update Frequency

| Data | Recommended Frequency |
|------|----------------------|
| **Market Hours** | Every 15 minutes |
| **Pre-Market** | Once at 9:00 AM |
| **Post-Market** | Once at 3:45 PM |
| **Off Hours** | Not needed |

## 🐛 Quick Troubleshooting

| Issue | Solution |
|-------|----------|
| **No data showing** | Run `update_safety_indicators` |
| **404 on API** | Check urls.py configuration |
| **NSE fetch fails** | Try VPN, check market hours |
| **Migration error** | Check migration dependencies |
| **ImportError** | Verify file locations, restart server |

## 📊 Validation Queries

```python
# In Django shell (python manage.py shell)
from marketdata.models_indicators import *

# Check latest safety score
score = OptionBuyerSafetyScore.objects.filter(index='NIFTY').first()
print(f"Score: {score.overall_score}/100")
print(f"Verdict: {score.verdict}")

# Check ATR
atr = ATRIndicator.objects.filter(index='NIFTY').first()
print(f"ATR: {atr.atr_14}, State: {atr.volatility_state}")

# Check VIX
vix = VIXIndicator.objects.first()
print(f"VIX: {vix.vix_value}, Trend: {vix.trend}")

# Check OI
oi = OpenInterestData.objects.filter(index='NIFTY').first()
print(f"PCR: {oi.pcr_oi}, Sentiment: {oi.sentiment}")
```

## 🎯 Success Metrics

Track these weekly:
- Win rate when score >70
- False positive rate
- Average P&L correlation
- Signal frequency

## 🔗 Resources

- **Full Docs:** `OPTION_BUYER_SAFETY_SYSTEM.md`
- **Setup Guide:** `IMPLEMENTATION_COMPLETE.md`
- **Test Suite:** `test_safety_system.py`
- **Setup Script:** `setup_safety_system.sh`

---

**Remember:** This is a decision support tool. Always use proper risk management and never risk more than you can afford to lose!

**Happy Trading! 🚀📈**
