"""
"All news in simple bullets" — one short line per market story, in the
reader's language, grouped by theme. Built only from what is already stored
(NewsAIBriefing summaries + their translations), so the button is instant and
never calls the model. A story whose translation is missing shows its English
headline and is queued for translation (reader path).
"""
from __future__ import annotations

import re
from datetime import timedelta

import pytz
from django.utils import timezone

from marketdata.news_ai.service import _FOREIGN_RE

IST = pytz.timezone("Asia/Kolkata")
WINDOW = timedelta(hours=24)
MAX_ITEMS = 60

THEME_NAMES = {
    "te": {"RBI_POLICY": "RBI & వడ్డీ రేట్లు", "FED_POLICY": "అమెరికా Fed", "USD_INR": "రూపాయి & డాలర్",
           "CRUDE_OIL": "క్రూడ్ ఆయిల్", "FII_FLOW": "విదేశీ పెట్టుబడులు (FII)", "GEOPOLITICAL": "అంతర్జాతీయ ఉద్రిక్తతలు",
           "TRADE_WAR": "టారిఫ్‌లు & వాణిజ్యం", "US_MARKETS": "అమెరికా మార్కెట్లు", "GLOBAL_CUES": "గ్లోబల్ మార్కెట్లు",
           "DOMESTIC_MACRO": "భారత ఆర్థిక వ్యవస్థ", "EARNINGS": "కంపెనీ ఫలితాలు", "BANKING": "బ్యాంకులు",
           "BUDGET": "బడ్జెట్", "MONSOON": "రుతుపవనాలు", "LIQUIDITY": "IPOలు & నిధుల ప్రవాహం", "GOLD": "బంగారం",
           "_OTHER": "ఇతర మార్కెట్ వార్తలు"},
    "en": {"_OTHER": "Other market news"},
}
UI = {
    "te": {"title": "అన్ని వార్తలు · సులభంగా", "copy": "కాపీ", "copied": "కాపీ అయింది",
           "translating": "{n} వార్తలు అనువాదం అవుతున్నాయి — మళ్ళీ తెరిస్తే తెలుగులో కనిపిస్తాయి.",
           "empty": "గత 24 గంటల్లో మార్కెట్ వార్తలు లేవు.",
           "note": "AI సారాంశం · సమాచారం మాత్రమే, ట్రేడింగ్ సలహా కాదు."},
    "en": {"title": "All news · in simple words", "copy": "Copy", "copied": "Copied",
           "translating": "{n} stories are still being translated — reopen to see them in your language.",
           "empty": "No market news in the last 24 hours.",
           "note": "AI summaries · information only, not trading advice."},
}


def _first_sentence(text, limit=170):
    text = " ".join((text or "").split())
    m = re.search(r"^(.{25,}?[.!?।])(\s|$)", text)
    out = m.group(1) if m else text
    return out if len(out) <= limit else out[:limit].rsplit(" ", 1)[0] + "…"


def build(lang="te", now=None):
    from marketdata.news_ai.service import attach_briefings, queue_localizations
    from marketdata.news_engine import CATEGORY_IMPACT, get_news_intelligence
    from marketdata.news_themes import LABELS as EN_THEMES
    from marketdata.models import NewsAIBriefing

    now = now or timezone.now()
    arts = [a for a in get_news_intelligence()["articles"]
            if a.get("is_market_relevant", True)
            and (a.get("published_at") is None or a["published_at"] >= now - WINDOW)]
    arts.sort(key=lambda a: a.get("published_at") or now, reverse=True)
    arts = arts[:MAX_ITEMS]
    attach_briefings(arts, lang)

    names = {**EN_THEMES, **THEME_NAMES["en"], **THEME_NAMES.get(lang, {})}
    groups, missing_keys, bad_keys = {}, [], []
    for a in arts:
        ai = a.get("ai") or {}
        done = ai.get("status") == "COMPLETED"
        if lang == "en":
            text, translated = (_first_sentence(ai.get("summary")) if done else a["title"]), True
        elif done and ai.get("is_localized") and not _FOREIGN_RE.search(ai.get("summary") or ""):
            text, translated = _first_sentence(ai.get("summary")), True
        elif done and ai.get("is_localized"):
            # Stored before the foreign-word check — show English, redo it.
            text, translated = a["title"], False
            bad_keys.append(a.get("key"))
        else:
            text, translated = a["title"], False
            if done:
                missing_keys.append(a.get("key"))
        cats = [c for c in (a.get("categories") or []) if c in CATEGORY_IMPACT]
        cat = max(cats, key=lambda c: CATEGORY_IMPACT[c]) if cats else "_OTHER"
        groups.setdefault(cat, []).append({
            "dir": a.get("sentiment") or "NEUTRAL",
            "text": text,
            "translated": translated,
            "source": a.get("source") or "",
            "time": a["published_at"].astimezone(IST).strftime("%d %b %H:%M") if a.get("published_at") else "",
            "url": a.get("url") or "",
        })

    for b in NewsAIBriefing.objects.filter(item__key__in=set(bad_keys)):
        loc = dict(b.localized or {})
        loc.pop(lang, None)
        loc.pop(f"{lang}:why", None)
        b.localized = loc
        b.save(update_fields=["localized"])
    missing_keys += bad_keys
    if missing_keys:
        briefs = NewsAIBriefing.objects.filter(item__key__in=set(missing_keys))
        queue_localizations(list(briefs), lang)

    order = sorted(groups, key=lambda c: (c == "_OTHER", -len(groups[c]), -CATEGORY_IMPACT.get(c, 0)))
    ui = UI.get(lang, UI["en"])
    return {
        "lang": lang,
        "ui": ui,
        "groups": [{"key": c, "label": names.get(c, c.replace("_", " ").title()), "items": groups[c]} for c in order],
        "count": len(arts),
        "bull": sum(1 for a in arts if a.get("sentiment") == "BULLISH"),
        "bear": sum(1 for a in arts if a.get("sentiment") == "BEARISH"),
        "pending_note": ui["translating"].format(n=len(missing_keys)) if missing_keys else "",
    }
