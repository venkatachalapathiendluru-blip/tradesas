"""
/admin-panel/pnl/ (2026-10-02 rewrite).

Definitions must match the rest of the product: win rate = wins / (wins +
losses); a trade is won/lost by the sign of its P&L; LIVE and PAPER money are
never added together; every number follows the selected period; admins only.
"""
import datetime as dt
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.utils import timezone

URL = "/admin-panel/pnl/"


def _admin():
    return User.objects.create_superuser("padmin", "padmin@ex.com", "pw123456")


def _signal(outcome, pnl=None, source="TREND", index="NIFTY", days_ago=1, conf="HIGH"):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(
        index=index, direction="PE", confidence=conf, confidence_score=70, spot=22500,
        atm=22500, strike=22500, entry_lo=100, entry_hi=110, target1=130, target2=150,
        stop_loss=85, pcr=1, vix=14, outcome=outcome, pnl_pct=pnl,
        signal_type="MAIN", strategy_source=source,
    )
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=timezone.now() - dt.timedelta(days=days_ago))
    return s


def _trade(user, pnl, paper, days_ago=1, reason="TARGET"):
    from autotrade.models import AutoTrade, AutoTradeProfile

    # the profile-on-signup signal is not loaded under pytest
    AutoTradeProfile.objects.get_or_create(user=user)

    t = AutoTrade.objects.create(
        user=user, index="NIFTY", strike=22500, option_type="PE", lots=1, lot_size=65,
        quantity=65, entry_price=Decimal("100"), sl_price=Decimal("80"),
        target_price=Decimal("130"), pnl=Decimal(str(pnl)), exit_price=Decimal("110"),
        paper_trade=paper, status="CLOSED", exit_reason=reason,
    )
    AutoTrade.objects.filter(pk=t.pk).update(closed_at=timezone.now() - dt.timedelta(days=days_ago))
    return t


@pytest.mark.django_db
def test_access_is_admin_only(client):
    assert client.get(URL).status_code == 302                       # anonymous
    u = User.objects.create_user("plainuser", password="pw123456")
    client.force_login(u)
    assert client.get(URL).status_code == 302                       # non-admin
    client.force_login(_admin())
    assert client.get(URL).status_code == 200


@pytest.mark.django_db
def test_time_exits_count_as_wins_or_losses_open_excluded(client):
    """12 Oct (owner's choice): no 'expired' — a time exit is a win if it
    closed in profit, else a loss. Open signals stay out of the win rate."""
    for _ in range(2):
        _signal("WIN_T1", 20)
    _signal("LOSS", -20)
    for _ in range(4):
        _signal("EXPIRED", 1)       # closed in profit at the exit → wins
    _signal("EXPIRED", -3)          # closed in loss → a loss
    _signal("PENDING")
    client.force_login(_admin())
    s = client.get(URL).context["signals"]
    assert (s["fired"], s["wins"], s["losses"], s["expired"], s["pending"]) == (9, 6, 2, 0, 1)
    assert s["win_rate"] == round(6 / 8 * 100, 1)                   # not 6/9


@pytest.mark.django_db
def test_period_filter_applies_to_signals_and_trades(client):
    user = User.objects.create_user("trader_p")
    _signal("WIN_T1", 20, days_ago=2)
    _signal("LOSS", -20, days_ago=20)
    _trade(user, 500, paper=True, days_ago=2)
    _trade(user, 700, paper=True, days_ago=20)
    client.force_login(_admin())
    seven = client.get(URL + "?days=7").context
    thirty = client.get(URL + "?days=30").context
    assert seven["signals"]["fired"] == 1 and thirty["signals"]["fired"] == 2
    assert seven["totals"]["paper"]["pnl"] == 500 and thirty["totals"]["paper"]["pnl"] == 1200


@pytest.mark.django_db
def test_live_and_paper_are_never_summed_and_wins_use_pnl_sign(client):
    user = User.objects.create_user("trader_lp")
    _trade(user, 1000, paper=False, reason="TRAIL_SL")              # a win that is not "TARGET"
    _trade(user, -400, paper=False, reason="EOD")                   # a loss that is not "SL"
    _trade(user, 250, paper=True)
    client.force_login(_admin())
    ctx = client.get(URL).context
    row = next(r for r in ctx["user_pnl"] if r["username"] == "trader_lp")
    assert (row["live"]["trades"], row["live"]["wins"], row["live"]["losses"], row["live"]["pnl"]) == (2, 1, 1, 600)
    assert (row["paper"]["trades"], row["paper"]["pnl"]) == (1, 250)
    assert row["live"]["invested"] == 13000 and row["live"]["received"] == 13600
    assert ctx["totals"]["live"]["pnl"] == 600 and ctx["totals"]["paper"]["pnl"] == 250


@pytest.mark.django_db
def test_page_renders_signed_amounts_and_bad_period_falls_back(client):
    user = User.objects.create_user("trader_r")
    _trade(user, -1284, paper=False, reason="SL")
    client.force_login(_admin())
    r = client.get(URL + "?days=abc")
    assert r.status_code == 200 and r.context["days"] == 30
    html = r.content.decode()
    assert "−₹1,284" in html                                        # loss keeps its sign
    assert "Live · real money" in html
