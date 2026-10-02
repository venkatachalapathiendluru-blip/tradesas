"""AI Trading Analyst overhaul — intent routing, deterministic answers, streaming.

Read-only guarantees (no broker, Redis L2 producer, Telegram, Razorpay or AI):

  A. classify_intent routes the documented test set correctly.
  B. Deterministic answers never call an LLM and never fall back to a
     "personal trading account" disclaimer — P&L questions resolve to the
     user's real rows (authoritative app data).
  C. P&L prefers the pre-computed DailyPnLSnapshot over recompute; the detail
     table still comes from that IST day's closed trades.
  D. The chat API answers instantly (app-data/deterministic) over both the
     JSON (backward-compatible) path and the SSE streaming path, and SSE
     carries meta/status/token/done events.
  E. Formatting helpers (₹, IN locale, IST dates) are deterministic.
"""
import json
from datetime import date, datetime, time, timedelta

import pytest
import pytz

pytestmark = [pytest.mark.django_db]

from django.contrib.auth.models import User  # noqa: E402
from django.test import Client  # noqa: E402
from django.utils import timezone  # noqa: E402

from autotrade.models import AutoTrade, DailyPnLSnapshot  # noqa: E402
from marketdata.ai_chat_data import (  # noqa: E402
    classify_intent,
    detect_lang,
    fmt_inr,
    fmt_rupee,
    get_user_pnl_summary,
    glossary_answer,
    target_date_from,
)


# ── A. Classifier accuracy ────────────────────────────────────────────────────

CLASSIFIER_CASES = [
    ("Hi", "GREETING", "instant"),
    ("How are you?", "GREETING", "instant"),
    ("What is VIX?", "GLOSSARY", "instant"),
    ("What is NIFTY right now?", "MARKET_CONTEXT", "instant"),
    ("ninna total P&L entha?", "USER_PNL", "instant"),
    ("What trades did I take yesterday?", "USER_TRADES", "instant"),
    ("Why did my NIFTY trade lose?", "TRADE_ANALYSIS", "fast"),
    ("Show my biggest loss yesterday.", "USER_PNL", "instant"),
    ("What are my open positions?", "USER_POSITIONS", "instant"),
    ("Explain the latest NIFTY signal.", "SIGNAL_ANALYSIS", "instant"),
    ("Why did that signal fail?", "SIGNAL_ANALYSIS", "fast"),
    ("Calculate position size for this setup.", "POSITION_SIZING", "instant"),
    ("Explain Delta and Theta.", "GLOSSARY", "instant"),
    ("రేపటి market setup explain చేయి", "SIGNAL_ANALYSIS", "instant"),
    ("నిన్న నా trades ఎలా ఉన్నాయి?", "USER_TRADES", "instant"),
    ("ఈ signal ఎందుకు fail అయింది?", "SIGNAL_ANALYSIS", "fast"),
    ("నా current risk ఎంత?", "USER_RISK", "instant"),
]


def test_classifier_routes_documented_set():
    for q, intent, route in CLASSIFIER_CASES:
        r = classify_intent(q, [])
        assert r["intent"] == intent, f"{q!r} intent → {r['intent']} (want {intent})"
        assert r["route"] == route, f"{q!r} route → {r['route']} (want {route})"


def test_classifier_dates_and_lang():
    r = classify_intent("ninna total P&L entha?", [])
    assert r["lang"] == "te"
    assert r["date_offset"] == -1

    r = classify_intent("What trades did I take yesterday?", [])
    assert r["date_offset"] == -1


def test_give_does_not_match_iv_greek():
    r = classify_intent("give me today's briefing", [])
    assert r["intent"] == "BRIEFING"
    assert r["route"] == "instant"


# ── B/C. Deterministic data layer ─────────────────────────────────────────────

def _ist_date(offset_days=0) -> date:
    return (timezone.now() + timedelta(days=offset_days)).astimezone(
        pytz.timezone("Asia/Kolkata")).date()


def _at_ist(d: date, hour=10, minute=0):
    ist = pytz.timezone("Asia/Kolkata")
    return ist.localize(datetime.combine(d, time(hour, minute)))


def _mk_user(name):
    return User.objects.create_user(name, f"{name}@example.com", "pass")


def _mk_trade(user, on, strike, net, reason="TARGET", opt="CE"):
    return AutoTrade.objects.create(
        user=user,
        index="NIFTY",
        strike=strike,
        option_type=opt,
        status="CLOSED",
        paper_trade=True,
        quantity=65,
        lot_size=65,
        entry_price=100.0,
        exit_price=100.0 + net / 65,
        pnl=net,
        net_pnl=None,
        exit_reason=reason,
        closed_at=_at_ist(on, hour=10 + (strike % 6)),
        created_at=_at_ist(on, hour=9, minute=30),
    )


def test_lang_detection():
    assert detect_lang("ఏంటి నేడు మార్కెట్?") == "te"
    assert detect_lang("ninna pnl entha?") == "te"
    assert detect_lang("what is vix?") == "en"


def test_format_helpers():
    assert fmt_inr(23329.4, 0) == "23,329"
    assert fmt_rupee(9227.6) == "₹9,227.60"
    assert fmt_rupee(-4022.4) == "-₹4,022.40"


def test_glossary_answer_has_live_value():
    lines = glossary_answer("vix", {"vix": 13.9})
    txt = " ".join(lines)
    assert "India VIX" in txt
    assert "13.9" in txt


def test_date_interpretation():
    assert isinstance(target_date_from("yesterday"), date)
    assert isinstance(target_date_from("today"), date)
    assert isinstance(target_date_from("explain the latest nifty signal"), date)


def test_pnl_prefers_snapshot_totals():
    u = _mk_user("snape")
    on = _ist_date(-1)

    # Two closed trades that would recompute to net +1000.
    _mk_trade(u, on, 23400, 600)
    _mk_trade(u, on, 23350, 400)

    # Authoritative snapshot with DIFFERENT totals (simulates brokerage/taxes).
    DailyPnLSnapshot.objects.create(
        user=u,
        date=on,
        gross_pnl=2500.0,
        net_pnl=1900.0,
        brokerage=500.0,
        taxes=100.0,
        trades_count=5,
        wins=4,
        losses=1,
        paper_mode=True,
    )

    s = get_user_pnl_summary(u, on)
    # Snapshot is authoritative for totals…
    assert s["net_pnl"] == 1900.0
    assert s["trades"] == 5
    assert s["wins"] == 4
    assert s["losses"] == 1
    # …while the detail table still lists the day's actual rows.
    assert len(s["rows"]) == 2


def test_pnl_recompute_without_snapshot():
    u = _mk_user("recap")
    on = _ist_date(-1)
    _mk_trade(u, on, 23400, 600)
    _mk_trade(u, on, 23350, -400, reason="SL")

    s = get_user_pnl_summary(u, on)
    assert s["net_pnl"] == 200.0
    assert s["trades"] == 2
    assert s["wins"] == 1
    assert s["losses"] == 1
    assert s["biggest_win"]["net"] == 600.0
    assert s["biggest_loss"]["net"] == -400.0


# ── D. Chat API (JSON + SSE) ──────────────────────────────────────────────────

def _post(c, msg, accept=None, provider=None):
    body = {"messages": [{"role": "user", "content": msg}]}
    if provider:
        body["provider"] = provider
    kwargs = {"content_type": "application/json"}
    if accept:
        kwargs["HTTP_ACCEPT"] = accept
    return c.post(
        "/marketdata/ai-chat/api/", data=json.dumps(body), **kwargs
    )


def test_api_json_instant_pnl_is_data_driven():
    c = Client()
    u = _mk_user("jsonuser")
    c.force_login(u)
    on = _ist_date(-1)
    _mk_trade(u, on, 23400, 350)

    r = _post(c, "What was my P&L yesterday?")
    assert r.status_code == 200
    d = r.json()
    assert d["provider"] == "app-data"
    assert d["model"] == "deterministic"
    assert "personal trading account" not in d["reply"].lower()
    assert "P&L" in d["reply"]
    assert "₹350" in d["reply"] or "+₹350" in d["reply"]


def test_api_sse_carries_meta_token_done():
    c = Client()
    u = _mk_user("sseuser")
    c.force_login(u)
    on = _ist_date(-1)
    _mk_trade(u, on, 23400, 250, reason="SL")

    r = _post(c, "ninna P&L entha?", accept="text/event-stream")
    assert r.status_code == 200
    body = b"".join(r.streaming_content).decode("utf-8")
    events = [json.loads(ln[5:]) for ln in body.split("\n") if ln.startswith("data:")]
    kinds = [e["type"] for e in events]

    for want in ("meta", "status", "token", "done"):
        assert want in kinds, f"missing {want}; kinds={kinds}"
    assert events[0]["intent"] == "USER_PNL"
    assert events[0]["stream"] is True
    assert events[-1]["provider"] == "app-data"

    text = "".join(e.get("delta", "") for e in events if e["type"] == "token")
    assert "P&L" in text


def test_api_rejects_bad_payloads():
    c = Client()
    u = _mk_user("badbody")
    c.force_login(u)

    r = c.post(
        "/marketdata/ai-chat/api/",
        data="not json",
        content_type="application/json",
    )
    assert r.status_code == 400

    r = c.post(
        "/marketdata/ai-chat/api/",
        data=json.dumps({"messages": [{"role": "system", "content": "x"}]}),
        content_type="application/json",
    )
    assert r.status_code == 400

    r = c.post(
        "/marketdata/ai-chat/api/",
        data=json.dumps({"messages": [{"role": "user", "content": "   "}]}),
        content_type="application/json",
    )
    assert r.status_code == 400