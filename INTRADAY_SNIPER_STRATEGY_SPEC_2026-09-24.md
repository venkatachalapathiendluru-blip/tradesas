# Intraday Sniper — Formal Strategy Specification

**Date:** 2026-09-24
**Status:** REVERSE-ENGINEERED FROM SOURCE SPREADSHEET — TRIGGER RULES PARTIALLY UNRESOLVED
**Source:** `~/Downloads/sni 8.xlsx` (WPS Office workbook, single sheet `sheet1`, WPS `etCustomData` namespace), ranges `E2:T24`.

> Every rule below is either (a) a formula literally present in the workbook, or
> (b) a literal label/heading in the workbook, or (c) marked `UNRESOLVED_STRATEGY_RULE`.
> Nothing was invented. Where the workbook and the task brief disagree, **both are
> preserved** and the conflict noted, pending strategy-owner confirmation.

---

## 1. Strategy Objective

Produce, from the **first 5-minute NIFTY candle**, a set of **intrinsic-value
(sniper) levels** for one CE and one PE option, and a **watch/trigger** scheme
("Focus CE" / "Focus PE") that tells the trader which option side to focus on
during the day.

## 2. Source Audit — Workbook Cell Map vs Task Brief Values

The task brief's worked example and the workbook agree on every numeric:

| Input | Brief | Workbook cell | Workbook formula/value |
|---|---|---|---|
| First candle Open | 23080 | `K5` | literal `23080` |
| First candle High | 23139 | `K6` | literal `23139` |
| First candle Low | 23070 | `K7` | literal `23070` |
| First candle Close | 23130 | `K8` | literal `23130` (also `R4 = =K8`) |
| CE strike ("round of CE value") | 23100 | `R5` | literal `23100` (manual "Enter" cell, `P5:label`) |
| PE strike ("round of PE value") | 23200 | `R6` | literal `23200` (manual "Enter" cell, `P6:label`) |
| CE intrinsic | 30 | `S5` | `=R4-R5` → `23130-23100 = 30` |
| PE intrinsic | 70 | `T5` | `=R6-R4` → `23200-23130 = 70` |
| First-5m CE premium | 152 | `S9` | literal `152` (manual entry) |
| First-5m PE premium | 98 | `T9` | literal `98` (manual entry) |
| CE+PE | 250 | `L14` | `=L13+M13` where `L13==S9`, `M13==T9` |
| Average | 125 | `L15` | `=L14/2` |
| CE base | 155 | `L18` | `=L15+L16` (`L16 == S5` CE intrinsic) |
| CE base −50 | 105 | `L17` | `=L18-50` |
| CE base +50 | 205 | `L19` | `=L18+50` |
| PE base | 195 | `L23` | `=L21+L15` (`L21 == T5` PE intrinsic) |
| PE base −50 | 145 | `L22` | `=L23-50` |
| PE base +50 | 245 | `L24` | `=L23+50` |
| CE levels list | 105 / 155 / 205 | `L17`,`L18`,`L19` | as above |
| PE levels list | 145 / 195 / 245 | `L22`,`L23`,`L24` | as above |

**All thirteen computed values in the task brief reproduce exactly from the
workbook formulas.** No conflict between brief and workbook for the computation
block.

## 3. Underlying / Timeframe / Session

- **Underlying:** NIFTY (workbook header `H3`: "Based Nifty 1st 5 min candle").
  NIFTY only is documented. SENSEX/BANKNIFTY are NOT documented by the source.
  The implementation is index-parameterised where data exists but the
  **documented underlying is NIFTY only**.
- **Timeframe:** First **5-minute** candle of the NSE F&O session, 09:15–09:20 IST.
- **Session:** NSE F&O cash/derivative session `09:15–15:30` IST, Mon–Fri,
  non-holiday (matches `optionchain.data_cache._market_status()` semantics but with
  an explicit **weekday check** — see `candle.py`).

## 4. Formal Strategy Definition

### 4.1 First-Candle definition (`first_candle`)
- = the aggregate of the first five 1-minute bars with timestamps
  `t` such that `09:15:00 ≤ t < 09:20:00 IST`.
  - Open = first bar open; High = max(highs); Low = min(lows); Close = last bar close.
- The candle is **finalised only after its interval has closed**:
  `now ≥ 09:20:00 IST`. `close` taken from the bar stamped `09:19` (closes 09:20). *(Inferred from NSE bar convention — flagged as ENGINEERING choice, not sourced rule.)*
- **`UNRESOLVED_STRATEGY_RULE`:** the workbook never states whether close should be
  the 09:20 **tick close** or the 09:19-bar close. Implementation uses the 09:19 1-min
  bar close at 09:20:00 (standard bar semantics). Owner to confirm.

### 4.2 Inputs
`spot_close` (= first-candle close, `23130`)
`ce_strike` (= "round of CE value", `23100`)
`pe_strike` (= "round of PE value", `23200`)
`ce_premium` (= first-5m CE LTP `152`)
`pe_premium` (= first-5m PE LTP `98`)

### 4.3 Calculations (implied by workbook formulas — all reproduced)
`ce_intrinsic   = spot_close - ce_strike` (workbook `=R4-R5`)
`pe_intrinsic   = pe_strike - spot_close` (workbook `=R6-R4`)
`combined       = ce_premium + pe_premium` (workbook `=L13+M13`)
`average        = combined / 2` (workbook `=L14/2`)
`ce_base        = average + ce_intrinsic` (workbook `=L15+L16`)
`pe_base        = average + pe_intrinsic` (workbook `=L21+L15`)

### 4.4 Levels
`ce_levels = [ce_base - STRIKE_STEP, ce_base, ce_base + STRIKE_STEP]`
`pe_levels = [pe_base - STRIKE_STEP, pe_base, pe_base + STRIKE_STEP]`
where `STRIKE_STEP = 50` for NIFTY (workbook hardcodes `-50/+50`).
> **CONFLICT/Preservation note:** workbook hardcodes the band width as `50`
> (the NIFTY strike step). For SENSEX/BANKNIFTY (step 100) this would be 100,
> but the source does not document those indices at all. Default `50`; made
> configurable from `IndexConfig.strike_step` **only for non-NIFTY** and flagged.

### 4.5 IV Check (workbook block `Q2..T6`, heading "IV Check")
Literal labels:
- `S3`: "value check for CE more that 20"
- `T3`: "Value check for PE more that 100"

Interpretation (deterministic, matches labels and the `CE IV value (Close price -strik price)` /
`PE IV =ITM PE strike price -close price` definitions of `S5`/`T5` in the sheet):
`ce_iv_ok  = ce_intrinsic > 20`
`pe_iv_ok  = pe_intrinsic > 100`

Worked example: CE 30 > 20 → **pass**; PE 70 > 100 → **fail**.
> **minor risk note:** "more that" is unsigned greedy — implementation uses strict `>`.
> `>=` variant is `UNRESOLVED_STRATEGY_RULE` (boundary value), owner to confirm.

### 4.6 Focus rules (workbook block `Q13..R18`) — the unknown part
Literal workbook cells:
- `Q14`: "Focus CE", `R13`: "IF PE ITM close below", `R14`: `125` (`=L15` average)
- `Q17`: "Focus PE", `R17`: "ID CE ATM/ITM Close below", `R18`: `152` (`=L13` CE first-5m premium)

Following the workbook layout (value directly below its label), the recorded rules are:
- **Focus CE** iff 「IF PE ITM close below **average (125)**」
- **Focus PE** iff 「IF CE ATM/ITM **close below first-5m CE premium (152)**」

**Every trigger question from Phase 3 is UNRESOLVED_STRATEGY_RULE** (the workbook is a
manual sheet; these two rules are prose notes, not formulas — no operator, no LTP-vs-close,
no timeframe, no confirmation, no reversal, no both/neither handling was encoded):

1. Which option must cross the trigger? — literal: PE ITM for Focus CE; CE ATM/ITM for Focus PE.
2. Comparison operator: `<`, `<=`, `>`, `>=`? — **UNRESOLVED** (text says "below"; implementation config assumes `<`).
3. Threshold object: LTP or candle close? — text says "close … below"; **UNRESOLVED** whether "close" means intraday candle close or LTP. Implementation config assumes candle close.
4. Timeframe of the closing candle? — **UNRESOLVED** (5m/15m/any).
5. One-candle confirmation required? — **UNRESOLVED**.
6. Does the trigger remain valid after being crossed? — **UNRESOLVED**.
7. Can the signal reverse (Focus CE → Focus PE)? — **UNRESOLVED**.
8. Both CE and PE conditions true simultaneously? — **UNRESOLVED** (sheet shows vertical list: a day focuses one side).
9. Neither condition true? — **UNRESOLVED** (implied no-trade / WAIT).
10. Does "IV Check" gate the focus, or the no-trade state? — **UNRESOLVED** (see 4.5).

**Consequence:** the engine computes and exposes the two focus-rule outcomes as
`focus_ce_provided` / `focus_pe_provided` using the **provisional** config below, but
the **SIGNAL** field is set to `UNRESOLVED` (never fabricated). Provisional config is
wired but `ENABLED=False` by default until the owner resolves the questions above.

Provisional config (flagged, off by default):
- comparison `<`; object = 5-minute candle close; confirmation = 1; valid after cross = False (once crossed, stays);
  reversal = False (first focus wins); both → PE wins (arbitrary, off); neither → WAIT.
- `focus_ce`: trigger on PE ITM; `focus_pe`: trigger on CE ATM/ITM.

### 4.7 Strike selection
Workbook labels `R5`/`R6` are manual-entry cells ("Enter"), so the exact rule is
partly human. Task brief Phase 8 asks to encode "nearest ATM CE / one ITM PE".
Encoder (matches workbook example `23130 → 23100 / 23200`, step 50):
`ce_strike = floor(spot_close / step) * step`
`pe_strike = ceil(spot_close / step) * step + step`
- `UNRESOLVED_STRATEGY_RULE (strike distance):` only one workbook example exists;
  `pe = ce + 2·step` fits (23100→23200) but `pe = first strike above spot`
  (23150) is equally defensible from "ITM PE". The +1-step-above-ce (`+2·step`)
  encoder above is the deterministic default and is **configurable + flagged**.

### 4.8 Entry / Exit / SL / Targets
- Entry/exit/SL/target price rules: **NOT documented** in the workbook.
  `UNRESOLVED_STRATEGY_RULE` — does not imply zero, simply nothing to encode.

### 4.9 Time / Expiry restrictions
- Day: any NSE session day that produces a first 5-min candle.
- **`UNRESOLVED_STRATEGY_RULE`:** workbook says nothing about expiry-day-only or
  DTE restrictions. Config `allow_all_days = True` (no expiry enforcement).

## 5. Implementation Contract

```
STRATEGY        INTRADAY_SNIPER
UNDERLYING      NIFTY (documented); index-parameterised engine
REFERENCE       FIRST_5M_CANDLE  09:15–09:20 IST
STATES          WAITING_FOR_FIRST_CANDLE → FIRST_CANDLE_READY → LEVELS_CALCULATED
                → WATCHING_CE|WATCHING_PE → (provisional) CE_TRIGGERED|PE_TRIGGERED
                DATA_UNAVAILABLE | EXPIRED
SIGNAL          UNRESOLVED until owner resolves 4.6 questions
SIDE_GATES      ce_iv_ok = ce_intrinsic > 20 ; pe_iv_ok = pe_intrinsic > 100
DATA_RULES      live source only (never synthetic); stale → DATA_UNAVAILABLE
EXECUTION       NONE — signal-only; no broker, no autotrade wiring
```

## 6. Rounding / formula version
- `FORMULA_VERSION = "0.1.0"` (workbook-derived). Level values are exact integers
  in the workbook (all integer inputs) — engine keeps `round(x, 2)` and the spec
  test asserts exact equality on the golden case.