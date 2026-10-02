"""
cai.ai_rules — deterministic rule-based reasoning (the no-AI fallback).

When neither NVIDIA nor Ollama is reachable, these builders convert the
deterministic analyzer output directly into well-formed finding dicts so the
pipeline still runs end-to-end.  They are deliberately conservative: they only
promote facts that already exist in the structured bundle.
"""
from __future__ import annotations

from cai.patterns import NO_CONFIDENCE_BASIS as NO_PATTERN_CONFIDENCE

SEVERITY_BY_IMPACT = {"POTENTIAL_MISSED_REVERSAL": "HIGH", "SIGNAL_TRAP": "MEDIUM"}

#: Fallback label for a pattern with no recognised ``pattern_type``.
UNKNOWN_PATTERN = "UNKNOWN"


def rule_findings_for_call(call_type: str, structured: dict) -> list[dict]:
    """Build fallback findings from a structured bundle."""
    if call_type == "PATTERN_DISCOVERY":
        return _pattern_findings(structured)
    return _session_findings(structured)


def _session_findings(structured: dict) -> list[dict]:
    findings = []

    # 1. Signal traps from deterministic signal audit
    for obs in (structured.get("observations") or [])[:6]:
        if obs.get("kind") != "SIGNAL_TRAP":
            continue
        trap = obs.get("trap_type", "UNKNOWN")
        findings.append(
            {
                "finding_type": "SIGNAL_AUDIT",
                "severity": "MEDIUM",
                "title": f"Trap {trap} hit signal {obs.get('signal_id')}",
                "summary": (
                    f"A {obs.get('direction')} signal (strike {obs.get('strike')} at "
                    f"{obs.get('time')}) ended {obs.get('outcome')} with trap_type={trap}. "
                    f"Failure reason: {obs.get('failure_reason') or 'n/a'} (pnl {obs.get('pnl_pct')}%)."
                ),
                "hypothesis": (
                    f"Short-term momentum indicators can detect {trap} conditions earlier "
                    "than the current entry gate."
                ),
                "confidence": 60,
                "evidence_used": [f"signal_id {obs.get('signal_id')}", f"trap_type={trap}"],
                "missed_opportunity_ids": [],
                "proposed_parameter_change": None,
                "proposed_action": {
                    "action_type": "RESEARCH",
                    "title": f"Investigate {trap} detection quality",
                    "hypothesis": f"Can {trap} be predicted pre-entry on this index?",
                },
                "is_recurring": False,
            }
        )

    # 2. Day-level weakness → strategy behaviour finding
    day_quality = structured.get("day_quality")
    counts = structured.get("counts") or {}
    losses = counts.get("losses", 0)
    if day_quality and day_quality.startswith("WEAK") and losses >= 2:
        findings.append(
            {
                "finding_type": "STRATEGY_BEHAVIOR",
                "severity": "HIGH",
                "title": "Weak session — multiple losses on the same index",
                "summary": (
                    f"{structured.get('index')} session produced {counts.get('decided', 0)} "
                    f"decided signals with {losses} losses and win_rate "
                    f"{counts.get('win_rate_pct')}%. Flagged for pattern research."
                ),
                "hypothesis": "A regime gate would skip these sessions without sacrificing wins.",
                "confidence": 55,
                "evidence_used": ["day_quality", "counts.losses", "counts.win_rate_pct"],
                "missed_opportunity_ids": [],
                "proposed_parameter_change": {"component": "regime_gate", "action": "ADD",
                    "from": None, "to": None, "rationale": "Add a regime filter for weak sessions"},
            "proposed_action": {"action_type": "BACKTEST", "title": "Backtest a regime gate",
                                "hypothesis": "A regime filter improves win_rate on weak days"},
            }
        )

    # 3. High-severity missed opportunities → findings (deterministic)
    for mo in (structured.get("missed_opportunities") or [])[:3]:
        if mo.get("severity_score", 0) < 60:
            continue
        findings.append(
            {
                "finding_type": "MISSED_OPPORTUNITY",
                "severity": "HIGH" if mo.get("severity_score", 0) >= 80 else "MEDIUM",
                "title": f"Missed {mo.get('direction')} move of {mo.get('move_pct')}% on {structured.get('index')}",
                "summary": (
                    f"Market moved {mo.get('direction')} {mo.get('move_pct')}% "
                    f"({mo.get('window_start')}-{mo.get('window_end')}) with "
                    f"{'an opposing signal active' if mo.get('opposed_by_signal') else 'no signal in that direction'}. "
                    "Detected deterministically from intraday bars; pre-move evidence was attached for AI review."
                ),
                "hypothesis": "Intraday momentum/CVD turn could flag this reversal earlier.",
                "confidence": 65,
                "evidence_used": [f"MissedOpportunity#{mo.get('id')}", f"move_pct={mo.get('move_pct')}"],
                "missed_opportunity_ids": [mo.get("id")] if mo.get("id") else [],
                "proposed_parameter_change": None,
                "proposed_action": {"action_type": "RESEARCH", "title": f"Study {mo.get('direction')} reversal windows",
                                    "hypothesis": "CVD + momentum divergence anticipates these moves"},
                "is_recurring": False,
            }
        )

    # 4. TradeMemory execution observations → findings (deterministic, diagnosis-first)
    findings.extend(_trade_execution_findings(structured))

    # 5. TradeEpisode self-correction evidence (Phase 2A) — diagnosis only
    findings.extend(_trade_episode_findings(structured))

    # 6. Deterministic failure patterns (Phase 2C) — research only
    findings.extend(_failure_pattern_findings(structured))

    return findings


# ── trade-memory execution findings ──────────────────────────────────────────

_EXECUTION_PRIORITY = {
    "EXECUTION_DIRECTION_ALIGNED_LOSS": 0,
    "EXECUTION_LOSS": 1,
    "EXECUTION_STOP_HUNT": 2,
    "EXECUTION_DIRECTION_MISMATCH": 3,
    "EXECUTION_EXIT_UNVERIFIED": 4,
    "EXECUTION_SIGNAL_UNAVAILABLE": 5,
    "EXECUTION_DATA_QUALITY": 6,
}
# Hardening-5 review (documented decision): these two knobs are deliberately
# NOT promoted to CAI settings env knobs.  CAI_MAX_FINDINGS_PER_RUN is the
# existing operator-tunable run cap (settings.py); _EXECUTION_KIND_MAX is a
# per-builder kind sub-cap and the 60 is a rule confidence heuristic.  Surfacing
# implementation heuristics as deploy-time env vars would add configuration
# surface disproportionate to their operational value.  Behavior intentionally
# unchanged.
_EXECUTION_KIND_MAX = 4


def _trade_execution_findings(structured: dict) -> list[dict]:
    """Deterministic rule findings from ``EXECUTION_*`` observations.

    One finding per observation kind per session, so repeated same-kind losses
    collapse into a single idempotent, tenant-safe finding.  Phase 1 is
    diagnosis-first: ``proposed_parameter_change`` is always None and the
    action is RESEARCH (never ENGINEERING_CHANGE).
    """
    kinds = {}
    for obs in structured.get("observations") or []:
        kind = str(obs.get("kind", ""))
        if not kind.startswith("EXECUTION_"):
            continue
        kinds.setdefault(kind, []).append(obs)

    index = structured.get("index", "")
    findings = []
    for kind, group in sorted(kinds.items(), key=lambda kv: _EXECUTION_PRIORITY.get(kv[0], 99))[:_EXECUTION_KIND_MAX]:
        first = group[0]
        n = len(group)
        evidence = [f"tm_id {first.get('tm_id')}"]
        if first.get("signal_id"):
            evidence.append(f"signal_id {first.get('signal_id')}")

        if kind == "EXECUTION_DIRECTION_ALIGNED_LOSS":
            ftype, sev = "EXECUTION_OBSERVATION", "MEDIUM"
            title = f"Aligned-direction executions still lost on {index}"
            summary = (
                f"{n} execution(s) on {index} had the direction aligned "
                "(direction came true) but still closed in loss — direction was "
                "aligned but execution lost."
            )
            hypothesis = "Entry timing and/or fill quality on the executed leg need review."
        elif kind == "EXECUTION_LOSS":
            ftype, sev = "EXECUTION_OBSERVATION", "MEDIUM"
            title = f"Executed trades closed in loss on {index}"
            summary = f"{n} executed trade(s) on {index} closed in loss (direction did not come true)."
            hypothesis = "Direction selection diverges from the executed outcome."
        elif kind == "EXECUTION_STOP_HUNT":
            ftype, sev = "SIGNAL_AUDIT", "MEDIUM"
            title = f"STOP_HUNT-linked executions on {index}"
            summary = (
                f"{n} executed trade(s) were linked to a signal classified with "
                "STOP_HUNT. This states the linkage only; it does not claim causality."
            )
            hypothesis = "Pre-entry trap detection could flag STOP_HUNT-prone levels earlier."
        elif kind == "EXECUTION_DIRECTION_MISMATCH":
            ftype, sev = "EXECUTION_OBSERVATION", "MEDIUM"
            title = f"Signal won but executed trade lost on {index}"
            summary = (
                f"{n} executed trade(s) on {index} were linked to a signal that "
                "resolved in the traded direction while the executed trade lost — "
                "the two authoritative layers disagree."
            )
            hypothesis = "Execution captures a different window than the signal outcome."
        elif kind == "EXECUTION_EXIT_UNVERIFIED":
            ftype, sev = "DATA_QUALITY", "LOW"
            title = f"Unverified live exits on {index}"
            summary = (
                f"{n} live execution(s) closed without a broker-confirmed exit "
                "fill — final exit price remains UNKNOWN."
            )
            hypothesis = "Exit-fill confirmation coverage needs improvement in the execution layer."
        elif kind == "EXECUTION_SIGNAL_UNAVAILABLE":
            ftype, sev = "DATA_QUALITY", "LOW"
            title = f"Executions without resolvable signals on {index}"
            summary = f"{n} closed execution(s) could not be linked to a TradeSignal."
            hypothesis = ""
        elif kind == "EXECUTION_DATA_QUALITY":
            ftype, sev = "DATA_QUALITY", "LOW"
            title = f"Degraded execution records on {index}"
            summary = f"{n} execution record(s) carry degraded data_quality (STALE/MISSING)."
            hypothesis = ""
        else:
            continue

        findings.append(
            {
                "finding_type": ftype,
                "severity": sev,
                "title": title,
                "summary": summary,
                "hypothesis": hypothesis,
                "confidence": 60,
                "evidence_used": evidence,
                "missed_opportunity_ids": [],
                "proposed_parameter_change": None,
                "proposed_action": {
                    "action_type": "RESEARCH",
                    "title": f"Study {kind.lower().replace('_', ' ')} evidence",
                    "hypothesis": hypothesis or "Investigate deterministic execution observations.",
                },
                "is_recurring": False,
            }
        )
    return findings


# ── trade-episode self-correction findings (Phase 2A) ───────────────────────

# Same documented rationale as the Phase-1 execution knobs: a per-builder sub-cap
# is an implementation heuristic, not an operator tuning surface, so it stays
# internal rather than becoming a settings env var.
_EPISODE_KIND_MAX = 3
_EPISODE_DIVERGENCE_PRIORITY = {
    "UNDERLYING_DIRECTION": 0,
    "SIGNAL_DIRECTION": 1,
    "OPTION_PREMIUM_RESPONSE": 2,
    "ENTRY_TIMING": 3,
    "EXIT": 4,
    "IV": 5,
    "EXECUTION": 6,
    "DATA_QUALITY": 7,
    "NEWS": 8,
    "TRAP": 9,
    "UNKNOWN": 10,
}
# Categories whose linkage is time-window only are never promoted above LOW.
_EPISODE_LOW_ONLY = {"NEWS", "TRAP", "UNKNOWN", "DATA_QUALITY"}


def _trade_episode_findings(structured: dict) -> list[dict]:
    """Deterministic findings from ``trade_episodes`` (Phase 2A self-correction).

    Episodes are diagnoses, not verdicts.  These builders state what was
    *observed* and what is a *possible contributor*; they never assert a cause
    and never propose a parameter change — the action is always RESEARCH.
    """
    bundle = structured.get("trade_episodes") or {}
    episodes = bundle.get("episodes") or []
    if not episodes:
        return []

    index = bundle.get("index") or structured.get("index", "")
    recurrence = bundle.get("recurrence") or {}
    by_divergence = recurrence.get("by_first_divergence") or {}
    by_decision = recurrence.get("by_decision_quality") or {}

    # Episode DETAIL is capped for payload size, while ``recurrence`` is a rollup
    # over the COMPLETE session population.  The two must never be conflated: a
    # count taken from the displayed sample reads as "this is all of them" and
    # understates a session whose detail was capped.  So every count below names
    # its population — the finding count is the full recurrence population, and
    # the displayed sample is reported separately and labelled as a sample.
    session_total = int(
        (bundle.get("counts") or {}).get("total")
        or sum(by_divergence.values())
        or len(episodes)
    )

    # Group episodes by the first divergence the deterministic engine identified.
    groups = {}
    for ep in episodes:
        category = (ep.get("first_divergence") or {}).get("category") or "UNKNOWN"
        groups.setdefault(category, []).append(ep)

    findings = []
    ordered = sorted(
        groups.items(),
        key=lambda kv: (_EPISODE_DIVERGENCE_PRIORITY.get(kv[0], 99), kv[0]),
    )[:_EPISODE_KIND_MAX]

    for category, group in ordered:
        first = group[0]
        sampled = len(group)
        # Full population for this category, from the session rollup.  Never let
        # it fall below the observed sample: a missing rollup must not undercount
        # episodes that are demonstrably present.
        population = max(int(by_divergence.get(category, 0) or 0), sampled)
        sample_truncated = population > sampled

        evidence = [f"episode {ep.get('episode_id')}" for ep in group[:3]]
        if sample_truncated:
            evidence.append(
                f"first_divergence={category} in {population} episode(s) this session "
                f"(full recurrence population; {sampled} episode(s) displayed as a capped "
                "sample — the displayed list is NOT the whole population)"
            )
        else:
            evidence.append(
                f"first_divergence={category} in {population} episode(s) this session"
            )
        linked = sum(1 for ep in group if (ep.get("identity") or {}).get("signal_linkage") == "LINKED")
        if sample_truncated:
            evidence.append(f"signal_linked={linked}/{sampled} within the displayed sample")
        else:
            evidence.append(f"signal_linked={linked}/{population}")
        severity = "LOW" if category in _EPISODE_LOW_ONLY else "MEDIUM"
        n = population

        if category in ("NEWS", "TRAP"):
            ftype = "MARKET_REGIME"
            title = f"{category} links observed inside {n} trade episode(s) on {index}"
            summary = (
                f"{n} episode(s) on {index} have a {category} item inside the episode "
                "time window. This is timestamp linkage only — no causal link to the "
                "outcome is established or claimed."
            )
            hypothesis = f"Does {category.lower()} context change option-leg outcomes?"
        elif category == "DATA_QUALITY":
            ftype = "DATA_QUALITY"
            title = f"Degraded episode records on {index}"
            summary = (
                f"{n} episode(s) carry degraded execution records (data_quality "
                "STALE/MISSING). The divergence is observed; the underlying cause is not."
            )
            hypothesis = "Record freshness at execution needs coverage review."
        elif category == "UNKNOWN":
            ftype = "DATA_QUALITY"
            title = f"No observable divergence established on {index}"
            summary = (
                f"{n} episode(s) produced no observable divergence from the canonical "
                "evidence available — expectations, genuine market state or premiums "
                "were missing."
            )
            hypothesis = "Self-correction evidence coverage is insufficient to diagnose these episodes."
        else:
            ftype = "EXECUTION_OBSERVATION"
            title = f"First observed divergence: {category} on {index}"
            fd = first.get("first_divergence") or {}
            summary = (
                f"{n} episode(s) on {index} first diverged at {category} "
                f"(first seen {fd.get('at') or 'unknown time'}, stage {fd.get('stage') or 'n/a'}). "
                f"Expected {fd.get('expected')}; observed {fd.get('actual')}. "
                "Stated as an observed divergence with possible contributors — not a cause."
            )
            hypothesis = (
                "Review the deterministic root-cause candidates attached to these "
                "episodes before any strategy hypothesis is formed."
            )
        if sample_truncated:
            summary += (
                f" Counts are the full session population of {population} episode(s); "
                f"only {sampled} episode(s) are displayed as a capped sample."
            )

        findings.append(
            {
                "finding_type": ftype,
                "severity": severity,
                "title": title,
                "summary": summary,
                "hypothesis": hypothesis,
                "confidence": 55 if severity == "MEDIUM" else 40,
                "evidence_used": evidence,
                "missed_opportunity_ids": [],
                "proposed_parameter_change": None,
                # Explicit population/sample split so no consumer has to infer
                # which of the two a number refers to.
                "episode_population": population,
                "episode_sample_shown": sampled,
                "episode_sample_truncated": sample_truncated,
                "proposed_action": {
                    "action_type": "RESEARCH",
                    "title": f"Study {category.lower()} episodes",
                    "hypothesis": hypothesis,
                },
                # Recurring means this category occurred more than once in the
                # session population.  It must NOT be derived by comparing the
                # rollup against the (possibly capped) sample, which reported a
                # single occurrence as recurring purely because detail was capped.
                "is_recurring": population > 1,
            }
        )

    # Decision-quality distribution: a session-level behavioural observation.
    if by_decision:
        bad = sum(v for k, v in by_decision.items() if k == "BAD_DECISION")
        possible = sum(
            v for k, v in by_decision.items() if k in ("POSSIBLE_BAD_DECISION", "POSSIBLE_BAD_LUCK")
        )
        if bad or possible:
            top = sorted(by_decision.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
            findings.append(
                {
                    "finding_type": "STRATEGY_BEHAVIOR",
                    "severity": "HIGH" if bad else "MEDIUM",
                    "title": f"Episode decision-quality mix on {index}: "
                             f"{bad} bad / {possible} possible",
                    "summary": (
                        f"Across {session_total} episode(s) this session the deterministic "
                        f"classifier split decision quality as {dict(top)}. BAD_DECISION "
                        "requires the execution and signal layers to agree the direction "
                        "failed; anything weaker stays 'possible'. No causality is claimed."
                        + (
                            f" Counts cover the full session population of {session_total}; "
                            f"only {len(episodes)} episode(s) are displayed as a capped sample."
                            if session_total > len(episodes) else ""
                        )
                    ),
                    "hypothesis": (
                        "Recurring decision-quality cohorts warrant research before any "
                        "strategy discussion."
                    ),
                    "confidence": 50,
                    "evidence_used": [
                        f"episode {episodes[0].get('episode_id')} (session recurrence rollup)",
                        "trade_episodes.recurrence.by_decision_quality",
                        f"episode_population={session_total}",
                        f"episodes_displayed={len(episodes)}",
                    ],
                    "missed_opportunity_ids": [],
                    "proposed_parameter_change": None,
                    "proposed_action": {
                        "action_type": "RESEARCH",
                        "title": f"Review {index} decision-quality cohorts",
                        "hypothesis": "Repeat the same divergence across sessions to justify a hypothesis.",
                    },
                    "is_recurring": True,
                }
            )

    return findings


def _pattern_findings(structured: dict) -> list[dict]:
    findings = []
    for pat in (structured.get("patterns") or [])[:5]:
        dim, key = pat.get("dimension"), pat.get("key")
        flag = pat.get("flag")
        findings.append(
            {
                "finding_type": "PATTERN_DISCOVERY",
                "severity": "HIGH" if pat.get("n", 0) >= 5 else "MEDIUM",
                "title": f"{flag}: {dim}.{key} cohort (win_rate {pat.get('win_rate')}%)",
                "summary": (
                    f"Over the window, cohort {dim}.{key} has n={pat.get('n')} signals, "
                    f"wins={pat.get('wins')}, losses={pat.get('losses')}, expired={pat.get('expired')} "
                    f"and win_rate={pat.get('win_rate')}% — a deterministic behavioural {flag.lower()}."
                ),
                "hypothesis": f"The {dim} dimension ({key}) carries predictive signal that the weight model mis-bids.",
                "confidence": 62,
                "evidence_used": [f"{dim}.{key}", f"n={pat.get('n')}", f"win_rate={pat.get('win_rate')}"],
                "missed_opportunity_ids": [],
                "is_recurring": True,
                "proposed_parameter_change": {
                    "component": f"{dim}.{key}",
                    "action": "DECREASE" if flag == "UNDERPERFORMING" else "INCREASE",
                    "from": None,
                    "to": None,
                    "rationale": f"Cohort is {flag.lower()} vs 50% baseline at n={pat.get('n')}",
                },
                "proposed_action": {
                    "action_type": "BACKTEST",
                    "title": f"Backtest {dim}.{key} weight sensitivity",
                    "hypothesis": f"Adjusting the {key} contribution improves overall win rate.",
                },
            }
        )
    return findings

# ── deterministic failure patterns (Phase 2C) ───────────────────────────────

# Same documented rationale as the Phase-1/2A sub-caps: an implementation
# heuristic, not an operator tuning surface, so it stays internal.
_PATTERN_FINDING_MAX = 4

# Causal status carried by a family decides how strongly the finding may speak.
# It is read FROM the pattern, never re-derived here, so a reader sees the same
# causality the deterministic engine assigned.
_CAUSAL_TO_SEVERITY = {
    "observed": "MEDIUM",
    "possible": "MEDIUM",
    "not_established": "LOW",
}
_TIMESTAMP_LINKAGE_KINDS = {"TIMESTAMP_LINKAGE_ONLY", "DATA_QUALITY_RECORD"}


def _failure_pattern_findings(structured: dict) -> list[dict]:
    """Deterministic findings from the Phase 2C pattern bundle.

    A pattern already states what recurred and over how many episodes, so the
    finding's job is only to route that into the existing CAI ledger.  It
    proposes no parameter change, asserts no cause beyond the pattern's own
    ``causal_status``, and always routes to RESEARCH.

    Families with no supporting episode are never emitted: "we checked and
    found nothing" is recorded in the pattern bundle, not as a finding.
    """
    bundle = structured.get("failure_patterns") or {}
    patterns = bundle.get("patterns") or []
    index = bundle.get("index") or structured.get("index", "")

    supported = [p for p in patterns if (p.get("episode_count") or 0) > 0]
    # Recurring families first, then by descending episode count, then by name —
    # a total order, so the emitted list is identical on every run.
    supported.sort(
        key=lambda p: (not p.get("recurring"), -(p.get("episode_count") or 0),
                       p.get("pattern_type") or "")
    )

    findings = []
    for pattern in supported[:_PATTERN_FINDING_MAX]:
        ptype = pattern.get("pattern_type", UNKNOWN_PATTERN)
        count = int(pattern.get("episode_count") or 0)
        population = int(pattern.get("episode_population") or 0)
        unknown = int(pattern.get("unknown_count") or 0)
        causal = pattern.get("causal_status") or "not_established"
        kind = pattern.get("evidence_kind") or ""
        refs = pattern.get("supporting_episode_refs") or []
        truncated = bool(pattern.get("supporting_episode_refs_truncated"))

        evidence = [f"{pattern.get('pattern_id')} {ptype} episode_count={count}"]
        evidence.extend(f"episode {ref}" for ref in refs)
        evidence.append(
            f"source_field={pattern.get('source_field')} "
            f"evidence_kind={kind} evidence_quality={pattern.get('evidence_quality')}"
        )
        if unknown:
            evidence.append(
                f"{unknown} episode(s) not evaluable for this family — absence of "
                f"evidence is not counted as absence of the pattern"
            )
        if truncated:
            evidence.append(
                f"supporting refs shown {len(refs)} of {count}; the ref list is a "
                f"capped display sample, the count is the full population"
            )

        outcome_bits = []
        for label, key in (("LOSS", "loss_count"),
                           ("DIRECTION_WIN_LOSS", "direction_win_loss_count"),
                           ("WIN", "win_count"),
                           ("UNKNOWN", "unknown_outcome_count")):
            value = int(pattern.get(key) or 0)
            if value:
                outcome_bits.append(f"{label}={value}")

        severity = _CAUSAL_TO_SEVERITY.get(causal, "LOW")
        if kind in _TIMESTAMP_LINKAGE_KINDS:
            # Linkage-only evidence can never be promoted above LOW, matching
            # the Phase 2A policy for NEWS/TRAP categories.
            severity = "LOW"

        summary = (
            f"{count} of {population} closed episode(s) on {index} match {ptype} "
            f"(evaluable {pattern.get('evaluable_episode_count')}, not evaluable {unknown}"
            + (f", {', '.join(outcome_bits)}" if outcome_bits else "")
            + f"). First seen {pattern.get('first_seen') or 'unknown'}; last seen "
            f"{pattern.get('last_seen') or 'unknown'}."
        )
        if causal == "not_established":
            summary += " Linkage/coincidence only — causality is not established."
        elif causal == "possible":
            summary += (
                " Stated as an observed structure with possible contributors; no "
                "cause is established."
            )
        if truncated:
            summary += (
                f" Counts cover the full population of {count} episode(s); the "
                f"{len(refs)} reference(s) shown are a capped sample."
            )
        if pattern.get("stale_flag"):
            summary += (
                f" {pattern.get('stale_episode_count')} supporting episode(s) leaned on "
                "stale observations."
            )
        if pattern.get("synthetic_flag"):
            summary += (
                f" {pattern.get('synthetic_episode_count')} supporting episode(s) are "
                "synthetic/paper records."
            )
        # Say so in the prose, because AIFinding.confidence is a non-null
        # 0-100 column and a stored 0 renders as a measured "0%" in the CAI
        # templates.  Without this sentence a reader would take it for a score.
        summary += (
            " No confidence score is stated: an occurrence count over observed "
            "episodes is not a probability, and none is derivable from this "
            "evidence."
        )

        findings.append(
            {
                "finding_type": "PATTERN_DISCOVERY",
                "severity": severity,
                "title": f"{ptype}: {count} episode(s) on {index}",
                "summary": summary,
                "hypothesis": pattern.get("lesson") or "",
                # A deterministic occurrence count is not a confidence measure,
                # and AIFinding.confidence is a non-null 0-100 column.  0 is the
                # "not stated" sentinel here, never a computed score: no pattern
                # finding may carry an invented probability.  Consumers should
                # read ``confidence_basis`` rather than the number, and the
                # summary states plainly that no score is claimed.
                "confidence": 0,
                "confidence_basis": pattern.get("confidence_basis") or NO_PATTERN_CONFIDENCE,
                "evidence_used": evidence,
                "missed_opportunity_ids": [],
                "proposed_parameter_change": None,
                "proposed_action": {
                    "action_type": "RESEARCH",
                    "title": f"Research {ptype} across closed episodes",
                    "hypothesis": pattern.get("lesson") or "",
                },
                "is_recurring": bool(pattern.get("recurring")),
                # Carried through so a UI/consumer never has to re-derive them.
                "pattern_id": pattern.get("pattern_id"),
                "pattern_type": ptype,
                "episode_population": population,
                "episode_supporting": count,
                "pattern_unknown_count": unknown,
                "causal_status": causal,
            }
        )
    return findings
