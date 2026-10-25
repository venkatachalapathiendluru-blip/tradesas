"""
Day-end close behaviour: carry-forward and the same-day cancel flag.

Rules locked in (2026-10-12):
  * carry_forward=True  -> eod_close_all leaves the user's positions OPEN.
  * eod_close_skip_date == today -> leaves them OPEN (popup was cancelled).
  * otherwise -> closes as before.
  * An NRML option expiring today is STILL force-closed even for a
    carry-forward user — a long option cannot be carried into settlement.

No broker APIs are touched (paper only). Django test DB, rolled back.
"""
import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest


def _make_trade(user, **kw):
    from autotrade.models import AutoTrade

    return AutoTrade.objects.create(
        user=user,
        index="NIFTY",
        strike=23300,
        option_type="PE",
        lots=1,
        lot_size=65,
        quantity=65,
        entry_price=Decimal("129.15"),
        sl_price=Decimal("116.24"),
        target_price=Decimal("142.07"),
        paper_trade=True,
        status="OPEN",
        product_type=kw.pop("product_type", "MIS"),
        **kw,
    )


@pytest.fixture
def user_and_profile():
    from django.contrib.auth.models import User
    from autotrade.models import AutoTradeProfile

    user = User.objects.create_user("eod_cf_user", password="testpass")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    profile.paper_mode = True
    profile.virtual_balance = Decimal("100000.00")
    profile.virtual_balance_initial = Decimal("100000.00")
    profile.save()
    return user, profile


def _run_eod(quote=120.0):
    from autotrade import tasks

    with patch.object(tasks, "_ltp_for_trade", return_value=quote):
        return tasks.eod_close_all()


@pytest.mark.django_db
def test_carry_forward_leaves_position_open(user_and_profile):
    user, profile = user_and_profile
    profile.carry_forward = True
    profile.save(update_fields=["carry_forward"])
    trade = _make_trade(user)

    _run_eod()

    trade.refresh_from_db()
    assert trade.status == "OPEN", "carry-forward must skip the day-end close"


@pytest.mark.django_db
def test_same_day_cancel_leaves_position_open(user_and_profile):
    from django.utils import timezone

    user, profile = user_and_profile
    profile.eod_close_skip_date = timezone.localdate()
    profile.save(update_fields=["eod_close_skip_date"])
    trade = _make_trade(user)

    _run_eod()

    trade.refresh_from_db()
    assert trade.status == "OPEN", "a cancelled popup must skip today's close"


@pytest.mark.django_db
def test_normal_position_is_closed(user_and_profile):
    user, _ = user_and_profile
    trade = _make_trade(user)

    _run_eod(quote=120.0)

    trade.refresh_from_db()
    assert trade.status == "CLOSED"
    assert float(trade.exit_price) == 120.00


@pytest.mark.django_db
def test_expiring_nrml_closed_even_with_carry_forward(user_and_profile):
    from django.utils import timezone
    from autotrade.models import UpstoxInstrumentCache

    user, profile = user_and_profile
    profile.carry_forward = True
    profile.save(update_fields=["carry_forward"])
    key = "NSE_FO|EODCF"
    UpstoxInstrumentCache.objects.create(
        instrument_key=key,
        exchange="NSE",
        name="NIFTY",
        tradingsymbol="NIFTY-EODCF",
        expiry=timezone.localdate(),
        strike=23300,
        lot_size=65,
        instrument_type="PE",
    )
    trade = _make_trade(user, product_type="NRML", instrument_token=key)

    _run_eod(quote=120.0)

    trade.refresh_from_db()
    assert trade.status == "CLOSED", "an expiring NRML option must never be carried"


# ── popup status / cancel endpoints ───────────────────────────────────────────


@pytest.mark.django_db
def test_status_endpoint_active_with_open_position(client, user_and_profile):
    from django.utils import timezone

    user, _ = user_and_profile
    _make_trade(user)
    client.force_login(user)
    d = client.get("/autotrade/api/eod-close/status/").json()
    assert d["ok"] and d["has_open"]
    assert d["close_label"] == "3:24 PM"
    assert d["active"] is (timezone.localdate().weekday() < 5)


@pytest.mark.django_db
def test_status_inactive_without_open_positions(client, user_and_profile):
    user, _ = user_and_profile
    client.force_login(user)
    d = client.get("/autotrade/api/eod-close/status/").json()
    assert d["has_open"] is False and d["active"] is False


@pytest.mark.django_db
def test_status_inactive_when_carry_forward(client, user_and_profile):
    user, profile = user_and_profile
    profile.carry_forward = True
    profile.save(update_fields=["carry_forward"])
    _make_trade(user)
    client.force_login(user)
    d = client.get("/autotrade/api/eod-close/status/").json()
    assert d["carry_forward"] is True and d["active"] is False


@pytest.mark.django_db
def test_cancel_endpoint_sets_skip_date(client, user_and_profile):
    from django.utils import timezone

    user, profile = user_and_profile
    _make_trade(user)
    client.force_login(user)
    r = client.post("/autotrade/api/eod-close/cancel/")
    assert r.status_code == 200 and r.json()["ok"]
    profile.refresh_from_db()
    assert profile.eod_close_skip_date == timezone.localdate()


# ── settings page + popup markup ──────────────────────────────────────────────


def _pro_user(name):
    from django.contrib.auth.models import User
    from accounts.models import Subscription
    from autotrade.models import AutoTradeProfile
    from django.utils import timezone
    import datetime as dt

    u = User.objects.create_user(name, password="pw123456")
    AutoTradeProfile.objects.get_or_create(user=u)
    Subscription.objects.update_or_create(
        user=u,
        defaults={"plan": "monthly", "status": "active",
                  "active_until": timezone.now() + dt.timedelta(days=30)},
    )
    return u


@pytest.mark.django_db
def test_settings_page_shows_carry_forward_and_popup(client):
    u = _pro_user("eod_settings_render")
    client.force_login(u)
    html = client.get("/autotrade/broker-setup/").content.decode()
    assert 'name="carry_forward"' in html
    assert "Carry forward past the session" in html
    assert "eod-close-pop" in html          # popup markup is included via base
    assert "eod-count" in html


@pytest.mark.django_db
def test_settings_post_saves_carry_forward(client):
    from autotrade.models import AutoTradeProfile

    u = _pro_user("eod_settings_save")
    client.force_login(u)
    r = client.post(
        "/autotrade/broker-setup/",
        {"paper_mode": "1", "lots": "1", "max_trades": "2", "loss_limit": "3000",
         "confidence": "HIGH", "max_consecutive_losses": "3",
         "max_trades_per_day": "5", "indices": ["NIFTY"], "carry_forward": "1"},
    )
    assert r.status_code == 302
    assert AutoTradeProfile.objects.get(user=u).carry_forward is True




# ── Trader Profile shares the save view but has no carry-forward field ───────

_BASE_FORM = {"paper_mode": "1", "lots": "1", "max_trades": "2", "loss_limit": "3000",
              "confidence": "HIGH", "max_consecutive_losses": "3",
              "max_trades_per_day": "5", "indices": ["NIFTY"]}


@pytest.mark.django_db
@pytest.mark.parametrize("start, posted, expected", [
    (False, "1", True),    # Broker Setup: "Carry forward" radio checked
    (True, "0", False),    # Broker Setup: "Close at day end" radio checked
])
def test_settings_post_explicit_carry_forward_wins(client, start, posted, expected):
    from autotrade.models import AutoTradeProfile

    u = _pro_user(f"eod_cf_explicit_{posted}")
    AutoTradeProfile.objects.filter(user=u).update(carry_forward=start)
    client.force_login(u)
    r = client.post("/autotrade/broker-setup/", {**_BASE_FORM, "carry_forward": posted})
    assert r.status_code == 302
    assert AutoTradeProfile.objects.get(user=u).carry_forward is expected


@pytest.mark.django_db
@pytest.mark.parametrize("start", [True, False])
def test_trader_profile_save_preserves_carry_forward(client, start):
    """my_account.html's risk form omits carry_forward — saving it must keep
    whatever Broker Setup set, in both directions."""
    from autotrade.models import AutoTradeProfile

    u = _pro_user(f"eod_cf_omitted_{start}")
    AutoTradeProfile.objects.filter(user=u).update(carry_forward=start)
    client.force_login(u)
    r = client.post("/autotrade/broker-setup/",
                    {**_BASE_FORM, "lots": "2", "return_to": "my_account"})
    assert r.status_code == 302 and r.url == "/autotrade/trader-profile/"
    p = AutoTradeProfile.objects.get(user=u)
    assert p.lots_per_trade == 2            # the save itself went through
    assert p.carry_forward is start


@pytest.mark.django_db
def test_trader_profile_form_contract_has_no_carry_forward(client):
    """Pins the contract the omitted-field rule relies on."""
    u = _pro_user("eod_cf_contract")
    client.force_login(u)
    html = client.get("/autotrade/trader-profile/").content.decode()
    assert 'name="return_to" value="my_account"' in html
    assert 'name="carry_forward"' not in html


@pytest.mark.django_db
def test_bad_carry_forward_value_saves_nothing(client):
    from autotrade.models import AutoTradeProfile

    u = _pro_user("eod_cf_bad")
    AutoTradeProfile.objects.filter(user=u).update(carry_forward=True)
    client.force_login(u)
    client.post("/autotrade/broker-setup/", {**_BASE_FORM, "lots": "4", "carry_forward": "yes"})
    p = AutoTradeProfile.objects.get(user=u)
    assert p.carry_forward is True and p.lots_per_trade != 4
