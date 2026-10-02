"""
F1 provenance regression tests — SIGNAL_DIRECTION is all-source by contract.

Contract under test:
    SIGNAL_DIRECTION means the latest eligible (non-WAIT) TradeSignal for the
    selected index, regardless of strategy_source. A NEWS signal is therefore
    eligible, and the alert must explicitly name the source that fired.

These tests pin both halves of that contract: eligibility (News still fires,
WAIT and other indices still do not) and attribution (the source is carried in
the human message and in every delivery payload).

NOTE on the Telegram patch below: `accounts.telegram_service` does not export
`send_message_to_user`, so the SmartAlert Telegram branch has never delivered.
The function is injected here with create=True purely to exercise the message
string that F1 changed. Production code is deliberately NOT altered by this
task — see the F1 report for the owner decision on that separate defect.
"""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import RequestFactory
from django.utils import timezone

from accounts.models import OutboundWebhook, TradeSignal
from autotrade.models import SmartAlert
from autotrade.services.smart_alert_engine import _evaluate, _read_live_value


# ── helpers ────────────────────────────────────────────────────────────────

def _mk_signal(user, source, *, index="NIFTY", direction="CE", minutes_ago=0):
    return TradeSignal.objects.create(
        index=index, direction=direction,
        signal_type="NEWS" if source == "NEWS" else "MAIN",
        strategy_source=source, confidence="HIGH", confidence_score=80,
        spot=24000, atm=24000, strike=24000,
        entry_lo=100, entry_hi=110, target1=135, target2=150, stop_loss=70,
        pcr=1.0, vix=14.0, outcome="PENDING", reason="f1 provenance test",
        generated_at=timezone.now() - timedelta(minutes=minutes_ago),
    )


def _mk_alert(user, **kw):
    kw.setdefault("name", "f1 dir alert")
    kw.setdefault("instrument", "NIFTY")
    kw.setdefault("condition_type", "SIGNAL_DIRECTION")
    kw.setdefault("notify_telegram", False)
    kw.setdefault("notify_email", False)
    kw.setdefault("notify_webhook", False)
    return SmartAlert.objects.create(user=user, **kw)


def _fired(alert):
    """Resolve the alert the way the engine does and return (value, message)."""
    value = _read_live_value(alert)
    assert value is not None, "alert should have resolved to a live value"
    triggered, message = _evaluate(alert, value)
    assert triggered, "SIGNAL_DIRECTION should always fire once it resolves"
    return value, message


@pytest.fixture
def user(db):
    return get_user_model().objects.create_user("f1_alerts", password="x")


# ── eligibility: all-source semantics preserved ────────────────────────────

@pytest.mark.django_db
def test_news_only_signal_fires_and_is_labelled_news(user):
    """A NEWS signal alone satisfies SIGNAL_DIRECTION and is labelled News."""
    _mk_signal(user, "NEWS")
    _value, message = _fired(_mk_alert(user))
    assert "📡 Signal engine fired" in message
    assert "(News)" in message


@pytest.mark.django_db
def test_trend_only_signal_fires_and_is_labelled_trend(user):
    """A technical signal is unaffected, and is labelled with its own source."""
    _mk_signal(user, "TREND")
    _value, message = _fired(_mk_alert(user))
    assert "📡 Signal engine fired" in message
    assert "Trend" in message
    assert "News" not in message


@pytest.mark.django_db
def test_newer_news_supersedes_older_trend_and_is_identified_as_news(user):
    """
    Latest-signal semantics are preserved: the newer NEWS row is the one that
    satisfies the alert, and the message must name NEWS rather than letting a
    stale technical signal pass as the trigger.
    """
    trend = _mk_signal(user, "TREND", minutes_ago=60)
    news = _mk_signal(user, "NEWS", minutes_ago=1)

    alert = _mk_alert(user)
    value = _read_live_value(alert)
    assert value is not None

    # the selected row is the newer NEWS signal, not the older TREND one
    assert alert._signal_source == "NEWS"
    assert alert._signal_id == news.pk
    assert alert._signal_id != trend.pk

    _triggered, message = _evaluate(alert, value)
    assert "(News)" in message
    assert "Trend" not in message


@pytest.mark.django_db
def test_older_news_does_not_displace_newer_trend(user):
    """Recency still wins in the other direction — ordering is not news-biased."""
    _mk_signal(user, "NEWS", minutes_ago=60)
    trend = _mk_signal(user, "TREND", minutes_ago=1)
    alert = _mk_alert(user)
    assert _read_live_value(alert) is not None
    assert alert._signal_source == "TREND"
    assert alert._signal_id == trend.pk


@pytest.mark.django_db
def test_wait_signal_does_not_fire(user):
    _mk_signal(user, "NEWS", direction="WAIT")
    assert _read_live_value(_mk_alert(user)) is None


@pytest.mark.django_db
def test_wrong_index_signal_does_not_fire(user):
    _mk_signal(user, "NEWS", index="SENSEX")
    assert _read_live_value(_mk_alert(user)) is None


@pytest.mark.django_db
def test_no_signal_at_all_does_not_fire(user):
    assert _read_live_value(_mk_alert(user)) is None


@pytest.mark.django_db
def test_direction_filter_still_applies_to_news(user):
    """A CE-filtered alert must not be satisfied by a PE news signal."""
    _mk_signal(user, "NEWS", direction="PE")
    assert _read_live_value(_mk_alert(user, direction_filter="CE")) is None
    assert _read_live_value(_mk_alert(user, name="pe", direction_filter="PE")) is not None


@pytest.mark.django_db
def test_non_signal_direction_conditions_have_no_source_attribution(user):
    """Provenance is scoped to SIGNAL_DIRECTION; other conditions are unchanged."""
    alert = _mk_alert(user, condition_type="SCAN_SIGNAL", threshold_value=50)
    assert not hasattr(alert, "_signal_source")
    _read_live_value(alert)
    assert not hasattr(alert, "_signal_source")
    _triggered, message = _evaluate(alert, 60.0)
    assert message == "🔍 Scanner signal on NIFTY (score 60)"


# ── delivery payloads carry strategy_source ────────────────────────────────
# These drive the real entry point (check_all_active) so provenance is carried
# through the genuine _read_live_value → _evaluate → _fire_alert sequence.

@pytest.mark.django_db
def test_telegram_payload_contains_strategy_source(user):
    from autotrade.services.smart_alert_engine import check_all_active
    _mk_signal(user, "NEWS")
    _mk_alert(user, notify_telegram=True)

    with patch("accounts.telegram_service.send_message_to_user", create=True) as send:
        assert check_all_active(user=user) == 1

    assert send.call_count == 1
    text = send.call_args.args[1]
    assert "NEWS" in text                      # raw strategy_source
    assert "(News)" in text                    # human label from the message
    assert "Source: NEWS" in text


@pytest.mark.django_db
def test_email_payload_contains_strategy_source(user):
    from autotrade.services.smart_alert_engine import check_all_active
    user.email = "f1@example.com"
    user.save(update_fields=["email"])
    _mk_signal(user, "NEWS")
    _mk_alert(user, notify_email=True)

    with patch("accounts.telegram_service.send_message_to_user", create=True):
        assert check_all_active(user=user) == 1

    assert len(mail.outbox) == 1
    body = mail.outbox[0].body
    assert "NEWS" in body
    assert "(News)" in body
    assert "Source: NEWS" in body


@pytest.mark.django_db
def test_webhook_payload_contains_strategy_source(user):
    from autotrade.services.smart_alert_engine import check_all_active
    _mk_signal(user, "NEWS")
    OutboundWebhook.objects.create(user=user, name="wh", url="https://example.com/hook")
    _mk_alert(user, notify_webhook=True)

    with patch("requests.post") as post:
        assert check_all_active(user=user) == 1

    assert post.call_count == 1
    payload = post.call_args.kwargs["json"]
    assert payload["event"] == "smart_alert"
    assert payload["strategy_source"] == "NEWS"
    # identity/confidence already on the fetched row — reported, not invented
    assert payload["signal_id"] == TradeSignal.objects.get(strategy_source="NEWS").pk
    assert payload["confidence"] == "HIGH"
    assert "(News)" in payload["message"]


@pytest.mark.django_db
def test_technical_signal_delivery_is_attributed_to_its_own_source(user):
    """A TREND alert must not be mislabelled as News."""
    from autotrade.services.smart_alert_engine import check_all_active
    _mk_signal(user, "TREND")
    _mk_alert(user, notify_webhook=True)
    OutboundWebhook.objects.create(user=user, name="wh", url="https://example.com/hook")

    with patch("requests.post") as post:
        assert check_all_active(user=user) == 1

    payload = post.call_args.kwargs["json"]
    assert payload["strategy_source"] == "TREND"
    assert "News" not in payload["message"]


@pytest.mark.django_db
def test_non_signal_direction_webhook_payload_has_no_strategy_source(user):
    """No source key is emitted for conditions that have no signal provenance."""
    from autotrade.services.smart_alert_engine import check_all_active
    _mk_alert(user, condition_type="SCAN_SIGNAL", threshold_value=50, notify_webhook=True)
    OutboundWebhook.objects.create(user=user, name="wh", url="https://example.com/hook")

    with patch("requests.post") as post:
        # SCAN_SIGNAL needs a ScanResult row; with none, nothing fires and no
        # payload is built. Force the branch by evaluating the payload directly.
        assert check_all_active(user=user) == 0

    # no ScanResult existed, so nothing was delivered — assert the shape instead
    from autotrade.services.smart_alert_engine import _fire_alert
    alert = SmartAlert.objects.get()
    with patch("requests.post") as post:
        _fire_alert(alert, 60.0, "🔍 Scanner signal on NIFTY (score 60)")
    assert "strategy_source" not in post.call_args.kwargs["json"]


def _reset_daily_contract(user_id, index, strike, option_type):
    """
    Clear the Redis daily-contract claim for one contract.

    quote_gate.claim_daily_contract() reserves a key in Django's default cache
    (Redis, 48h TTL) keyed on user|date|index|strike|type. That cache survives
    pytest's per-test DB rollback, so the guard leaks state between runs and
    between tests. Deleting the single key (rather than cache.clear(), which
    would wipe a developer's shared Redis) keeps this test hermetic.
    """
    import hashlib

    from django.core.cache import cache
    from django.utils import timezone

    identity = "|".join((
        str(user_id),
        timezone.localdate().isoformat(),
        str(index or "").upper(),
        str(strike),
        str(option_type or "").upper(),
    ))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    cache.delete(f"execution:daily-contract:{digest}")


# ── F2: execution boundary must be unchanged by F1 ─────────────────────────

def _news_autotrade_request(user, signal, *, paper):
    r = RequestFactory().post(
        "/autotrade/api/quick-execute/",
        data=json.dumps({
            "index": "NIFTY", "strike": 24000, "option_type": "CE",
            "entry_price": 105, "paper": paper,
            "signal_ref": f"WAR_ROOM_AUTO:NEWS:{signal.pk}",
        }),
        content_type="application/json",
    )
    r.user = user
    return r


@pytest.mark.django_db
def test_news_paper_false_rejected_by_existing_server_side_guard(user):
    """F1 must not weaken the pre-existing automatic→live block."""
    from autotrade.api_views import quick_execute
    from autotrade.models import AutoTrade
    signal = _mk_signal(user, "NEWS")

    with patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")):
        resp = quick_execute(_news_autotrade_request(user, signal, paper=False))

    assert resp.status_code == 400
    assert b"cannot route to live execution" in resp.content
    assert AutoTrade.objects.count() == 0


@pytest.mark.django_db
def test_news_paper_true_remains_subject_to_existing_guards(user):
    """Paper path still works for News and still enforces its own guards."""
    from autotrade.api_views import quick_execute
    from autotrade.models import AutoTrade, AutoTradeProfile
    AutoTradeProfile.objects.create(user=user, virtual_balance=100000)
    signal = _mk_signal(user, "NEWS")
    _reset_daily_contract(user.pk, "NIFTY", 24000, "CE")

    with patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")), \
         patch("autotrade.services.engine_weights.get_engine_weight", return_value={"weight": 1}), \
         patch("autotrade.tasks._quote_from_paper_cache", return_value=(105, {
             "instrument_key": "NSE_FO|123", "ltp": 105,
             "age_s": 1, "provenance": "FRESH_CACHE",
         })):
        first = quick_execute(_news_autotrade_request(user, signal, paper=True))
        second = quick_execute(_news_autotrade_request(user, signal, paper=True))

    assert first.status_code == 200
    # existing idempotency guard still applies
    assert second.status_code == 409
    row = AutoTrade.objects.get()
    assert row.paper_trade is True
    assert row.signal_ref == f"WAR_ROOM_AUTO:NEWS:{signal.pk}"


@pytest.mark.django_db
def test_news_paper_true_blocked_outside_market_hours(user):
    """The market-hours guard is untouched and applies to News refs too."""
    from autotrade.api_views import quick_execute
    from autotrade.models import AutoTrade
    signal = _mk_signal(user, "NEWS")

    # Freeze the guard's clock to 20:00 IST on a weekday: this test asserts
    # the off-hours path, so it must not depend on when the suite runs.
    import datetime as _dt
    import pytz as _pytz

    _off_hours = _pytz.timezone("Asia/Kolkata").localize(_dt.datetime(2026, 9, 30, 20, 0))
    with patch("django.utils.timezone.now", return_value=_off_hours):
        resp = quick_execute(_news_autotrade_request(user, signal, paper=True))

    assert resp.status_code == 400
    assert b"Market closed" in resp.content
    assert AutoTrade.objects.count() == 0
