"""Paid feeds must not reach unpaid accounts: webhooks and the signals API."""
import datetime
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone


def _user(name, paid):
    from accounts.models import APIToken, Subscription

    u = User.objects.create_user(name, f"{name}@example.com", "pw")
    if paid:
        Subscription.objects.update_or_create(
            user=u, defaults={"plan": "monthly", "status": "active", "active_until": timezone.now() + datetime.timedelta(days=10)})
    APIToken.objects.get_or_create(user=u)
    return u


def _hook(u):
    from accounts.models import OutboundWebhook

    return OutboundWebhook.objects.create(user=u, name="h", url="https://example.com/h", events="signal.new", is_active=True)


def _signal(hours_ago):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(
        index="NIFTY", direction="CE", confidence="HIGH", confidence_score=80, strategy_source="TREND", spot=22400, atm=22400,
        strike=22400, entry_lo=100, entry_hi=105, target1=120, target2=140, stop_loss=80, valid_until=timezone.now())
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=timezone.now() - datetime.timedelta(hours=hours_ago))
    return s


@pytest.fixture(autouse=True)
def _c(db):
    cache.clear()


def test_webhooks_fire_only_for_paid_accounts():
    from accounts.tasks import fire_webhook_event

    paid, free = _user("wh_paid", True), _user("wh_free", False)
    h_paid, h_free = _hook(paid), _hook(free)
    with patch("accounts.tasks.deliver_webhook.delay") as delay:
        fire_webhook_event("signal.new", {"x": 1})
    assert [c.args[0] for c in delay.call_args_list] == [h_paid.pk]


def test_queued_delivery_is_dropped_if_the_plan_lapsed():
    from accounts.tasks import deliver_webhook

    free = _user("wh_lapsed", False)
    h = _hook(free)
    with patch("requests.post") as post:
        out = deliver_webhook.run(h.pk, "signal.new", {"x": 1})
    assert out["skipped"] and post.call_count == 0


def test_free_account_cannot_create_a_webhook(client):
    from accounts.models import OutboundWebhook

    u = _user("wh_new_free", False)
    client.force_login(u)
    client.post("/webhooks/save/", {"name": "n", "url": "https://example.com/x", "events": "signal.new", "is_active": "on"})
    assert not OutboundWebhook.objects.filter(user=u).exists()
    p = _user("wh_new_paid", True)
    client.force_login(p)
    client.post("/webhooks/save/", {"name": "n", "url": "https://example.com/x", "events": "signal.new", "is_active": "on"})
    assert OutboundWebhook.objects.filter(user=p).count() == 1


def test_signals_api_is_live_for_paid_and_24h_delayed_for_free(client):
    live, old = _signal(0.1), _signal(30)
    paid, free = _user("api_paid", True), _user("api_free", False)
    import json

    def ids(user):
        r = client.get("/api/v1/signals/", HTTP_AUTHORIZATION=f"Bearer {user.api_token.key}")
        assert r.status_code == 200, r.content
        return json.loads(r.content), {s["id"] for s in json.loads(r.content)["signals"]}

    body, got = ids(paid)
    assert live.id in got and old.id in got and "delayed_24h" not in body
    body, got = ids(free)
    assert got == {old.id} and body["delayed_24h"] is True              # the live one is withheld
