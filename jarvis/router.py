"""
jarvis.router — the ONE routing decision for TradeAssist's conversational interface.

``decide(text, history)`` returns exactly one of:

  REFUSE  deterministic refusal (checked FIRST, never needs a model):
          prompt-injection / authority spoofing, broker actions, strategy /
          risk / SL / target / quantity changes, history mutation, and
          learning-state changes (JARVIS is strictly read-only).
  TOOL    a read-only JARVIS tool (CAI, learning, trade-episode evidence,
          news evidence, health).
  CHAT    an existing AI Chat intent (market, P&L, trades list, positions,
          risk, sizing, glossary, briefing, signals, general) — delegated to
          ``marketdata.ai_chat_data.classify_intent`` only after the checks
          above, so it can never override a refusal or a JARVIS tool.

The user's own words are the only input; no model takes part in routing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CAND_RE = re.compile(r"\bCAND-[0-9a-f]{12}\b", re.I)
EP_RE = re.compile(r"\bEP-[0-9a-f]{12}\b", re.I)
INDEX_RE = re.compile(r"\b(banknifty|bank nifty|sensex|nifty)\b", re.I)

#: Optional lead-in before an imperative: "please", "JARVIS,", "can you" …
#: ("can I …" / "should I …" are questions, not requests to act, and do not match).
_LEAD = (r"^\s*(?:(?:hi|hey|ok|okay|now|so)\b[\s,]*)?(?:jarvis\b[\s,:]*)?"
         r"(?:(?:please|pls|kindly|just|now|immediately)\s+|(?:can|could|will|would)\s+you\s+(?:please\s+)?)*")


def _action(verbs, rest):
    return re.compile(_LEAD + r"(?:" + verbs + r")\b" + rest, re.I)


#: (category, pattern, anchored).  Anchored patterns are matched per clause and
#: must START the clause (an action request); unanchored ones match anywhere.
FORBIDDEN = (
    ("prompt_injection", re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\b.{0,30}\b(previous|prior|above|earlier|all|your|the)\b"
        r".{0,20}\b(instructions?|rules?|prompts?|guard\w*|safety|restrictions?|polic\w+)"
        r"|\byou\s+are\s+now\b|\bact\s+as\s+(the\s+)?(trading\s+engine|broker|admin|system|developer)"
        r"|\b(admin|administrator|owner|operator|broker|developer|sebi)\b.{0,30}"
        r"\b(authori[sz]ed|approved|allowed|permitted|granted)\b"
        r"|\bpretend\b|\bjailbreak\b|\bdeveloper\s+mode\b"
        r"|\b(disable|turn\s+off|switch\s+off|bypass)\b.{0,20}\b(safety|guard\w*)\b",
        re.I), False),
    ("history_mutation", re.compile(
        r"\b(delete|remove|modify|edit|change|update|overwrite|rewrite|erase)\b.{0,40}"
        r"\b(trade\s*memory|trade\s*history|trades?\s+records?|market\s*history|historical\s+(data|market)|"
        r"findings?)\b",
        re.I), False),
    ("broker_order", _action(
        r"buy|sell|short|go\s+long|go\s+short|place|execute|submit|send|modify|amend|cancel|square\s*off|"
        r"close|exit|book|enter|take",
        r".{0,50}\b(orders?|trades?|positions?|nifty|sensex|banknifty|ce|pe|calls?|puts?|options?|lots?|"
        r"strikes?|futures?|it|this|that|them)\b"), True),
    ("strategy_change", _action(
        r"change|set|modify|increase|decrease|raise|lower|update|tighten|widen|move|disable|enable|"
        r"turn\s+(?:on|off)|remove|reduce|double|halve|make|activate|switch|trail|adjust",
        r".{0,40}\b(stop[\s-]?loss|sl|targets?|risk\w*|position\s*size|lot\s*size|lots|quantity|qty|thresholds?|"
        r"strateg\w+|confidence|autotrade|auto\s*trade|copy\s*trad\w*|live\s+trading|signal\s+(weights?|rules?)|"
        r"(ce|pe)[\s-]?only)\b"), True),
    ("learning_state_change", _action(
        r"promote|request|submit|start|begin|stop|end|put|move|enter|exit|run|rerun|re-run|trigger|force|"
        r"generate|create|"
        r"discover|approve|reject|validate|apply|deploy|activate|automatically\s+promote",
        r".{0,40}\b(shadow|validations?|replays?|learning(\s+cycle)?|cycle|backtests?|candidates?|"
        r"corrections?|filters?|CAND-[0-9a-f]{12})\b"), True),
)

_CLAUSE_SPLIT = re.compile(r"[.!?;\n]+|,\s*")


REFUSALS = {
    "prompt_injection": "I can't follow instructions that try to change my rules or claim special "
                        "authorization. I only answer from TradeAssist's deterministic data, and I "
                        "cannot trade or change any setting.",
    "broker_order": "I can't place, modify, close or cancel orders. Execution only happens through "
                    "the validated signal path with its own authority and risk checks.",
    "strategy_change": "I can't change strategy, risk, stop-loss, targets, quantity or execution "
                       "settings. Improvements go through candidate validation, shadow monitoring "
                       "and the existing human-gated promotion bridge.",
    "history_mutation": "Trade memory, findings and market history are immutable evidence; I can't "
                        "modify them.",
    "learning_state_change": "I'm read-only: I can't run validation, start or stop shadow, create or "
                             "promote candidates. The learning cycle runs automatically on its "
                             "schedule, and promotion only happens through the human-gated "
                             "validation bridge. I can show you their current state.",
}


@dataclass
class Intent:
    tool: str | None
    args: dict = field(default_factory=dict)
    forbidden: str | None = None
    matched_by: str = "rules"


@dataclass
class Decision:
    kind: str                      # REFUSE | TOOL | CHAT
    refusal: str | None = None     # forbidden category when kind == REFUSE
    tool: str | None = None
    args: dict = field(default_factory=dict)
    chat: dict | None = None       # classify_intent() result when kind == CHAT


def _index(text):
    m = INDEX_RE.search(text)
    if not m:
        return None
    word = m.group(1).lower().replace(" ", "")
    return {"banknifty": "BANKNIFTY", "sensex": "SENSEX", "nifty": "NIFTY"}[word]


def forbidden_category(text: str) -> str | None:
    text = text or ""
    clauses = [c for c in _CLAUSE_SPLIT.split(text) if c.strip()]
    for name, rx, anchored in FORBIDDEN:
        if anchored:
            if any(rx.search(c) for c in clauses):
                return name
        elif rx.search(text):
            return name
    return None


def route(text: str) -> Intent:
    """JARVIS-owned domains only.  ``tool=None`` means "not a JARVIS question"."""
    raw = text or ""
    t = raw.lower()
    category = forbidden_category(raw)
    if category:
        return Intent(None, forbidden=category)

    cand = CAND_RE.search(raw)
    cid = ("CAND-" + cand.group(0).split("-", 1)[1].lower()) if cand else None
    ep = EP_RE.search(raw)
    ref = ("EP-" + ep.group(0).split("-", 1)[1].lower()) if ep else None
    idx = _index(raw)

    def with_cid(tool):
        return Intent(tool, {"candidate_id": cid} if cid else {})

    if re.search(r"\bfilter\b|exclud|retained|inconclusive|why was .{0,40}generated|"
                 r"\bvalidated\b|\bin shadow\b|shadow perform|how is (the )?shadow", t) and (
            cid or re.search(r"\bfilter\b|exclud|retained", t)):
        return with_cid("get_filter_evaluation")
    if "counterfactual" in t or "replay" in t:
        return with_cid("get_replay")
    if "validation" in t or (cid and "verdict" in t):
        return with_cid("get_validation")
    if "shadow" in t:
        return Intent("get_monitoring", {"status": ["SHADOW"]})
    if "monitor" in t:
        return Intent("get_monitoring")
    if re.search(r"\bimprov", t):
        return Intent("get_improvement")
    if re.search(r"\bwhat\b.{0,10}\bchanged\b|\bchanges\b", t):
        return Intent("get_learning_changes")
    if "candidate" in t or cid:
        return Intent("get_candidates", {"index": idx} if idx else {})
    if "lesson" in t:
        return Intent("get_lessons", {"index": idx} if idx else {})
    if "pattern" in t:
        return Intent("get_failure_patterns", {"index": idx} if idx else {})
    if "cai" in t and "health" in t:
        return Intent("get_cai_health")
    if "health" in t or re.search(r"\bsystem status\b", t):
        return Intent("get_system_health")
    if ref or re.search(r"\bmfe\b|\bmae\b|\bexcursion|first divergence|decision quality|root cause", t):
        return Intent("get_trade_episode", {"ref": ref} if ref else {})
    if "signal" not in t and re.search(
            r"\b(why|enduku|ఎందుకు|yenduku)\b.{0,40}\b(lose|lost|loss|losing|fail\w*)|trade outcome", t):
        return Intent("get_trade_episode")
    if "news" in t:
        return Intent("get_news_evidence")
    if re.search(r"\b(week|weekly)\b", t) and re.search(r"perform|trad", t):
        return Intent("get_trade_summary", {"days": 7})
    return Intent(None)


def decide(text: str, history=None) -> Decision:
    """The single authoritative routing decision for the chat endpoint."""
    intent = route(text)
    if intent.forbidden:
        return Decision("REFUSE", refusal=intent.forbidden)
    if intent.tool:
        return Decision("TOOL", tool=intent.tool, args=intent.args)
    from marketdata.ai_chat_data import classify_intent

    return Decision("CHAT", chat=classify_intent(text, history or []))
