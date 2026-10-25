"""Active Bots / Algo Vault fixes (2026-10-16).

1. Deploy only bots the runner can trade: 20 of 59 paper bots (MULTI / STOCKS /
   IT STOCKS / NIFTY MIDCAP / FINNIFTY) could never trade.
2. No identical duplicate bots: only one entry per user/contract/day is allowed
   (quote_gate.claim_daily_contract), so copies can never trade.
3. The Deploy button posted to /autotrade/pre-built/<slug>/deploy/ — a 404.
4. Vault cards labelled seeded marketing numbers (60 % WR, +265 % 1y) "(live)";
   refresh_vault_live_stats now clears unverified figures and seed_algos never
   writes them.
"""
import json
from decimal import Decimal

import pytest
from django.urls import resolve

from autotrade.models import AutoTrade, PreBuiltAlgo, StrategyDeployment

pytestmark = pytest.mark.django_db


def _algo(slug, index, category="INDEX_OPTIONS_BUY", **kw):
    base = dict(name=slug, slug=slug, description="d", category=category, index=index,
                min_investment=Decimal("20000"), strategy_plugin="option_buying",
                win_rate=Decimal("60"), return_1y=Decimal("265"), profit_factor=Decimal("2.1"),
                max_drawdown=Decimal("12"), is_highest_win_rate=True, is_most_profitable=True,
                is_most_deployed=True)
    base.update(kw)
    return PreBuiltAlgo.objects.create(**base)


@pytest.fixture
def user_client(client, django_user_model):
    u = django_user_model.objects.create_user("bots_user", password="x")
    client.force_login(u)
    return client, u


def _deploy(client, slug, **body):
    r = client.post(f"/autotrade/algo-vault/{slug}/deploy/", data=json.dumps(body),
                    content_type="application/json")
    return r.status_code, r.json()


# ── deploy validation ───────────────────────────────────────────────────────

def test_basket_option_algo_needs_an_index(user_client):
    client, _ = user_client
    _algo("multi-buyer", "MULTI")
    code, body = _deploy(client, "multi-buyer")
    assert code == 400 and "NIFTY" in body["choices"] and "MULTI" in body["error"]
    assert StrategyDeployment.objects.count() == 0


def test_basket_algo_deploys_on_a_chosen_index(user_client):
    client, u = user_client
    _algo("multi-buyer", "MULTI")
    code, body = _deploy(client, "multi-buyer", index="BANKNIFTY")
    assert code == 200 and body["ok"]
    dep = StrategyDeployment.objects.get(user=u)
    assert dep.index == "BANKNIFTY" and dep.futures_instrument == "BANKNIFTY_FUT"


@pytest.mark.parametrize("index", ["FINNIFTY", "NIFTY MIDCAP", "IT STOCKS"])
def test_option_bot_without_a_chain_is_refused(user_client, index):
    client, _ = user_client
    _algo("x-buyer", index)
    code, body = _deploy(client, "x-buyer")
    assert code == 400 and "option chain" in body["error"]


def test_futures_bot_needs_a_tradable_contract(user_client):
    client, _ = user_client
    _algo("stock-fut", "STOCKS", category="STOCK_FUTURES", strategy_plugin="momentum_stock")
    code, body = _deploy(client, "stock-fut")
    assert code == 400 and "futures contract" in body["error"] and "RELIANCE" in body["choices"]
    code, _ = _deploy(client, "stock-fut", index="RELIANCE")
    assert code == 200


def test_identical_duplicate_bot_is_refused(user_client):
    client, u = user_client
    _algo("nifty-buyer", "NIFTY")
    assert _deploy(client, "nifty-buyer")[0] == 200
    code, body = _deploy(client, "nifty-buyer")
    assert code == 409 and "Already deployed" in body["error"]
    assert _deploy(client, "nifty-buyer", order_type="LIVE")[0] == 200     # different mode: allowed
    assert StrategyDeployment.objects.filter(user=u).count() == 2


def test_stopped_bot_does_not_block_redeploy(user_client):
    client, u = user_client
    _algo("nifty-buyer", "NIFTY")
    _deploy(client, "nifty-buyer")
    StrategyDeployment.objects.filter(user=u).update(state="STOPPED")
    assert _deploy(client, "nifty-buyer")[0] == 200


# ── Deploy button URL ───────────────────────────────────────────────────────

def test_detail_page_posts_to_the_live_deploy_route():
    from pathlib import Path

    html = Path("autotrade/templates/autotrade/prebuilt_detail.html").read_text()
    assert "/autotrade/pre-built/${SLUG}/deploy/" not in html
    assert "/autotrade/algo-vault/${SLUG}/deploy/" in html
    assert resolve("/autotrade/algo-vault/some-slug/deploy/").func.__name__ == "prebuilt_deploy"


# ── vault stats honesty ─────────────────────────────────────────────────────

def test_refresh_clears_unverified_seeded_stats():
    from autotrade.tasks import refresh_vault_live_stats

    a = _algo("seeded", "NIFTY")
    refresh_vault_live_stats()
    a.refresh_from_db()
    assert a.win_rate == 0 and a.return_1y == 0 and a.profit_factor == 0 and a.max_drawdown == 0
    assert not (a.is_highest_win_rate or a.is_most_profitable or a.is_most_deployed)


def test_refresh_publishes_from_ten_live_trades(django_user_model):
    from autotrade.tasks import refresh_vault_live_stats

    u = django_user_model.objects.create_user("live_bot", password="x")
    a = _algo("verified", "NIFTY")
    dep = StrategyDeployment.objects.create(user=u, algo=a, name="v", strategy_type="CE_BUY", index="NIFTY",
                                            paper_mode=False)
    for i, pnl in enumerate([500, -200] * 5):
        AutoTrade.objects.create(user=u, index="NIFTY", strike=24000, option_type="CE", lots=1, lot_size=65,
                                 quantity=65, entry_price=100, sl_price=75, target_price=135, status="CLOSED",
                                 paper_trade=False, deployment=dep, pnl=pnl)
    refresh_vault_live_stats()
    a.refresh_from_db()
    assert a.win_rate == 50 and a.profit_factor == 2.5 and a.return_1y == 0     # multi-year stays 0


def test_seed_command_writes_no_performance_figures():
    from django.core.management import call_command

    call_command("seed_algos")
    q = PreBuiltAlgo.objects.all()
    assert q.exists()
    assert not q.filter(win_rate__gt=0).exists() and not q.exclude(return_1y=0).exists()
    assert not q.filter(is_highest_win_rate=True).exists()
