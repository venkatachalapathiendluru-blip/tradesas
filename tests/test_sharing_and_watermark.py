"""Account-sharing detector + per-account watermark (leak tracing)."""
import datetime
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone

from accounts import sharing_risk as sr
from accounts import telegram_format as fmt

CHROME_WIN = "Mozilla/5.0 (Windows NT 10.0) Chrome/120 Safari/537"
CHROME_AND = "Mozilla/5.0 (Linux; Android 13) Chrome/120 Mobile Safari/537"
SAF_IOS = "Mozilla/5.0 (iPhone; CPU iPhone OS 17) Safari/604"
FF_LIN = "Mozilla/5.0 (X11; Linux x86_64) Firefox/121"
EDGE_MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X) Edg/120"
T0 = datetime.datetime(2026, 10, 1, 9, 0, tzinfo=datetime.timezone.utc)


def _ev(minutes, ip, ua):
    return (T0 + datetime.timedelta(minutes=minutes), ip, ua)


@pytest.fixture(autouse=True)
def _c(db):
    cache.clear()


def _user(name, paid=True, staff=False):
    from accounts.models import Subscription

    u = User.objects.create_user(name, f"{name}@example.com", "pw", is_staff=staff)
    if paid:
        Subscription.objects.update_or_create(
            user=u, defaults={"plan": "monthly", "status": "active", "active_until": timezone.now() + datetime.timedelta(days=9)})
    return u


def _log(u, minutes_ago, ip, ua, action="LOGIN_OK"):
    from accounts.models import UserAuditLog

    row = UserAuditLog.objects.create(user=u, action=action, ip_address=ip, user_agent=ua, success=True)
    UserAuditLog.objects.filter(pk=row.pk).update(created_at=timezone.now() - datetime.timedelta(minutes=minutes_ago))


# ── scoring ──────────────────────────────────────────────────────────────────

def test_device_signature_and_networks():
    assert sr.device_signature(CHROME_WIN) == "Chrome/Windows" and sr.device_signature(SAF_IOS) == "Safari/iOS"
    assert sr.device_signature(EDGE_MAC) == "Edge/macOS" and sr.device_signature("") == "Other/Other"
    assert sr._network("49.36.10.5") == sr._network("49.36.10.200")        # same /24
    assert sr._network("49.36.10.5") != sr._network("49.36.11.5")


def test_one_trader_is_not_flagged():
    ev = [_ev(0, "49.36.10.5", CHROME_WIN), _ev(60 * 24, "49.36.10.5", CHROME_WIN), _ev(60 * 48, "49.36.10.9", CHROME_AND)]
    m = sr.analyse_events(ev)
    assert not m["suspicious"] and m["score"] == 0 and m["networks"] == 1


def test_a_shared_account_is_flagged_with_reasons():
    ips = ["10.1.1.1", "10.2.2.2", "10.3.3.3", "10.4.4.4", "10.5.5.5"]
    uas = [CHROME_WIN, CHROME_AND, SAF_IOS, FF_LIN, EDGE_MAC]
    ev = [_ev(i * 10, ips[i], uas[i]) for i in range(5)]               # 5 networks, 5 devices, hopping every 10 minutes
    m = sr.analyse_events(ev)
    assert m["suspicious"] and m["score"] >= 70
    text = " ".join(m["flags"])
    assert "networks" in text and "devices" in text and "hops" in text


def test_hops_only_count_within_the_window():
    slow = [_ev(0, "1.1.1.1", CHROME_WIN), _ev(300, "2.2.2.2", CHROME_WIN), _ev(700, "3.3.3.3", CHROME_WIN), _ev(1100, "4.4.4.4", CHROME_WIN)]
    assert sr.analyse_events(slow)["hops"] == 0


def test_report_covers_paid_non_admin_accounts_only():
    shared, calm, free, admin = _user("shared"), _user("calm"), _user("freebie", paid=False), _user("boss", staff=True)
    for i, (ip, ua) in enumerate(zip(["10.1.1.1", "10.2.2.2", "10.3.3.3", "10.4.4.4"], [CHROME_WIN, CHROME_AND, SAF_IOS, FF_LIN])):
        for u in (shared, free, admin):
            _log(u, 600 - i * 10, ip, ua)
    _log(calm, 60, "49.1.1.1", CHROME_WIN)
    rep = {r["username"]: r for r in sr.sharing_report(days=7)}
    assert set(rep) == {"shared", "calm"}                                 # free + staff excluded
    assert rep["shared"]["suspicious"] and not rep["calm"]["suspicious"]
    assert sr.sharing_report(days=7)[0]["username"] == "shared"           # ranked first
    assert rep["shared"]["tag"] == sr.watermark_tag(shared.pk)


# ── watermark ────────────────────────────────────────────────────────────────

def test_tags_are_stable_unique_and_reversible():
    a, b = _user("wm_a"), _user("wm_b")
    assert sr.watermark_tag(a.pk) == sr.watermark_tag(a.pk) and sr.watermark_tag(a.pk) != sr.watermark_tag(b.pk)
    assert len(sr.watermark_tag(a.pk)) == 6
    assert sr.user_for_tag(sr.watermark_tag(b.pk).lower()) == b
    assert sr.user_for_tag("ZZZZZZ") is None


def test_fingerprint_round_trips_and_is_invisible():
    base = "📡 <b>NIFTY signal</b>\n━━━━\nBuy NIFTY 22400 PUT"
    marked = fmt.apply_watermark(base, "A7K2QP")
    assert fmt.extract_fingerprint(marked) == "A7K2QP"
    visible = marked.replace("​", "").replace("‌", "").replace("‍", "")
    assert visible.startswith(base.split("\n")[0]) and "ID A7K2QP" in visible          # nothing visible changed except the footer
    assert fmt.extract_fingerprint(base) == "" and fmt.extract_fingerprint("") == ""
    assert fmt.embed_fingerprint(base, "!!!") == base and fmt.apply_watermark(base, "") == base   # bad / empty tag is harmless
    # survives being pasted into a plain-text channel
    assert fmt.extract_fingerprint(fmt.strip_tags(marked)) == "A7K2QP"


def test_every_recipient_gets_their_own_traceable_copy():
    from accounts import telegram_service as tg
    from accounts.models import UserProfile

    sent = []
    users = {}
    for n, chat in (("fan_a", "5001"), ("fan_b", "5002")):
        u = _user(n)
        p, _ = UserProfile.objects.get_or_create(user=u)
        p.telegram_chat_id = chat
        p.save()
        users[chat] = u
    with patch.object(tg, "send", lambda cid, text, parse_mode="HTML": sent.append((cid, text)) or True), patch.dict("os.environ", {"TELEGRAM_OWNER_CHAT_ID": "999"}):
        tg.broadcast_to_index("NIFTY", "📡 <b>Signal</b>\nBuy it")
    got = {cid: text for cid, text in sent}
    assert set(got) == {"5001", "5002", "999"}
    for chat, u in users.items():
        assert fmt.extract_fingerprint(got[chat]) == sr.watermark_tag(u.pk) and f"ID {sr.watermark_tag(u.pk)}" in got[chat]
    assert fmt.extract_fingerprint(got["999"]) == ""                      # the owner's own copy is clean
    assert fmt.extract_fingerprint(got["5001"]) != fmt.extract_fingerprint(got["5002"])


def test_signal_task_stamps_each_account(monkeypatch):
    from accounts.models import TradeSignal, UserProfile
    from accounts.tasks import send_telegram_alerts

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    u = _user("task_u")
    p, _ = UserProfile.objects.get_or_create(user=u)
    p.telegram_chat_id = "6001"
    p.save()
    TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", confidence_score=80, strategy_source="TREND", spot=22400,
                               atm=22400, strike=22400, entry_lo=100, entry_hi=105, target1=120, target2=140, stop_loss=80, vix=14, pcr=1,
                               valid_until=timezone.now(), outcome="PENDING")
    with patch("accounts.tasks.requests.post") as post:
        post.return_value.status_code = 200
        send_telegram_alerts()
    text = post.call_args.kwargs["json"]["text"]
    assert fmt.extract_fingerprint(text) == sr.watermark_tag(u.pk) and "ID " + sr.watermark_tag(u.pk) in text


# ── admin page, command, daily alert ─────────────────────────────────────────

def test_admin_sharing_page_is_admin_only_and_finds_a_leaked_id(client):
    paid, boss = _user("leaker"), _user("admin_u", staff=True)
    boss.is_superuser = True
    boss.save()
    for i, (ip, ua) in enumerate(zip(["10.1.1.1", "10.2.2.2", "10.3.3.3", "10.4.4.4"], [CHROME_WIN, CHROME_AND, SAF_IOS, FF_LIN])):
        _log(paid, 100 - i * 5, ip, ua)
    assert client.get("/admin-panel/sharing/").status_code in (302, 401, 403)
    client.force_login(paid)
    assert client.get("/admin-panel/sharing/").status_code in (302, 403)          # a normal user cannot
    client.force_login(boss)
    r = client.get("/admin-panel/sharing/")
    assert r.status_code == 200 and b"leaker" in r.content
    r = client.get(f"/admin-panel/sharing/?tag={sr.watermark_tag(paid.pk)}")
    assert b"leaker" in r.content and sr.watermark_tag(paid.pk).encode() in r.content


def test_daily_watch_messages_the_owner_once(monkeypatch):
    from accounts.tasks import sharing_watch

    sh = _user("watch_u")
    for i, (ip, ua) in enumerate(zip(["10.1.1.1", "10.2.2.2", "10.3.3.3", "10.4.4.4"], [CHROME_WIN, CHROME_AND, SAF_IOS, FF_LIN])):
        _log(sh, 100 - i * 5, ip, ua)
    monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "777")
    with patch("accounts.telegram_service.send") as send:
        assert "1 flagged" in sharing_watch.run()
        assert "1 flagged" in sharing_watch.run()                  # second run the same day: no second message
    assert send.call_count == 1 and send.call_args.args[0] == "777" and "watch_u" in send.call_args.args[1]
    cache.clear()
    with patch("accounts.telegram_service.send") as send:
        monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "")
        sharing_watch.run()
    assert send.call_count == 0                                    # no owner chat configured: nothing sent


def test_beat_schedule_has_the_daily_watch():
    from django.conf import settings

    assert settings.CELERY_BEAT_SCHEDULE["sharing-watch-daily"]["task"] == "accounts.sharing_watch"
