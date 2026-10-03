"""
Broker Setup security (2026-10-02 review):

  * one connected broker per user; switch/disconnect refused while a LIVE
    position is open (exits would go to a different account)
  * a broker client ID / API app can belong to one platform user only
  * disconnect is POST-only, wipes token + stored secrets, never silently
    re-points orders at another broker
  * stored secrets are never rendered back into the page
  * "Use <broker> for orders" works for all six brokers, only when connected
  * Paper → Live only when live_readiness passes
  * credential encryption fails closed
"""
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User


def _user(name, **profile):
    from accounts.models import Subscription
    from autotrade.models import AutoTradeProfile
    from django.utils import timezone
    import datetime as dt

    u = User.objects.create_user(name, password="pw123456")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    for k, v in profile.items():
        setattr(p, k, v)
    p.save()
    Subscription.objects.update_or_create(
        user=u, defaults={"plan": "monthly", "status": "active",
                          "active_until": timezone.now() + dt.timedelta(days=30)})
    return u


def _profile(u):
    from autotrade.models import AutoTradeProfile

    return AutoTradeProfile.objects.get(user=u)


def _open_live_trade(u):
    from autotrade.models import AutoTrade

    AutoTrade.objects.create(user=u, index="NIFTY", strike=22500, option_type="CE",
                             lots=1, lot_size=65, quantity=65, entry_price=Decimal("100"),
                             sl_price=Decimal("80"), target_price=Decimal("130"),
                             paper_trade=False, status="OPEN")


@pytest.mark.django_db
class TestDisconnect:
    def test_get_is_not_allowed(self, client):
        u = _user("d_get", kite_access_token="tok", broker="kite")
        client.force_login(u)
        assert client.get("/autotrade/kite/disconnect/").status_code == 405
        assert _profile(u).kite_access_token == "tok"

    def test_blocked_while_live_position_open(self, client):
        u = _user("d_live", kite_access_token="tok", broker="kite", paper_mode=False)
        _open_live_trade(u)
        client.force_login(u)
        client.post("/autotrade/kite/disconnect/")
        assert _profile(u).kite_access_token == "tok"

    def test_wipes_secrets_and_never_reroutes_orders(self, client):
        u = _user("d_ok", angel_one_access_token="jwt", angel_one_pin="1234",
                  angel_one_totp_secret="BASE32SECRET", angel_one_client_id="A123",
                  upstox_access_token="", broker="angelone", paper_mode=False, enabled=True)
        client.force_login(u)
        client.post("/autotrade/angelone/disconnect/")
        p = _profile(u)
        assert (p.angel_one_access_token, p.angel_one_pin, p.angel_one_totp_secret) == ("", "", "")
        assert p.broker == "angelone"          # not silently switched to upstox
        assert p.enabled is False              # live AutoTrade has no broker now


@pytest.mark.django_db
class TestConnect:
    def test_second_broker_refused_while_one_connected(self, client):
        u = _user("c_two", kite_access_token="tok", broker="kite")
        client.force_login(u)
        with patch("autotrade.views._validate_dhan_token", return_value=True):
            client.post("/autotrade/dhan/connect/",
                        {"dhan_client_id": "D1", "dhan_access_token": "x"})
        p = _profile(u)
        assert p.dhan_access_token == "" and p.broker == "kite"

    def test_account_linked_to_another_user_refused(self, client):
        _user("owner", dhan_client_id="SAMEID", dhan_access_token="t1", broker="dhan")
        other = _user("sharer")
        client.force_login(other)
        with patch("autotrade.views._validate_dhan_token", return_value=True):
            client.post("/autotrade/dhan/connect/",
                        {"dhan_client_id": "SAMEID", "dhan_access_token": "t2"})
        assert _profile(other).dhan_access_token == ""

    def test_first_broker_connects(self, client):
        u = _user("c_ok")
        client.force_login(u)
        with patch("autotrade.views._validate_dhan_token", return_value=True):
            client.post("/autotrade/dhan/connect/",
                        {"dhan_client_id": "MYID", "dhan_access_token": "tok"})
        p = _profile(u)
        assert p.dhan_access_token == "tok" and p.broker == "dhan"


@pytest.mark.django_db
class TestSetActiveBroker:
    def test_fyers_accepted_when_connected(self, client):
        u = _user("s_fy", fyers_access_token="tok", broker="upstox")
        client.force_login(u)
        r = client.post("/autotrade/api/broker/set/", {"broker": "fyers"})
        assert r.status_code == 302 and _profile(u).broker == "fyers"

    def test_unconnected_broker_refused(self, client):
        u = _user("s_no", broker="upstox")
        client.force_login(u)
        r = client.post("/autotrade/api/broker/set/", {"broker": "icici"},
                        HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        assert r.status_code == 400 and _profile(u).broker == "upstox"


@pytest.mark.django_db
def test_page_never_renders_stored_secrets(client):
    u = _user("p_secret", angel_one_totp_secret="TOPSECRETBASE32", angel_one_pin="9876",
              kite_api_secret="KITESECRETVALUE")
    client.force_login(u)
    html = client.get("/autotrade/broker-setup/").content.decode()
    for secret in ("TOPSECRETBASE32", "9876", "KITESECRETVALUE"):
        assert secret not in html


@pytest.mark.django_db
def test_live_switch_needs_readiness(client):
    u = _user("l_switch", paper_mode=True)               # no broker connected
    client.force_login(u)
    client.post("/autotrade/broker-setup/", {"paper_mode": "0", "lots": "1",
                                             "max_trades": "1", "loss_limit": "3000",
                                             "indices": ["NIFTY"]})
    assert _profile(u).paper_mode is True


def test_encryption_fails_closed():
    from autotrade import encryption

    with patch.object(encryption, "_get_fernet", side_effect=ValueError("bad key")):
        with pytest.raises(RuntimeError):
            encryption.encrypt_token("secret-token")
