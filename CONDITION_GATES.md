# Condition-Gate Equivalence — unified_daily_setup vs signal_state_api

> Status: **documented.** The two surfaces are NOT fully equivalent. Four of
> six core conditions behave identically; two (PCR, Global cue) differ by
> input/threshold. Trading gate semantics were NOT changed.
>
> This audit compares the `short_term_trade.conditions` built at
> `marketdata/views.py:10750-10850` (`unified_daily_setup`, page render)
> against `signal_state_api`'s `_build_conditions`
> (`marketdata/views.py:7154-7206`), which powers the 15s async hero-card poll.

## Shared gate rule (identical in both)

Both surfaces require **`conditions_met >= 4`** for `setup_gate = True`
(`"SAFE TO ENTER"`). The denominator differs because `unified_daily_setup`
may append optional informational conditions.

## Condition-by-condition comparison

### 1. VIX — ✅ EQUIVALENT
| | unified_daily_setup | signal_state_api |
|---|---|---|
| Input | `vix` from engine sig | `sig["vix"]` |
| Threshold | no-man zone `15.0 ≤ vix ≤ 18.0` | same |
| met | `not (15 ≤ vix ≤ 18)` | same |
| Label | "VIX sweet spot" / "VIX no-man zone" | same |
| Detail | backtest 26% WR in no-man zone | same |

### 2. PCR — ❌ DIFFERENT THRESHOLDS
| | unified_daily_setup | signal_state_api |
|---|---|---|
| Input | `pcr` from engine sig | `sig["pcr"]` |
| CE met | `pcr > 0.9` | `pcr > 0.85` |
| PE met | `pcr < 1.0` | `pcr < 0.95` |
| Effect | wider CE band, wider PE band | narrower CE band, narrower PE band |

A PCR of e.g. `0.87` with a CE side passes `signal_state_api` (>0.85) but
fails the page render (>0.9). This can cause a **visible flash**: page loads
with `met=false`, then the 15s poll flips it to `met=true` (or vice versa).
The `setup_gate` can therefore differ between render and poll for borderline
PCR readings.

### 3. Global cue — ❌ DIFFERENT INPUT & LOGIC
| | unified_daily_setup | signal_state_api |
|---|---|---|
| Input | `global_markets["global_bias"]` (US-overnight categorical) | `sig["gift_nifty_change_pct"]` (GIFT/NIFTY %) |
| CE met | bias ∈ {BULLISH, MIXED, NEUTRAL} | gift % > 0.10 |
| PE met | bias ∈ {BEARISH, MIXED, NEUTRAL} | gift % < -0.10 |

These are **different signals**. `global_bias` comes from `_fetch_global_markets`
(US indices). `gift_nifty_change_pct` comes from `_gift_nifty_live`, which during
market hours is simply **NIFTY's own live % change**, and pre-market is
`global_bias_pct * 0.5`. In addition the master engine's internal
`_build_global_cue_signal` uses yet another threshold (`pct > 0.5` / `<- 0.5`).

Net effect: the page render's "Global cue" and the poll's "Global cue" report
different conditions from different sources.

### 4. DTE — ✅ EQUIVALENT
| | unified_daily_setup | signal_state_api |
|---|---|---|
| Input | `dte` (engine) | `sig["dte"]` |
| Threshold | `> 1` | `> 1` |

### 5. Grade — ✅ EFFECTIVELY EQUIVALENT (given grade space)
| | unified_daily_setup | signal_state_api |
|---|---|---|
| met | `grade not in ("D",)` | `grade in ("A+","A","B","C")` |

Different code, same behavior: `_quality_grade` only ever emits
`{A+, A, B, C, D}` (`marketdata/master_signal_engine.py:70-96`), so
`not in ("D",)` ≡ `in ("A+","A","B","C")`.

### 6. FII+DII flow — ✅ EQUIVALENT
| | unified_daily_setup | signal_state_api |
|---|---|---|
| Input | `net_flow` + `dii_net_flow` (cache keys `fii_net_flow`/`dii_net_flow`) | same |
| CE met | combined > -2000 | same |
| PE met | combined < 1000 | same |

### 7. Optional informational conditions — unified_daily_setup ONLY
- **GIFT Nifty** (7th condition, from `gift_nifty_pct`, appended when not None):
  CE `> 0.10`, PE `< -0.10`.
- **News Sentiment** (8th condition, from `news_engine.get_news_sentiment_score`).
- These **do not change the `>= 4` gate**; they only enlarge the denominator.
  They should be treated as informational. `signal_state_api` has neither.

## Summary

| # | Condition | Equivalent? |
|---|---|---|
| 1 | VIX | ✅ |
| 2 | PCR | ❌ (CE >0.9 vs >0.85; PE <1.0 vs <0.95) |
| 3 | Global cue | ❌ (global_bias vs gift %) |
| 4 | DTE | ✅ |
| 5 | Grade | ✅ (code differs, behavior identical) |
| 6 | FII+DII | ✅ |
| — | GIFT / News (unified only) | informational only |

## Decision

Both surfaces were **left unchanged**. The differences are intentional-ish
(inconsistent) representations dating from when each surface was built
independently; normalizing them would change visible trading-gate behavior on
one surface, which the stabilization brief forbids without an explicit ruling.
Two concrete defects worth a business/engineering ruling:

1. **PCR threshold drift** (CE 0.9 vs 0.85, PE 1.0 vs 0.95) — the most likely
   source of render/poll "flash" when a borderline signal toggles.
2. **Global cue basis mismatch** (categorical US bias on render vs GIFT % on
   poll) — the two surfaces can disagree on the same signal state.

Recommended fix once the intended thresholds are confirmed: extract a single
`build_conditions(side, vix, pcr, dte, grade, inst_flow, global_bias, gift_pct,
news_score)` helper used by both endpoints, with the PCR thresholds and Global
basis set once in one place, and add unit tests asserting the VIX/DTE/Grade/FII
equivalence table above.