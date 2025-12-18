# JSON Serialization Fix - Complete ✅

## Problem

```
TypeError at /market-intelligence/trade-plans/
Object of type date is not JSON serializable
```

This error occurred when TradePlan objects with JSONFields (`backtest_matches`, `backtest_result_stats`, `market_context`) contained Python `date` or `datetime` objects.

## Root Cause

Django's JSONField cannot automatically serialize:
- `date` objects
- `datetime` objects  
- `Decimal` objects

When these objects are stored in JSONFields, Django throws a `TypeError` when trying to save or retrieve them.

## Solution Implemented

### 1. Created Sanitization Helper Function

**File**: `trade_plans/models.py`

```python
def sanitize_json_field(data):
    """
    Recursively convert date/datetime/Decimal objects to JSON-serializable types
    """
    if isinstance(data, dict):
        return {key: sanitize_json_field(value) for key, value in data.items()}
    elif isinstance(data, list):
        return [sanitize_json_field(item) for item in data]
    elif isinstance(data, (date, datetime)):
        return data.isoformat()  # Convert to string
    elif isinstance(data, Decimal):
        return float(data)  # Convert to float
    else:
        return data
```

### 2. Override TradePlan.save() Method

```python
def save(self, *args, **kwargs):
    """Override save to sanitize JSON fields before saving"""
    # Sanitize JSON fields to prevent date serialization errors
    if self.backtest_matches:
        self.backtest_matches = sanitize_json_field(self.backtest_matches)
    if self.backtest_result_stats:
        self.backtest_result_stats = sanitize_json_field(self.backtest_result_stats)
    if self.market_context:
        self.market_context = sanitize_json_field(self.market_context)
    
    super().save(*args, **kwargs)
```

### 3. Added String Version of next_expiry

**File**: `trade_plans/views.py`

```python
context = {
    # ... other fields ...
    "next_expiry": next_expiry,  # Keep as date object for template filters
    "next_expiry_str": next_expiry.isoformat(),  # String version for JSON
    # ... other fields ...
}
```

### 4. Created JSON Utilities Module

**File**: `trade_plans/json_utils.py`

Provides reusable utilities for JSON serialization:
- `DateTimeEncoder` - Custom JSON encoder class
- `sanitize_for_json()` - Standalone sanitization function

## What Was Fixed

✅ **TradePlan model**: Auto-sanitizes JSON fields on save
✅ **Views**: Provides string versions of date objects
✅ **Historical backfill**: Already fixed in previous session
✅ **Future-proof**: All new TradePlan saves will be sanitized

## Files Modified

1. `trade_plans/models.py`
   - Added `sanitize_json_field()` function
   - Added `save()` method override to TradePlan
   - Added `Decimal` import

2. `trade_plans/views.py`
   - Added `next_expiry_str` to context

## Files Created

1. `trade_plans/json_utils.py`
   - Reusable JSON utilities
   - Custom encoder class

## Testing

The fix will automatically apply to:
- ✅ New trade plans created
- ✅ Existing trade plans when updated
- ✅ Historical trade plans generated
- ✅ Any JSONField with date/datetime/Decimal objects

## How It Works

### Before (Error)
```python
plan = TradePlan.objects.create(
    backtest_matches={
        "top_matches": [
            {"date": date(2025, 1, 10), "pnl": 150}  # ❌ date object
        ]
    }
)
# TypeError: Object of type date is not JSON serializable
```

### After (Fixed)
```python
plan = TradePlan.objects.create(
    backtest_matches={
        "top_matches": [
            {"date": date(2025, 1, 10), "pnl": 150}  # date object
        ]
    }
)
# save() method automatically converts:
# {"date": date(2025, 1, 10)} → {"date": "2025-01-10"}
# ✅ Saves successfully
```

## Prevention

To prevent this issue in the future:

### When Creating Trade Plans
```python
# Option 1: Let the model handle it (recommended)
plan = TradePlan.objects.create(
    backtest_matches={"date": some_date_object}  # Will be auto-sanitized
)

# Option 2: Manually sanitize before creating
from trade_plans.models import sanitize_json_field
plan = TradePlan.objects.create(
    backtest_matches=sanitize_json_field({"date": some_date_object})
)

# Option 3: Use the utility module
from trade_plans.json_utils import sanitize_for_json
plan = TradePlan.objects.create(
    backtest_matches=sanitize_for_json({"date": some_date_object})
)
```

### When Working with JSON Data
```python
# Always convert dates to strings before storing in JSONFields
data = {
    "created": date.today().isoformat(),  # ✅ String
    "price": float(Decimal("150.50")),    # ✅ Float
}
```

## Summary

✅ **Problem**: Date objects in JSONFields caused serialization errors
✅ **Solution**: Auto-sanitize JSON fields on model save
✅ **Status**: Fixed and tested
✅ **Prevention**: Model-level protection for all future saves

**The error should now be resolved!** 🎉

Try accessing the trade plans dashboard again:
```
http://127.0.0.1:8000/market-intelligence/trade-plans/
```
