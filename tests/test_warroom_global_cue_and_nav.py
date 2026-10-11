"""War Room entry checks: the live poll's "Global cue" must use the same source and
rule as the server-rendered page; and the Night Plan (Swing Brief) is reachable
from the sidebar.

Previously the poll read ``gift_nifty_change_pct`` from the engine signal, a key
the signal dict never carries, so the check always rendered "—" ✗ once the page
started polling.
"""
import json

import pytest

from tests.test_warroom_signal_ai_fixes import _FakeDt, _NullCache, TestSignalStateApiTradeAction

pytestmark = [pytest.mark.django_db]


def _poll(monkeypatch, side="CE", global_markets=None, raise_gm=False):
    import datetime as _dt

    from django.contrib.auth import get_user_model
    from django.test import RequestFactory

    from marketdata import views

    sig = TestSignalStateApiTradeAction()._engine_signal_conf55()
    sig.pop("gift_nifty_change_pct")  # the real engine output has no such key
    sig["trade_side"] = side
    monkeypatch.setattr(_dt, "datetime", _FakeDt)
    monkeypatch.setattr("django.core.cache.cache", _NullCache())
    monkeypatch.setattr("optionchain.data_cache.get", lambda index: {})
    monkeypatch.setattr("marketdata.master_signal_engine.generate_trade_signal_for_index",
                        lambda index: dict(sig))

    def fake_gm():
        if raise_gm:
            raise RuntimeError("global feed down")
        return global_markets

    monkeypatch.setattr(views, "_fetch_global_markets", fake_gm)
    n = get_user_model().objects.count()
    user = get_user_model().objects.create_user(username=f"gc_user_{n}", password="pw")
    import datetime as _d

    from accounts.models import Subscription
    from django.utils import timezone as _tz

    # live conditions are a paid feature (marketdata.live_lock): the poll is read by a paying viewer
    Subscription.objects.update_or_create(
        user=user, defaults={"plan": "monthly", "status": "active", "active_until": _tz.now() + _d.timedelta(days=5)})
    req = RequestFactory().get("/marketdata/api/signal-state/?index=NIFTY")
    req.user = user
    data = json.loads(views.signal_state_api(req).content.decode())
    return next(c for c in data["conditions"] if c["label"] == "Global cue")


@pytest.mark.parametrize("side,bias,met", [
    ("CE", "BULLISH", True), ("CE", "NEUTRAL", True), ("CE", "MIXED", True), ("CE", "BEARISH", False),
    ("PE", "BEARISH", True), ("PE", "NEUTRAL", True), ("PE", "BULLISH", False),
])
def test_poll_global_cue_matches_page_rule(monkeypatch, side, bias, met):
    cue = _poll(monkeypatch, side=side, global_markets={"global_bias": bias})
    assert cue["value"] == bias and cue["met"] is met
    assert cue["value"] != "—"


def test_poll_global_cue_missing_feed_is_neutral_like_the_page(monkeypatch):
    for kwargs in ({"global_markets": {}}, {"global_markets": None}, {"raise_gm": True}):
        cue = _poll(monkeypatch, **kwargs)
        assert cue["value"] == "NEUTRAL" and cue["met"] is True


def test_sidebar_links_night_plan(client):
    from django.contrib.auth import get_user_model

    client.force_login(get_user_model().objects.create_user("nav_user", password="pw"))
    html = client.get("/marketdata/ai-chat/").content.decode()
    assert 'href="/marketdata/swing-brief/"' in html and "Night Plan" in html
    r = client.get("/marketdata/night-plan/")
    assert r.status_code == 301 and r["Location"] == "/marketdata/swing-brief/"
