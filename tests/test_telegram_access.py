"""
Telegram: one paid account must not serve ten people, and every alert must arrive intact.
"""
import datetime
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone

from accounts import telegram_access as acc
from accounts import telegram_format as fmt
from accounts import telegram_service as tg


def _user(name, plan=True, chat=None, **prof_kw):
    from accounts.models import Subscription, UserProfile

    u = User.objects.create_user(name, f"{name}@example.com", "pw")
    if plan:
        Subscription.objects.update_or_create(
            user=u, defaults={"plan": "monthly", "status": "active", "active_until": timezone.now() + datetime.timedelta(days=20)})
    p, _ = UserProfile.objects.get_or_create(user=u)
    if chat:
        p.telegram_chat_id = chat
    for k, v in prof_kw.items():
        setattr(p, k, v)
    p.save()
    return u


@pytest.fixture(autouse=True)
def _clean(db, monkeypatch):
    cache.clear()
    monkeypatch.delenv("TELEGRAM_OWNER_CHAT_ID", raising=False)
    sent = []
    monkeypatch.setattr(tg, "send", lambda chat, text, parse_mode="HTML": sent.append((str(chat), text)) or True)
    monkeypatch.setattr(tg, "_send_keyboard", lambda *a, **k: None)
    return sent


# ── the abuse scenarios ──────────────────────────────────────────────────────

def test_ten_strangers_messaging_the_bot_get_nothing_and_are_not_registered(_clean):
    sent = _clean
    paying = _user("payer", chat="1001")
    for n in range(10):
        tg.handle_command(str(9000 + n), "/start", f"friend{n}")
        tg.handle_command(str(9000 + n), "/predict", f"friend{n}")
    # every stranger got only the "private bot" notice, never a signal or prediction
    assert all("private" in text.lower() for chat, text in sent if chat.startswith("90"))
    assert not any("PREDICTION" in text.upper() or "signal" in text.lower() for chat, text in sent if chat.startswith("90"))
    assert acc.recipients() == ["1001"]                        # still only the paying account
    paying.profile.refresh_from_db()
    assert paying.profile.telegram_chat_id == "1001"           # nobody overwrote a chat id


def test_start_never_overwrites_the_superuser_chat(_clean):
    root = User.objects.create_superuser("root", "r@example.com", "pw")
    from accounts.models import UserProfile

    p, _ = UserProfile.objects.get_or_create(user=root)
    p.telegram_chat_id = "777"
    p.save()
    tg.handle_command("4242", "/start", "stranger")
    p.refresh_from_db()
    assert p.telegram_chat_id == "777"


def test_group_or_channel_cannot_be_linked(_clean):
    u = _user("grp", chat=None)
    tok = acc.create_link_token(u)
    tg.handle_command("-100123456", f"/start {tok}", "x", chat_type="supergroup")
    u.profile.refresh_from_db()
    assert not u.profile.telegram_chat_id
    assert any("private chat" in t for _, t in _clean)
    # even if a group id arrives labelled "private", negative ids are refused
    assert acc.link_chat(tok, "-5", "private") == (False, "not_private")
    assert acc.link_chat(tok, "55", "private") == (True, "ok")   # the token survived the failed attempts


def test_one_telegram_chat_belongs_to_one_account(_clean):
    a, b = _user("acc_a"), _user("acc_b")
    ta, tb = acc.create_link_token(a), acc.create_link_token(b)
    assert acc.link_chat(ta, "555", "private") == (True, "ok")
    assert acc.link_chat(tb, "555", "private") == (False, "taken")      # second account cannot reuse the chat
    b.profile.refresh_from_db()
    assert not b.profile.telegram_chat_id


def test_link_token_is_single_use_and_user_bound(_clean):
    a, b = _user("one"), _user("two")
    tok = acc.create_link_token(a)
    assert acc.link_chat(tok, "600", "private") == (True, "ok")
    assert acc.link_chat(tok, "601", "private") == (False, "bad_token")  # used up
    assert acc.link_chat("garbage", "602", "private") == (False, "bad_token")
    a.profile.refresh_from_db(); b.profile.refresh_from_db()
    assert a.profile.telegram_chat_id == "600" and not b.profile.telegram_chat_id


def test_relinking_moves_the_account_to_the_new_chat(_clean):
    a = _user("mover")
    assert acc.link_chat(acc.create_link_token(a), "700", "private")[0]
    assert acc.link_chat(acc.create_link_token(a), "701", "private")[0]
    a.profile.refresh_from_db()
    assert a.profile.telegram_chat_id == "701"


# ── who receives alerts ──────────────────────────────────────────────────────

def test_only_active_plans_receive_alerts_and_lapse_stops_them(_clean):
    paid = _user("paid", chat="11")
    free = _user("free", plan=False, chat="12")
    assert acc.recipients() == ["11"]
    from accounts.models import Subscription

    Subscription.objects.filter(user=paid).update(active_until=timezone.now() - datetime.timedelta(days=1))
    cache.clear()
    assert acc.recipients() == []                          # lapsed -> silent, no manual cleanup


def test_user_switches_and_index_preferences_are_respected(_clean):
    _user("a", chat="21", telegram_indices="NIFTY")
    _user("b", chat="22", telegram_indices="SENSEX")
    _user("c", chat="23", notify_telegram=False)
    _user("d", chat="24", notify_signals=False)
    assert sorted(acc.recipients("NIFTY")) == ["21"]
    assert sorted(acc.recipients("SENSEX")) == ["22"]
    assert sorted(acc.recipients()) == ["21", "22"]


def test_blocked_chat_is_skipped(_clean):
    _user("blk", chat="31")
    acc.mark_blocked("31")
    assert acc.recipients() == []


def test_broadcast_reaches_only_entitled_chats_plus_owner(_clean, monkeypatch):
    sent = _clean
    _user("p1", chat="41")
    _user("nosub", plan=False, chat="42")
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "99")
    tg.broadcast("hello")
    assert sorted(c for c, _ in sent) == ["41", "99"]


# ── bot access control ───────────────────────────────────────────────────────

def test_linked_entitled_chat_can_use_commands_lapsed_chat_cannot(_clean):
    sent = _clean
    u = _user("cmd", chat="51")
    with patch.object(tg, "fmt_master_prediction", return_value="PREDICTION-X"):
        tg.handle_command("51", "/predict", "cmd")
        assert ("51", "PREDICTION-X") in sent
        from accounts.models import Subscription

        Subscription.objects.filter(user=u).update(active_until=timezone.now() - datetime.timedelta(days=1))
        cache.clear()
        sent.clear()
        tg.handle_command("51", "/predict", "cmd")
    assert sent and "plan" in sent[0][1].lower() and "PREDICTION-X" not in sent[0][1]


def test_callbacks_from_unlinked_chats_change_nothing(_clean, monkeypatch):
    monkeypatch.setattr(tg, "_answer_callback", lambda *a, **k: None)
    u = _user("cb", chat="61", telegram_indices="NIFTY")
    tg.handle_callback("1", "98765", "toggle_SENSEX")           # a stranger's callback
    u.profile.refresh_from_db()
    assert u.profile.telegram_indices == "NIFTY"
    tg.handle_callback("1", "61", "toggle_SENSEX")             # the owner's own callback works
    u.profile.refresh_from_db()
    assert "SENSEX" in u.profile.telegram_indices


def test_group_messages_are_ignored_and_commands_are_rate_limited(_clean, monkeypatch):
    sent = _clean
    _user("rl", chat="71")
    seen = []
    monkeypatch.setattr(tg, "handle_command", lambda *a, **k: seen.append(a))
    tg._handle_update({"message": {"chat": {"id": -100, "type": "supergroup"}, "text": "/start", "from": {}}})
    assert seen == [] and any("private chat" in t for _, t in sent)
    for _ in range(30):
        tg._handle_update({"message": {"chat": {"id": 71, "type": "private"}, "text": "/help", "from": {}}})
    assert len(seen) == 20                                       # the rest were dropped


# ── delivery correctness ─────────────────────────────────────────────────────

class _Resp:
    def __init__(self, code, body=None):
        self.status_code, self._b = code, body or {}

    def json(self):
        return self._b


def _real_send():
    """The module with its real send() (the autouse fixture replaces it with a recorder)."""
    import importlib

    import accounts.telegram_service as mod

    importlib.reload(mod)
    return mod


def test_send_falls_back_to_plain_text_on_a_parse_error(db, monkeypatch):
    mod = _real_send()
    monkeypatch.setattr(mod, "BOT_TOKEN", "t")
    calls = []
    def post(url, json=None, timeout=0):
        calls.append(json)
        return _Resp(400, {"description": "Bad Request: can't parse entities"}) if len(calls) == 1 else _Resp(200)
    monkeypatch.setattr(mod._req, "post", post)
    assert mod.send("5", "<b>Hello</b> a_b*c") is True
    assert calls[0].get("parse_mode") == "HTML" and "parse_mode" not in calls[1] and "<b>" not in calls[1]["text"]


def test_send_blocks_a_chat_after_403_and_retries_after_429(db, monkeypatch):
    mod = _real_send()
    monkeypatch.setattr(mod, "BOT_TOKEN", "t")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    seq = iter([_Resp(429, {"parameters": {"retry_after": 1}}), _Resp(200)])
    monkeypatch.setattr(mod._req, "post", lambda *a, **k: next(seq))
    assert mod.send("6", "x") is True
    monkeypatch.setattr(mod._req, "post", lambda *a, **k: _Resp(403, {"description": "Forbidden: bot was blocked by the user"}))
    assert mod.send("7", "x") is False and acc.is_blocked("7")
    monkeypatch.setattr(mod._req, "post", MagicMock(side_effect=AssertionError("must not be called")))
    assert mod.send("7", "x") is False                                    # skipped, no network call


def test_legacy_markdown_callers_are_converted_to_safe_html(db, monkeypatch):
    mod = _real_send()
    monkeypatch.setattr(mod, "BOT_TOKEN", "t")
    seen = {}
    monkeypatch.setattr(mod._req, "post", lambda url, json=None, timeout=0: seen.update(json) or _Resp(200))
    mod.send("8", "*Night plan* a_b <x> & `y`", parse_mode="Markdown")
    assert seen["parse_mode"] == "HTML" and "<b>Night plan</b>" in seen["text"] and "&lt;x&gt;" in seen["text"] and "<code>y</code>" in seen["text"]


# ── formatting ───────────────────────────────────────────────────────────────

def test_dynamic_text_is_escaped_so_it_cannot_break_the_message():
    assert fmt.esc("PCR < 0.7 & RSI_14 > 60 *x* `y`") == "PCR &lt; 0.7 &amp; RSI_14 &gt; 60 *x* `y`"
    assert fmt.strip_tags("<b>Hi</b> &amp; <code>x</code>") == "Hi & x"


def test_signal_card_contains_every_level_and_survives_hostile_reason(db):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(
        index="NIFTY", direction="PE", confidence="HIGH", confidence_score=82, strategy_source="TREND", spot=22400, atm=22400,
        strike=22400, entry_lo=100.5, entry_hi=106.7, target1=140, target2=171, stop_loss=77.7, vix=14.4, pcr=0.69,
        reason="PCR < 0.7 & RSI_14 > 60 <script>x</script>", valid_until=timezone.now())
    out = fmt.fmt_signal_row(s, "Short-Term (TREND)")
    for needle in ("NIFTY 22400 PUT", "100.5 – 106.7", "77.7", "140.0", "171.0", "HIGH (82/100)", "14.4 / 0.69", "Source: Short-Term (TREND)", f"#{s.pk}"):
        assert needle in out
    assert "<script>" not in out and "&lt;script&gt;" in out and "<blockquote>" in out


def test_trade_event_cards(db):
    from decimal import Decimal
    from autotrade.models import AutoTrade

    u = _user("fmt_u")
    t = AutoTrade.objects.create(user=u, index="NIFTY", strike=24200, option_type="CE", lots=1, lot_size=65, quantity=65,
                                 entry_price=Decimal("108"), sl_price=Decimal("81"), target_price=Decimal("135"), paper_trade=True,
                                 status="CLOSED", exit_price=Decimal("136"), pnl=Decimal("1340"), exit_reason="TARGET", signal_ref="TradeSignal:1")
    o, c = fmt.fmt_trade_event(t, "OPEN"), fmt.fmt_trade_event(t, "CLOSE")
    assert "PAPER trade opened" in o and "₹108.00" in o and "₹81.00" in o and "₹135.00" in o and "NIFTY 24200 CE" in o
    assert "PAPER trade closed" in c and "+₹1,340" in c and "TARGET" in c and "✅" in c
    t.pnl = Decimal("-500")
    assert "-₹500" in fmt.fmt_trade_event(t, "CLOSE") and "🔴" in fmt.fmt_trade_event(t, "CLOSE")


# ── website: the chat id is no longer user-editable ──────────────────────────

def test_profile_form_cannot_set_a_chat_id(client, db):
    u = _user("web", chat=None)
    client.force_login(u)
    client.post("/profile/", {"phone": "9876543210", "telegram_chat_id": "-100999"})
    u.profile.refresh_from_db()
    assert u.profile.phone == "9876543210" and not u.profile.telegram_chat_id


def test_connect_telegram_issues_a_token_and_redirects_to_the_bot(client, db, monkeypatch):
    u = _user("conn")
    monkeypatch.setattr(acc, "bot_username", lambda: "Demo_bot")
    assert client.post("/telegram/link/").status_code in (302, 401, 403)          # anonymous: login first
    assert client.get("/telegram/link/").status_code in (302, 405)
    client.force_login(u)
    assert client.get("/telegram/link/").status_code == 405
    r = client.post("/telegram/link/")
    assert r.status_code == 302 and r["Location"].startswith("https://t.me/Demo_bot?start=")
    token = r["Location"].split("start=")[1]
    assert acc.link_chat(token, "808", "private") == (True, "ok")
    client.post("/telegram/unlink/")
    u.profile.refresh_from_db()
    assert not u.profile.telegram_chat_id


def test_signal_task_does_not_message_unentitled_chats_and_sends_html(db, monkeypatch):
    from accounts.models import TradeSignal
    from accounts.tasks import send_telegram_alerts

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    _user("rcv", chat="901")
    _user("nope", plan=False, chat="902")
    TradeSignal.objects.create(
        index="NIFTY", direction="CE", confidence="HIGH", confidence_score=80, strategy_source="TREND", spot=22400, atm=22400,
        strike=22400, entry_lo=100, entry_hi=105, target1=120, target2=140, stop_loss=80, vix=14, pcr=1.0,
        reason="a_b *c* `d` <e>", valid_until=timezone.now(), outcome="PENDING")
    with patch("accounts.tasks.requests.post") as post:
        post.return_value.status_code = 200
        send_telegram_alerts()
    chats = [c.kwargs["json"]["chat_id"] for c in post.call_args_list]
    assert chats == ["901"] and post.call_args.kwargs["json"]["parse_mode"] == "HTML"
    assert "&lt;e&gt;" in post.call_args.kwargs["json"]["text"]
