"""
cai.learning — the automated, idempotent algorithm-improvement loop.

    closed trades → episodes → patterns → lessons → candidates
        → historical validation (counterfactual replay) → SHADOW → MONITORING

Everything here reuses the authoritative engines (``cai.episode``,
``cai.patterns``, ``cai.candidates``, ``cai.replay``, ``cai.validation``).

Persistence (no new model): one ``AIFinding`` per index is the learning ledger
(``title="[learning-ledger] <INDEX>"``, status MONITORING); each candidate is an
``ActionItem`` on it whose ``proposal["candidate"]`` holds the record.

Lifecycle::

    DISCOVERED → FILTER_VALIDATING → VALIDATED | REJECTED | INCONCLUSIVE   (filters)
    DISCOVERED → VALIDATING → INCONCLUSIVE (NOT_REPLAYABLE)            (research)
    VALIDATED → SHADOW → MONITORING        (automatic; shadow never trades)
    SHADOW/MONITORING → SHADOW_STOPPED     (controlled operation)

Walk-forward: a candidate is frozen at discovery (``discovery.cutoff_session``).
Window A (≤ cutoff) defined it; filter validation uses only window B (sessions
after the cutoff, re-evaluated as sessions arrive); shadow monitoring uses only
window C (sessions after shadow started).  REJECTED / INCONCLUSIVE filters are
re-validated when window B gains sessions.

Promotion: the repository's only promotion path is the human-gated validation
bridge (``cai.validation``: "a backtest that improves metrics NEVER makes the
request VALIDATED").  There is no deterministic auto-promotion contract, so
this loop never promotes; ``request_promotion`` routes a candidate with a
canonical knob equivalent into that existing bridge, and every other candidate
reports ``PROMOTION_POLICY_NOT_DEFINED``.

Idempotent and restart-safe: the cycle recomputes from immutable history; a
candidate is keyed by its deterministic ``candidate_id``; a row is written only
when its canonical JSON changed; transitions are appended only on change.
"""
from __future__ import annotations

import datetime
import json
import logging

from django.db import transaction

from cai import candidates as cand_engine
from cai import replay as replay_engine

logger = logging.getLogger(__name__)

INDEXES = ("NIFTY", "SENSEX", "BANKNIFTY")
LEDGER_TITLE = "[learning-ledger] {index}"
DEFAULT_WINDOW_DAYS = 90  # existing discover_patterns / CAI_VALIDATION_WINDOW_DAYS default

ACTIVE = ("SHADOW", "MONITORING")
TERMINAL_VALIDATION = ("REJECTED", "INCONCLUSIVE")
ITEM_STATUS = {
    "DISCOVERED": "OPEN", "VALIDATING": "OPEN", "FILTER_VALIDATING": "OPEN", "VALIDATED": "OPEN",
    "SHADOW": "IN_PROGRESS", "MONITORING": "IN_PROGRESS",
    "REJECTED": "DONE", "INCONCLUSIVE": "DONE", "SHADOW_STOPPED": "CANCELLED",
}
PROMOTION_NOT_DEFINED = {
    "status": "PROMOTION_POLICY_NOT_DEFINED",
    "detail": (
        "No deterministic promotion contract exists. The only promotion path is the "
        "existing human-gated validation bridge; strategy settings are never changed here."
    ),
}


def _canon(obj):
    return json.dumps(obj, sort_keys=True, default=str)


def _window_days():
    from django.conf import settings

    return int(getattr(settings, "CAI_VALIDATION_WINDOW_DAYS", DEFAULT_WINDOW_DAYS))


def get_ledger(index, create=True):
    from cai.models import AIFinding
    from cai.patterns import NO_CONFIDENCE_BASIS

    title = LEDGER_TITLE.format(index=index)
    ledger = AIFinding.objects.filter(finding_type="PATTERN_DISCOVERY", title=title,
                                      index=index).first()
    if ledger or not create:
        return ledger
    return AIFinding.objects.create(
        finding_type="PATTERN_DISCOVERY", severity="INFO", status="MONITORING",
        title=title, index=index, provider="rules", model="cai-learning", confidence=0,
        summary=(f"Automated learning ledger for {index}: recurring patterns, lessons and "
                 "candidate corrections. Research evidence only. No confidence score is "
                 "stated: counts are not probabilities."),
        evidence={"learning_state": {}, "confidence_basis": NO_CONFIDENCE_BASIS},
    )


def _transition(record, to, cycle_end, reason=""):
    frm = record.get("status")
    if frm == to:
        return
    record["status"] = to
    record.setdefault("history", []).append(
        {"cycle_end": str(cycle_end), "from": frm, "to": to, "reason": reason})


def _save_item(item, record, ledger):
    from cai.models import ActionItem

    status = record["status"]
    verdict = (record.get("validation") or {}).get("verdict") or ""
    fields = dict(
        title=f"{record['candidate_id']} · {record['correction_type']}"[:200],
        action_type="BACKTEST" if record.get("replayable") else "RESEARCH",
        status=ITEM_STATUS.get(status, "OPEN"),
        verdict=verdict if verdict in ("VALIDATED", "REJECTED", "INCONCLUSIVE") else "",
        hypothesis=record.get("source_lesson") or "",
        result_summary=_summary_line(record),
        requires_human=False,
        proposal={"candidate": record},
    )
    if item is None:
        return ActionItem.objects.create(finding=ledger, **fields), True
    current = {k: getattr(item, k) for k in fields}
    if _canon(current) == _canon(fields):
        return item, False
    for k, v in fields.items():
        setattr(item, k, v)
    item.save()
    return item, True


def _summary_line(record):
    parts = [record["status"]]
    val = record.get("validation") or {}
    if val.get("verdict"):
        parts.append(f"validation {val['verdict']}")
    mon = record.get("monitoring") or {}
    if mon.get("verdict"):
        parts.append(f"monitoring {mon['verdict']} ({mon.get('forward_episodes', 0)} fwd)")
    return " · ".join(parts)


def load_candidates(index):
    """{candidate_id: ActionItem} for the index ledger (one query)."""
    ledger = get_ledger(index, create=False)
    if ledger is None:
        return None, {}
    items = {}
    for item in ledger.action_items.all().order_by("id"):
        rec = (item.proposal or {}).get("candidate")
        if isinstance(rec, dict) and rec.get("candidate_id"):
            items[rec["candidate_id"]] = item
    return ledger, items


def _pattern_summary(p):
    keys = ("pattern_id", "pattern_type", "title", "recurring", "episode_count",
            "episode_population", "evaluable_episode_count", "unknown_count", "causal_status",
            "causality", "evidence_kind", "evidence_quality", "stale_episode_count",
            "synthetic_episode_count", "lesson", "first_seen", "last_seen",
            "supporting_episode_refs", "supporting_episode_refs_truncated",
            "loss_count", "direction_win_loss_count", "win_count", "unknown_outcome_count")
    return {k: p.get(k) for k in keys}


def _needs_validation(record, loaded):
    """Deterministic trigger.  Filters are re-evaluated walk-forward whenever the
    post-discovery window gains sessions; other candidates are validated once."""
    status = record.get("status")
    if record.get("validation_mode") == replay_engine.MODE_FILTER:
        if status not in ("DISCOVERED", "FILTER_VALIDATING") + TERMINAL_VALIDATION:
            return False
        cutoff = (record.get("discovery") or {}).get("cutoff_session")
        digest = replay_engine.validation_refs_digest(
            loaded["population"], loaded["session_dates"], cutoff)
        return (status in ("DISCOVERED", "FILTER_VALIDATING")
                or (record.get("validation") or {}).get("validation_refs_digest") != digest)
    return status in ("DISCOVERED", "VALIDATING")


def _validate(record, loaded, cycle_end):
    filt = record.get("validation_mode") == replay_engine.MODE_FILTER
    _transition(record, "FILTER_VALIDATING" if filt else "VALIDATING", cycle_end,
                "walk-forward filter validation" if filt else "validation scheduled")
    result = replay_engine.validate_candidate(record, loaded["population"], loaded["session_dates"])
    result["evidence_digest"] = record["evidence_digest"]
    result["window"] = {"start": str(loaded["start"]), "end": str(loaded["end"])}
    record["validation"] = result
    _transition(record, result["verdict"], cycle_end, result.get("reason") or "validation complete")
    if result["verdict"] == "VALIDATED":
        record["shadow"] = {"started_session": str(cycle_end), "active": True}
        _transition(record, "SHADOW", cycle_end, "validated → shadow (paper; never trades)")


def _monitor(record, loaded, cycle_end):
    shadow = record.get("shadow") or {}
    mon = replay_engine.monitor_candidate(
        record, loaded["population"], loaded["session_dates"],
        shadow.get("started_session", str(cycle_end)), reference=record.get("validation"))
    if str(loaded["start"]) > shadow.get("started_session", ""):
        mon["limitations"] = ["Shadow started before the current window; earlier forward "
                              "sessions are outside this cycle's window."]
    record["monitoring"] = mon
    if record["status"] == "SHADOW" and mon.get("forward_episodes"):
        _transition(record, "MONITORING", cycle_end, "first forward episodes observed")


def run_index_cycle(index, end_date, days=None, persist=True):
    from cai.episode import historical_pattern_bundle_from, load_historical_episodes

    days = int(days or _window_days())
    loaded = load_historical_episodes(index, end_date, days)
    bundle = historical_pattern_bundle_from(loaded)
    window = {"start": str(loaded["start"]), "end": str(loaded["end"]), "days": days}
    found = cand_engine.generate_candidates(bundle, loaded["population"], index, window=window)
    report = {"index": index, "window": window, "episodes": len(loaded["population"]),
              "sessions": len(loaded["sessions"]), "discovered": [], "transitions": [],
              "candidates": 0, "status": "OK"}
    if not loaded["population"]:
        # No closed trades in the window: nothing to learn from and nothing to
        # write — no ledger, no candidates, no fabricated evidence.
        report["status"] = "NO_DATA"
        return report
    cutoff = max(loaded["session_dates"].values())
    if not persist:
        report["candidates"] = len(found)
        return report

    with transaction.atomic():
        ledger = get_ledger(index)
        ledger, items = load_candidates(index)
        current_ids = {c["candidate_id"] for c in found}
        records = {}
        for cand in found:
            item = items.get(cand["candidate_id"])
            if item is None:
                record = dict(cand)
                record["history"] = [{"cycle_end": str(end_date), "from": None,
                                      "to": "DISCOVERED", "reason": "pattern recurred"}]
                record["promotion"] = dict(PROMOTION_NOT_DEFINED)
                # Frozen at discovery: validation only ever uses LATER sessions.
                record["discovery"] = {"cutoff_session": cutoff, "cycle_end": str(end_date),
                                       "window": window,
                                       "supporting_episode_refs": cand["supporting_episode_refs"]}
                report["discovered"].append(cand["candidate_id"])
            else:
                record = json.loads(_canon(item.proposal["candidate"]))
                if record.get("evidence_digest") != cand["evidence_digest"]:
                    for k in ("supporting_episode_refs", "supporting_count", "evidence_digest",
                              "evidence_basis", "source_lesson", "provenance", "expected_effect",
                              "source_pattern_id", "source_pattern_type", "source_patterns"):
                        if k in cand:
                            record[k] = cand[k]
                    record["revision"] = int(record.get("revision", 0)) + 1
            record["currently_supported"] = True
            record["validation_mode"] = cand["validation_mode"]
            if "discovery" not in record:
                # Records created before walk-forward validation: freeze now so
                # validation never re-uses the episodes that defined them.
                record["discovery"] = {"cutoff_session": cutoff, "cycle_end": str(end_date),
                                       "window": window,
                                       "supporting_episode_refs": record["supporting_episode_refs"]}
            records[cand["candidate_id"]] = (item, record)
        for cid, item in items.items():
            if cid not in current_ids:
                record = json.loads(_canon(item.proposal["candidate"]))
                record["currently_supported"] = False
                records[cid] = (item, record)

        for cid in sorted(records):
            item, record = records[cid]
            before = record.get("status")
            if _needs_validation(record, loaded):
                _validate(record, loaded, end_date)
            if record["status"] in ACTIVE:
                _monitor(record, loaded, end_date)
            if record["status"] != before:
                report["transitions"].append({"candidate_id": cid, "from": before,
                                              "to": record["status"]})
            _save_item(item, record, ledger)
        report["candidates"] = len(records)

        counts = {}
        for _item, record in records.values():
            counts[record["status"]] = counts.get(record["status"], 0) + 1
        state = {
            "cycle": {**window, "sessions": [str(d) for d in loaded["sessions"]],
                      "episode_count": len(loaded["population"]),
                      "sessions_without_episodes": loaded["empty_sessions"]},
            "patterns": [_pattern_summary(p) for p in bundle["patterns"] if p.get("episode_count")],
            "lessons": [{"pattern_id": p["pattern_id"], "pattern_type": p["pattern_type"],
                         "lesson": p.get("lesson"), "episode_count": p.get("episode_count"),
                         "causal_status": p.get("causal_status")}
                        for p in bundle["patterns"] if p.get("recurring")],
            "candidate_counts": dict(sorted(counts.items())),
            "temporal_boundary": bundle.get("historical_temporal_boundary"),
        }
        evidence = dict(ledger.evidence or {})
        if _canon(evidence.get("learning_state")) != _canon(state):
            evidence["learning_state"] = state
            ledger.evidence = evidence
            ledger.save(update_fields=["evidence", "updated_at"])
    return report


def run_learning_cycle(index="ALL", end_date=None, days=None, persist=True):
    """Entry point for the scheduled task and JARVIS research operations."""
    from django.conf import settings

    from cai import evidence

    if getattr(settings, "CAI_ENABLED", True) is False:
        return []
    if isinstance(end_date, str):
        end_date = datetime.date.fromisoformat(end_date)
    end_date = end_date or evidence.session_day()
    indices = INDEXES if str(index).upper() == "ALL" else (str(index).upper(),)
    reports = []
    for idx in indices:
        try:
            reports.append(run_index_cycle(idx, end_date, days=days, persist=persist))
        except Exception as exc:  # noqa: BLE001 — one index must not stop the others
            logger.exception("cai.learning: cycle failed for %s", idx)
            reports.append({"index": idx, "error": type(exc).__name__})
    return reports


# ── lookups + controlled operations ─────────────────────────────────────────

def find_candidate(candidate_id):
    from cai.models import ActionItem

    for item in ActionItem.objects.filter(title__startswith=f"{candidate_id} ").select_related("finding"):
        rec = (item.proposal or {}).get("candidate") or {}
        if rec.get("candidate_id") == candidate_id:
            return item, json.loads(_canon(rec))
    return None, None


def all_candidates(status=None, index=None):
    from cai.models import ActionItem

    qs = ActionItem.objects.filter(finding__title__startswith="[learning-ledger]")
    if index:
        qs = qs.filter(finding__index=index)
    out = []
    for item in qs.order_by("id"):
        rec = (item.proposal or {}).get("candidate")
        if isinstance(rec, dict) and (status is None or rec.get("status") in (
                status if isinstance(status, (list, tuple, set)) else (status,))):
            out.append(rec)
    out.sort(key=lambda r: r["candidate_id"])
    return out


def revalidate(candidate_id, end_date=None, days=None):
    """Re-run the candidate's historical validation on a fresh window (research op)."""
    from cai import evidence
    from cai.episode import load_historical_episodes

    item, record = find_candidate(candidate_id)
    if item is None:
        return {"ok": False, "error": "candidate not found"}
    end_date = end_date or evidence.session_day()
    loaded = load_historical_episodes(record["index"], end_date, int(days or _window_days()))
    if record["status"] in ACTIVE:
        _monitor(record, loaded, end_date)
    else:
        _validate(record, loaded, end_date)
    _save_item(item, record, item.finding)
    return {"ok": True, "candidate": record}


def start_shadow(candidate_id, end_date=None):
    from cai import evidence

    item, record = find_candidate(candidate_id)
    if item is None:
        return {"ok": False, "error": "candidate not found"}
    if (record.get("validation") or {}).get("verdict") != "VALIDATED":
        return {"ok": False, "error": "only a VALIDATED candidate can enter shadow"}
    if record["status"] in ACTIVE:
        return {"ok": True, "candidate": record, "note": "already in shadow"}
    end_date = end_date or evidence.session_day()
    record["shadow"] = {"started_session": str(end_date), "active": True}
    _transition(record, "SHADOW", end_date, "shadow started by operator")
    _save_item(item, record, item.finding)
    return {"ok": True, "candidate": record}


def stop_shadow(candidate_id, end_date=None):
    from cai import evidence

    item, record = find_candidate(candidate_id)
    if item is None:
        return {"ok": False, "error": "candidate not found"}
    if record["status"] not in ACTIVE:
        return {"ok": False, "error": f"candidate is {record['status']}, not in shadow"}
    end_date = end_date or evidence.session_day()
    record.setdefault("shadow", {})["active"] = False
    _transition(record, "SHADOW_STOPPED", end_date, "shadow stopped by operator")
    _save_item(item, record, item.finding)
    return {"ok": True, "candidate": record}


def request_promotion(candidate_id, actor="caipipeline"):
    """Route into the existing human-gated validation bridge, or report why not."""
    from cai.models import AIFinding
    from cai.validation import create_validation_request

    item, record = find_candidate(candidate_id)
    if item is None:
        return {"ok": False, "error": "candidate not found"}
    if (record.get("validation") or {}).get("verdict") != "VALIDATED":
        return {"ok": False, "error": "only a VALIDATED candidate can be proposed for promotion",
                "promotion": record.get("promotion") or PROMOTION_NOT_DEFINED}
    knob = record.get("canonical_equivalent")
    if not knob:
        record["promotion"] = {**PROMOTION_NOT_DEFINED,
                               "detail": PROMOTION_NOT_DEFINED["detail"] + " This correction has "
                               "no canonical strategy-knob equivalent."}
        _save_item(item, record, item.finding)
        return {"ok": False, "promotion": record["promotion"]}
    finding, _ = AIFinding.objects.get_or_create(
        finding_type="STRATEGY_BEHAVIOR", title=f"[promotion-request] {candidate_id}"[:200],
        index=record["index"],
        defaults=dict(
            severity="MEDIUM", status="VALIDATING", provider="rules", model="cai-learning",
            confidence=0, summary=(
                f"Candidate {candidate_id} ({record['correction_type']}) was VALIDATED by "
                "counterfactual replay and is submitted to the human-gated validation bridge. "
                "No confidence score is stated."),
            hypothesis=record.get("source_lesson") or "",
            proposal=dict(knob), requires_production_change=True,
            evidence={"candidate_id": candidate_id, "validation": {
                k: (record.get("validation") or {}).get(k)
                for k in ("verdict", "baseline", "variant", "deltas", "criteria")}},
        ),
    )
    vr = create_validation_request(finding, created_by=str(actor)[:64])
    record["promotion"] = {"status": "SUBMITTED_TO_HUMAN_GATED_BRIDGE",
                           "validation_request": getattr(vr, "request_id", None),
                           "detail": "A human decides in the existing validation bridge."}
    _save_item(item, record, item.finding)
    return {"ok": True, "promotion": record["promotion"]}
