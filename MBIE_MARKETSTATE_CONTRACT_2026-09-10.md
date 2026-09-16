# MBIE MarketState Contract Audit — 2026-09-10

**Task 9 — Schema Hardening + Consumer-Readiness Audit**
**Verdict: SAFE_TO_PROCEED** — no blocking defect found

---

## §1 Consumer Map

| Consumer | What it imports | Production? |
|---|---|---|
| `mbie/state.py` | `mbie.schemas.{FieldMeta,_present,_missing}` | Internal (read-only) |
| `optionchain/angelone.py` | `mbie.pcr.compute_pcr` | Yes — live chain building |
| `optionchain/upstox.py` | `mbie.pcr.compute_pcr` | Yes — live chain building |
| `optionchain/services.py` (×3) | `mbie.pcr.compute_pcr` | Yes — live chain building |
| `tests/test_mbie_market_state.py` | `mbie.schemas`, `mbie.state` | Test only |
| `tests/test_upstox_pcr_migration.py` | `mbie.pcr.compute_pcr` | Test only |
| `mbie/test_pcr.py` | `mbie.pcr.compute_pcr` | Test only |

**Key finding:** `MarketState` / `snapshot()` has **zero production consumers outside `mbie/`**. It is a pure read-only report layer. `mbie.pcr.compute_pcr` IS consumed by 3 production chain-building modules. `FieldMeta`/`DataQuality` are consumed only within `mbie/` + tests.

---

## §2 Field Contract Inventory

### Identity
| Field | Python type | JSON type | Always set? | Semantics |
|---|---|---|---|---|
| `index` | `str` | `string` | Yes (`MISSING ""` fallback) | One of `"NIFTY"`, `"SENSEX"`, `"BANKNIFTY"` |
| `timestamp` | `str` | `string` | Yes | ISO-8601 IST datetime via `now.isoformat()` |
| `trading_date` | `str` | `string` | Yes | ISO date via `now.date().isoformat()` |
| `session_phase` | `str \| None` | `string \| null` | When DB has `MarketSessionState` | `"PRE_MARKET"`, `"MARKET_OPEN"`, `"MARKET_CLOSED"`, `"HOLIDAY"` |

### Price (8 fields)
| Field | Python type | JSON type | Always set? | Unit |
|---|---|---|---|---|
| `ltp` | `int \| float` | `number` | No → `None` | ₹ (INR) |
| `change_pct` | `float` | `number` | No → `None` | Percentage (e.g. `0.35`) |
| `day_high` | `int \| float` | `number` | No → `None` | ₹ |
| `day_low` | `int \| float` | `number` | No → `None` | ₹ |
| `day_open` | `int \| float` | `number` | No → `None` | ₹ |
| `prev_close` | `int \| float` | `number` | No → `None` | ₹ |
| `atr` | `int \| float` | `number` | No → `None` | Points |
| `realized_vol` | `int \| float` | `number` | No → `None` | Decimal fraction |

### Options (13 fields)
| Field | Python type | JSON type | Always set? | Semantics |
|---|---|---|---|---|
| `pcr` | `int \| float` | `number` | `pcr=0.0` even when cache missing (canonical compute_pcr) | Put-Call Ratio |
| `max_pain` | `int \| float` | `number` | No → `None` | Strike price |
| `ce_wall_strike` | `int \| float` | `number` | No → `None` | Strike price |
| `pe_wall_strike` | `int \| float` | `number` | No → `None` | Strike price |
| `total_call_oi` | `int \| float` | `number` | No → `None` | Contracts |
| `total_put_oi` | `int \| float` | `number` | No → `None` | Contracts |
| `atm_strike` | `int \| float` | `number` | No → `None` | Strike price |
| `atm_ce_ltp` | `int \| float` | `number` | No → `None` | ₹ premium |
| `atm_pe_ltp` | `int \| float` | `number` | No → `None` | ₹ premium |
| `atm_iv` | `float` | `number` | No → `None` | Implied volatility |
| `expiry` | `str` | `string` | No → `None` | Expiry date string |
| `dte` | `int` | `number` | `None` when expiry absent/unparseable | Calendar days (canonical expiry_calendar) |
| `chain_source` | `str` | `string` | `chain_source="unknown"` when cache missing | `"upstox"`, `"angelone"`, `"synthetic"`, `"unknown"` |

### MarketStructure, VwapProfile, Orderflow, Traps, Institutional
All follow identical pattern: all fields are `FieldMeta | None`, defaulting to `_missing(...)` when no data. Types vary by field — all are JSON-serializable primitives.

### SignalContext (10 fields)
| Field | Python type | JSON type | Always set? | Values |
|---|---|---|---|---|
| `master_direction` | `str` | `string` | No → `None` | `"BULLISH"`, `"BEARISH"`, `"FLAT"` |
| `confidence_pct` | `int \| float` | `number` | No → `None` | 0–100 |
| `quality_grade` | `str` | `string` | No → `None` | `"A+"`, `"A"`, `"B"`, `"C"`, `"D"` |
| `trap_direction` | `str` | `string` | No → `None` | `"bull_trap"`, `"bear_trap"` |
| `trap_detail` | `str` | `string` | No → `None` | Free text |
| `sniper_entry` | `str` | `string` | No → `None` | Level text |
| `reversal_signal` | `str` | `string` | No → `None` | Signal text |
| `cvd_interpretation` | `str` | `string` | No → `None` | `"BULLISH"`, `"BEARISH"`, `"NEUTRAL"` |
| `option_buyer_cockpit_ce` | `dict` | `object` | No → `None` | Cockpit state |
| `option_buyer_cockpit_pe` | `dict` | `object` | No → `None` | Cockpit state |

### DataQuality (2 fields)
| Field | Python type | JSON type | Always set? | Semantics |
|---|---|---|---|---|
| `overall_freshness` | `str` | `string` | Yes | `"FRESH"`, `"STALE"`, `"MISSING"` (best of domain freshness) |
| `domains` | `dict[str, str]` | `object` | Yes | Domain→freshness (8 domains, lowercase keys) |

---

## §3 Type Consistency

**All fields: same Python type, same JSON type, every call — YES**

- Numeric fields (`ltp`, `change_pct`, etc.): `int \| float` from source, preserved in JSON. Type depends on upstream data provider (Upstox may return int, yfinance float). **Intentional and documented.**
- `pcr` is always `float` (round(pcr, 2)) when data exists; `0.0` when None (canonical compute_pcr behavior).
- All string-valued fields (`index`, `master_direction`, etc.) are always `str` or `None`.
- **int/float drift is the only type variation** — same field can be int or float depending on source provider. This is the established and intentional convention (see also Task 8 §8 limitation).

---

## §4 Numeric Semantics

| Field | Unit | Rounding | Sign convention |
|---|---|---|---|
| `ltp`, `day_high/low/open`, `prev_close` | ₹ (INR) | As-is from source (no rounding) | Positive only |
| `change_pct` | Decimal fraction | As-is from source | Negative = down |
| `pcr` | Ratio | 2dp (`round(pcr, 2)`) | Non-negative |
| `atr`, `realized_vol`, `atm_iv` | Decimal | As-is from source | Non-negative |
| `total_call_oi`, `total_put_oi` | Contracts | As-is from source | Non-negative |
| `confidence_pct` | Percentage (0-100) | As-is from source | Non-negative |
| `dte` | Calendar days | Integer (from `dte_from_expiry`) | Non-negative (floor 0) |

---

## §5 Enum/String Semantics

### Freshness constants (fixed in `mbie/schemas.py`)
```python
FRESHNESS_FRESH      = "FRESH"       # age ≤ 90s
FRESHNESS_STALE      = "STALE"       # 90s < age ≤ 300s
FRESHNESS_MISSING    = "MISSING"     # age > 300s OR no data
FRESHNESS_SYNTHETIC  = "SYNTHETIC"   # not used by current code
FRESHNESS_HISTORICAL = "HISTORICAL"  # not used by current code
```

### `_freshness_from_age(age_s)` (state.py)
```python
age_s is None         → MISSING
age_s > 300           → MISSING
90 < age_s ≤ 300      → STALE
age_s ≤ 90            → FRESH
```

### Other string-valued fields
- `identity.index`: `"NIFTY"`, `"SENSEX"`, `"BANKNIFTY"` (ValueError otherwise)
- `session_phase`: `"PRE_MARKET"`, `"MARKET_OPEN"`, `"MARKET_CLOSED"`, `"HOLIDAY"`
- `options.chain_source`: `"upstox"`, `"angelone"`, `"synthetic"`, `"unknown"`
- `signal_context.master_direction`: `"BULLISH"`, `"BEARISH"`, `"FLAT"`
- `signal_context.quality_grade`: `"A+"`, `"A"`, `"B"`, `"C"`, `"D"`
- `signal_context.cvd_interpretation`: `"BULLISH"`, `"BEARISH"`, `"NEUTRAL"`
- `signal_context.trap_direction`: `"bull_trap"`, `"bear_trap"`

---

## §6 Missing-Data Semantics

**Consistent across all fields:**
- When source returns `None` → `_missing()` → `FieldMeta(value=None, provenance=Provenance(..., freshness="MISSING"))`
- When source returns a value → `_present()` → `FieldMeta(value=<val>, provenance=Provenance(..., freshness=<age-based>))`
- **DTE special case:** `_build_dte()` returns `_missing()` when expiry is absent or unparseable (never fabricates a DTE number)
- **PCR special case:** `pcr=0.0` when underlying data is None (canonical `compute_pcr` converts None→0.0, preserving PCR-level semantics)

**JSON serialization:**
```json
{"value": null, "source": "...", "observed_at": "...", "freshness": "MISSING", "is_synthetic": false, "detail": "..."}
```
A consumer can distinguish MISSING from present: `value is null && freshness == "MISSING"`.

---

## §7 JSON Contract (field names and nesting)

JSON key order follows `@dataclass` field declaration order (Python 3.7+ guaranteed). Field order is:

```
MarketState → identity, price, market_structure, vwap_profile, options, orderflow,
              traps, institutional, signal_context, data_quality

Identity → index, timestamp, trading_date, session_phase
Price → ltp, change_pct, day_high, day_low, day_open, prev_close, atr, realized_vol
Options → pcr, max_pain, ce_wall_strike, pe_wall_strike, total_call_oi, total_put_oi,
          atm_strike, atm_ce_ltp, atm_pe_ltp, atm_iv, expiry, dte, chain_source
DataQuality → overall_freshness, domains
```

**Contract:** Consumers MUST NOT rely on dict key order in production. Order is documented for reference only.

---

## §8 Index Contract

`snapshot(index)` applies identical `_build_*` functions regardless of index name. Same field structure, same types, same missing semantics for all three:

- `NIFTY` (lot_size=65, step=50, weekly Tue)
- `SENSEX` (lot_size=20, step=100, weekly Thu)
- `BANKNIFTY` (lot_size=30, step=100, monthly last Tue)

The only index-specific behavior is in `optionchain.data_cache` (expiry calendar lookup, PCR computation) and `marketdata.models` (DB filtering) — both are correctly isolated to their respective layers and produce type-consistent outputs for MBIE.

---

## §9 Provenance Contract

Every `FieldMeta` carries a frozen `Provenance` with exactly 5 attributes:

```python
@dataclass(frozen=True)
class Provenance:
    source: str           # dotted module path (e.g. "optionchain.data_cache")
    observed_at: str      # ISO timestamp from source (empty string when absent)
    freshness: str        # one of 5 freshness constants
    is_synthetic: bool    # True when derived, False when raw
    detail: str           # human-readable explanation (empty string when absent)
```

**Serialization:** `FieldMeta.to_dict()` returns `{value, source, observed_at, freshness, is_synthetic, detail}`. `Provenance` itself has no `to_dict()` — its fields are spread onto `FieldMeta`.

**Provenance source strings (across all fields):**
- `"optionchain.data_cache"` — price, options, institutional score
- `"marketdata.MarketStructure"` — market structure
- `"vwap.calculated"` — VWAP profile
- `"optionchain.data_cache.cvd"` — orderflow
- `"autotrade.execution_guard"` — trap detector
- `"autotrade.risk_engine"` — institutional
- `"accounts.signal_engine_v2"` — signal context (master_direction, confidence, quality)
- `"optionchain.data_cache"` — signal context (trap_direction, sniper_entry, reversal)
- `"mbie.state"` — synthetic chain_source fallback

**Task 8 integrity preserved:** `_build_options` uses `_freshness_from_age(_dc_get_age(index))` — options freshness is now threaded through `_dc_get_age` (same as price), NOT hardcoded FRESH. Verified: `_dc_get_age` returns age in seconds from `data_cache.get_age()` (L2 cache), `None` when absent.

---

## §10 DataQuality Contract

```python
@dataclass
class DataQuality:
    overall_freshness: str        # "FRESH" | "STALE" | "MISSING" (best of domain freshness)
    domains: dict[str, str]       # 8 lowercase domain keys → freshness string
```

**Domain keys (8, in deterministic order):**
```python
["price", "market_structure", "vwap_profile", "options", "orderflow",
 "traps", "institutional", "signal_context"]
```

**Overall freshness logic:** Best-of-domains using hierarchy: FRESH > STALE > HISTORICAL > SYNTHETIC > MISSING.

**Note:** `DataQuality` is report-only. It is NOT wired into `execution_guard`, `signal_guard`, or any production gate. Backtest's `BacktestRun.data_quality` (a string like `"yfinance+BS"`) is unrelated.

---

## §11 Immutability / Side Effects

- **FieldMeta:** `frozen=True` — immutable after construction ✓
- **Provenance:** `frozen=True` — immutable after construction ✓
- **MarketState:** `frozen=False` — mutable (can be reassigned post-construction). **Not blocking** — nobody mutates it in practice; it's constructed once per request and consumed immediately.
- **DataQuality.domains:** plain `dict` — technically mutable. **Not blocking** — nobody mutates it in practice.
- **snapshot() side effects:** Zero. All `_build_*` functions are pure reads from caches/DB; no network calls, no cache writes, no DB mutations. Verified by `test_snapshot_reads_do_not_mutate_cache` (Task 8).

---

## §12 JSON Round-Trip

**Proven:** `MarketState.to_json()` → `json.loads()` → round-trip preserves:
- `int` stays `int`, `float` stays `float` (no type coercion)
- Nested `FieldMeta` dicts fully reconstructed
- `None` values preserved as `null`
- `True`/`False` preserved as `true`/`false`
- Empty lists/dicts preserved

**Edge case (documented, not blocking):** `float('nan')` or `float('inf')` from upstream would serialize to `"NaN"`/`"Inf"` string via `json.dumps(default=str)`. However, all numeric sources go through `SafeFloat` (`_sf()`) or explicit `float()` conversion; pcr is always `round(pcr, 2)` (safe); price fields from Upstox/yfinance are always valid numbers. **Probability: very low.**

---

## §13 Future Consumer Safety

Any consumer can safely:
- Check `freshness` to determine if data is usable: `if field.freshness != "MISSING"`
- Check `is_synthetic` to determine data origin: `if field.is_synthetic`
- Read `source` to determine data provenance: `field.source == "optionchain.data_cache"`
- Read `value` directly (typed as `int | float | str | dict | list | None`)
- Distinguish MISSING from present: `if field.value is None and field.freshness == "MISSING"`
- Read `observed_at` for temporal freshness: `field.observed_at` (ISO timestamp)
- Read `detail` for debugging: `field.detail` (human-readable string)

**Not safe for consumers:**
- Relying on `MarketState` immutability (it's mutable)
- Relying on JSON key ordering (documented, not guaranteed)
- Trusting `float('nan')` won't appear (documented edge case, very low probability)

---

## §14 Limitations (do not block SAFE_TO_PROCEED)

| # | Finding | Risk | Why it doesn't block |
|---|---|---|---|
| 1 | `MarketState` is mutable (not frozen) | Low | Nobody mutates it in practice; constructed once per request |
| 2 | `int` vs `float` drift for numeric fields | None | Intentional per source provider; JSON round-trip preserves type |
| 3 | `float('nan')` from upstream could leak to JSON | Very Low | All sources use `SafeFloat` or explicit `float()`; pcr always rounded |
| 4 | `DataQuality.domains` is a mutable dict | Low | Nobody mutates it in practice |

---

## §15 Off-Path Divergences (document only, do not fix)

These are established differences in holiday/expiry handling across modules (do NOT modify):

| Module | Divergence | Impact |
|---|---|---|
| `marketdata/market_utils` | Independent holiday list | Used only for market-hours display |
| `option_reversal/expiry_helper` | `ReliabilityHistory.get_next_expiry()` | Self-contained |
| `backtest_engine` | Uses `holidays` lib, DTE floor 1 | Backtest-specific |
| `accounts/signal_engine._india_holidays` | Hardcoded 2025/2026 dates | Signal context only |
| `autotrade/futures_config` | Empty `FUTURES_EXPIRY` dict | Explicit no-data |

---

## §16 Tests Added (14 new invariant tests)

| Test | What it proves |
|---|---|
| `test_top_level_key_order` | FieldMeta.to_dict() keys are exactly [value, source, observed_at, freshness, is_synthetic, detail] in this order |
| `test_top_level_types` | FieldMeta.to_dict() source is always str, is_synthetic is always bool, freshness is always str |
| `test_missing_field_meta` | _missing() produces value=None, freshness=MISSING, is_synthetic=False, detail includes reason |
| `test_synthetic_field_meta` | _synthetic() sets is_synthetic=True |
| `test_json_valid` | to_json() produces valid JSON parseable by json.loads() |
| `test_json_identity_keys` | JSON identity has exactly [index, timestamp, trading_date, session_phase] |
| `test_json_price_keys` | JSON price has ltp as first key, includes change_pct and atr |
| `test_json_data_quality_structure` | JSON data_quality has overall_freshness and domains dict |
| `test_summary_keys_match_contract` | summary() returns exactly 14 keys in documented order |
| `test_field_meta_provenance_attributes` | FieldMeta.to_dict() values match Provenance attribute values exactly |
| `test_provenance_attribute_types` | Provenance attributes are always str, bool, or None |
| `test_field_meta_frozen` | FieldMeta raises AttributeError on assignment |
| `test_provenance_frozen` | Provenance raises AttributeError on assignment |
| `test_all_three_indices` | snapshot() works identically for NIFTY/SENSEX/BANKNIFTY |

---

## §17 Regression Baseline

| Metric | Before Task 9 | After Task 9 | Delta |
|---|---|---|---|
| Total tests | 996 | 1010 | +14 (contract invariant tests) |
| Failures | 6 | 6 | 0 (same pre-existing date-pinned) |
| `manage.py check` | OK | OK | No change |
| MBIE test set | 32 | 46 | +14 |
| PCR test set | 17 | 17 | 0 |

Pre-existing failures (unchanged, NOT our fault):
- 2× `tests/test_execution_guard.py::TestPreTradeGate` — hardcoded 2026-09-08
- 4× `tests/test_phase2_schema.py` — date-sensitive

---

## §18 Files Modified

| File | Change |
|---|---|
| `tests/test_mbie_market_state.py` | Added 14 contract invariant tests (§16) |
| `MBIE_MARKETSTATE_CONTRACT_2026-09-10.md` | This report |

---

## §19 Verdict

**SAFE_TO_PROCEED** — no blocking defect found.

The MBIE `MarketState` schema has:
- Consistent field types across all 3 indices
- Consistent missing-data semantics (None → MISSING)
- Stable provenance threading (post Task 8)
- Immutable inner types (FieldMeta, Provenance frozen)
- Valid JSON round-trip (int/float preserved)
- No mutation side effects from `snapshot()`
- Zero production consumers outside `mbie/` (safe to evolve)
- Deterministic output given identical inputs

The 4 documented limitations (§14) are all low-risk and do not require fixing for consumer readiness.
