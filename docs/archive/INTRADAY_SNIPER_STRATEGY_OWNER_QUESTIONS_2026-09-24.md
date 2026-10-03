# Intraday Sniper — Strategy Owner Rule Questionnaire (2026-09-24)

**Purpose:** convert every remaining `UNRESOLVED — NO AUTHORITATIVE SOURCE` Intraday
Sniper rule into a precise questionnaire for the strategy owner.

This is **documentation only**. Nothing here is an answer, a default, a recommendation,
or an inference. No source code was modified and no tests are required by this task.

**Background reference:** the authoritative source is `~/Downloads/sni 8.xlsx`
(decoded cell map). The unresolved inventory is maintained in
`INTRADAY_SNIPER_PHASE2_RULE_AUDIT_2026-09-24.md` (§6) and the current state in
`INTRADAY_SNIPER_PHASE2_FINAL_VERIFICATION_2026-09-24.md` (§10–§16).

---

## How to use this document

Each rule (RULE-01 … RULE-12) contains:

1. **Rule ID**
2. **Current status** — always `UNRESOLVED — NO AUTHORITATIVE SOURCE` until the owner answers
3. **What is already source-backed** — the workbook evidence that exists today
4. **Exact unresolved question**
5. **Allowed answer choices** — recorded for clarity; **none are selected**
6. **Required additional information** — what to supply if no choice applies
7. **Why the answer affects deterministic implementation**
8. **Example of resulting behavior** — consequences per candidate answer; **no answer implied**

Internal registry IDs from `sniper/intraday/spec.py::unresolved_rules()` are cited for
each rule so the owner can trace the mapping.

---

# RULE-01 — Trigger operator

- **Rule ID:** RULE-01 (registry: `TRIGGER_OPERATOR`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** workbook labels `R13` "IF PE ITM **close below**"
  and `R17` "IF CE ATM/ITM **close below**". The only operator word present in the
  source is "below" — a prose label, not a formula or operator cell. The engine's
  provisional config uses `<`; that provisional value is **not** authoritative.
- **Exact unresolved question:** Which comparison operator defines a trigger?
- **Allowed answer choices:**
  - `<` (strictly below)
  - `<=` (below or equal)
  - `>` (strictly above)
  - `>=` (above or equal)
  - `touch/cross` (any equality/printing through the level)
  - other (see below)
- **Required additional information if none apply:** define the exact boolean test in
  terms of `CE LTP`, `PE LTP`, `average_premium`, `ce_first_premium`, and the three
  level values `[base-50, base, base+50]` per side.
- **Why it affects deterministic implementation:** the engine's
  `focus_ce`/`focus_pe` flags and the `trigger_reason` string are emitted per
  evaluation; an off-by-boundary operator changes results only at the exact equality
  point, but that boundary determines the historical replay signal set and any test
  oracle. A fixed operator is required before the engine can produce byte-for-byte
  reproducible evaluations.
- **Example of resulting behavior:** under `<`, at `PE LTP == average_premium` the
  focus flag is `False`, under `<=` it is `True`; the two candidate answers differ
  **only** at that equality instant. The owner's choice fixes which.

---

# RULE-02 — Trigger timing

- **Rule ID:** RULE-02 (registry: `TRIGGER_OBJECT`, `TRIGGER_TIMEFRAME`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** the prose threshold values are anchored
  (`average_premium`, first-5m CE premium), and the inputs arrive as live
  per-capture LTP snapshots plus 1-minute index candles. The workbook references only
  the **first 5-minute candle** and the captured premium numbers; it never says which
  series the focus comparison is evaluated against.
- **Exact unresolved question:** When exactly is the trigger evaluated — and against
  what object?
- **Allowed answer choices (evaluation cadence):**
  - every LTP tick
  - per 1-minute close
  - per 5-minute close
  - candle high/low (intra-candle excursion)
  - a single fixed evaluation time (specify which)
  - other (see below)
- **Allowed answer choices (comparison object):**
  - current LTP
  - 1-minute candle close
  - 5-minute candle close
  - candle low for PE-trigger / candle high for CE-trigger
  - other (see below)
- **Required additional information if none apply:** specify the exact series
  (price field, bar interval, timestamp convention) the comparison reads.
- **Why it affects deterministic implementation:** historical 1-minute bars do not
  currently exist (`MarketRecord` has only 5-minute index bars); a tick/LTP or
  1-minute-close evaluation therefore cannot be replayed today, whereas a 5-minute-close
  evaluation can. The trigger path and its historical replay fidelity depend entirely
  on this answer.
- **Example of resulting behavior:** under "5-minute close" the engine reads the
  closing LTP of the 09:20/09:25/… bars; under "LTP tick" it evaluates each snapshot.
  The same price series yields different trigger instants — and different replay
  requirements — between these candidates.

---

# RULE-03 — Trigger confirmation

- **Rule ID:** RULE-03 (registry: `TRIGGER_CONFIRMATION`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** nothing. The workbook contains no
  confirmation-language cell.
- **Exact unresolved question:** Does merely touching/crossing the level fire the
  trigger, or is a confirmation required? If confirmation is required, what exactly
  does it mean?
- **Allowed answer choices:**
  - no confirmation — first qualified evaluation fires
  - one additional qualified evaluation at the same level
  - N consecutive qualified evaluations (specify N)
  - close must be beyond the threshold for a full bar
  - threshold must be held for N minutes
  - other (see below)
- **Required additional information if none apply:** define confirmation precisely
  (what is re-checked, over what window, what terminates a confirmation attempt).
- **Why it affects deterministic implementation:** confirmation adds state (counters
  or timestamps) to the state machine. Without it the trigger is a single transition;
  with it, the `WATCHING_*` → `*_TRIGGERED` transition becomes conditional and
  test scenarios multiply.
- **Example of resulting behavior:** with "N consecutive", the engine needs a new
  `confirmed_evaluations` counter; with "no confirmation", the transition is immediate.
  Replay must reproduce the confirmation accounting the same way live does.

---

# RULE-04 — Post-cross validity

- **Rule ID:** RULE-04 (registry: `TRIGGER_VALIDITY_AFTER_CROSS`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** nothing. The provisional config currently keeps a
  crossed trigger valid; that is a provisional behavior, not a workbook rule.
- **Exact unresolved question:** After a level is crossed, for how long is the
  resulting trigger valid?
- **Allowed answer choices:**
  - immediate only (one evaluation)
  - valid for the remainder of the same candle
  - valid for N minutes after crossing
  - valid until session end
  - valid until the threshold is re-crossed in the opposite direction
  - other (see below)
- **Required additional information if none apply:** specify the expiry rule for a
  fired-but-unacted trigger (timestamps, events, or conditions that cancel it).
- **Why it affects deterministic implementation:** validity bounds decide whether the
  state machine must track a firing timestamp and a cancellation condition, and
  whether a single day can produce more than one transition. This is a second source
  of state beyond RULE-03.
- **Example of resulting behavior:** under "until session end" a fired CE trigger at
  10:00 stays `CE_TRIGGERED` at 15:29; under "N minutes" it lapses unless re-crossed,
  affecting the day's final signal record.

---

# RULE-05 — Reversal behavior

- **Rule ID:** RULE-05 (registry: `TRIGGER_REVERSAL`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** nothing. The provisional config sets
  `reversal_allowed=False` (first focus wins); provisional, not authoritative.
- **Exact unresolved question:** If price crosses a qualifying level and then reverses
  (moves back through it), what happens to the pending signal?
- **Allowed answer choices:**
  - signal remains valid
  - signal cancels
  - signal reverses to the opposite side (CE ↔ PE)
  - signal waits for a fresh confirmation
  - other (see below)
- **Required additional information if none apply:** define the exact event that
  constitutes "reverse" (which price, which boundary) and the resulting state.
- **Why it affects deterministic implementation:** reversal defines an additional
  state transition (and possibly a side switch). It also interacts with RULE-04
  (validity) and RULE-12 (same-day lifecycle).
- **Example of resulting behavior:** with reversal allowed, a `WATCHING_CE` state can
  transition to `WATCHING_PE`; with reversal disallowed it cannot. Historical replay
  of a whipsaw day differs between the two.

---

# RULE-06 — Multiple simultaneous conditions

- **Rule ID:** RULE-06 (registry: `TRIGGER_BOTH`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`. The engine has a
  **documented provisional** tie-break ("both → PE wins", `PE_WINS`) that is off by
  default. It is **not** authoritative — do not treat it as a resolved rule.
- **What is already source-backed:** the workbook shows the two focus rules as a
  vertical list ("Focus CE" above "Focus PE"), which suggests one side per day, but no
  both-case cell or priority statement exists.
- **Exact unresolved question:** If CE and PE conditions are both true simultaneously,
  what is the exact priority?
- **Allowed answer choices:**
  - CE always wins
  - PE always wins
  - first to qualify wins
  - neither (no trigger when both true)
  - both may fire independently (two signals)
  - other (see below)
- **Required additional information if none apply:** specify the deterministic
  priority function the engine must apply at the instant both conditions hold.
- **Why it affects deterministic implementation:** the simultaneous case forces a
  branch in `_provisional_focus`; the chosen priority must be a total ordering so the
  same inputs always give the same output (a tie-break rule is mandatory for
  determinism regardless of which answer is chosen).
- **Example of resulting behavior:** on an evaluation where `focus_ce` and `focus_pe`
  are both true, the emitted side (`trigger_reason`, state transition) is decided by
  the chosen priority; each candidate produces a different observable output.

---

# RULE-07 — Neither-side condition

- **Rule ID:** RULE-07 (registry: `TRIGGER_NEITHER`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** nothing. The workbook has no "no trade" cell.
  The engine's current behavior (stay `LEVELS_CALCULATED`, `signal=None`) is a
  conservative default, not a workbook rule.
- **Exact unresolved question:** What happens when neither CE nor PE qualifies?
- **Allowed answer choices (recorded — none selected):**
  - no signal / WAIT (do nothing for the session)
  - no signal but continue evaluating (re-check later)
  - no signal and stop evaluating for the day
  - default to a side
  - emit a neutral signal
  - other (see below)
- **Required additional information if none apply:** define the no-qualification
  terminal or re-check behavior.
- **Why it affects deterministic implementation:** this decides whether the state
  machine stays armed, terminates, or enters an explicit no-trade state — and whether
  the day ends with `RULE_UNRESOLVED`, a neutral outcome, or a terminal state.
- **Example of resulting behavior:** under "WAIT for the session" the engine keeps
  evaluating; under "stop for the day" it parks in a single state after levels are
  known. Replay of a flat day is defined by this choice.

---

# RULE-08 — IV gate role

- **Rule ID:** RULE-08 (registry: `IV_CHECK_GATE_ROLE`)
- **Current status:** thresholds `SOURCE_EXPLICIT`; **role** `UNRESOLVED — NO AUTHORITATIVE SOURCE`.
- **What is already source-backed:** workbook `S3` "value check for CE more that 20",
  `T3` "Value check for PE more that 100", with `S5`/`T5` defining the checked value as
  the intrinsic (`CE_intrinsic = spot − ce_strike`, `PE_intrinsic = pe_strike − spot`).
  The engine currently exposes `ce_iv_ok`/`pe_iv_ok` as read-only gates (`>`).
- **Exact unresolved question:** What exactly do these gates control?
- **Allowed answer choices:**
  - eligibility (the level set is only computed if the gate passes)
  - trigger enablement (the gate must hold for a signal to fire)
  - filtering (a flag shown to the user, no control flow)
  - strike selection (chooses which strikes qualify)
  - confirmation (a precondition inside confirmation, RULE-03)
  - other (see below)
- **Required additional information if none apply:** specify the control point in the
  pipeline (before levels, at focus, at signal emission) and whether a failing gate
  blocks or only annotates.
- **Why it affects deterministic implementation:** the gate today is informational.
  If the owner makes it a control branch, the engine's `DATA_UNAVAILABLE`/state path
  changes on days where `pe_iv_ok` is false (e.g., the golden row) — a single source
  change that would alter the whole test suite and replay.
- **Example of resulting behavior:** if the gate is "trigger enablement", a day with
  `pe_intrinsic = 70` (like the golden row) can still compute levels but can never
  emit a PE-side signal; if it is purely informative, the same day behaves exactly as
  today.

---

# RULE-09 — Strike generality

- **Rule ID:** RULE-09 (registry: `STRIKE_DISTANCE`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE` as a general rule. The
  example row is `SOURCE_EXPLICIT` for one observation only.
- **What is already source-backed:** the workbook's `R5`/`R6` strikes are manual
  "Enter" cells. The single golden example (`spot 23130` → CE 23100, PE 23200) shows a
  50-point grid and a CE↔PE spacing of 100 (= 2×50), i.e., a "±200 / 50-step" theme.
  No derivation formula exists. The engine's encoder
  (`CE = floor(spot/step)·step`, `PE = (ceil(spot/step)+1)·step`) reproduces the
  example but is a deterministic default, not a workbook rule.
- **Exact unresolved question:** For which universe of stocks/indices/expiries does
  the example generalize?
- **Allowed answer choices:**
  - NIFTY-only
  - universal across indices (same relative rule with per-index step)
  - index-specific (each index has its own documented mapping)
  - expiry-specific (mapping differs by expiry week/month)
  - dynamically calculated (a formula the owner will provide)
  - other (see below)
- **Required additional information if none apply:** provide the exact
  `spot → (CE, PE)` mapping for each required instrument/expiry, or the formula.
- **Why it affects deterministic implementation:** every level, intrinsic, and focus
  threshold derives from `ce_strike`/`pe_strike`. On days where spot is not near a
  50-grid boundary, different mappings yield different level sets; replay and tests
  cannot be fixed without the mapping.
- **Example of resulting behavior:** if "first strike above spot" (PE 23150) had been
  the mapping, the golden PE intrinsic would have been 20 not 70; the owner's mapping
  fully determines the level arrays used by RULE-01…RULE-08.

---

# RULE-10 — Exit rules

- **Rule ID:** RULE-10 (registry: `EXIT_SL_TARGET`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** nothing. The workbook contains only label cells
  ("PE Targets ", "CE Targets ", "Above ") with **no values and no formulas**.
- **Exact unresolved question:** What are the exact exit rules?
- **Allowed answer choices (recorded — neither values nor rules are selected):**
  - stop loss (value or rule, e.g. % of premium, felt distance, level)
  - target 1 (value or rule)
  - target 2 (value or rule)
  - trailing behavior (step, distance, activation point)
  - time-based exit (e.g., a session cut-off time)
  - reversal exit (exit when RULE-05 fires)
  - maximum holding duration
  - none (intraday manual exit)
  - other (see below)
- **Required additional information if none apply:** provide each exit as an explicit
  numeric rule (or a formula in workbook/Excel syntax) the engine can implement.
  Specify whether exits apply to the premium or to spot.
- **Why it affects deterministic implementation:** exits are required to (a) record
  `WIN_T1/WIN_T2/LOSS`-style outcomes, (b) compute any P&L, and (c) give the state
  machine an exit transition. Without them the engine cannot report a completed trade —
  historically the summary simply ends at signal generation.
- **Example of resulting behavior:** a target rule such as "exit at 1.35× entry"
  would create a `TARGET1` exit event with an exit price; a strict 2:30 PM rule would
  force all open signals to close at that time. Every candidate produces a different
  outcome history.

---

# RULE-11 — Expiry behavior

- **Rule ID:** RULE-11 (registry: `EXPIRY_RESTRICTION`)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** nothing. No expiry cell exists in the workbook.
  Historical `OISnapshot` captures span multiple expiries (e.g., 2026-09-22 and
  2026-09-29) with no rule attached. The engine today computes on any trading session
  day (`allow_all_days`, no expiry enforcement) and merely reports `dte` in
  `expiry_info`.
- **Exact unresolved question:** What is the expiry policy?
- **Allowed answer choices (recorded):**
  - allowed on expiry day
  - NOT allowed on expiry day
  - different behavior on expiry day (specify)
  - different behavior in expiry week (specify)
  - DTE-dependent behavior (specify DTE bounds)
  - any session day with no expiry consideration
  - other (see below)
- **Required additional information if none apply:** give the exact
  day-selection predicate (calendar rule per instrument) the engine must apply.
- **Why it affects deterministic implementation:** expiry gates change which days are
  in scope. If expiry-day is excluded, the engine must refuse (`DATA_UNAVAILABLE` or an
  explicit scope flag) on those dates, which changes replay coverage and the historical
  signal set.
- **Example of resulting behavior:** "not allowed on expiry day" would exclude the
  09-23 2026 session (expiry 2026-09-29 is then 6 days out — not the deciding example)
  from any trading scope; "any session day" keeps it. The owner's answer defines the
  allowed session set for all validation.

---

# RULE-12 — Signal lifecycle

- **Rule ID:** RULE-12 (registry: `TRIGGER_VALIDITY_AFTER_CROSS` + `TRIGGER_BOTH` + day-state)
- **Current status:** `UNRESOLVED — NO AUTHORITATIVE SOURCE`
- **What is already source-backed:** nothing in the workbook. The engine currently
  treats `*_TRIGGERED` as terminal per day (one signal per (index, trading-date), no
  further re-triggering).
- **Exact unresolved question:** What is the life of a signal within a session?
- **Allowed answer choices (recorded):**
  - one signal per session (first trigger wins, no more)
  - signal invalidates when the exit rules fire (RULE-10) and may re-enter
  - CE can become PE intraday (side switch)
  - PE can become CE intraday (side switch)
  - unlimited re-triggers on fresh qualifying evaluations
  - other (see below)
- **Additional sub-questions:**
  - When does a signal become invalid (never / on exit / on reversal / at a time)?
  - Can another signal occur on the same day?
  - Can a CE signal become a PE signal, and vice versa?
  - Is only one signal permitted per session?
- **Required additional information if none apply:** define the full transition graph
  the state machine must follow over a session (which states can repeat, which
  invalidations exist).
- **Why it affects deterministic implementation:** the state machine is currently
  one-shot/idempotent (`TERMINAL_STATES` include `CE_TRIGGERED`/`PE_TRIGGERED`).
  A multi-signal lifecycle requires non-terminal fired states, event counters, and a
  different idempotence semantic — a structural change to
  `state_machine.py` regardless of the exact rules.
- **Example of resulting behavior:** under "one signal per session" the state machine
  parks at `PE_TRIGGERED` and ignores later crossings; under "CE can become PE", a
  later PE-qualifying evaluation must flip the recorded side. Each candidate changes
  the day's final record.

---

# Source-backed rules (already resolved — do not re-answer)

These are established by the workbook (formulas, labels, or the decoded cell map) and
are already implemented. They are listed for completeness and are **not** part of this
questionnaire:

| # | Rule | Source evidence |
|---|---|---|
| 1 | Reference candle = first 5-minute NIFTY candle, 09:15–09:20 IST | `H3` "Based Nifty 1st 5 min candle" + bar window |
| 2 | Documented underlying scope = NIFTY | `H3`; SENSEX/BANKNIFTY flagged `documented_underlying_only` |
| 3 | CE/PE premiums are the first-5m LTPs at the reference strikes | `S9`/`T9` (152 / 98) |
| 4 | CE intrinsic = spot − CE strike; PE intrinsic = PE strike − spot | `S5 = R4-R5`, `T5 = R6-R4` |
| 5 | combined = CE premium + PE premium | `L14 = L13+M13` |
| 6 | average = combined / 2 | `L15 = L14/2` |
| 7 | CE base = average + CE intrinsic | `L18 = L15+L16` |
| 8 | PE base = average + PE intrinsic | `L23 = L21+L15` |
| 9 | Levels = [base − 50, base, base + 50] (NIFTY 50-step) | `L17/L18/L19`, `L22/L23/L24` |
| 10 | IV gate value CE intrinsic > 20 | `S3` "value check for CE more that 20" |
| 11 | IV gate value PE intrinsic > 100 | `T3` "Value check for PE more that 100" |
| 12 | Focus-CE condition: PE LTP < average premium | `R13` + `R14 = L15` |
| 13 | Focus-PE condition: CE LTP < first-5m CE premium | `R17` + `R18 = L13` |

> Note: rows 10–11 pin the **values** used by the gates; row role (what the gates
> control) is RULE-08 and remains open. Rows 3 and 12–13 pin the **threshold anchors**;
> operator/timing semantics remain open (RULE-01/02).

---

# Implementation blockers

**Objective explanation — not a ranking, no scores.** Two distinct gates exist:

1. **Deterministic historical replay** requires every rule that *constructs the signal*
   (which strikes, which levels, which evaluation, when it fires) to be fully pinned.
   Missing semantics here mean the replay cannot be proven to reproduce what live would
   have produced — this is the `REPLAY LIMITATION` stated in the Phase-2 verification.
2. **Safe execution** requires every rule that *defines the trade and its completion*
   (entry, exits, expiry scope, lifecycle) to be signed off as well, because execution
   inherits all validation requirements plus an unambiguous exit contract.

| Rule | Required before strategy validation? | Required before execution? | Objective reason |
|---|---|---|---|
| RULE-01 Trigger operator | Yes | Yes | Defines when any signal fires; identical logic needed by live and replay |
| RULE-02 Trigger timing | Yes | Yes | Fixes the evaluation series (LTP tick / 1m / 5m close); 1-minute history does not exist yet, so this also decides replay feasibility |
| RULE-03 Trigger confirmation | Yes | Yes | Adds trigger state/counters; replay must reproduce confirmation identically |
| RULE-04 Post-cross validity | Yes | Yes | Bounds whether a fired trigger persists; changes the day's recorded signal |
| RULE-05 Reversal behavior | Yes | Yes | Adds reversal transitions (side switch); changes whipsaw-day replay |
| RULE-06 Simultaneous conditions | Yes | Yes | Priority function is required for determinism even before the owner answers |
| RULE-07 Neither-side condition | Yes | Yes | Fixes the no-qualification path and the day's terminal record |
| RULE-08 IV gate role | Yes | Yes | Turned from informational to control (or confirmed informational), the gate changes state flow on days like the golden row |
| RULE-09 Strike generality | Yes | Yes | Level/intrinsic/focus sets depend on the spot→(CE,PE) mapping per instrument/expiry |
| RULE-10 Exit rules | No (signal-only validation) — **Yes** if validation includes outcomes/P&L | Yes | Not needed to *generate* a signal, but required to evaluate outcomes, compute P&L, and exit positions |
| RULE-11 Expiry behavior | Yes | Yes | Defines which sessions are in scope for replay and for trading |
| RULE-12 Signal lifecycle | Yes | Yes | Multi-signal lifecycle changes the state machine structure and the per-day record |

**Which missing semantics prevent deterministic historical replay:** RULE-01/02/03/04/05/06/07
(the trigger semantics), RULE-08 (gating control point), RULE-09 (strike mapping per
historical day) and RULE-11 (session scope) and RULE-12 (per-day evaluation count).

**Which prevent safe execution:** all of the above **plus** RULE-10 (no exit/target/SL
contract means an entered position has no defined closed) — execution additionally
requires the full exit and lifecycle contract before any order pipeline may be
connected.

---

# CURRENT STATUS

**Intraday Sniper is currently a source-faithful deterministic reference/levels
system. Production trigger validation and execution remain blocked until
authoritative answers are supplied for the unresolved strategy semantics.**

No profitability, accuracy, or production-readiness claim is made or implied by this
document or by the current implementation.

---

*End of questionnaire — awaiting strategy-owner answers for RULE-01 … RULE-12.*