"""Official calls — the one trade call per index a subscriber is given.

Why (2026-10-20 review): subscribers saw ~12.6 signals a day from 7 engines
(4.4 per index-day, up to 8), including engines AutoTrade itself refuses to
trade (SHADOW stage) and a second engine's signal on an index that was
already in a trade. Engine "confidence" did not separate winners from losers
(50-90 scores all won 45-50 %), so it cannot be the filter. Replayed on the
93 graded signals of 8-19 Oct: 49 official calls, 53 % win, +121 % summed
P&L, vs 48 % win for everything; same-index stacked signals 55 % / -21 %.

A signal is an official call when:
  0. it was made at or after 09:55 IST (opening-noise window, 21 Oct 2026);
  1. its engine is at PAPER or LIVE stage (autotrade.services.engine_stage) —
     shadow engines are research: graded and listed, never called;
  2. it is not a same-contract duplicate (``[DUP-CONTRACT #`` marker);
  3. its index has no official call still open at that moment, same IST day
     (open = not yet resolved). A later signal while one is open is not a new
     instruction — same side it is already in, opposite side is a conflict.

Display and alerts only: AutoTrade keeps its own gates. Stage is today's
stage, so a re-staged engine changes which past rows count as official.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date

import pytz

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")
DUP_MARKER = "[DUP-CONTRACT #"


def _callable_engines():
    """Engines whose stage lets them be called (PAPER or LIVE)."""
    from autotrade.services.engine_stage import ENGINES, SHADOW, stage_info

    out = set()
    for eng in ENGINES:
        try:
            if stage_info(eng)["stage"] != SHADOW:
                out.add(eng)
        except Exception as exc:  # stage lookup must never break a page or alert
            logger.warning("official_call: stage lookup failed for %s: %s", eng, exc)
    return out


OPENING_WINDOW_FROM = date(2026, 10, 22)


def _in_opening_window(generated_at) -> bool:
    """Signals made before the opening-noise end (autotrade buyer_protection
    OPENING_NOISE_END, 09:55 IST) are graded but never official: automated
    entries refuse them, so alerting them would announce calls nobody trades
    (21 Oct 2026: 09:30–09:40 calls went 1 win / 5 losses)."""
    from autotrade.services.buyer_protection import OPENING_NOISE_END

    t = generated_at.astimezone(IST)
    # Forward only: calls already announced (21 Oct and earlier) stay official,
    # wins and losses alike — the track record is never rewritten.
    if t.date() < OPENING_WINDOW_FROM:
        return False
    return t.hour >= 9 and (t.hour, t.minute) < OPENING_NOISE_END


def official_ids(signals, engines=None) -> set:
    """Ids of the official calls among ``signals`` (CE/PE TradeSignals).

    Pass every signal of the index-days being judged: whether a call is open
    depends on the earlier signals of the same index and day.
    """
    engines = _callable_engines() if engines is None else engines
    by_day = defaultdict(list)
    for s in signals:
        if s.direction in ("CE", "PE") and s.generated_at:
            by_day[(s.index, s.generated_at.astimezone(IST).date())].append(s)
    ids = set()
    for rows in by_day.values():
        calls = []
        for s in sorted(rows, key=lambda r: (r.generated_at, r.id)):
            if (s.strategy_source or "").upper() not in engines:
                continue
            if (s.reason or "").startswith(DUP_MARKER):
                continue
            if _in_opening_window(s.generated_at):
                continue   # tracked, never called (see _in_opening_window)
            if any(c.outcome == "PENDING" or (c.resolved_at and c.resolved_at > s.generated_at)
                   for c in calls):
                continue
            calls.append(s)
            ids.add(s.id)
    return ids


# ── Engine consensus (21 Oct 2026) ──────────────────────────────────────────
# One call per index stays the rule; every OTHER engine (any stage, shadow
# included, same-contract duplicates too) that fired on the same index in the
# CONSENSUS_WINDOW_MIN before the call is shown as backing or conflict.
# 8–21 Oct, 66 calls: backed 58 % win / +4.9 % avg vs alone 50 % / +1.4 %;
# conflict n=1. Alone calls were still profitable, so this is shown and
# replay-tracked (signal_replay FILTERS "backed"), never used to block.
CONSENSUS_WINDOW_MIN = 15


def consensus_map(signals) -> dict:
    """{signal_id: {"agree": [engine, …], "conflict": [engine, …]}} for every
    CE/PE signal in ``signals``, from the other engines' signals in the list
    (same index, same IST day, [t − window, t + 1 min]). Causal: an alert
    reads only engines that had already fired."""
    import datetime as _dt

    win = _dt.timedelta(minutes=CONSENSUS_WINDOW_MIN)
    by_day = defaultdict(list)
    for s in signals:
        if s.direction in ("CE", "PE") and s.generated_at:
            by_day[(s.index, s.generated_at.astimezone(IST).date())].append(s)
    out = {}
    for rows in by_day.values():
        for s in rows:
            eng = (s.strategy_source or "TREND").upper()
            agree, conflict = set(), set()
            for o in rows:
                oeng = (o.strategy_source or "TREND").upper()
                if o.id == s.id or oeng == eng:
                    continue
                if s.generated_at - win <= o.generated_at <= s.generated_at + _dt.timedelta(minutes=1):
                    (agree if o.direction == s.direction else conflict).add(oeng)
            out[s.id] = {"agree": sorted(agree), "conflict": sorted(conflict - agree)}
    return out


def consensus_for(signal) -> dict:
    """consensus_map for one signal, reading its index-day from the DB."""
    from accounts.models import TradeSignal

    day = signal.generated_at.astimezone(IST).date()
    rows = {s.id: s for s in TradeSignal.objects.filter(
        index=signal.index, direction__in=["CE", "PE"], generated_at__date=day)}
    rows[signal.id] = signal
    return consensus_map(rows.values()).get(signal.id, {"agree": [], "conflict": []})


def consensus_text(c: dict) -> str:
    """'Backed by Option Chain, Volume Profile' · 'Conflict: Harmonics on the
    other side' · 'No other engine agrees'."""
    from autotrade.signal_tracking import source_label

    agree = [source_label(e) for e in (c or {}).get("agree", [])]
    conflict = [source_label(e) for e in (c or {}).get("conflict", [])]
    if conflict:
        return ("Mixed: " if agree else "Conflict: ") + ", ".join(conflict) + " on the other side" + (
            f" · backed by {', '.join(agree)}" if agree else "")
    if agree:
        return "Backed by " + ", ".join(agree)
    return "No other engine agrees"


def is_official(signal, engines=None) -> bool:
    """Is ``signal`` an official call? Reads its index-day's earlier signals."""
    from accounts.models import TradeSignal

    if signal.direction not in ("CE", "PE") or not signal.generated_at:
        return False
    day = signal.generated_at.astimezone(IST).date()
    same_day = TradeSignal.objects.filter(
        index=signal.index, direction__in=["CE", "PE"],
        generated_at__date=day, generated_at__lte=signal.generated_at,
    )
    rows = {s.id: s for s in same_day}
    rows[signal.id] = signal
    return signal.id in official_ids(rows.values(), engines)
