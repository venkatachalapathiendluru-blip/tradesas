"""Close → open news window for the News page (display only).

Collects every major story from the last Indian close (e.g. Friday 15:30 IST)
until the next open (e.g. Monday 09:15) and reads how it is likely to affect
that open. The live RSS bundle only keeps 36 h, so this reads the stored
``NewsFlowItem`` rows (persisted every 3 min by Celery) and re-scores them with
the current rules — rows stored before a rule fix keep stale labels.

Never a signal input: it is news context for planning the next session.
"""
from __future__ import annotations

import datetime as _dt
import logging
import re
from collections import defaultdict

from django.core.cache import cache

logger = logging.getLogger(__name__)

CACHE_TTL = 180          # Celery refresh_news_engine prewarms every 3 min
MAJOR_MIN_SCORE = 2.5    # same cut as news_engine.NEWS_AGAINST_MIN_SCORE
MAJOR_MIN_IMPACT = 60    # news_engine.IMPACT_HIGH_THRESHOLD
MAX_STORIES = 40
LEAN_MIN_SHARE = 0.20    # same rule as news_flow.FLOW_MIN_EDGE_SHARE
LEAN_MIN_EDGE = 2.5      # one strong story's worth
GAP_CUE_PCT = 0.2        # overnight_monitor.FAVOUR_PCT
# A story in the last minutes of the session is barely in the closing price:
# 21 Oct 2026, "ship attacked near the Strait of Hormuz" (15:26, impact 70)
# fell 4 min before the close and was left out of the next open's read.
LATE_SESSION_MIN = 15

# Recaps of the session that just closed ("Market wrap: top gainers", "Sensex,
# Nifty rebound 1%", "Rupee posts weekly fall") describe moves already in the
# closing price — shown, but never counted toward the next open's lean.
_RECAP_SUBJECT = re.compile(
    r"\b(sensex|nifty|d-street|dalal street|indian (?:stock |share )?markets?|stock market|"
    r"rupee|india(?:n)? bonds?|bond yields?|market wrap|closing bell|stocks?|shares)\b")
_RECAP_MOVE = re.compile(
    r"\b(rebound\w*|rall(?:y|ies|ied)|relief rally|ends?|ended|closes?|closed|settles?|"
    r"weekly|week's|losing (?:streak|run)|winning (?:streak|run)|gainers|losers|wrap|"
    r"heavy lifting|extends?|posts?|snaps?|breaks?|top (?:gainers|losers)|performance|"
    r"surge[sd]?|slump\w*|tumble\w*|jump(?:s|ed)?)\b")
_SECTOR_NAMES = {"IT": "IT", "FMCG": "FMCG", "OIL_GAS": "Oil & Gas", "PSU_BANK": "PSU banks"}


def is_recap(title):
    t = (title or "").lower()
    return bool(_RECAP_SUBJECT.search(t) and _RECAP_MOVE.search(t)) and not re.search(
        r"\b(will|may|could|likely|expected|outlook|ahead|next week|tomorrow|monday)\b", t)


def sector_name(s):
    return _SECTOR_NAMES.get(s, s.replace("_", " ").title())


def window_for(now):
    """(start, end, mode) of the close → open window at ``now`` (IST).

    mode "OVERNIGHT": market closed — last close → now (the open is ahead).
    mode "OPENED": in session — previous close → today's 09:15 (what set the open).
    """
    from marketdata.holidays import is_trading_day
    from marketdata.overnight_monitor import IST, last_india_close

    now = now.astimezone(IST)
    start = last_india_close(now)
    mins = now.hour * 60 + now.minute
    if is_trading_day(now.date()) and 555 <= mins < 930:
        return start, IST.localize(_dt.datetime.combine(now.date(), _dt.time(9, 15))), "OPENED"
    return start, now, "OVERNIGHT"


def next_open(now):
    from marketdata.holidays import is_trading_day
    from marketdata.overnight_monitor import IST

    now = now.astimezone(IST)
    day = now.date()
    if now.hour * 60 + now.minute >= 555:
        day += _dt.timedelta(days=1)
    for _ in range(15):
        if is_trading_day(day):
            break
        day += _dt.timedelta(days=1)
    return IST.localize(_dt.datetime.combine(day, _dt.time(9, 15)))


def _rescore(item):
    """Current-rule labels for a stored row (title + stored excerpt)."""
    from marketdata.news_engine import _categories, _impact_article, _relevance, _score, _sectors

    title, summ = item.title or "", (item.excerpt or "")[:400]
    sentiment, score, reason = _score(title, summ)
    cats, secs = _categories(title, summ), _sectors(title, summ)
    ok, _rel = _relevance(title, summ, tuple(cats), tuple(secs))
    if item.llm_relevant is False:          # the AI read already ruled it out
        ok = False
    if not ok:
        sentiment, score, reason = "NEUTRAL", 0.0, ""
    a = {"title": title, "summary": summ, "sentiment": sentiment, "score": score,
         "categories": cats, "sectors": secs, "is_market_relevant": ok,
         "published_at": item.published_at or item.first_seen, "weight": 1.0}
    a["impact"] = _impact_article(a)
    a.update(url=item.url, source=item.source, reason=reason)
    return a


def _vgen():
    """Bumped on every verdict submit, so a new Claude read shows immediately."""
    try:
        from marketdata.news_verdict import generation

        return generation()
    except Exception:
        return 0


def is_major(a):
    from marketdata.news_engine import MACRO_CATS

    if not a["is_market_relevant"]:
        return False
    s = abs(float(a["score"] or 0))
    return (s >= MAJOR_MIN_SCORE or a["impact"] >= MAJOR_MIN_IMPACT
            or (s >= 2 and set(a["categories"]) & MACRO_CATS))


def news_lean(stories):
    bull = sum(abs(a["score"]) for a in stories if a["sentiment"] == "BULLISH")
    bear = sum(abs(a["score"]) for a in stories if a["sentiment"] == "BEARISH")
    edge, total = bull - bear, bull + bear
    if total == 0:
        lean = "NONE"
    elif abs(edge) < LEAN_MIN_EDGE or abs(edge) < LEAN_MIN_SHARE * total:
        lean = "MIXED"
    else:
        lean = "BULLISH" if edge > 0 else "BEARISH"
    return lean, round(bull, 1), round(bear, 1)


def open_read(lean, gap):
    """One-line read of the open from news lean + global implied gap (%)."""
    g_up = gap is not None and gap >= GAP_CUE_PCT
    g_dn = gap is not None and gap <= -GAP_CUE_PCT
    gtxt = f"global markets imply {gap:+.2f}%" if gap is not None else ""
    if lean == "BEARISH" and g_dn:
        return "BEARISH", f"Gap-down risk — news and global markets both lean bearish ({gtxt}). Favours PE buyers at the open; CE buyers wait for the first 15 minutes to settle."
    if lean == "BULLISH" and g_up:
        return "BULLISH", f"Gap-up setup — news and global markets both lean bullish ({gtxt}). Favours CE buyers; don't chase an opening spike above the entry zone."
    if (lean == "BEARISH" and g_up) or (lean == "BULLISH" and g_dn):
        return "MIXED", f"Conflict — news leans {lean.lower()} but {gtxt}. Expect a choppy open: no trade in the first 15 minutes, then follow the side that holds the CPR."
    if lean in ("BEARISH", "BULLISH"):
        side = "PE" if lean == "BEARISH" else "CE"
        tail = f"; {gtxt}" if gtxt else ""
        return lean, f"News leans {lean.lower()}{tail}. Mild {side} bias for the open — confirm with the first 15-minute candle."
    if g_up or g_dn:
        return ("BULLISH" if g_up else "BEARISH"), f"News has no clear edge; {gtxt}, so global cues set the open."
    return "NEUTRAL", "No strong cue from news or global markets — a flat-to-mild open is likely; trade the levels, not the headlines."


def build(now=None, index="NIFTY", force=False):
    """Close → open news window. Cached; Celery prewarms it with the news refresh."""
    from marketdata.overnight_monitor import IST

    now = (now or _dt.datetime.now(IST)).astimezone(IST)
    start, end, mode = window_for(now)
    key = f"news_since_close:v5:{_vgen()}:{index}:{start:%Y%m%d}:{mode}"
    hit = None if force else cache.get(key)
    if hit and (mode == "OPENED"            # the pre-open window is fixed once the market opens
                or (now - hit["built_at"]).total_seconds() < CACHE_TTL):
        return hit

    from marketdata.models import NewsFlowItem
    from marketdata.news_themes import LABELS, NOTES

    from marketdata.news_verdict import effective_for_item

    late_from = start - _dt.timedelta(minutes=LATE_SESSION_MIN)
    rows = (NewsFlowItem.objects.filter(published_at__gte=late_from, published_at__lt=end)
            .select_related("verdict").order_by("published_at"))
    seen, stories = set(), []
    for it in rows.iterator():
        t = " ".join((it.title or "").lower().split())
        if t in seen:                       # same story syndicated under another URL
            continue
        seen.add(t)
        stories.append(effective_for_item(it, _rescore(it)))     # Claude's read once done

    relevant = [a for a in stories if a["is_market_relevant"]]
    recaps = [a for a in relevant if a["sentiment"] != "NEUTRAL" and is_recap(a["title"])]
    major = [a for a in relevant if is_major(a) and not is_recap(a["title"])]
    lean, bull_w, bear_w = news_lean(major)

    gap, cues = None, []
    try:
        from marketdata.overnight_monitor import build_monitor

        mon = build_monitor(index, now=now)
        gap, cues = mon.get("implied_gap_pct"), mon.get("cues") or []
    except Exception as exc:
        logger.warning("news since close: global cues unavailable: %s", exc)
    read_dir, read_text = open_read(lean, gap)

    # Themes: what the major stories are about and what that means for buyers
    by_cat = defaultdict(list)
    for a in major:
        for c in a["categories"][:1]:
            by_cat[c].append(a)
    themes = []
    for c, items in by_cat.items():
        net = sum(a["score"] for a in items)
        d = "BULLISH" if net >= MAJOR_MIN_SCORE else "BEARISH" if net <= -MAJOR_MIN_SCORE else "NEUTRAL"
        themes.append({"label": LABELS.get(c, c.replace("_", " ").title()), "direction": d,
                       "count": len(items), "note": NOTES.get((c, d), "")})
    themes.sort(key=lambda t: (-t["count"], t["label"]))

    # Sectors hit by the directional relevant stories
    sec = defaultdict(float)
    for a in relevant:
        if is_recap(a["title"]):
            continue
        for s in a["sectors"]:
            sec[s] += a["score"]
    sectors = [{"name": sector_name(s), "net": round(v, 1),
                "direction": "BULLISH" if v > 0 else "BEARISH"}
               for s, v in sorted(sec.items(), key=lambda kv: -abs(kv[1])) if abs(v) >= 2][:6]

    # Timeline by IST day, newest first
    nxt = next_open(now) if mode == "OVERNIGHT" else end
    days = defaultdict(list)
    for a in sorted(major, key=lambda a: a["published_at"], reverse=True)[:MAX_STORIES]:
        p = a["published_at"].astimezone(IST)
        days[p.date()].append({
            "title": a["title"], "url": a["url"], "source": a["source"],
            "time": p.strftime("%H:%M") + (" · before the close" if p < start else ""),
            "sentiment": a["sentiment"],
            "score": a["score"], "impact": a["impact"],
            "claude_note": a.get("claude_note") or "",
            "what": ", ".join([LABELS.get(c, c.replace("_", " ").title()) for c in a["categories"][:2]]
                              + [sector_name(s) for s in a["sectors"][:2]]),
        })
    timeline = []
    for d in sorted(days, reverse=True):
        tag = ""
        if d == start.date():
            tag = "after the close"
        elif d == nxt.date():
            tag = "pre-open"
        timeline.append({"label": d.strftime("%a %d %b"), "tag": tag, "items": days[d]})

    out = {
        "mode": mode,
        "start": start, "end": end, "next_open": nxt,
        "window_label": f"{start:%a %d %b %I:%M %p} → {nxt:%a %d %b %I:%M %p}",
        "hours": round((end - start).total_seconds() / 3600, 1),
        "counts": {
            "stored": len(stories), "relevant": len(relevant), "major": len(major),
            "recap": len(recaps),
            "bull": sum(1 for a in major if a["sentiment"] == "BULLISH"),
            "bear": sum(1 for a in major if a["sentiment"] == "BEARISH"),
            "claude": sum(1 for a in major if a.get("verdict_source") == "claude"),
        },
        "lean": lean, "bull_w": bull_w, "bear_w": bear_w,
        "gap_pct": gap, "cues": cues,
        "read": {"direction": read_dir, "text": read_text},
        "themes": themes[:5], "sectors": sectors, "timeline": timeline,
        # newest major stories, flat — the War Room's compact card
        "latest": [dict(i, day=d["label"]) for d in timeline for i in d["items"]][:5],
        "recaps": [{"title": a["title"], "url": a["url"], "source": a["source"],
                    "sentiment": a["sentiment"],
                    "time": a["published_at"].astimezone(IST).strftime("%a %H:%M")}
                   for a in sorted(recaps, key=lambda a: a["published_at"], reverse=True)[:8]],
        "built_at": now,
    }
    try:
        cache.set(key, out, 60 * 60 * 24 * 4)
    except Exception:
        pass
    return out


# ── "Yesterday close → today close" day-window card (2026-10-13) ─────────────
# A fixed window: news published after the previous session's close up to the
# close of today's session, plus how the market actually moved in that window
# and whether it followed the news lean. Additive — the close→open card above is
# untouched. Counts cover every market-relevant story (so the ▲/▼ tallies read
# like the feed); the lean is computed from the strong (major) stories only.

DAY_WINDOW_TTL = 90          # live NIFTY move refreshes within 90 s
FLAT_DAY_BAND = 0.15         # % — a move this small is "flat", whatever the lean

VERDICT_LABEL = {
    "PENDING": "Open pending",
    "FLAT": "Flat effect",
    "ALIGNED": "News followed",
    "CONFLICT": "News ignored",
    "MIXED": "Mixed cues",
}


def day_window(now):
    """(start, end) of the day card window in IST.

    Trading day → previous session's 15:30 close → today's 15:30 close.
    Weekend/holiday → last closed session's 15:30 → next session's 15:30.
    """
    from marketdata.holidays import is_trading_day
    from marketdata.overnight_monitor import IST, last_india_close

    now = now.astimezone(IST)
    day = now.date()

    def next_close(d):
        x = d
        for _ in range(60):
            if is_trading_day(x):
                return IST.localize(_dt.datetime.combine(x, _dt.time(15, 30)))
            x += _dt.timedelta(days=1)

    if is_trading_day(day):
        prev = day - _dt.timedelta(days=1)
        for _ in range(400):
            if is_trading_day(prev):
                break
            prev -= _dt.timedelta(days=1)
        start = IST.localize(_dt.datetime.combine(prev, _dt.time(15, 30)))
        return start, next_close(day)
    return last_india_close(now), next_close(day)


def _day_move(now, end, index):
    """NIFTY's move (prev close → now/close) for the day window, or None."""
    from marketdata.holidays import is_trading_day
    from marketdata.overnight_monitor import IST

    now = now.astimezone(IST)
    day = now.date()
    trading = is_trading_day(day)
    live = trading and _dt.time(9, 15) <= now.time() < _dt.time(15, 30)
    closed = trading and now.time() >= _dt.time(15, 30)
    if not (live or closed):
        return None
    try:
        from optionchain.data_cache import get as _dc

        _n = _dc(index) or {}
        cp = _n.get("change_pct")
        if _n.get("spot") and cp is not None:
            return round(float(cp), 2)
    except Exception:
        pass
    if closed:
        try:
            from marketdata.open_outlook_log import session_prices

            p = session_prices(index, end.date())
            if p and p.get("prev_close"):
                return round((p["close"] / p["prev_close"] - 1) * 100, 2)
        except Exception:
            pass
    return None


def session_verdict(lean, move_pct, flat=FLAT_DAY_BAND):
    """Did the day follow the news lean? PENDING/FLAT/ALIGNED/CONFLICT/MIXED."""
    if move_pct is None:
        return {
            "verdict": "PENDING", "verdict_label": VERDICT_LABEL["PENDING"], "verdict_css": "warn",
            "read": {"direction": "PENDING",
                     "text": "Market hasn't opened yet — the count since yesterday's close is live; the effect lands as the session trades."},
        }
    if abs(move_pct) < flat:
        return {
            "verdict": "FLAT", "verdict_label": VERDICT_LABEL["FLAT"], "verdict_css": "warn",
            "read": {"direction": "FLAT",
                     "text": f"NIFTY {move_pct:+.2f}% — flat despite a {lean.lower() if lean in ('BULLISH', 'BEARISH') else 'news'} lean. Headlines are background noise until a real break."},
        }
    if lean in ("BULLISH", "BEARISH"):
        hit = (lean == "BEARISH" and move_pct < 0) or (lean == "BULLISH" and move_pct > 0)
        if hit:
            return {
                "verdict": "ALIGNED", "verdict_label": VERDICT_LABEL["ALIGNED"],
                "verdict_css": "up" if lean == "BULLISH" else "dn",
                "read": {"direction": lean,
                         "text": f"NIFTY {move_pct:+.2f}% — {lean.lower()} news followed through today. The lean proved out; respect the move, don't chase."},
            }
        return {
            "verdict": "CONFLICT", "verdict_label": VERDICT_LABEL["CONFLICT"], "verdict_css": "warn",
            "read": {"direction": lean,
                     "text": f"NIFTY {move_pct:+.2f}% against a {lean.lower()} lean — headlines were noise today and the market ignored them."},
        }
    return {
        "verdict": "MIXED", "verdict_label": VERDICT_LABEL["MIXED"], "verdict_css": "warn",
        "read": {"direction": "MIXED",
                 "text": f"News carried no single lean, yet NIFTY moved {move_pct:+.2f}% — other drivers set today's tone."},
    }


def build_day(now=None, index="NIFTY", force=False, move_pct=None):
    """Yesterday close → today close: counts + lean + how the market followed."""
    from marketdata.overnight_monitor import IST

    now = (now or _dt.datetime.now(IST)).astimezone(IST)
    start, end = day_window(now)
    key = f"news_day:v2:{_vgen()}:{index}:{start:%Y%m%d}:{end:%Y%m%d}"
    hit = None if force else cache.get(key)
    if hit and (now - hit["built_at"]).total_seconds() < DAY_WINDOW_TTL:
        return hit

    from marketdata.models import NewsFlowItem
    from marketdata.news_verdict import effective_for_item

    rows = (NewsFlowItem.objects.filter(published_at__gte=start, published_at__lt=end)
            .select_related("verdict").order_by("published_at"))
    seen, stories = set(), []
    for it in rows.iterator():
        t = " ".join((it.title or "").lower().split())
        if t in seen:
            continue
        seen.add(t)
        stories.append(effective_for_item(it, _rescore(it)))

    from marketdata.news_effect import AFFECT_MIN_IMPACT

    # Same population as the page's counts: market news with a real impact
    # (16 Oct: this card showed 48 "neutral" — recaps and impact-5 asides).
    driving = [a for a in stories if a["is_market_relevant"] and not is_recap(a["title"])
               and (a.get("impact") or 0) >= AFFECT_MIN_IMPACT]
    major = [a for a in driving if is_major(a)]
    lean, bull_w, bear_w = news_lean(major)
    bull = sum(1 for a in driving if a["sentiment"] == "BULLISH")
    bear = sum(1 for a in driving if a["sentiment"] == "BEARISH")
    move = move_pct if move_pct is not None else _day_move(now, end, index)
    v = session_verdict(lean, move)

    ist = IST
    try:
        ordered = sorted(major, key=lambda a: a["published_at"] or ist.localize(_dt.datetime(1970, 1, 1)),
                         reverse=True)
    except Exception:
        ordered = sorted(major, key=lambda a: a.get("published_at") or _dt.datetime.now(ist), reverse=True)
    latest = []
    for a in ordered[:3]:
        pub = a.get("published_at")
        latest.append({
            "title": a["title"], "url": a.get("url") or "",
            "sentiment": a["sentiment"], "impact": a.get("impact"),
            "time": pub.astimezone(ist).strftime("%H:%M") if pub else "",
            "claude": a.get("verdict_source") == "claude",
        })

    out = {
        "start": start, "end": end, "move_pct": move,
        "window_label": f"{start:%a %d %b %I:%M %p} → {end:%a %d %b %I:%M %p}",
        "counts": {
            "bullish": bull, "bearish": bear, "neutral": len(driving) - bull - bear,
            "major": len(major),
            "claude": sum(1 for a in major if a.get("verdict_source") == "claude"),
        },
        "lean": lean, "bull_w": bull_w, "bear_w": bear_w,
        "verdict": v["verdict"], "verdict_label": v["verdict_label"],
        "verdict_css": v["verdict_css"], "read": v["read"],
        "latest": latest, "built_at": now,
    }
    try:
        cache.set(key, out, 60 * 60 * 4)
    except Exception:
        pass
    return out
