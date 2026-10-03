# T1 BROKER EXIT INVESTIGATION

**Date:** 2026-09-09 · **Mode:** investigation only — no production code modified
**Scope:** T1 partial-exit execution integrity for live AutoTrade positions
**Verification state at start:** pytest 844 + 4 known DTE · Django autotrade 44 · check clean · migrations clean · zero broker calls

---

## 1. EXECUTIVE CONCLUSION

**FINAL VERDICT: PROVEN BUG (critical execution-integrity finding)**

When a **live** AutoTrade reaches T1 (`LTP >= t1_price`), the system does **NOT send any broker SELL** for the T1 half. The T1 block in `autotrade/tasks.py:1132-1154` performs **database bookkeeping only** (`half_exited = True`, trailing SL → cost, P&L credited for `floor(Q/2)`, notes appended). No `place_market_sell`, no `execute_live_market_exit`, no SL-leg sell is invoked.

This was **proven empirically** with a throwaway pytest harness (created, run, deleted — no production impact):

```
T1 HIT on LIVE Q=100   → BROKER_CALLS: []            (no sell, no SL cancel)
                         half_exited=True trailing_sl=105.00 pnl=1750  status=OPEN

T2 AFTER T1 (LTP=162)  → SELL_QTYS: [50]             (sells only the remaining half)
                         status=CLOSED  pnl=3100     (DB closed, broker still holds 50)
```

Consequences:

1. **The broker keeps the full Q** after T1. The position is *never* partially sold.
2. Every subsequent exit **sells only the remaining half** (`max(Q - floor(Q/2), 1)`), so after the DB marks the trade `CLOSED` the **broker still holds Q/2** — a naked long the platform believes is flat.
3. The passive broker SL is **reduced to Q/2** (P0-3 `remaining_open_qty`) via `protect_sl_orders` promotion, *after* T1 — so the real full-Q position is **under-protected by Q/2** the moment the SL promotion lands.
4. For **fast-path** (FastExecEngine) trades, a broker **target bracket of full Q is left standing** at T1; if T2 is reached the broker sells Q *and* the software exits Q/2 → **net-short Q/2 double-sell** risk.
5. For **NRML** positions the residual Q/2 **carries overnight** with no broker stop and, if the trade is DB-CLOSED, no reconciler coverage (reconciler only inspects DB-`OPEN` trades, and parses only MIS product rows).

**Core question (Part 2): answer B.** *No broker SELL occurs; only DB `half_exited=True`.* The brokers (Upstox/Kite/Dhan adapters) receive no T1 exit order from any path.

---

## 2. EXACT T1 RUNTIME PATH

```
monitor_positions (Celery, every 60s)            autotrade/tasks.py:914
  └─ AutoTrade.objects.filter(status="OPEN")      tasks.py:939
       └─ _check_trade(trade)                     tasks.py:946 → 1057
            ├─ ltp = _ltp_for_trade(trade)        tasks.py:1058 (broker LTP → fail-closed quote/cache)
            ├─ t1 = float(trade.t1_price or tgt)  tasks.py:1075
            └─ if not half_exited and ltp >= t1:  tasks.py:1133
                 half_qty = trade.quantity // 2   tasks.py:1134
                 trade.half_exited = True         tasks.py:1136
                 trade.trailing_sl_price = entry × 1.05   tasks.py:1138
                 trade.pnl += (ltp - entry) × half_qty    tasks.py:1140
                 trade.notes += "| T1 HIT ... booked {half_qty} lots ..." tasks.py:1141
                 trade.save(update_fields=[...])  tasks.py:1145
                 logger.info(...)                 tasks.py:1148
                 → update_trailing_sl(trade, ltp) tasks.py:1165 (early-returns below trail activation)
                 → return
```

**There is no broker call in this block.** No `_execute_live_market_exit` (which is the only function that performs a broker market SELL, `tasks.py:1225-1261`).

---

## 3. LEGACY PATH (Celery `execute_auto_trade`)

- Entry: live BUY (`place_market_buy`, tasks.py:679) + SL-Limit SELL full-Q (`place_sl_sell`, tasks.py:735). **No target bracket.**
- Lifecycle: `monitor_positions` → `_check_trade` (the T1 block above).
- **T1 broker SELL: NO.** Same DB-only block.
- After T1, exits that DO reach the broker:
  - T2 (`ltp >= tgt`, tasks.py:1157/1171): `_exit_trade_for_target` → `_execute_live_market_exit` → sells **Q/2** (remaining), closes DB. Residual **Q/2** open at broker.
  - Trail SL breach (tasks.py:1201-1211): `_execute_live_market_exit` sells **Q/2**.
  - NRML software SL (tasks.py:1183-1200): sells **Q/2**.
  - EOD (`eod_close_all`, tasks.py:1591-1599): cancels SL, **DB-only close**, no market sell — relies on broker MIS auto-square for the actual flatten; **NRML is skipped** (carries, only force-closed on expiry day) so a half-exited NRML carries Q/2 (its "remaining") while the broker holds Q with a Q/2 stop → **Q/2 unprotected overnight**.

---

## 4. FAST PATH (FastExecEngine / `POST /api/v2/autotrade/execute`)

- Entry bracket (`_upstox_broker_flow`, `autotrade/services/fast_orders.py:762-804`): margin → LIMIT BUY Q → **SL sell Q (trigger=sl) + target sell Q (at target)** placed simultaneously. Target order id is stored **only in `notes`** (fast_orders.py:723-726) — there is no `target_order_id` column on `AutoTrade`.
- Lifecycle: same `monitor_positions` → `_check_trade`.
- **T1 broker SELL: NO** (same DB-only T1 block, no exception).
- **Additional fast-path hazard:** the standing **target sell bracket (qty = FULL Q)** still exists after T1. If price reaches target:
  1. Broker target bracket sells **Q**;
  2. Software `_check_trade` also sees `ltp >= tgt` and `_execute_live_market_exit` sells **Q/2**;
  3. Combined = **1.5 × Q sold against a Q position → net short Q/2** (double-sell). The SL cancel in `_execute_live_market_exit` does not cancel the target bracket.

---

## 5. COPYTRADE PATH

`copytrade/tasks.py:270-389` is a **whole-position exit**, not a T1-half partial:
- Sells the **full** copy quantity via `adapter.place_market_sell` (task line 290) with idempotency key + ACCEPTED state;
- Confirms fill (`_confirm_live_copytrade_exit`, line 311) via `verify_fill`, records `exit_fill_qty_actual`/`exit_fill_price_actual`, handles PARTIAL/REJECTED/UNKNOWN;
- T1 is relevant only as a *leader outcome* (`outcome="WIN_T1"` → close the copied position), never as a half-booking.
- **T1 broker SELL: NOT APPLICABLE** (no T1-half concept). CopyTrade has the only *real* broker exit-with-fill-tracking loop in the codebase; outside scope but it works because it does sell the whole position.

---

## 6. ALL EXECUTION PATH CLASSIFICATION

| # | Path | T1 broker SELL | Notes |
|---|---|---|---|
| 1 | Legacy Celery (`execute_auto_trade` → `_check_trade`) | **NO** | DB-only T1; subsequent exits sell only remaining Q/2; residual Q/2 MIS-squares at EOD or carries NRML |
| 2 | FastExecEngine (route + `_check_trade`) | **NO** | Plus standing Q target bracket → T2 double-sell (net short Q/2) risk |
| 3 | Manual exit (`views.manual_exit`, `api_views.close_trade`) | **NO** | Full close path; if `half_exited` → sells Q/2 but books P&L on full Q (inconsistent) |
| 4 | War Room / cockpit close | **NO** | Same manual sum path (`api_views.py:96-123`) |
| 5 | CopyTrade | **N/A** | Whole-position real exit + fill confirmation; no T1 half |
| 6 | Strategy/algo runners (`strategy/plugins/*`) | **N/A** | `get_exit_rules()` returns advisory dicts only; consumed by `futures_runner` (futures, not AutoTrade); options funnel through paths 1–4 |
| 7 | Trailing/SL-promotion (`sl_protector`, `trailing_sl`) | **NO** | `promote_trailing_sl_on_broker` recreates the SL order (sell-limit at stop), it does not sell the T1 half |

---

## 7. BROKER SELL PROOF

- **Static:** the only live-T1 branch in the whole system is `tasks.py:1133`. Its body contains zero broker calls (verified by reading lines 1132-1154 and by repo-wide grep for `place_market_sell`/`execute_live_market_exit` callers — none reachable from that block).
- **Empirical (throwaway harness, run 2026-09-09, deleted afterwards):** a LIVE trade Q=100, `t1_price=135`, broker adapter replaced with a recorder → `_check_trade` → `BROKER_CALLS: []`. Then a follow-up scenario LTP=162 → only `[50]` sold. No real broker/API touch at any point.

---

## 8. ORDER QUANTITY

- **The (nonexistent) T1 sell's intended quantity:** `half_qty = trade.quantity // 2` (floor, tasks.py:1134). E.g. NIFTY 2 lots = 130 → 65; 1 lot = 65 → **32** (floor), remaining 33.
- The **only** sell quantity ever sent for a half-exited trade is in `_execute_live_market_exit` (tasks.py:1245-1247):
  `qty = trade.quantity` normally; `qty = max(trade.quantity - (trade.quantity // 2), 1)` if `half_exited` (i.e., sells ceil(Q/2) = remaining).
- **Conclusion:** quantity logic used for exits is `remaining quantity` (via `quantity - floor(Q/2)`), never `actual broker fill` (AutoTrade has no exit-fill fields; `fill_qty_actual` exists for the *entry* only). The T1 half is **never sold**, so "booked 32 lots" in the notes is a **fixture**.

---

## 9. FILL CONFIRMATION / ORDER STATE

- **T1:** no order exists, so there is no ACCEPTED→FILLED transition, no verification, no timeout, nothing to confirm. `half_exited=True` is written **immediately on price observation**, before (and, in fact, without) any broker event.
- **Contrast — entry side is correct:** `execution_state` ACCEPTED→FILLED and `fill_verified`/`fill_price_actual`/`fill_qty_actual` guard entry (`verify_pending_fills`, `execution_tasks.py:44-163`).
- **Contrast — CopyTrade exit is correct:** `exit_execution_state` ACCEPTED→FILLED/PARTIALLY_FILLED with broker `exit_fill_qty_actual`.
- **AutoTrade exit side has none of this.** A T1-triggered DB close after a later exit books P&L from observed LTP, not from any broker fill of the half.

---

## 10. SL INTERACTION SEQUENCE

Order of operations:

```
T1 trigger (LTP ≥ t1)
  → DB: half_exited=True, trailing_sl=entry×1.05      [NO broker activity]
  → update_trailing_sl: early-return (needs LTP ≥ entry×1.5)  [no broker change]
  → (≤ ~2 min later) protect_sl_orders → protect_trade
      → promote_trailing_sl_on_broker → recreate_sl_order
          → cancels old SL (qty=Q) and places NEW SL (qty = remaining_open_qty = Q/2)
```

**The broker SL is reduced from Q to Q/2 *after* T1 is flagged but *without any actual T1 sell having occurred*.** Because no half-sell exists, this **under-protects the true full-Q position by Q/2**. Between the DB flag and the SL recreation window (up to ~2 min), the original full-Q SL still covers Q; after recreation, Q/2 is covered and Q/2 is naked. P0-3 made the SL quantity consistent with the (incorrect) DB model; the correct fix must make the broker position itself consistent (actually sell the half).

---

## 11. FAILURE SCENARIOS (code/tests only)

| # | Scenario | Broker position | DB state | SL qty | P&L | Recovery |
|---|---|---|---|---|---|---|
| 1 | "T1 sell fully succeeds" | **Does not exist** — no T1 sell is submitted | `half_exited=True` | promoted to Q/2 | T1 profit booked in `pnl` | none (nothing to do) |
| 2 | "T1 sell rejected" | N/A — never submitted | **falsely** `half_exited=True` | reduced to Q/2 while broker holds Q | overstated (full-Q reality vs half-held model) | no recovery path for a false partial |
| 3 | "T1 sell times out" | N/A | N/A | N/A | N/A | N/A (no order) |
| 4 | "T1 sell partially fills" | N/A | N/A | N/A | N/A (no order) |
| 5 | "T1 sell ambiguous response" | N/A | N/A | N/A | N/A |
| 6 | DB failure after T1 acceptance | N/A | N/A | N/A | N/A |
| 7 | Worker restart after T1 submission | N/A | N/A | N/A | N/A (nothing to resubmit) |
| 8 | Duplicate T1 evaluation | — | second pass guarded by `not trade.half_exited` (no double-credit in DB) | — | — | `half_exited` prevents re-booking, but duplicate **software exits** on T2/trail remain possible (no exit idempotency on AutoTrade) |

**Highest-impact real failure modes (not the synthetic ones above, which cannot occur because there is no T1 order):**

- **After any post-T1 software close:** DB `CLOSED`, broker still **Q/2 long**. MIS → auto-squared at 3:20 by broker (realized P&L independent of DB). **NRML → carries overnight** with no stop and no reconciler (reconciler reads DB-`OPEN` only; `_parse_broker_positions` skips NRML product).
- **Fast-path T2 double-sell:** standing full-Q target bracket + software Q/2 exit → net **short Q/2**.
- **Early SL recreation window:** original Q SL → Q/2 SL promotion before any half-sell → Q/2 naked in the interim.

---

## 12. EXISTING T1 TESTS

| Test | Location | Proves |
|---|---|---|
| `test_half_exit_sets_flag` | `tests/test_paper_trade_flow.py:205` | `half_exited=True` persists (DB flag only) — **NOT a broker sell** |
| `SlQuantityAfterT1Tests` (P0-3) | `autotrade/tests.py:741-808` | SL recreation quantity after T1 (`remaining_open_qty`) — **passive SL, not a sell** |
| `test_execution_guard.py:623-624` | `tests/test_execution_guard.py` | SL-verification fixtures carry `half_exited=True` |
| CopyTrade exit tests | `tests/test_copytrade_live_exit_safety.py` | Whole-position exit (not T1-half) |

**Nothing anywhere proves a T1 broker SELL occurs, its quantity, ACCEPTED≠FILLED, partial/reject/timeout, or SL-after-confirmed-T1.** The harness that proved "no sell" was throwaway and has been deleted.

**Missing tests (needed after a fix, per Part 9):**
1. LIVE trade, T1 reached → assert exactly one broker SELL for `floor(Q/2)` is submitted.
2. Assert sell uses the *actual remaining* quantity (`Q - sold`) with odd Q.
3. Assert ACCEPTED ≠ FILLED — exit not booked until broker confirms.
4. Partial fill of the T1 sell → remainder handling + idempotency.
5. T1 sell rejected / timeout / ambiguous → `half_exited` stays **False**, SL unchanged (no under-protection), result reconcileable.
6. Duplicate T1 evaluation → no second sell, no double P&L credit.
7. SL quantity after **confirmed** T1 fill = remaining (already partially covered by P0-3 tests, but they must become conditional on confirmed fill).
8. Recovery after ambiguous T1 sell → reconciler path.

---

## 13. FINANCIAL IMPACT

**Classification: P0 — CRITICAL execution-integrity bug.**

- The platform **reports positions flat/closed while the broker holds a real long option for Q/2** at every post-T1 close (legacy T2, trail-SL, manual). This residual is:
  - a **naked-long** with no stop after the software close;
  - **invisible** to the position reconciler (DB-`OPEN` only, MIS-only parse);
  - **carried overnight for NRML** and, for MIS, only saved by the 3:20 exchange square-off.
- The T1 "profit" booked in `trade.pnl` is **not broker-realized** — the T1 half was never sold, so part of it is later realized (or reversed) on the residual's actual square/sell.
- Fast-path T2 interactions can **short the user Q/2** (double-sell) — a fresh directional exposure of the opposite sign.
- Manual closes after T1 also book P&L on the **full Q** while selling **Q/2** (double accounting, `api_views.py:114` vs `_execute_live_market_exit` qty).

---

## 14. RECOMMENDED NEXT IMPLEMENTATION TASK

Do **not** fix during this investigation. When approved, the minimal correct fix (separate task) must:

1. **Add a real T1 broker SELL** in the T1 branch of `_check_trade` (live, non-NRML-safe) for `floor(Q/2)` via `_execute_live_market_exit`-style call, *before* setting `half_exited=True`.
2. **Gate `half_exited=True` on the sell outcome** (ACCEPTED→FILLED confirmation): rejected/timeout/ambiguous/partial → do **not** flag half-exited, do **not** shrink the SL, leave the position fully protected; book P&L only on confirmed fills.
3. **Track exit orders/fills on `AutoTrade`** (add `exit_order_id`/`exit_execution_state`/`exit_fill_qty_actual`/`exit_fill_price_actual` — same pattern as `CopiedTrade` Phase 4A).
4. **Cancel/reduce the fast-path target bracket at T1** (currently full-Q and untracked) to avoid the T2 double-sell.
5. **Fix manual close P&L** when `half_exited` (use remaining qty, consistent with `_close_trade`).
6. **Extend the reconciler** to detect DB-`CLOSED`/killed trades that still have broker qty > 0 (incl. NRML) and alert/square.
7. Reuse the P0-3 `remaining_open_qty` as the SL quantity but **only after a confirmed** T1 fill.

This is intentionally scoped *after* decision; the fix task should start with item 1 + a proof test.

---

## 15. EXACT FILES / FUNCTIONS / LINES INVOLVED

| File | Symbol | Lines |
|---|---|---|
| `autotrade/tasks.py` | `_check_trade` T1 branch (DB-only) | 1132-1154 |
| `autotrade/tasks.py` | `_execute_live_market_exit` (the only live market-sell) — sells remaining only when `half_exited` | 1225-1261 |
| `autotrade/tasks.py` | `_exit_trade_for_target` | 1214-1222 |
| `autotrade/tasks.py` | `_close_trade` (half P&L model) | 1264-1326 |
| `autotrade/tasks.py` | `eod_close_all` (cancel SL + DB close, no sell; NRML carries) | 1551-1633 |
| `autotrade/tasks.py` | `_close_trade_market` (drawdown) | 1015-1037 |
| `autotrade/services/fast_orders.py` | `_upstox_broker_flow` (BUY + SL-Q + target-Q bracket; target untracked) | 762-804 |
| `autotrade/services/sl_protector.py` | `recreate_sl_order` (qty → `remaining_open_qty`; P0-3) | 114-191 |
| `autotrade/services/sl_protector.py` | `promote_trailing_sl_on_broker` (SL-to-cost after T1) | 197-220 |
| `autotrade/services/sl_protector.py` | `protect_trade` (T1 promotion branch) | 244-266 |
| `autotrade/services/trailing_sl.py` | `update_trailing_sl` / `_promote_on_broker` | 29-118 / 121-144 |
| `autotrade/models.py` | `half_exited`, `trailing_sl_price`, `remaining_open_qty` | 346, 410-424 |
| `autotrade/api_views.py` | `_close_trade_locally` (books full-Q P&L) | 96-123 |
| `autotrade/views.py` | `manual_exit` | 649-684 |
| `autotrade/services/position_reconciler.py` | `_parse_broker_positions` (MIS-only), `reconcile_user` (DB-OPEN only) | 43-67, 77-120 |
| `copytrade/tasks.py` | whole-position exit + fill confirmation (reference implementation) | 270-389 |
| `tests/test_paper_trade_flow.py` | `test_half_exit_sets_flag` (flag-only "T1 test") | 205-213 |

---

## 16. VERIFICATION & CONFIRMATIONS

**ZERO production files were modified.** Investigation artefacts:
- Created temporary throwaway proof harness `tests/test_t1_proof_harness.py` · run once · **deleted**. It used only the pytest throwaway DB and a recording fake broker (no real broker/API/network).
- No `git add`, no commit, no stage. Working tree unchanged by this investigation (`git status` shows the same WIP as before, minus the deleted throwaway file).

**Recommended safe verification status (unchanged):** `pytest tests/` 844 passed + 4 known DTE failures · `manage.py test autotrade` 44 passed · `manage.py check` clean · `makemigrations --check` clean.

**Nothing staged. Nothing committed. STOP after investigation.**

---

### FINAL VERDICT

> **PROVEN BUG** — For LIVE AutoTrade, the T1 partial exit performs **no broker SELL** (answer B). The half is only "booked" in the DB; the broker keeps the full quantity, all subsequent exits sell only the remaining half, leaving a real long position at the broker that the platform reports as flat/closed — under-protected by a prematurely-reduced SL (P0-3 quantity model now references a position that was never de-risked), carried overnight for NRML, invisible to reconciliation, and at risk of a short-capable double-sell on the fast path.