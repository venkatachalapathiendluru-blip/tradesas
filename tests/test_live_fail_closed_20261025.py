"""
Readiness audit 25 Oct 2026 — gaps not covered elsewhere:

  * an exception inside a live-readiness check never leaves an account Live;
  * enabling AutoTrade (activate-all) never changes Paper/Live or the kill switch;
  * a connected-but-unsupported broker cannot be switched Live by either path.

Mocks only; the conftest network guard keeps every broker host unreachable.
"""

import json
from unittest import mock

import pytest

from tests.test_paper_live_audit_20261024 import _user

_FORM = {"lots": "1", "max_trades": "2", "loss_limit": "3000", "confidence": "HIGH",
         "max_consecutive_losses": "3", "max_trades_per_day": "5", "indices": ["NIFTY"]}


def _p(u):
    from autotrade.models import AutoTradeProfile

    return AutoTradeProfile.objects.get(user=u)


@pytest.mark.django_db
def test_settings_save_readiness_error_keeps_paper_and_saves_nothing(client):
    u = _user("fc_settings_err", paper_mode=True, lots_per_trade=1)
    client.force_login(u)
    with mock.patch("autotrade.services.live_readiness.live_switch_readiness",
                    side_effect=RuntimeError("readiness backend down")):
        try:
            client.post("/autotrade/broker-setup/", {**_FORM, "lots": "3", "paper_mode": "0"})
        except RuntimeError:
            pass  # surfaced as a server error — what matters is the stored state
    p = _p(u)
    assert p.paper_mode is True
    assert p.lots_per_trade == 1


@pytest.mark.django_db
def test_go_live_readiness_error_keeps_paper(client):
    u = _user("fc_golive_err", paper_mode=True, enabled=True)
    client.force_login(u)
    with mock.patch("autotrade.services.live_readiness.live_switch_readiness",
                    side_effect=RuntimeError("readiness backend down")):
        r = client.post("/autotrade/api/go-live/", json.dumps({"confirm": True}),
                        content_type="application/json")
    assert r.status_code == 500 and r.json()["ok"] is False
    assert _p(u).paper_mode is True


@pytest.mark.django_db
@pytest.mark.parametrize("broker, token_field", [("dhan", "dhan_access_token"),
                                                 ("angelone", "angel_one_access_token")])
def test_unsupported_broker_cannot_go_live_by_either_path(client, broker, token_field):
    from autotrade.services.broker_accounts import BROKERS

    if BROKERS.get(broker, {}).get("token") != token_field:
        pytest.skip(f"{broker} token field is {BROKERS.get(broker, {}).get('token')!r}")
    u = _user(f"fc_unsupported_{broker}", paper_mode=True, enabled=True,
              broker=broker, **{token_field: "connected-in-test"})
    client.force_login(u)
    r = client.post("/autotrade/api/go-live/", json.dumps({"confirm": True}),
                    content_type="application/json")
    assert r.status_code == 400
    assert any(i["code"] == "broker_live_unsupported" for i in r.json()["issues"])
    client.post("/autotrade/broker-setup/", {**_FORM, "paper_mode": "0"})
    assert _p(u).paper_mode is True


@pytest.mark.django_db
@pytest.mark.parametrize("kill", [False, True])
def test_activate_all_never_changes_mode_or_kill_switch(client, kill):
    u = _user(f"fc_activate_{kill}", paper_mode=True, enabled=False, kill_switch=kill)
    client.force_login(u)
    client.post("/autotrade/api/activate-all/")
    p = _p(u)
    assert p.paper_mode is True
    assert p.kill_switch is kill
