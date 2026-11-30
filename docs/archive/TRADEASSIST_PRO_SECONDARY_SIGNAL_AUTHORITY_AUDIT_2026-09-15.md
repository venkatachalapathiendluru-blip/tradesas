# TRADEASSIST PRO — SECONDARY TradeSignal PERSISTENCE AUTHORITY AUDIT — 2026-09-15

**Mode:** READ-ONLY FORENSIC · No code modified · No fix applied · No staging/commit  
**Date:** Mon 2026-09-15 (NIFTY weekly expiry day)  
**Root verified:** `/home/venkat/trade/trading_assistant`  
**Source audit:** `TRADEASSIST_PRO_NIFTY_EXPIRY_DAY_CONSISTENCY_AUDIT_2026-09-15.md`

---

## 1. OBJECTIVE

Determine exactly what `marketdata/secondary_signal_tasks.py:156` is permitted to create, whether it can violate canonical signal authority (strategy_source=TREND, signal_type=MAIN, expiry-day gate), and whether TradeSignal id 933 was created by the secondary persistence path.

---

## 2. SECONDARY ENGINE INVENTORY

**Module:** `marketdata/secondary_signal_tasks.py`  
**Entry point:** `generate_secondary_signals` (Celery task, `marketdata.generate_secondary_signals`)  
**Trigger:** Scheduled by Celery beat during market hours (weekdays 9:30–15:15 IST)  
**Indices:** NIFTY, SENSEX, BANKNIFTY

### Full Execution Flow

| Step | Function | File:Line | Purpose |
|---|---|---|---|
| 1 | `generate_secondary_signals` | secondary_signal_tasks.py:435 | Celery task entry, runs `_run_index` for each index |
| 2 | `_market_save_ok` | :41 | Time gate: weekdays 9:30–15:15 IST |
| 3 | `_run_index` | :185 | Per-index engine orchestration |
| 4 | Data freshness check | :196-207 | Rejects stale/synthetic option chains (source must be upstox/angelone, age <60s) |
| 5 | ATM premium check | :217-222 | Rejects if no live CE or PE premiums in cache |
| 6 | `_tape_alignment_ok` | :107 | Multi-timeframe EMA guard: blocks CE when both 5m+15m bearish, blocks PE when both bullish |
| 7 | `_dup_exists` | :62 | Dedup window: SCALP/VP/SM 30 min, NP/HM 6 hours |
| 8 | `_engine_cold_today` | :73 | Circuit breaker: stops if last 3 signals today all LOSS/EXPIRED |
| 9 | `confirm_signal_quality` | (quality gate) | AI quality gate (fail-open: CAUTION appends note, REJECT blocks) |
| 10 | `_gated_create` | :135 | Final quality gate + `TradeSignal.objects.create()` |

### Engine Details

| Engine | Function Source | signal_type | strategy_source | Dedup Window | Trade Side | Confidence | Grade | Special Gates |
|---|---|---|---|---|---|---|---|---|
| **SCALP** | `scalp_engine.compute_scalp_signal` | `SCALP` | `SCALP` | 30 min | CE/PE from engine | HIGH if score≥7, else MEDIUM | score (0-10) | None beyond generic |
| **VOLPROFILE** | `pdvp_signal_engine.get_pdvp_signal` | `SCALP` | `VOLPROFILE` | 30 min | CE/PE from engine | HIGH if confidence≥65, else MEDIUM | confidence (0-100) | None beyond generic |
| **SMARTMONEY** | `traps.signal_composer.get_trading_signal` | `SCALP` | `SMARTMONEY` | 30 min | CE/PE from engine | String from engine (HIGH/MEDIUM/LOW) | score×20 | None beyond generic |
| **NIGHTPLAN** | `night_engine.compute_night_plan` | **`MAIN`** | `NIGHTPLAN` | **6 hours** | CE/PE from engine | confidence_label from engine | confidence (0-100) | **hour≥14:00, dte≥1, no prem_est** |
| **HARMONICS** | `harmonics_engine.detect_harmonic_pattern` | **`MAIN`** | `HARMONICS` | **6 hours** | CE/PE from engine | HIGH if confidence≥75, else MEDIUM | confidence (0-100) | None beyond generic |

### Quality Gates Applied (all engines)

1. **Tape alignment** (`_tape_alignment_ok`): Blocks CE when 5m+15m EMA stack is BEARISH; blocks PE when both BULLISH. Result cached 3 min.
2. **AI quality gate** (`confirm_signal_quality`): Fail-open (CAUTION = append note, REJECT = block). Not an expiry-day gate.
3. **Dedup** (`_dup_exists`): Prevents same-index/side/strategy within window.
4. **Circuit breaker** (`_engine_cold_today`): Stops firing after 3 consecutive LOSS/EXPIRED today.
5. **Fresh data** (`_run_index`): Rejects non-Upstox/AngelOne chains or chains >60s old.
6. **Live premiums** (`_run_index`): Rejects if no live ATM CE/PE premiums in cache.

### Gates Explicitly ABSENT

- **Expiry-day 68% confidence gate** — NO gate on DTE=0 or near-expiry
- **DTE 2-3 caution gate** — NO gate for 2-3 DTE
- **DTE=1 afternoon block** — NO gate for afternoon entries on 1 DTE
- **Entry premium floor** — NO minimum entry price gate

---

## 3. `_gated_create` ANALYSIS

**File:** `marketdata/secondary_signal_tasks.py:135-182`

### Fields Written to `TradeSignal.objects.create()` (line 156-175)

| Field | Value Source | Deterministic? |
|---|---|---|
| `index` | `index` parameter from `_run_index` | Yes (NIFTY/SENSEX/BANKNIFTY) |
| `direction` | `side` parameter (CE/PE) | Yes |
| `confidence` | `confidence` parameter (HIGH/MEDIUM/LOW) | Yes |
| `confidence_score` | `confidence_score` parameter (int) | Yes |
| `spot` | `spot` from option chain cache, `round(spot, 2)` | Yes |
| `atm` | Computed: `round(spot / step) * step` | Yes |
| `strike` | `strike` from engine output | Yes |
| `entry_lo` | `entry_lo` from engine output | Yes |
| `entry_hi` | `entry_hi` from engine output | Yes |
| `target1` | `t1` from engine output | Yes |
| `target2` | `t2` from engine output | Yes |
| `stop_loss` | `sl` from engine output | Yes |
| `pcr` | `pcr` from option chain cache, fallback 1.0 | Yes |
| `vix` | `vix` from option chain cache | Yes |
| `outcome` | **Hardcoded `"PENDING"`** | Yes |
| `signal_type` | `signal_type` parameter (`SCALP` or `MAIN`) | Yes |
| `strategy_source` | `strategy_source` parameter (SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS) | Yes |
| `reason` | `reason` parameter (engine-specific text) | Yes |

### Fields NOT Written (use model defaults)

| Field | Model Default | Set by Secondary? |
|---|---|---|
| `valid_until` | `null=True` → **NULL** | **NO** |
| `pattern_type` | `""` (blank) | **NO** |
| `pattern_score` | `0.0` | **NO** |
| `sniper_bias` | `""` (blank) | **NO** |
| `sniper_score` | `0.0` | **NO** |
| `reversal_bias` | `""` (blank) | **NO** |
| `reversal_score` | `0.0` | **NO** |
| `is_premium` | `False` | **NO** |
| `event_risk` | `""` (blank) | **NO** |

---

## 4. STRATEGY_SOURCE ANALYSIS

**Can secondary create `strategy_source="TREND"`?**

**NO.** Proven by direct code inspection of every engine call in `_run_index`:

| Engine | strategy_source value | Source |
|---|---|---|
| SCALP | `"SCALP"` | Line 272 |
| VOLPROFILE | `"VOLPROFILE"` | Line 312 |
| SMARTMONEY | `"SMARTMONEY"` | Line 347 |
| NIGHTPLAN | `"NIGHTPLAN"` | Line 392 |
| HARMONICS | `"HARMONICS"` | Line 424 |

`strategy_source` is passed as a literal string to `_gated_create`. There is no path through which any engine substitutes `"TREND"`.

---

## 5. SIGNAL_TYPE ANALYSIS

**Can secondary create `signal_type="MAIN"`?**

**YES.** Two engines pass `signal_type="MAIN"`:
- **NIGHTPLAN** (line 392): `signal_type="MAIN"`, `strategy_source="NIGHTPLAN"`
- **HARMONICS** (line 424): `signal_type="MAIN"`, `strategy_source="HARMONICS"`

**Is this a violation?**

**NO.** Per the TradeSignal model definition (`accounts/models.py:372-376`):

```python
# Signal type — MAIN (swing, 1-session hold) or SCALP (quick 10–20 pt, 15 min)
SIGNAL_TYPE_CHOICES = [("MAIN", "Main Swing"), ("SCALP", "Scalp")]
signal_type = models.CharField(max_length=10, choices=SIGNAL_TYPE_CHOICES, default="MAIN")
```

`signal_type` is a **hold-duration classifier** (MAIN = swing/overnight, SCALP = quick intraday), orthogonal to `strategy_source` (which identifies the engine). The model comment explicitly states this orthogonality at line 378:

```python
# Which engine produced this signal — orthogonal to signal_type (hold-duration),
# used to group/label signals by strategy in the war-room UI.
```

NIGHTPLAN (overnight hold) and HARMONICS (pattern-based swing) are legitimately classified as `signal_type="MAIN"` per this model contract. This is **not** a `strategy_source` authority violation.

---

## 6. EXPIRY-DAY GATE ANALYSIS

### Canonical Expiry-Day Gate

**File:** `accounts/signal_engine.py:1445-1474`

```python
# Only apply the strict expiry gate when _dte <= 1 (trading today's contract).
if _on_expiry and _near_expiry:
    if confidence_score < 68:
        # BLOCK
    if _entry_lo < 60:
        # BLOCK
    if _mins2 >= 780:
        # BLOCK (after 1 PM)
```

This gate applies in `generate_signals_now()` which feeds into `TradeSignal.objects.create()` at line 1730.

### Secondary Path

**File:** `marketdata/secondary_signal_tasks.py:135-182`

`_gated_create` applies:
- Tape alignment guard ✓
- AI quality gate (fail-open) ✓
- Dedup ✓
- Circuit breaker ✓

**Expiry-day confidence gate: ABSENT.** There is no check of DTE, expiry proximity, or confidence threshold gating in `_gated_create` or any of its callers within `_run_index`.

### Consequence

A secondary engine can persist a CE/PE signal with `confidence_score < 68` on an expiry day (DTE=0), which the canonical master path would block.

### Is this intentional?

The module docstring (`secondary_signal_tasks.py:7-13`) says:

> Why: these engines were computed AND saved only inside the war-room page view (unified_daily_setup). On any 5-minute window nobody had the page open, their signals were never persisted... Only TREND ran purely on Celery.

And the comment in `_gated_create` (lines 178-181) says:

> Secondary rows are evidence for the War Room, Signal Log, analytics, and AI context only. The primary master signal path is the sole source allowed to enter AutoTrade; keeping this boundary here prevents a supporting engine from creating an independent order intent.

**However**, this comment is not fully accurate — secondary signals CAN reach execution via War Room Buy buttons (Part 7 below). The missing expiry-day gate therefore has broader implications than just "evidence only."

---

## 7. EXECUTION REACHABILITY

### Path A: Canonical Master Fan-out (BLOCKED for secondary)

**Source:** `accounts/signal_engine.py:1770-1803` (called only from `generate_signals_now()`)  
**Targets:** `execute_auto_trade.delay()`, `paper_trade_signal.delay()`  
**Filter:** Only called for signals created by the master engine. Secondary never triggers this.

**Secondary blocked?** YES — secondary never calls `execute_auto_trade.delay()` or `paper_trade_signal.delay()`.

### Path B: Copy Trade + Webhooks (BLOCKED for secondary)

**File:** `accounts/tasks.py:30-66`  
**Filter:** `strategy_source="TREND"` only

```python
new_sigs = TradeSignal.objects.filter(
    direction__in=["CE", "PE"],
    strategy_source="TREND",       # ← secondary blocked here
    generated_at__gte=timezone.now() - timedelta(minutes=6),
)
```

**Secondary blocked?** YES — secondary rows are excluded by `strategy_source="TREND"` filter.

### Path C: War Room Auto-Paper-Execute (REACHABLE — paper only)

**File:** `marketdata/templates/marketdata/unified_setup.html:3094-3141`  
**Endpoint:** `/autotrade/api/quick-execute/`

The War Room JS polls `signal_state_api` every 20 seconds (line 3129). The API returns `latest_by_strategy` (views.py:7346-7372) which queries TradeSignal rows for ALL six strategy sources:

```python
for _src in ("TREND", "SCALP", "VOLPROFILE", "SMARTMONEY", "NIGHTPLAN", "HARMONICS"):
    _l = TradeSignal.objects.filter(
        index=index, generated_at__date=_today, strategy_source=_src
    ).order_by("-generated_at")...
```

When a new signal ID is detected, `autoExecute()` fires with `paper: true` (hardcoded at line 3101).

**Secondary REACHABLE?** YES — secondary TradeSignal DB rows trigger auto-paper trades (paper only).

### Path D: War Room Manual Execute (REACHABLE — paper OR live)

**Files:**
- Signal card "Buy →" button: `unified_setup.html:1956-1959`
- Hero card "Buy →" button: `unified_setup.html:3037-3048`
- Both call `openOrderTicket` → `/autotrade/api/manual-execute/`
- **Endpoint:** `autotrade/api_views.py:1460` → `_execute_for_user`

`_execute_for_user` checks `profile.paper_mode` — if `False`, places a LIVE broker order via Upstox API.

**Secondary REACHABLE?** YES — a user can click "Buy →" on any secondary signal card, and if their profile is in live mode, a real broker order is placed.

### Execution Reachability Summary

| Path | Secondary Can Reach? | Live Money? |
|---|---|---|
| Canonical master fan-out | **NO** | N/A |
| Copy Trade | **NO** (TREND-only filter) | N/A |
| Webhooks | **NO** (TREND-only filter) | N/A |
| War Room auto-paper-execute | **YES** (paper only) | No |
| War Room manual execute | **YES** (paper or live) | **YES** if profile.paper_mode=False |

---

## 8. WAR ROOM REACHABILITY

### Hero Card (Main Signal Card)

The hero card (`st` / `short_term_trade`) is built from **live engine computations**, not from persisted TradeSignal DB rows:

1. Master engine outputs `short_term_trade` with entry/SL/target levels (views.py:13411)
2. If master has no setup (`short_term_trade is None`), the strongest non-TREND live signal is promoted (views.py:13609-13639):

```python
if short_term_trade is None and active_signals:
    _promo = max(active_signals, key=lambda s: s["win_rate"])
    short_term_trade = {... "strategy_source": _promo["strategy_source"], ...}
```

3. The promoted signal gets full hero card treatment with "Buy →" button

**Can a secondary signal appear as the canonical primary trade?**  
**YES** — when TREND has no live setup, a secondary engine's live output (SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS) is promoted to the hero card slot. The hero card displays `data-hero-source="{{ st.strategy_source }}"` which identifies it as non-TREND.

### Six-Card Signal Grid

All six strategy cards are always shown (views.py:13685-13698). Each active secondary signal card has a "Buy →" button that submits to `manual_execute_trade`.

### Signal Log

The Signal Log table queries TradeSignal objects and renders ALL strategies (secondary included) with outcome badges and P&L.

---

## 9. ROW 933 FIELD COMPARISON

### Row 933 Actual Data (from DB SELECT, read-only)

```
id=933
generated_at: 2026-09-15 09:20:31.895676 IST
index: NIFTY
direction: CE
confidence: HIGH
confidence_score: 65
spot: 23505.3
atm: 23500
strike: 23500
entry_lo: 50.1
entry_hi: 54.3
target1: 56.9
target2: 60.7
stop_loss: 47.0
pcr: 1.01
vix: 12.3
reason: "The setup favors CE buyers today. VIX 12.3 is low — premiums are cheap and IV crush risk is minimal for buyers. Only 0 d..."
is_premium: True
signal_type: MAIN
strategy_source: TREND
outcome: LOSS
pattern_type: "Tradable Setup"
pattern_score: 65.0
valid_until: 2026-09-15 09:42:31.879155 UTC (generated_at + 22 min)
sniper_bias: ""
reversal_bias: ""
event_risk: ""
```

### Field Comparison Table

| Field | Row 933 | Canonical (signal_engine.py:1730) | Secondary (_gated_create:156) | War Room Autosave (FIX D — removed) |
|---|---|---|---|---|
| `strategy_source` | `TREND` | Defaults to `"TREND"` (model default) | **SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS** (never TREND) | Unknown (autosave removed) |
| `signal_type` | `MAIN` | Defaults to `"MAIN"` (model default) | SCALP or MAIN (NIGHTPLAN/HARMONICS only) | Unknown (autosave removed) |
| `valid_until` | **2026-09-15 09:42:31 UTC** (generated_at + 22 min) | **`timezone.now() + timedelta(minutes=22)`** (line 1751) | **NOT SET → NULL** | Unknown |
| `pattern_type` | `"Tradable Setup"` | `sig.get("quality_label", "")` (line 1752) | **NOT SET → `""`** | Unknown |
| `pattern_score` | `65.0` | `confidence_score` (line 1753) | **NOT SET → `0.0`** | Unknown |
| `is_premium` | `True` | `confidence == "HIGH"` → True when HIGH (line 1750) | **NOT SET → `False`** | Unknown |
| `reason` | `"The setup favors CE buyers today. VIX 12.3 is low..."` (ai_coach text) | `sig.get("ai_coach", "")[:500]` (line 1749) | Engine-specific label text (e.g., "Scalp 7/10 — window") | Unknown |
| `sniper_bias` | `""` | Set explicitly to `""` (line 1743) | NOT SET → `""` (same default) | Unknown |
| `reversal_bias` | `""` | Set explicitly to `""` (line 1745) | NOT SET → `""` (same default) | Unknown |
| `event_risk` | `""` | Set explicitly to `""` (line 1754) | NOT SET → `""` (same default) | Unknown |

### Discriminating Fields (hard differentiators)

| Field | Row 933 Value | Canonical Sets? | Secondary Sets? | Discriminator |
|---|---|---|---|---|
| `strategy_source` | `TREND` | Defaults to `TREND` | **NEVER** (hardcoded engine name) | **PROVES canonical** |
| `valid_until` | Non-null (22min) | **YES** (`timedelta(minutes=22)`) | **NO** (never set → NULL) | **PROVES canonical** |
| `pattern_type` | `"Tradable Setup"` | **YES** (quality_label) | **NO** (never set → `""`) | **PROVES canonical** |
| `pattern_score` | `65.0` | **YES** (= confidence_score) | **NO** (never set → `0.0`) | **PROVES canonical** |
| `is_premium` | `True` | **YES** (`confidence == "HIGH"`) | **NO** (never set → `False`) | **PROVES canonical** |
| `reason` | `"The setup favors CE buyers..."` (ai_coach) | **YES** (ai_coach text) | **NO** (engine-specific labels) | **PROVES canonical** |

**Five independent hard discriminators all point to canonical.**

---

## 10. ROW 933 CREATOR PROVENANCE

**Classification: PROVEN_CANONICAL**

Evidence:
1. `strategy_source='TREND'` — secondary never creates this (code proof, Part 4)
2. `valid_until` set (generated_at + 22 min) — secondary never sets this (code proof, Part 3)
3. `pattern_type='Tradable Setup'` — secondary never sets this (code proof, Part 3)
4. `pattern_score=65.0` — secondary never sets this; defaults to 0 (code proof, Part 3)
5. `is_premium=True` — secondary never sets this; defaults to False (code proof, Part 3)
6. `reason` text is canonical ai_coach narrative — secondary uses engine-specific labels
7. Log at 09:20:31: `Signal saved: NIFTY CE [HIGH] score=65 VIX=12.3 grade=B` — canonical format from signal_engine.py:1758
8. Log at 09:20:33: `paper_trade_signal: 2 paper trades created for NIFTY 23500CE` — canonical post-save paper trade
9. Log at 09:20:35: `[FAST] No instrument key for NIFTY 23500 CE` — canonical auto-trade attempt
10. No `[SECONDARY]` logs for NIFTY in 09:15–09:22 window (first secondary NIFTY activity not until 09:30)

---

## 11. LOG CORRELATION

### 2026-09-15 09:15–09:22:00 — Row 933 Window

| Timestamp | Source | Log Line | Action |
|---|---|---|---|
| 09:20:29.645 | Celery/ForkPoolWorker-4 | SENSEX MarketState computed | MBIE orchestrator run |
| 09:20:29.899 | ForkPoolWorker-2 | `Orchestrator [SENSEX]: conf=70 health=None` | SENSEX signal evaluation |
| **09:20:31.907** | **ForkPoolWorker-5** | **`Signal saved: NIFTY CE [HIGH] score=65 VIX=12.3 grade=B`** | **ROW 933 CREATED (canonical)** |
| 09:20:33.846 | ForkPoolWorker-2 | `paper_trade_signal: 2 paper trades created for NIFTY 23500CE` | Canonical post-save paper trade |
| 09:20:34.918 | ForkPoolWorker-3 | `Analyst morning brief SENSEX: HOLD — Insufficient market structure data` | AI analyst output |
| 09:20:35.647 | ForkPoolWorker-2 | `[FAST] No instrument key for NIFTY 23500 CE` | Canonical auto-trade (instrument not found) |
| 09:21:26.994 | ForkPoolWorker-3 | `Published positions for 2 users` | Position update |
| 09:21:28.295+ | ForkPoolWorker-3 | NIFTY MarketState deserialized/computed | MBIE NIFTY run |

### First Secondary Engine Activity on 2026-09-15

| Timestamp | Log Line |
|---|---|
| 09:30:18.590 | `[SECONDARY] Quick Scalp Signal BANKNIFTY REJECTED by quality gate` |
| 09:30:22.355 | `[SECONDARY] Harmonics Signal BANKNIFTY REJECTED by quality gate` |

**The secondary engine first fired 10 minutes AFTER row 933 was created. No secondary logs appear in the 09:15–09:22 window for NIFTY.**

### One Secondary Save on 2026-09-15

| Timestamp | Log Line |
|---|---|
| 10:25:12.054 | `[SECONDARY] HARMONICS saved BANKNIFTY CE 56300 @ 727.2` |

Only one secondary signal was actually persisted all day (HARMONICS/BANKNIFTY). All others were rejected by the AI quality gate.

---

## 12. SIGNAL AUTHORITY CONTRACT

### Contract Definitions

**Source:** `accounts/views.py:2439-2454` (`_classify_signal_population`)

```python
_RESEARCH_STRATEGIES = {"HARMONICS"}
_SUPPORTING_STRATEGIES = {
    "SCALP", "VOLPROFILE", "SMARTMONEY", "NIGHTPLAN"
}

def _classify_signal_population(strategy_source):
    source = (strategy_source or "").strip().upper()
    if source == "TREND":
        return source, "CANONICAL_TRADING", "Canonical"
    if source in _SUPPORTING_STRATEGIES:
        return source, "SUPPORTING_SIGNAL", "Supporting"
    if source in _RESEARCH_STRATEGIES:
        return source, "RESEARCH_SIGNAL", "Research"
    return source or "UNKNOWN", "UNKNOWN_SIGNAL", "Unknown"
```

### Classification

| strategy_source | Classification | signal_type | Secondary Code? | Contract Conformant? |
|---|---|---|---|---|
| `TREND` | CANONICAL_TRADING | MAIN (default) | **Never created by secondary** | ✅ |
| `SCALP` | SUPPORTING_SIGNAL | SCALP | Created with signal_type=SCALP | ✅ |
| `VOLPROFILE` | SUPPORTING_SIGNAL | SCALP | Created with signal_type=SCALP | ✅ |
| `SMARTMONEY` | SUPPORTING_SIGNAL | SCALP | Created with signal_type=SCALP | ✅ |
| `NIGHTPLAN` | SUPPORTING_SIGNAL | MAIN | Created with signal_type=MAIN | ✅ |
| `HARMONICS` | RESEARCH_SIGNAL | MAIN | Created with signal_type=MAIN | ✅ |

**The secondary code conforms to the signal authority contract for strategy_source.** It never creates TREND. The signal_type values are semantically correct (MAIN = swing/overnight, SCALP = quick intraday).

### Contract Violation

The signal authority contract is conformed at the **strategy_source** level. However, the contract's implicit assumption — that supporting/research signals are "evidence only" and cannot reach execution — is **violated by the execution paths** described in Part 7.

The module comment (`secondary_signal_tasks.py:178-181`) states:

> "The primary master signal path is the sole source allowed to enter AutoTrade"

This is **not fully accurate**: the War Room manual-execute path allows any signal (including secondary) to reach `_execute_for_user` → broker order API. The comment reflects the auto-execute boundary but not the manual-execute boundary.

---

## 13. QUESTIONS 1–5

### QUESTION 1: Can secondary_signal_tasks create a TREND/MAIN TradeSignal?

**strategy_source="TREND": NO** — proven by code inspection of all five engine calls (lines 272, 312, 347, 392, 424). Each passes a distinct literal string; none pass "TREND".

**signal_type="MAIN": YES** — NIGHTPLAN (line 392) and HARMONICS (line 424) pass `signal_type="MAIN"`. However, this is NOT a `strategy_source` authority violation. `signal_type` is a hold-duration classifier (MAIN = swing, SCALP = quick), orthogonal to `strategy_source`. NIGHTPLAN (overnight hold) and HARMONICS (pattern swing) are semantically MAIN.

### QUESTION 2: Can secondary TradeSignals bypass the canonical expiry-day 68% gate?

**YES.** `secondary_signal_tasks.py:156` (`_gated_create`) has no expiry-day confidence gate. The gates applied are: tape alignment, AI quality gate (fail-open), dedup, circuit breaker, and fresh data check. None of these check DTE or apply the 68% confidence threshold for expiry-day signals.

### QUESTION 3: Can secondary TradeSignals reach real-money execution?

**YES, indirectly.** Secondary TradeSignal DB rows can reach real-money execution through:

1. **War Room manual-execute**: Signal cards (6-card grid) and promoted hero card have "Buy →" buttons → `manual_execute_trade` → `_execute_for_user` → broker API. If the user's `profile.paper_mode=False`, a LIVE order is placed.

2. **War Room auto-paper-execute**: JS polls `latest_by_strategy` (reads ALL strategy sources from DB) → `autoExecute` → `quick_execute` with `paper: true`. Paper only.

The canonical `execute_auto_trade.delay()` path is NOT reachable by secondary (it's called only from within `signal_engine.py` for master signals). CopyTrade and Webhooks are also blocked (TREND-only filters).

### QUESTION 4: Can secondary TradeSignals appear in War Room as the canonical primary setup?

**YES, partially.** When the master TREND engine has no live setup (`short_term_trade is None`), the strongest non-TREND live signal is promoted to the hero card slot (views.py:13609-13639). This promotion uses **live engine computations**, not the persisted TradeSignal DB rows. The promoted card shows strategy_source label and has a "Buy →" button.

The six-card signal grid always shows all strategies, each with "Buy →" buttons for active signals.

However, the hero card is tagged with `data-hero-source="{{ st.strategy_source }}"`, which identifies it as non-TREND — the UI does distinguish it from the canonical TREND primary.

### QUESTION 5: Was row 933 actually created by secondary_signal_tasks?

**PROVEN — NO.**

Row 933 was created by the canonical master path (`accounts/signal_engine.py:1730`). Five independent hard discriminators prove this:
1. `strategy_source='TREND'` (secondary never creates)
2. `valid_until` set to generated_at + 22 min (secondary never sets)
3. `pattern_type='Tradable Setup'` (secondary never sets)
4. `pattern_score=65.0` (secondary defaults to 0)
5. `is_premium=True` (secondary defaults to False)

Additional corroborating evidence: log line format matches canonical signal_engine.py:1758; `reason` text is canonical ai_coach narrative; post-save paper_trade_signal and auto-trade logs confirm canonical pipeline; no [SECONDARY] logs for NIFTY in the 09:15–09:22 window.

**Acceptable answer: PROVEN**

---

## 14. CLASSIFICATION

### Decision Classification

**SECONDARY_AUTHORITY_NOT_VIOLATED** (for strategy_source)

The secondary code does not create `strategy_source="TREND"`. It creates only SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS — exactly as the signal authority contract defines for supporting and research signals.

**However, a secondary execution boundary issue exists:**

The secondary module comment states "The primary master signal path is the sole source allowed to enter AutoTrade." This is not fully accurate: secondary TradeSignal DB rows CAN reach the broker order API via War Room manual-execute buttons. The comment describes the auto-execute boundary correctly but misses the manual-execute boundary.

### Row 933 Classification

**ROW_933_PROVEN_CANONICAL** — Row 933 was definitively created by the canonical master path. It is not a secondary legacy artifact.

### Overall Status

**BLOCKED_NEEDS_DECISION**

Reasons:
1. Row 933 provenance is RESOLVED (PROVEN_CANONICAL) — no longer BLOCKED on this point
2. But the secondary expiry-day gate absence is an unresolved architectural question: should secondary signals be subject to the same DTE/68% confidence gate as canonical signals?
3. The execution reachability via manual-execute buttons contradicts the "evidence only" design intent documented in the module comments

---

## 15. RECOMMENDED NEXT DECISION

The audit resolves two open questions:

1. **Row 933 provenance: RESOLVED.** Row 933 was created by the canonical master engine, not the secondary engine. The expiry-day inconsistency (CE65 persisted at DTE=0) is a canonical engine issue (how confidence_score=65 passed the 68% gate), not a secondary persistence issue.

2. **Secondary strategy_source authority: CLEAN.** Secondary never creates TREND. No authority violation at the strategy_source level.

**Remaining architectural decisions (not addressed by this audit):**

| Decision | Current State | Recommendation |
|---|---|---|
| Expiry-day gate on secondary | Absent | Add gate if secondary signals should respect canonical confidence threshold |
| Manual-execute boundary | Secondary signals visible with Buy buttons | Add strategy_source gate to manual_execute_trade if supporting signals should not be executable |
| Auto-paper boundary | Secondary DB rows trigger auto-paper trades | Add strategy_source filter to signal_state_api if only TREND should auto-paper |

These are product/architecture decisions to be made at a future mandate. No code change from this audit.

---

## 16. SAFETY

| Check | Status |
|---|---|
| `REAL_BROKER_CALLS=0` | ✅ Confirmed — no broker API calls |
| `AI_CALLS=0` | ✅ Confirmed — no LLM calls |
| Database writes | ✅ None (read-only SELECT on row 933) |
| Redis writes | ✅ None |
| Code changes | ✅ None |
| Tests modified | ✅ None |
| Services restarted | ✅ None |

---

## 17. GIT STATUS

```
Working tree: modifications pre-exist (WIP preserved)
Files changed by this audit: 0
Code changes: 0
Database changes: 0
Commits: 0
```

`git diff --check` passed (exit=0).

```
 M accounts/signal_engine.py          (pre-existing WIP)
 M accounts/tasks.py                  (pre-existing WIP)
 M accounts/views.py                  (pre-existing WIP)
 M autotrade/api_views.py             (pre-existing WIP)
 M autotrade/tasks.py                 (pre-existing WIP)
 M copytrade/tasks.py                 (pre-existing WIP)
 ... (all pre-existing, unchanged by this audit)
```

No files staged, no commits made. All WIP preserved.

---

**Report generated read-only 2026-09-15.**  
**Status: BLOCKED_NEEDS_DECISION** (architectural decision on secondary execution boundary).  
**Row 933: PROVEN_CANONICAL — no longer BLOCKED.**  
**Secondary authority: NOT_VIOLATED at strategy_source level; execution boundary is an architectural gap.**
