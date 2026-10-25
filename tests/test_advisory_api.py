"""FundFlow advisory endpoints: read the client's own account, stop (never start) the algo."""

import datetime
import json
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.test import Client

from autotrade.models import AutoTradeProfile, DailyPnLSnapshot, KillSwitchLog
from publicapi.models import APIKey

pytestmark = [pytest.mark.django_db]


def _client_with_key(paper=True, enabled=True):
    user = User.objects.create_user("client1", "c@example.com", "pass")
    AutoTradeProfile.objects.update_or_create(
        user=user,
        defaults={
            "paper_mode": paper,
            "enabled": enabled,
            "virtual_balance": Decimal("150000"),
            "margin_available": Decimal("98000"),
        },
    )
    key = APIKey.generate(user)
    return user, {"HTTP_AUTHORIZATION": f"Bearer {key.key}"}


def test_all_endpoints_need_a_key():
    c = Client()
    assert c.get("/api/v1/advisory/account/").status_code == 401
    assert c.get("/api/v1/advisory/daily/").status_code == 401
    assert c.post("/api/v1/advisory/pause/").status_code == 401


def test_account_reports_paper_equity():
    _, auth = _client_with_key(paper=True)
    body = Client().get("/api/v1/advisory/account/", **auth).json()
    assert body["paper"] is True
    assert body["cash"] == 150000.0
    assert body["equity"] == 150000.0
    assert body["algo_enabled"] is True


def test_account_reports_live_broker_funds():
    _, auth = _client_with_key(paper=False)
    body = Client().get("/api/v1/advisory/account/", **auth).json()
    assert body["paper"] is False
    assert body["cash"] == 98000.0


def test_daily_returns_snapshots_for_current_mode_only():
    user, auth = _client_with_key(paper=True)
    day = datetime.date(2026, 10, 1)
    DailyPnLSnapshot.objects.create(user=user, date=day, paper_mode=True, gross_pnl=1200, net_pnl=1100, trades_count=3)
    DailyPnLSnapshot.objects.create(user=user, date=day, paper_mode=False, gross_pnl=-500, net_pnl=-560)
    r = Client().get("/api/v1/advisory/daily/?from=2026-10-01&to=2026-10-02", **auth)
    days = r.json()["days"]
    assert [d["net_pnl"] for d in days] == [1100.0]
    assert days[0]["final"] is True


def test_daily_rejects_bad_ranges():
    _, auth = _client_with_key()
    c = Client()
    assert c.get("/api/v1/advisory/daily/?from=bad", **auth).status_code == 400
    assert c.get("/api/v1/advisory/daily/?from=2026-10-05&to=2026-10-01", **auth).status_code == 400
    assert c.get("/api/v1/advisory/daily/?from=2024-01-01&to=2026-10-01", **auth).status_code == 400


def test_pause_disables_and_logs_without_csrf():
    user, auth = _client_with_key(enabled=True)
    c = Client(enforce_csrf_checks=True)
    r = c.post(
        "/api/v1/advisory/pause/",
        data=json.dumps({"reason": "daily loss limit"}),
        content_type="application/json",
        **auth,
    )
    assert r.status_code == 200
    assert r.json()["was_enabled"] is True
    assert AutoTradeProfile.objects.get(user=user).enabled is False
    assert KillSwitchLog.objects.filter(user=user, reason__contains="daily loss limit").exists()


def test_there_is_no_resume_endpoint():
    _, auth = _client_with_key(enabled=False)
    assert Client().post("/api/v1/advisory/resume/", **auth).status_code == 404
