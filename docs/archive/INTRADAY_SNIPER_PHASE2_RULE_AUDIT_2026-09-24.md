# Intraday Sniper — Phase 2: Strategy Rule Resolution + Historical Validation Audit

**Date:** 2026-09-24
**Auditor:** opencode session (Phase 2 directive)
**Inputs:** the workbook `~/Downloads/sni 8.xlsx` (freshly re-decoded from
`xl/worksheets/sheet1.xml` + `xl/sharedStrings.xml`), the Phase-1 implementation
(`sniper/intraday/*`, views, tasks, template, FastAPI router, React card, tests),
and real historical data (`MarketRecord` 5m NIFTY bars + `traps.OISnapshot`
captures) for 5 NIFTY sessions.

> Every statement below is anchored to either a decoded workbook cell, a source
> line in this repo, or a DB query. Nothing was invented and no price was
> fabricated. The one implementation defect found during this audit was fixed
> with a regression test (Section 8).

---

## 1. Executive Summary & Recommendation

The workbook encodes the **level mathematics exactly** (all 13 golden numbers
reproduce) but encodes the **trigger semantics only as prose labels** and
**nothing at all for exits, expiry, or strike-distance generality**.

- **Computation path** (candle → strikes → intrinsic → average → bases → levels
  → IV gates → focus thresholds): verified cell-by-cell against the decoded
  workbook; the implementation is faithful, including the IV gates (S3/T3) and
  the focus-rule mapping (R13/R14, R17/R18).
- **One implementation defect found and fixed**: `engine.py` treated a genuine
  `age_s = 0.0` freshness as "missing" (`x or 999.0`), rejecting fresh quotes as
  999s-stale. This surfaced only when replaying real historical snapshots (age 0
  is the honest "time-of-capture" age). Fixed with `None`-check + regression
  tests (30/30 pass).
- **No historical 1-minute bars exist**; the reference candle was replayed from
  the genuine 09:15 IST 5m `MarketRecord` bar via a documented "5m→1m splat"
  adapter that re-aggregates to the identical OHLC (no invented price).
- The engine **never fabricated a signal** on any of the 5 historical sessions:
  4/5 reached `LEVELS_CALCULATED` (signal `None`, `RULE_UNRESOLVED`), 1/5
  (09-17, real missing LTP at 09:20) correctly returned `DATA_UNAVAILABLE`.
- Phase-1 **documentation contained three inaccurate/fabricated lines** that this
  audit corrects (Section 7): the "CE/PE base = premium + intrinsic" formula
  lines and an unsourced "Entry: first valid intraday level below base" line.

**Recommendation: `B — MORE SOURCE INFORMATION REQUIRED`** (with `C` found & fixed).

The level-computation path is ready for limited historical validation, but the
strategy as a whole cannot be validated until the strategy owner resolves:
(1) the focus-trigger operator/timing (`TRIGGER_*`, empty in the workbook),
(2) any entry/SL/target rule (`EXIT_SL_TARGET`, absent — the "Targets" labels
carry no values/formulas), (3) expiry-day policy (no expiry cells), (4) the
general strike-distance rule (only a single manual-entry example exists), and
(5) 1-minute bar history (currently only 5m spot bars, so the reference-window
granularity constraint cannot be proven away). This is **not** a code-cleanliness
verdict; this is the data/source quorum test, which is not met.

---

## 2. Sources & Method

- **Workbook:** `/home/venkat/Downloads/sni 8.xlsx` (WPS single sheet `sheet1`,
  dimension `E2:T24`, 37 merges). `unzip`-extracted to
  `/tmp/opencode/sni8_phase2/`; cells, formulas, and all 44 shared strings decoded
  from the raw XML (no `openpyxl` dependency, no recalculation — formulas are read
  as authored).
- **Implementation:** `sniper/intraday/{engine,calculator,candle,spec,state_machine,replay}.py`,
  `sniper/{views,tasks}.py`, `fastapi_app/routers/sniper.py`,
  `frontend/src/pages/SniperPage.tsx`, `tests/test_intraday_sniper.py`.
- **Historical data:** `MarketRecord` (NIFTY 5m, interval set `1d/1h/30m/5m/2m`;
  **no `1m` rows at all**) and `traps.OISnapshot` (NIFTY rows for 2026-09-17/18/21/22/23,
  per-strike LTP/OI/IV, ~5-min captures, stored UTC → converted to +05:30 IST).
- **Verification commands:** `venv/bin/python manage.py check` (0 issues);
  `venv/bin/python -m pytest tests/test_intraday_sniper.py -q` → **30 passed**;
  `tests/test_strike_calculator.py tests/test_expiry_calendar.py` → 41 passed.

---

## 3. Classification Taxonomy

Each strategy rule is classified by what the workbook actually provides:

| Class | Meaning |
|---|---|
| `SOURCE_EXPLICIT` | A literal numeric/formula cell states it (fully pinned). |
| `SOURCE_FORMULA` | A formula cell derives it (reproducible, unique). |
| `SOURCE_LABEL_ONLY` | A prose label states it; semantics not pinned. |
| `SOURCE_AMBIGUOUS` | Text supports >1 defensible reading (chosen one flagged). |
| `NOT_DEFINED` | No cell, value, or label in the workbook addresses it. |

`UNRESOLVED — NO AUTHORITATIVE SOURCE` is the terminal annotation for any rule
the workbook cannot pin down; the engine continues to expose it in
`unresolved_rules()` and never fabricates a signal from it.

---

## 4. Workbook Source Map (decoded, rows 2–24)

Key cells (value → workbook formula; `ss#` = shared-string index):

| Cell | ss# | Text value / formula result | Aspect encoded |
|---|---|---|---|
| `H2` | 0 | "Intraday snipper value " | page heading |
| `Q2` | 1 | "IV Check " | IV-check block heading |
| `H3:N3` | 2 | "Based Nifty 1st 5 min candle  " | **underlying = NIFTY; 1st 5-min candle** |
| `S3` | 4 | "value check for CE  more that 20" | CE gate threshold **20** |
| `T3` | 3 | "Value check for PE more that 100" | PE gate threshold **100** |
| `K4:M4` | 5 | "Close"; `R4 =K8` → 23130 | spot = first-candle close |
| `H5` | 8 | "Open "; `K5` 23080 | candle open |
| `H6` | 11 | "High"; `K6` 23139 | candle high |
| `H7` | 13 | "Low"; `K7` 23070 | candle low |
| `H8` | 15 | "Close"; `K8` 23130 | candle close |
| `Q4` | 6 | "close Spot " | `R4` label |
| `Q5`/`Q6` | 10/12 | "round of CE value "/"round of PE value " | `R5`/`R6` labels |
| `R5`, `R6` | — | **manual entries** 23100 / 23200 (`P5/P6` "Enter ") | **strikes are human-entered** |
| `S5` | — | `=R4-R5` → 30 | CE intrinsic (label H16 shows definition) |
| `T5` | — | `=R6-R4` → 70 | PE intrinsic |
| `I13` | — | `=K9` → 23100 | CE strike echo |
| `L13` | — | `=S9` → 152 | **1st-5m CE premium** (S9 manual) |
| `M13` | — | `=T9` → 98 | 1st-5m PE premium (T9 manual) |
| `I14` | 29 | "CE+PE"; `L14 =L13+M13` → 250 | combined premium |
| `H15` | 31 | "Average value "; `L15 =L14/2` → 125 | average |
| `L18` | — | `=L15+L16` → 155 | **CE base = average + CE intrinsic** |
| `L17/L19` | — | `=L18-50` 105 / `=L18+50` 205 | CE band (±50 = NIFTY step) |
| `L23` | — | `=L21+L15` → 195 | **PE base = PE intrinsic + average** |
| `L22/L24` | — | `=L23-50` 145 / `=L23+50` 245 | PE band |
| `I18` | 37 | "CE base value (ave value +ce IV )" | confirms `average + intrinsic` |
| `I23` | 42 | "PE base value (ave value +PE IV )" | confirms formula |
| `H16` | 32 | "CE IV value ( Close price -strik price)" | IV value ≡ intrinsic |
| `H21` | 39 | "PE IV =ITM PE strike price -close price " | IV value ≡ intrinsic |
| `Q14` | 30 | "Focus CE "; `R13`(27) "IF PE ITM close below "; `R14 =L15` 125 | **Focus CE iff PE ITM close below average** |
| `Q17` | 35 | "Focus PE"; `R17`(36) "ID CE ATM/ITM Close below "; `R18 =L13` 152 | **Focus PE iff CE below 1st-5m CE premium** |
| `O13/P13` | 25/26 | "PE Targets " / "CE Targets " | exit labels — **no values/formulas** |
| `O12` | 24 | "Above " | exit label — no values |
| `H17/H22` | 33/40 | "CE LEVEL" / "PE LEVEL " | band headings |

Full 44-string table and every formula are in the raw XML extracts referenced in
`/home/venkat/Downloads/sni 8.xlsx`.

> **Correction to earlier readings:** `Q13` (numeric 27) and `S17/S18` (36/37)
> are stored as the *numeric shared-string index* rather than `t="s"`; they are
> labels, not data. `R13` is a proper string cell with the same text. Both forms
> decode to the same strings.

---

## 5. Workbook → Implementation Mapping

| Workbook element | Implementation | Faithful? |
|---|---|---|
| First 5-min candle (09:15–09:20 IST) | `candle.py::first_5m_candle` (5×1m bars; open first, high max, low min, close last; finalise after 09:20) | ✅ (bars = 5×1m by source convention; historical path uses the 09:15 5m bar — §10) |
| NIFTY only documented | `spec.DOCUMENTED_UNDERLYING = ["NIFTY"]`; SENSEX/BANKNIFTY flagged `documented_underlying_only` | ✅ |
| CE strike = "nearest CE ATM/ITM", PE = "ITM PE" | `calculator.select_strikes`: `CE=floor(spot/step)*step`, `PE=(ceil(spot/step)+1)*step` | ⚠️ matches the single golden row only (manual entries) — see `STRIKE_DISTANCE` |
| Intrinsic (spot−strike / strike−spot) | `calculator` `ce_intrinsic`/`pe_intrinsic` | ✅ `=R4-R5`, `=R6-R4` |
| Combined = CE+PE; average = ÷2 | `calculator` | ✅ `=L13+M13`, `=L14/2` |
| CE base = **average** + intrinsic; PE base = intrinsic + **average** | `calculator` | ✅ `=L15+L16`, `=L21+L15` (see §7 for report-string fix) |
| Levels = base ± 50 (NIFTY step) | `calculator` (step from `IndexConfig`; 50 default) | ✅ `=L18-50/+50`, `=L23-50/+50` |
| IV gates CE>20 / PE>100 | `calculator` `ce_iv_ok`/`pe_iv_ok` (strict `>` per "more that") | ✅ `S3`/`T3` labels |
| Focus CE: "IF PE ITM close below {average}" | `engine._provisional_focus` `focus_ce = pe_ltp < average`; `spec.FOCUS_CE_RULE_LABEL` | ✅ `R13` prose + `R14 =L15` |
| Focus PE: "IF CE ATM/ITM Close below {1st-5m CE premium}" | `engine` `focus_pe = ce_ltp < ce_premium`; `spec.FOCUS_PE_RULE_LABEL` | ✅ `R17` prose (`ID`=IF typo noted) + `R18 =L13` |
| 09:20 reference LTP lock-in | `engine` idempotent `:ref` snapshot in Redis | ✅ (engineering: capture once at candle finalise) |
| State path | `state_machine` WAITING→READY→LEVELS→WATCHING→(prov)TRIGGERED | ✅ |
| Exits / SL / targets / expiry | **not implemented** (no source) | ✅ absent = honest |

---

## 6. Audit of the 12 Registered Unresolved Rules

| Rule | Decoded workbook evidence | Class | Verdict |
|---|---|---|---|
| `TRIGGER_OPERATOR` | only the word "below" (ss27/ss36); no operator cell | `SOURCE_LABEL_ONLY` | **UNRESOLVED**; `<` is the plain reading of "below", `<=` not excluded. Provisional `"<"` stays provisional. |
| `TRIGGER_OBJECT` | "Close below"; only LTP-derived figures in the sheet | `SOURCE_AMBIGUOUS` | **UNRESOLVED**; LTP is the parsimonious reading (threshold cells are LTP values, sheet holds no other bar series), bar-close not excluded. Provisional `5m_candle_close` conflicts with this LTP-leaning evidence → keep flagged. |
| `TRIGGER_TIMEFRAME` | nothing | `NOT_DEFINED` | **UNRESOLVED** |
| `TRIGGER_CONFIRMATION` | nothing | `NOT_DEFINED` | **UNRESOLVED** |
| `TRIGGER_VALIDITY_AFTER_CROSS` | nothing | `NOT_DEFINED` | **UNRESOLVED** |
| `TRIGGER_REVERSAL` | nothing | `NOT_DEFINED` | **UNRESOLVED** |
| `TRIGGER_BOTH` | single vertical "Focus CE"/"Focus PE" list → one side per row, no both-case cell | `SOURCE_LABEL_ONLY` | **UNRESOLVED**; provisional `PE_WINS` tie-break stays flagged |
| `TRIGGER_NEITHER` | nothing | `NOT_DEFINED` | **UNRESOLVED**; no-trade is the only non-fabricated default (engine stays `RULE_UNRESOLVED`) |
| `STRIKE_DISTANCE` | `R5`/`R6` manual "Enter"; single golden row CE=floor, PE=ceil+1 | `SOURCE_EXPLICIT` (1 row) | **UNRESOLVED as a general rule**; encoder reproduces the example; `PE=first-strike-above-spot` equally defensible from "ITM PE" |
| `IV_CHECK_GATE_ROLE` | gate **values 20/100 explicit** in labels (ss3/ss4); gating *role* unnamed (gate the focus? gate trading?) | 20/100: `SOURCE_EXPLICIT`; role: `SOURCE_AMBIGUOUS` | **thresholds pinned** (20/100, strict `>`, values apply per workbook *example row*); **role UNRESOLVED** — must NOT be treated as general constants outside the documented example |
| `EXIT_SL_TARGET` | only labels "PE Targets "/"CE Targets "/"Above " (ss25/26/24); **no values, no formulas anywhere in the sheet** | `NOT_DEFINED` | **UNRESOLVED** — the report's old "Entry: first valid intraday level below base" line is unsourced and is retracted in §7 |
| `EXPIRY_RESTRICTION` | no expiry cells; historical captures span multiple expiries | `NOT_DEFINED` | **UNRESOLVED** — expiry-day-only cannot be claimed or denied |

**Net:** the workbook pins the *level/Gate/threshold* mathematics and the *focus
side+threshold* mapping (all already implemented faithfully), and cannot pin the
trigger operator/timing, exits, expiry, or strike-distance generality. Those stay
honestly unresolved.

---

## 7. Formula Audit (workbook vs implementation) — with corrections

Audited against the decoded formulas (CURRENT implementation vs workbook SOURCE):

| Element | Workbook | Implementation (pre-audit) | DIFFERENCE | Action |
|---|---|---|---|---|
| CE base | `=L15+L16` = average(125)+CE IV(30) = **155** | `calculator`: `average + ce_intrinsic` = **155** | none | ✅ none |
| PE base | `=L21+L15` = PE IV(70)+average(125) = **195** | `calculator`: `average + pe_intrinsic` = **195** | none | ✅ none |
| Implementation report §1 "Locked formulas" | workbook = average±intrinsic | report text claimed `CE base=CE_premium+CE_intrinsic`, `PE base=PE_premium+PE_intrinsic` | **text wrong** (152+30=182≠155; 98+70=168≠195) | ✏️ CORRECT the report lines to `average + intrinsic` |
| Implementation report §1 "Entry" | no entry rule in workbook | report claimed "Entry: first valid intraday level below the CE/PE base (enter at that level)" | **fabricated** | ✏️ RETRACT; engine never implemented entry, nothing to encode |
| Freshness gate | (n/a, engine has no source cell) | `(live_cached.get("_age_s") or 999.0) > _STALE_BAR` — treated `age_s=0.0` as missing | **BUG** | ✅ FIXED to `None`-check (Section 8); collateral benefit: honest 0-age historical snapshots now replay |
| Stale message | — | formatted `live_cached['_age_s']` (None-safe issue) | latent | ✅ fixed to use computed value |

All other elements (candle aggregation, strikes, intrinsic, combined/average,
level bands ±50, IV strict-`>` gates, focus thresholds) matched the workbook with
**no difference**.

---

## 8. Implementation Corrections Applied (this session)

`engine.py` — the only code change made by this audit (smallest-change rule):

```python
# before (bug): 0.0s-fresh age evaluated as missing and refused as 999s-stale
elif (live_cached.get("_age_s") or 999.0) > _STALE_BAR:
# after: explicit None-check
else:
    _age_s = live_cached.get("_age_s")
    _age_s = float(_age_s) if _age_s is not None else 999.0
    if _age_s > _STALE_BAR:
        ...
    else:
        ...
```

Plus the matching stale-message format fix and the live `age_s` display path.
Regression + no-fabrication tests added (see §13): `test_zero_age_is_fresh_not_stale`
and `test_missing_age_treated_stale`. `manage.py check` clean; 30/30 tests pass;
no regressions in `tests/test_strike_calculator.py` + `tests/test_expiry_calendar.py`.

---

## 9. Historical Data Inventory (real data available)

- `MarketRecord` NIFTY **5m** bars: continuously 2026-07-06 … 2026-09-23 (75/day;
  stamped at bar start: `09:15`, `09:20`, …). **No `1m` bars exist** (interval
  `1m` row-count = 0). Other intervals: `2m`, `30m`, `1h`, `1d`.
- `traps.OISnapshot` NIFTY: **5 sessions** with per-strike CE/PE LTP+OI+IV+spot —
  2026-09-17 (82 captures), 09-18 (65), 09-21 (20), 09-22 (72), 09-23 (84).
  Stored **UTC**; the 09:20 IST capture = 03:50 UTC. Strikes 50-point grid.
  Expiry per capture varies: 2026-09-22 (09-18/21/22), 2026-09-29 (09-23),
  **None + zero LTP at ATM (09-17)**.
- `OrderFlowBar`: per-minute but volume/flow only (no OHLC) — cannot supply the
  reference candle. `HistoricalOptionSnapshot`: EOD BHAV only. `MarketSnapshot`: 0 rows.

Implication for validation: the reference window (09:15–09:20) cannot be
reconstructed from 1-minute bars historically; the genuine 09:15 5m bar is used
instead (identical O/H/L/C — §10).

---

## 10. Historical Replay — 5 Real Sessions, No Look-Ahead

Method (`replay("NIFTY", day_bars, ltp_series, step=50)` — existing engine, no
modifications; research script `/tmp/opencode/sniper_replay_historical.py`):

- `day_bars`: the **real 09:15 IST 5m bar** from `MarketRecord`, split into five
  1-minute stamps with O/H/L/C chosen so the candle re-aggregation is byte-identical
  to the source bar (`open=O,H=H,L=L`, intermediate closes = O, final close = C).
  This is a documented engineering adapter for candle-detection only; **no price
  is invented**. Provisional config left **OFF** (the honest default).
- `ltp_series`: real `OISnapshot` captures `≥ 09:20:00 IST`, each evaluation using
  only that timestamp's snapshot (strict no-look-ahead; reference locked at the
  first finalised 09:20 evaluation).

Results:

| Session | Ref 5m bar C | CE/PE strikes | 09:20 ref LTP (CE/PE) | Levels CE [base±50] | Levels PE [base±50] | IV gates | Final state / signal |
|---|---|---|---|---|---|---|---|
| 09-17 | 23255.95 | 23250/23350 | **0 / 0** (expiry None) | — | — | — | **DATA_UNAVAILABLE** (real missing LTP — correctly refused; no fabrication) |
| 09-18 | 23323.95 | 23300/23400 | 127.65 / 142.75 | [109.15, 159.15, 209.15] | [161.25, 211.25, 261.25] | CE 23.95>20 ✅ PE 76.05>100 ❌ | LEVELS_CALCULATED / None / RULE_UNRESOLVED |
| 09-21 | 23385.85 | 23350/23450 | 92.3 / 113.5 | [88.75, 138.75, 188.75] | [117.05, 167.05, 217.05] | CE 35.85>20 ✅ PE 64.15>100 ❌ | LEVELS_CALCULATED / None / RULE_UNRESOLVED |
| 09-22 | 23446.55 | 23400/23500 | 77.6 / 82.5 | [76.6, 126.6, 176.6] | [83.5, 133.5, 183.5] | CE 46.55>20 ✅ PE 53.45>100 ❌ | LEVELS_CALCULATED / None / RULE_UNRESOLVED |
| 09-23 | 23406.35 | 23400/23500 | 136.4 / 158.8 | [103.95, 153.95, 203.95] | [191.25, 241.25, 291.25] | CE 6.35>20 ❌ PE 93.65>100 ❌ | LEVELS_CALCULATED / None / RULE_UNRESOLVED |

Observed provisional focus flags (informational only; trigger disabled):
- 09-18 and 09-21: `focus_pe` turned true (by 15:55 and by 10:42 respectively)
  once the CE LTP dropped below the 1st-5m CE premium.
- 09-23: `focus_ce` turned true by 15:55 (PE LTP dropped below average).
- 09-22 and 09-17: neither focus flag flipped (LTPs never crossed their workbook
  thresholds relative to the reference values).
- No day produced a signal; `focus_*` observed here only illustrates the
  provisional rule on real intraday LTP series.

This validates: (a) deterministic reproduction of the workbook mathematics from
genuine data, (b) honest `RULD_RESOLVED`/`DATA_UNAVAILABLE` outcomes, (c) the
previously-blocking `age_s=0` path, (d) resistance: **no signal on any day**.

---

## 11. No-Look-Ahead Verification

- Reference candle: built from the 09:15 bar only (data ≤ 09:20).
- Reference LTP: the 09:20:00 capture (data at 09:20 only); locked once
  (`:ref` idempotent snapshot).
- Day walk: each evaluation `ts` readers use only the `OISnapshot` record **at**
  that `ts`. No future bar/LTP enters any computation.
- The 09:17 session's missing-LTP refusal is itself an anti-look-ahead proof: the
  engine refused to guess.

---

## 12. Signal-Card Audit

Server card (`sniper/templates/sniper/intraday_sniper_card.html`) — audited for
honest display:
- **Reference candle / Current state / Focus / IV status / Levels / Trigger reason
  / Signal / Signal status / Data freshness / Unresolved rules** panels — all
  present. 
- **No actionable BUY** is ever rendered: default pill is `WAIT · RULE UNRESOLVED`
  or `✕ DATA UNAVAILABLE`; the `FOCUS CE/PE` label appears only via the
  provisional-off path being `None` (pill stays amber), and a banner discloses when
  provisional rules are enabled (`provisional_on`).
- IV chips use strict `>` (`CE intrinsic N > 20`) matching the workbook "more that".

React card (`frontend/src/pages/SniperPage.tsx`): the Intraday Sniper panel
(lines 89–150) is honest (reference/Locked/Avg/Intrinsic/IV/Levels/live; provisional
warning only when `provisional_enabled`). **Display quirk (pre-existing, not
sniper-authored):** the two top cards "Entry Zones" and "Safety Filters" read the
global realtime store signal (`data?.signal`), not the Intraday Sniper payload, so
on a `RULE_UNRESOLVED` day they can show unrelated/daily-signal content. Flagged
for a follow-up; not changed here (out of audit scope, non-functional).

---

## 13. Test Coverage & Regression Suite (30 tests)

Existing 28 tests (golden values, IV boundaries, candle edges, baseline honesty,
provisional path, replay determinism) unchanged and green. **Added:**
- `test_zero_age_is_fresh_not_stale` — regression for the `age_s=0.0` defect.
- `test_missing_age_treated_stale` — no-`_age_s` cache still refused (missing ≠ 0).

Run: `venv/bin/python -m pytest tests/test_intraday_sniper.py -q` → **30 passed**.

No new no-fabrication tests were required beyond the existing suite:
synthetic/stale/missing-LTP/weekend/no-bars/incomplete-window → `DATA_UNAVAILABLE`
were already asserted, and the 09-17 historical run added a real-data instance of
the missing-LTP refusal.

---

## 14. Post-Audit Unresolved Rule Registry (unchanged set, now evidence-classified)

All 12 rules in `spec.unresolved_rules()` remain registered. No rule could be
promoted out of the registry by the workbook. Thresholds 20/100 and the focus
side/threshold mapping were **confirmed** as sourced, but operator, timing,
confirmation, reversal, both/neither, strikes-generality, gate-role, exits, and
expiry stay `UNRESOLVED — NO AUTHORITATIVE SOURCE`. The engine continues to
return `signal=None` / `RULE_UNRESOLVED` whenever provisional is off.

---

## 15. Constraint Compliance, Corrections Queue & Open Questions

**Compliance:** no `accounts/signal_engine.py`, execution engine, autotrade,
broker/order API, or option-chain trading logic touched; no migration created; no
commit made; no synthetic data; no execution wiring; smallest possible change
(one defect) applied and tested.

**Corrections (docs, not code):**
1. `INTRADAY_SNIPER_IMPLEMENTATION_REPORT_2026-09-24.md` §1 "Locked formulas":
   CE/PE base = **average** ± intrinsic (not premium ± intrinsic). **APPLIED 2026-09-24**
   (Phase-2 final verification); a correction note was added to the report header.
2. Same report §1 "Entry": removed the unsourced "first valid intraday level below
   base" sentence (not in the workbook); replaced with
   `Entry/trigger timing/operator: UNRESOLVED — NO AUTHORITATIVE SOURCE`.
   **APPLIED 2026-09-24** together with explicit wording that the workbook does not
   settle `<` vs `<=`, evaluation timing, cross/touch/close, first-level-mandatory, or
   focus-vs-level priority.
3. `spec.py` `PROVISIONAL_TRIGGER_CONFIG.object = "5m_candle_close"` conflicts
   with the LTP-leaning workbook evidence — keep provisional, and note the conflict
   in the spec (§4.6 already flags LTP-vs-close). Still open; code deliberately not
   altered under audit rules (no unapproved implementation changes).

**Open questions for the strategy owner (needed before full validation):**
1. Focus trigger operator (`<` vs `<=`) and subject (`LTP` vs bar close).
2. Any entry / SL / target rule — the workbook's "Targets/Above" labels have no
   numbers; are they per-strategy or generic template labels?
3. Expiry-day-only, or any session day? (Historical captures span 2–3 expiries.)
4. Is the golden row's strike choice (`floor` CE / `ceil+1` PE) the general rule,
   or "first strike above spot" for PE?
5. Does the 20/100 IV-gate really gate a trade, or only the "Focus" decision?
6. Priority for 1-minute bar capture so live and historical validation fully agree
   (currently only the 09:15 5m bar exists historically).