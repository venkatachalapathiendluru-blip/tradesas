"""
jarvis.service — question → route → allow-listed tool → facts → explanation.

The response always carries the tool's deterministic ``facts`` (authoritative)
and an ``answer`` text: the NVIDIA explanation when available and safe, else a
deterministic rules rendering of the same facts.
"""
from __future__ import annotations

import json

from jarvis import llm, router, tools

HELP = (
    "I can report your trades and losses, explain why a trade lost, and show recurring "
    "failure patterns, lessons, candidate corrections, validation, counterfactual replay, "
    "shadow monitoring, learning changes, CAI health and system health. I cannot place or "
    "change orders or strategy."
)


def _fmt_pnl(v):
    return "UNKNOWN" if v is None else f"₹{v:,.2f}"


def _cohort_text(block) -> str:
    def one(name, m):
        if not m:
            return f"{name}: no data"
        return (f"{name}: {m.get('total_trades')} trades, {m.get('wins')} win / {m.get('losses')} loss / "
                f"{m.get('unknown')} UNKNOWN, accuracy {m.get('accuracy_pct')}%, avg P&L "
                f"{m.get('avg_pnl_pct')}%, net {_fmt_pnl(m.get('net_pnl_total'))}")
    return " | ".join([one("Baseline", block.get("baseline_metrics")),
                       one("Retained", block.get("retained_metrics")),
                       one("Excluded", block.get("excluded_metrics"))])


def render(tool: str, facts) -> str:
    """Deterministic plain-text rendering (the no-LLM answer)."""
    f = facts or {}
    if tool == "get_trade_summary":
        t = f.get("totals") or {}
        if not t.get("count"):
            return f"No {'losing ' if f.get('losses_only') else ''}closed trades of yours in {f['window']['start']}–{f['window']['end']}."
        lines = [f"{t['count']} closed trade(s) {f['window']['start']}–{f['window']['end']}: "
                 f"{t['wins']} win, {t['losses']} loss ({t['direction_win_losses']} direction-right "
                 f"but option lost), {t['unknown']} UNKNOWN. Net P&L {_fmt_pnl(t.get('net_pnl'))}."]
        for tr in f.get("trades", [])[:10]:
            lines.append(f"- {tr['ref']} {tr['session']} {tr['closed_at']} {tr['index']} {tr['side']}: "
                         f"{tr['outcome']} {_fmt_pnl(tr['net_pnl'])} (exit {tr['exit_reason']})")
        return "\n".join(lines)
    if tool == "get_trade_episode":
        if not f.get("found"):
            return f.get("detail") or "Trade not found."
        fd = f.get("first_divergence") or {}
        mm = f.get("mfe_mae") or {}
        lines = [
            f"Trade {f['ref']} ({f['identity'].get('index')} {f['identity'].get('trade_direction')}, "
            f"{f['session']}): outcome {f['actual'].get('outcome')}, net {_fmt_pnl(f['actual'].get('net_pnl'))}.",
            f"Expected underlying {f['expected'].get('expected_underlying_direction')}; actual "
            f"{f['actual'].get('actual_underlying_direction')}.",
            f"First divergence: {fd.get('category')} at {fd.get('at')} ({fd.get('causal_status')}).",
            f"Decision quality: {f.get('decision_quality')}.",
            f"Underlying MFE {mm.get('underlying_mfe_percent')}% / MAE {mm.get('underlying_mae_percent')}% "
            f"(status {mm.get('status')}; diagnostics {', '.join(mm.get('diagnostics') or []) or 'none'}).",
        ]
        for rc in (f.get("root_cause_candidates") or [])[:4]:
            if isinstance(rc, dict):
                lines.append(f"- Possible contributor: {rc.get('category') or rc.get('cause')} "
                             f"({rc.get('causal_status') or rc.get('status')})")
        if f.get("unknowns"):
            lines.append("UNKNOWN: " + " ".join(f["unknowns"]))
        return "\n".join(lines)
    if tool == "get_failure_patterns":
        pats = f.get("patterns") or []
        if not pats:
            return "No failure patterns recorded yet (the learning cycle has not produced any)."
        return "\n".join(
            [f"{sum(1 for p in pats if p.get('recurring'))} recurring pattern(s):"] +
            [f"- {p['index']} {p['pattern_type']}: {p['episode_count']}/{p['episode_population']} "
             f"episodes, {p.get('causal_status')} (causality not established)"
             for p in pats if p.get("recurring")][:15])
    if tool == "get_lessons":
        les = f.get("lessons") or []
        if not les:
            return "No lessons recorded yet."
        return "\n".join(f"- {l['index']} {l['pattern_type']}: {l['lesson']}" for l in les[:15])
    if tool in ("get_candidates", "get_monitoring"):
        cands = f.get("candidates") or []
        if not cands:
            return "No candidates in that state."
        return "\n".join([f"{len(cands)} candidate(s)."] + [
            f"- {c['candidate_id']} {c['index']} {c['correction_type']} [{c['status']}]"
            + (f" validation {c['validation_verdict']}" if c.get("validation_verdict") else "")
            + (f" monitoring {c['monitoring_verdict']}" if c.get("monitoring_verdict") else "")
            for c in cands[:20]])
    if tool == "get_validation" and f.get("validation") is not None:
        v = f["validation"]
        return (f"{f['candidate']['candidate_id']}: {v.get('verdict')} ({v.get('result_code') or v.get('reason') or ''})\n"
                + _cohort_text(v) + f"\nCriteria: {v.get('criteria')}")
    if tool == "get_replay" and f.get("candidate"):
        return (f"{f['candidate']['candidate_id']}: {f.get('excluded_count') or 0} of {f.get('rows_total') or 0} "
                "trades in the validation window would have been avoided (no counterfactual P&L is "
                "invented for them).\n" + _cohort_text(f))
    if tool == "get_filter_evaluation" and f.get("candidate"):
        w, v, m = f["why_generated"], f["validation"], f.get("monitoring")
        lines = [
            f"{f['candidate']['candidate_id']} "
            + (f"excludes {f['candidate']['proposed_change']['exclude']}."
               if f['candidate'].get('proposed_change') else
               f"is a research candidate ({f['candidate'].get('correction_type')}) with no proposed change."),
            f"Why: {w.get('expected_effect')}",
            f"Discovered from sessions up to {w['discovery'].get('cutoff_session')}; validated "
            f"walk-forward on later sessions only ({(v.get('validation_window') or {}).get('first')}"
            f" → {(v.get('validation_window') or {}).get('last')}).",
            f"Validation: {v.get('verdict')} ({v.get('result_code')}).",
            _cohort_text(v),
        ]
        if v.get("avoided_trades"):
            lines.append("Avoided trades (recorded outcomes): " + ", ".join(
                f"{a['episode_ref']} {a['actual_outcome']} {_fmt_pnl(a['actual_net_pnl'])}"
                for a in v["avoided_trades"][:10]))
        shadow = f.get("shadow") or {}
        if shadow:
            lines.append(f"Shadow since {shadow.get('started_session')} (active={shadow.get('active')}); "
                         "shadow never trades.")
        if m:
            lines.append(f"Shadow monitoring: {m.get('verdict')} over {m.get('forward_episodes')} later "
                         f"episode(s); flags {m.get('flags') or 'none'}. " + _cohort_text(m))
        lines.append(f"Promotion: {(f.get('promotion') or {}).get('status')}.")
        return "\n".join(lines)
    if tool == "get_filter_evaluation":
        cands = f.get("filter_candidates") or []
        return "\n".join([f"{len(cands)} filter candidate(s)."] + [
            f"- {c['candidate_id']} {c['index']} excludes {(c.get('proposed_change') or {}).get('exclude')} "
            f"[{c['status']}] {c.get('validation_result_code') or ''}" for c in cands[:20]])
    if tool == "get_improvement":
        return (f"Candidates by status: {f.get('candidate_counts')}. Forward improvement observed: "
                f"{f.get('forward_improvement_observed') or 'none'}. Regressions: "
                f"{f.get('forward_regressions') or 'none'}. Strategy changed: no. {f.get('promotion_policy')}")
    if tool == "get_learning_changes":
        ch = f.get("changes") or []
        if not ch:
            return f"No learning-system changes since {f.get('since')}."
        return "\n".join(f"- {c['cycle_end']} {c['candidate_id']} {c.get('from')} → {c['to']}"
                         for c in ch[:20])
    return json.dumps(f, default=str, sort_keys=True)[:3000]


def refusal(category: str) -> dict:
    """Deterministic refusal — no tool, no model."""
    return {"ok": False, "refused": category, "tool": None, "facts": None,
            "answer": router.REFUSALS[category], "source": "jarvis-safety"}


def answer_tool(user, question: str, tool: str, args=None, use_llm: bool = True) -> dict:
    """tool → facts → guarded model explanation (or deterministic rules text)."""
    try:
        tier, facts = tools.call(tool, user, **(args or {}))
    except (PermissionError, tools.ToolError) as exc:
        return {"ok": False, "tool": tool, "facts": None, "answer": str(exc), "source": "rules"}
    answer, source = (None, "disabled")
    if use_llm:
        answer, source = llm.explain(question, tool, facts)
    if not answer:
        answer, source = render(tool, facts), "rules"
    return {"ok": True, "tool": tool, "tier": tier, "facts": facts, "answer": answer,
            "source": source, "status": (facts or {}).get("status"),
            "authority": "facts are deterministic TradeAssist output; the answer text only explains them"}


def ask(user, question: str, use_llm: bool = True, history=None) -> dict:
    """Single-shot entry point using the one authoritative ``router.decide``.

    CHAT decisions are returned as a delegation (``delegate="ai_chat"``): the AI
    Chat endpoint owns those answers (market, P&L, positions, risk, glossary …).
    """
    decision = router.decide(question, history)
    if decision.kind == "REFUSE":
        return refusal(decision.refusal)
    if decision.kind == "TOOL":
        return answer_tool(user, question, decision.tool, decision.args, use_llm=use_llm)
    return {"ok": True, "tool": None, "facts": None, "delegate": "ai_chat",
            "chat_intent": (decision.chat or {}).get("intent"), "answer": HELP, "source": "rules"}
