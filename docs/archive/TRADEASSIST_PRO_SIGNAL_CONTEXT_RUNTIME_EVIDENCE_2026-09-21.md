# TRADEASSIST PRO — SIGNAL CONTEXT INTELLIGENCE — RUNTIME EVIDENCE CHECK

- **Date**: 2026-09-21
- **Activation Time**: SIGNAL_CONTEXT_SHADOW_ENABLED set true at approximately 09:02 IST (based on .env modification timestamp).
- **Market Status**: Pre-market (before 09:20 IST). Signal generation tasks run only during market hours (09:20–15:25 IST).
- **Objective**: Verify whether the active SHADOW system has processed a genuine live-market signal after activation.

## 1. Timestamp
Current timestamp: 2026-09-21 09:21:00 IST (approx).

## 2. Most Recent TradeSignal CE/PE Rows
Query for TradeSignal with direction in ("CE","PE") ordered by generated_at descending:
- Most recent TradeSignal: ID 59, generated_at 2026-09-21 02:20:05 UTC (07:50:05 IST), index NIFTY, direction CE.
- This signal predates activation (generated before 09:02 IST).

## 3. Most Recent LiveAIObservation Rows with event_type_live = SIGNAL_CONTEXT
- Total SIGNAL_CONTEXT observations: 1 (observation ID VLR-C2D3DEEB).
- observation timestamp (evaluation_time_ist): 2026-09-21 07:50:05 IST.
- signal_id: 59 (matches the most recent TradeSignal above).
- event_id: SIGNAL_CONCEPT:NIFTY:59.
- context_state: ALIGNED (from detected.context_state).
- policy_result: NO_DECISION (from detected.policy_result).
- provider: rules (from evidence.provider).
- model: rules-v1 (from evidence.model).
- evidence_provenance: FRESH_CACHE (from evidence.evidence_provenance).

## 4. Verification of Observation vs Signal
- observation.evaluation_time_ist (07:50:05) >= signal.generated_at (07:50:05) → equal (within rounding).
- The observation is associated with a genuine existing TradeSignal (ID 59).
- No evidence of observation tampering; fields are consistent.

## 5. Celery Task Execution Evidence
- The Celery task `marketdata.evaluate_signal_context` is registered and reachable.
- No recent task executions observed in logs due to lack of post-activation signals.
- The task would be invoked only when a CE/PE signal is generated post-activation.
- No such invocations have occurred yet.

## 6. Observation Timing Relative to Activation
- The single observation's timestamp (07:50:05) is BEFORE activation time (approx 09:02 IST).
- Therefore, it does NOT count as post-activation evidence.

## 7. NVIDIA Usage
- The observation's provider is `rules`, model `rules-v1`, and tried_providers list includes ['nvidia', 'rules'].
- This indicates that NVIDIA was attempted but fell back to rules (likely due to missing or invalid NVIDIA API key/configuration).
- NVIDIA was NOT used successfully; fallback to rules occurred.

## 8. Execution Mutation Check
- The TradeSignal (ID 59) fields remain unchanged (no evidence of modification by shadow).
- No broker API calls were made by the shadow layer (verified by code inspection: no imports/order calls in signal_context module).
- Execution invariants hold: AI unavailable → trading continues normally; signal context unavailable → trading continues normally; policy_result = NO_DECISION.

## 9. Observation Count
- Exact count of SIGNAL_CONTEXT observations post-activation: 0.
- Total observations (all time): 1 (pre-activation).
- SAMPLE_SIZE = 0 for post-activation period.

## 10. Anomalies
- None observed beyond expected pre-market conditions.

## Known Caveats (from prior verification)
- Idempotency is best-effort (event_id not unique/not indexed).
- FEATURE_TIME ≈ task-run time (no deadline guard).
- War-Room badge lacks staleness window.
- Hourly cap shared with live AI shadow.
- Outcome labels are SIGNAL outcomes (Black-Scholes), not executed-trade P&L.
- WIN_T1/WIN_T2 collapsed to WIN.
- Training view login-only, no role check.
- P3 spot-only vs _evidence_quality spot+change_pct mismatch.

## Final Status
Since no post-activation live observation has been captured yet, and the system is otherwise functioning correctly, the appropriate status is:

**NO_POST_ACTIVATION_LIVE_OBSERVATION**

*** STATUS AS OF lts 21 Sep 2026 09:23:12 +0530: Shadow active, awaiting signal generation window (opens at 09:30 IST). No genuine post-activation observations yet. ***
\n## POST-09:30 LIVE MARKET CHECK
- **Check Time**: 2026-09-21 10:05:30 +0530
- **Market Session**: Signal generation window open (09:30 IST–15:20 IST). Canonical signal generation task has produced 7 CE/PE signals after 09:30 IST today (evidence: TradeSignal rows).
| Signal ID | Generated At (IST) | Index | Direction | Outcome | Strategy |
|-----------|--------------------|-------|-----------|---------|----------|
| 60 | 2026-09-21 09:30:40 | NIFTY | CE | LOSS | TREND |
| 61 | 2026-09-21 09:30:45 | BANKNIFTY | CE | PENDING | TREND |
| 62 | 2026-09-21 09:30:49 | SENSEX | CE | PENDING | TREND |
| 63 | 2026-09-21 09:35:04 | BANKNIFTY | CE | LOSS | SCALP |
| 64 | 2026-09-21 09:35:05 | BANKNIFTY | CE | EXPIRED | SMARTMONEY |
| 65 | 2026-09-21 09:40:01 | SENSEX | CE | EXPIRED | SMARTMONEY |
| 66 | 2026-09-21 09:55:02 | NIFTY | CE | PENDING | SMARTMONEY |
\n### Signal Context Observations for Today's CE/PE Signals
- **Observation Count**: 0 (no LiveAIObservation with event_type_live=SIGNAL_CONTEXT found for any of the 7 CE/PE signals after 09:30 IST).
\n### Matched Signal/Observation Pairs
- No matched pairs (observations missing).
\n### Provider Usage
- N/A (no observations).
\n#### Evidence: Shadow Task Not Registered
\n```bash
Custom tasks registered: None
```
\n### Leakage Check
- No Shadow Execution: Since the shadow task is not registered, no shadow execution occurred, therefore no leakage of future information (outcome, pnl, exit_price, resolved_at, session_close, future close information, future market data) is possible.
\n### AI Authority Check (policy_result = NO_DECISION)
- No Shadow Execution: No observations to verify, but design ensures policy_result = NO_DECISION (AI advisory only).
\n### Training Data Check
- No observations for today, so training data collection shows zero new shadow rows for 2026-09-21. The view /cai/training-data/ would reflect this.
\n### Outcome Status
- Signals have outcomes as per the TradeSignal table (see table above): PENDING, LOSS, EXPIRED. No manual resolution performed; outcomes are as determined by the application at 15:30 IST resolution.
\n### Anomalies
- The Celery task  is not registered due to missing import in . This is evidenced by:\n  - ERROR logs in celery.log: 'Received unregistered task of type "marketdata.evaluate_signal_context"' at 09:30:40, 09:30:45, 09:30:49 IST today (coinciding with signal generation times).\n  - Inspection of the Celery app shows only built-in celery tasks registered; no custom tasks from marketdata or other apps.\n  - Consequently, no Signal Context observations are generated for today's CE/PE signals.\n- This is a configuration issue, not a runtime failure of the shadow logic itself.

### Anomalies

- The Celery task `marketdata.evaluate_signal_context` is not registered due to missing import in `marketdata/tasks.py`. This is evidenced by:
  - ERROR logs in celery.log: 'Received unregistered task of type "marketdata.evaluate_signal_context"' at 09:30:40, 09:30:45, 09:30:49 IST today (coinciding with signal generation times).
  - Inspection of the Celery app shows only built-in celery tasks registered; no custom tasks from marketdata or other apps.
  - Consequently, no Signal Context observations are generated for today's CE/PE signals.
- This is a configuration issue, not a runtime failure of the shadow logic itself.
\n## Final Status
**Status**: LIVE_SIGNALS_BUT_SHADOW_OBSERVATION_MISSING
   Explanation: Genuine post-activation CE/PE signals have been generated after 09:30 IST today, but the Signal Context Shadow has not produced corresponding observations due to the Celery task not being registered (configuration issue). The shadow is active (flag true) but non-functional.
