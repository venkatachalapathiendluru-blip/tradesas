# TRADEASSIST PRO — CAI LOOP / PROFESSIONAL UI CLARITY + LIVE AI SHADOW UX

- **Status**: `CAI_UI_REFINED_COMPLETE`
- **Date**: 2026-09-21
- **Scope**: UI/UX presentation layer only — certified CAI backend behaviour is untouched.
- **Git**: no commits, no pushes (out of scope for this prompt).

---

## 1. Executive Summary

The CAI Loop (Continuous AI Improvement) pages were power-user dumps of raw
backend enums with no work-flow structure.  This task rebuilt the presentation
layer around a single mental model — the **8-stage CAI LOOP** — with the Live AI
Shadow promoted to a first-class hero card, human-readable status labels, a
real lifecycle narrative on the finding detail page, and explicit empty /
operational states throughout.  No trading logic, no CAI evidence semantics,
no AI provider architecture, and no stored enums were modified.

## 2. Constraints Honoured (verified)

| Constraint | Where enforced |
|---|---|
| Do NOT modify deterministic trading algorithm / TradeDecision / RiskBoundary | Untouched — no code under `marketdata/` trading-engine modules edited |
| Do NOT modify broker execution / AutoTrade authority | Untouched |
| Do NOT modify CAI evidence semantics | `cai/evidence.py`, `analytics.py`, `validation.py`, `ai_service.py`, `ai_rules.py` logic untouched |
| Do NOT modify AI provider architecture | Only `engine_health()` re-read (already existed) and its display |
| No invented trading rules / thresholds / performance numbers | Every number rendered comes from a live queryset or `engine_health()` |
| No fabricated AI conclusions | Labels map real backend enums; no new textual "AI opinions" added |
| Do not delete / rewrite historical findings | Views only filter/read; no data mutation |
| Do not change backend enums | Human labels are **template filters** (`cai_ui.human_status`), raw codes kept as secondary labels |
| Advisory-only; no BUY/SELL/EXIT copy in CAI | All action labels are approval/rejection/validation wording |
| "READY" only when provider health says ready | Engine card maps `health.nvidia.available` → Ready, else Unavailable |

## 3. Current UI Audit (before)

- **Dashboard** — 5 metric cards, raw enum pills (`NEW`, `HUMAN_REVIEW`,
  `BACKTEST_IN_PROGRESS`), no Live AI Shadow, no flow structure, thin empty
  states, no provider-health surface.
- **Findings** — type-filter tabs only; status filter only reachable via raw
  URL; raw enum badges; table not overflow-safe on mobile.
- **Finding detail** — topic panels unordered; Evidence + AI report as giant
  raw `pprint`/`pre` blocks; decision buttons used machine statuses
  (`Approve → VALIDATED`).
- **Engine status** — functional but raw wording, no call-log empty state.
- **Nav** — `CAI Loop` single link under Execution; no submenu.
- **Live AI Shadow** — lived only in the War Room; not surfaced on CAI pages.

## 4. What Changed

### 4.1 Dashboard — 8-part CAI LOOP IA (`cai/templates/cai/dashboard.html`)
A clickable loop strip anchors the page to 8 numbered stages:

1. **Live AI Shadow** (hero card) — real `latest_observations()` feed
   (event type, provider flag, market context pills, evidence summary,
   reasoning, review action) + ADVISORY banner and shadow-only footer.
   Three explicit states: **live-with-observations**, **live-empty**
   ("scanner wakes on meaningful events during live hours"), and **off**
   (operator toggle).
2. **Today's Audit** — per-index run cards with real status/signals/W/L/E;
   per-index empty state.
3. **Needs Attention** — triage queue (NEW/RESEARCH/VALIDATING), severity
   colour + human status badges + dedicated empty state.
4. **Recent Findings** — time-ordered with full meta row; link to ledger.
5. **Patterns** — split panels: pattern discoveries vs recurring issues.
6. **Validation** — aggregate cards (Needs Review / Running · Baseline /
   Human Review / Validated) + recent validation-request rows.
7. **Improvements** — Open / In-Progress / Done action metrics + recent list.
8. **AI Engine** — NVIDIA NIM, Ollama, deterministic-rules readiness from
   `engine_health()` (real probes), with a link to the call log.

### 4.2 Shared stylesheet (`cai/static/cai/css/cai_ui.css`)
All four CAI templates now share one stylesheet: palette matches
`marketdata/css/design-system.css` (bg / s1 / blue / green / red / muted),
responsive grids (`auto-fit`), severity and status badge colour system,
lifecycle stepper, collapsible `details.tech`, health badges, and mobile
breakpoints (640px / 420px).  Responsive targets: 1920 / 1440 / 1366 / ~1024 /
~390 via fluid `minmax` grids and overflow-x wrappers.

### 4.3 Human-readable status labels (`cai/templatetags/cai_ui.py`)
Presentation-only filter `human_status` maps backend enums to friendly text
with raw code retained as a muted secondary label — backend values untouched:

```
PENDING                → Needs Review
BACKTEST_IN_PROGRESS   → Validation Running
BACKTEST_FAILED        → Validation Failed
BASELINE_COMPARISON    → Comparing Baseline
HUMAN_REVIEW           → Human Review
PAPER_VALIDATION       → Paper Validation
VALIDATED / REJECTED / BLOCKED → Validated / Rejected / Blocked
NEW/RESEARCH/VALIDATING/ENGINEERING_REVIEW/APPROVED/IMPLEMENTED/MONITORING/DISMISSED/CLOSED
```

### 4.4 Findings ledger (`cai/templates/cai/findings.html`)
- Added a **status-filter** row (deep-links `?status=…`, preserving type
  filter) in addition to the existing type filter.
- Human status badges + provider source flags.
- Table wrapped in `overflow-x-auto` (mobile-safe).
- Filtered-empty state with guidance.

### 4.5 Finding detail (`cai/templates/cai/finding_detail.html`)
Rebuilt as a numbered **lifecycle sequence**:

```
1. What happened → 2. AI analysis → 3. Research hypothesis
→ 4. Action items → 5. Validation (request + human decision)
→ Technical details (collapsible evidence bundle)
```

- Lifecycle stepper shows previous / current / next pipeline states.
- Raw evidence + AI report live inside `<details>` collapsibles (no giant
  dumps on the happy path).
- Human-decision panel labelled "Human decision required — the engine verdict
  above is advisory" with buttons `Approve → Validated`, `Paper validation`,
  `Rejected`, `Blocked`; the persisted enum stays visible as a secondary tag.
- Severity banner when a finding needs attention.

### 4.6 Engine status (`cai/templates/cai/engine_status.html`)
Readability: **Ready / Unavailable / Configured but unavailable / Not
configured** off `engine_health()` real probe results; call-log empty state.

### 4.7 Navigation (`marketdata/templates/marketdata/base_trading.html`)
`CAI Loop` now expands a submenu (Dashboard / Findings / AI Engine) reusing
the existing `toggleSubMenu` pattern; `Live AI Shadow` remains under the AI
Analyst group pointing at the War Room anchor.

## 5. Backend / View Changes

- `cai/views.py::dashboard` — added *read-only* context: live shadow feed +
  enabled flag, IST `today`, today's per-index runs, needs-attention findings,
  pattern vs recurring panels, recent validations, action ledger + stats, and
  `engine_health()`.  All existing context keys preserved.
- `cai/views.py::finding_detail` — added `lifecycle_before/after` derived by
  slicing `AIFinding.STATUS_FLOW` (no mutation).
- New template tags `cai/templatetags/cai_ui.py`, new static
  `cai/static/cai/css/cai_ui.css`.

## 6. Empty / Loading / Error States

| State | Surface |
|---|---|
| Live shadow off | hero card shows "Live AI Shadow is not enabled · operator toggle" |
| Live shadow on, no events | "scanner wakes on meaningful events during live hours" |
| No audit ever | per-index "No audit for today yet — scheduled Mon–Fri" |
| Nothing to triage | "Nothing needs attention" |
| No findings / filter miss | "No findings match — try clearing filters" |
| No validation requests | "create one above to prove or disprove the hypothesis" |
| No provider calls | "No AI calls yet — rules-only audits leave provider blank" |
| Provider down | engine card maps probe → Unavailable/Not configured (never fake Ready) |
| Audit FAILED | run card shows red badge + `error_msg` |

(Server-rendered pages: no client polling was added or needed.)

## 7. Accessibility Notes

- Severity is conveyed by colour **and** repeated verbatim text (`High`,
  `Critical`) in the same row, never colour alone.
- All status badges carry both human label and muted raw code.
- Buttons keep visible text (no icon-only links); anchors are readable links
  with underline affordances on hover.
- `details`/`summary` collapsibles for evidence are keyboard/AT friendly by
  default; mobile grids wrap rather than clip.

## 8. Verification

| Check | Result |
|---|---|
| `manage.py check` | ✅ 0 issues |
| `manage.py makemigrations --check --dry-run` | ✅ No changes detected |
| CAI pipeline / validation / foundation tests | ✅ 56 passed |
| Live AI Shadow tests | ✅ 22 passed |
| **New `tests/test_cai_ui.py`** (render + label mapping) | ✅ 11 passed |
| Broader battery (incl. warroom audit contracts, defect fixes, signal-log contract) | ✅ 147 passed |
| Manual render `/cai/dashboard/` via Django client (`HTTP_HOST=127.0.0.1:8002`) | ✅ 200, all 8 sections present |

**Playwright note:** no Playwright/browser E2E harness exists in this repo (and
none was installed).  Verification therefore uses Django's test client to
render every CAI page, assert each refined section/empty-state/label, and
exercise the status/type filter deep-links — the strongest available check in
this environment.

**Static note:** `collectstatic` was run once so the whitenoise manifest
storage satisfies `{% static %}` in tests (it had never been collected here).
This produced the generated `staticfiles/` output only.

## 9. Live AI Shadow Integration Recap (previously implemented)

- Source: `marketdata/live_ai_shadow.py` — advisory NVIDIA → Ollama → rules
  shadow layer; never trades, never touches SL/targets/TradeDecision.
- Post-market grading via `cai/analytics.py::evaluate_live_observations`
  (USEFUL / PARTIALLY_USEFUL / FALSE_ALERT / MISSED_EVENT /
  INSUFFICIENT_EVIDENCE) links the shadow into the CAI learning loop.
- War Room embed unchanged; this task added the prominent shadow surface on
  the CAI dashboard and the ADVISORY-only positioning.

## 10. Human Decision / Validation Flow (untouched, now clearer)

Backend transitions remain as certified (`PENDING → BACKTEST_IN_PROGRESS →
BASELINE_COMPARISON → HUMAN_REVIEW → VALIDATED/REJECTED/BLOCKED`).  The UI now
presents them as `Needs Review → Validation Running → Comparing Baseline →
Human Review → Validated/Rejected/Blocked`, always with the raw enum as a
secondary tag, and the decision panel explicitly frames the engine verdict as
advisory.

## 11. Out of Scope / Not Done

- No backend enum or model changes (no migrations).
- No trading/execution/AutoTrade changes.
- No fabricated counts, scam or AI conclusions.
- No historical finding edits/deletions.
- Nav "Live AI Shadow → War Room anchor" behaviour unchanged.

## 12. Files Changed

| File | Change |
|---|---|
| `cai/templates/cai/dashboard.html` | Rewritten — 8-part CAI LOOP IA + shadow hero |
| `cai/templates/cai/findings.html` | Status filter, human labels, mobile-safe table |
| `cai/templates/cai/finding_detail.html` | Lifecycle sequence + collapsible technicals |
| `cai/templates/cai/engine_status.html` | Readability + health/empty states |
| `cai/views.py` | Read-only dashboard context + lifecycle slices |
| `cai/templatetags/__init__.py` + `cai/templatetags/cai_ui.py` | New — presentation label filters |
| `cai/static/cai/css/cai_ui.css` | New — shared CAI stylesheet |
| `marketdata/templates/marketdata/base_trading.html` | CAI Loop submenu |
| `tests/test_cai_ui.py` | New — 11 UI render/label tests |

## 13. Risks / Notes

- The findings ledger caps at 200 rows (pre-existing); server-side pagination
  is a future enhancement, not part of this visual-refresh task.
- Status-filter deep links behave when combined with type filter (preserved
  via `?status=…&type=…`).
- If `LIVE_AI_SHADOW_ENABLED` is later enabled, the dashboard shadow hero
  auto-activates with no further code change.

## 14. Rollback

Pure presentation: revert the four `cai/templates/**` files, `cai/views.py`
delta, delete `cai/static/cai/`, `cai/templatetags/`, and `tests/test_cai_ui.py`,
and restore the CAI Loop nav block in `base_trading.html`.  No migration to
reverse.

## 15. Follow-ups (optional, non-blocking)

- Add `django.core.paginator` on the findings ledger.
- Wire E2E visual regressions when a browser runner is added to CI.
- Add a toggle surface (operator-only) for `LIVE_AI_SHADOW_ENABLED` in admin.

## 16. Conclusion

The CAI Loop now reads as a deliberate improvement **workflow**, not a dump of
enums: the Live AI Shadow is front and centre (advisory-only, honestly
stateful), every status speaks human language with the raw code still one tool
tip away, the finding detail walks a numbered lifecycle, and every emptiness
is explained.  The certified CAI backend is byte-for-byte untouched.

## 17. Final Status

`CAI_UI_REFINED_COMPLETE`