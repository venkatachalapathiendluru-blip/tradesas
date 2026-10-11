"""Realistic paper fills (autotrade/services/paper_fill.py)."""
import pytest

pytestmark = pytest.mark.paper_fill_realism


def test_entry_pays_the_ask_or_a_half_spread():
    from autotrade.services.paper_fill import entry_fill

    assert entry_fill(100.0, {"ask": 100.8, "bid": 99.2}) == 100.8
    assert entry_fill(100.0, {}) == 100.5                          # no quote: LTP + 0.5%
    assert entry_fill(100.0, {"ask": 120.0}) == 100.5              # stale/odd ask ignored
    assert entry_fill(None, {}) is None


def test_exit_gets_the_bid_and_stops_slip():
    from autotrade.services.paper_fill import exit_fill

    assert exit_fill(100.0, {"bid": 99.4}, "TARGET") == 99.4
    assert exit_fill(100.0, {}, "TIMESTOP") == 99.5
    assert exit_fill(100.0, {"bid": 99.4}, "SL") == round(99.4 * 0.99, 2)    # stop fills below trigger
    assert exit_fill(100.0, {}, "FULLY_EXITED") == 100.0           # accounting entry, not a sale


def test_switch_off(settings):
    from autotrade.services.paper_fill import entry_fill, exit_fill

    settings.PAPER_FILL_REALISM = False
    assert entry_fill(100.0, {"ask": 101}) == 100.0 and exit_fill(100.0, {"bid": 99}, "SL") == 100.0


@pytest.mark.django_db
def test_close_trade_books_paper_exit_at_the_bid(django_user_model):
    from autotrade.models import AutoTrade
    from autotrade.tasks import _close_trade

    user = django_user_model.objects.create_user("pf_user", password="x")
    t = AutoTrade.objects.create(user=user, index="NIFTY", strike=22500, option_type="CE", lots=1, lot_size=65,
                                 quantity=65, entry_price=100, sl_price=88, target_price=130, status="OPEN",
                                 paper_trade=True)
    _close_trade(t, 110.0, "TARGET", quote_meta={"bid": 109.6, "ask": 110.4})
    t.refresh_from_db()
    assert float(t.exit_price) == 109.6 and float(t.pnl) == round((109.6 - 100) * 65, 2)
