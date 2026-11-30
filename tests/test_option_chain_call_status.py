"""Option Chain setup card (optionchain.views._today_call_status).

22 Oct 2026: the card was TREND-only and PENDING-only, so on 21 Oct NIFTY said
"No Clear Setup" for ~295 of 375 minutes, through the whole PE fall. It now
carries today's open official call, and otherwise says why there is no trade
plus today's calls with their results."""
import datetime
from unittest.mock import patch

import pytest
import pytz

from accounts.models import TradeSignal
from optionchain.views import _today_call_status

IST = pytz.timezone("Asia/Kolkata")
DAY = datetime.date(2026, 10, 21)


def _at(h, m):
    return IST.localize(datetime.datetime(DAY.year, DAY.month, DAY.day, h, m))


def _sig(source, gen, direction="PE", outcome="PENDING", resolved=None, pnl=None):
    s = TradeSignal.objects.create(
        index="NIFTY", direction=direction, confidence="HIGH", confidence_score=70,
        spot=1.0, atm=1, strike=22850, entry_lo=1, entry_hi=2, target1=3, target2=4, stop_loss=0.5,
        strategy_source=source, outcome=outcome, resolved_at=resolved, pnl_pct=pnl,
    )
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=gen)
    s.refresh_from_db()
    return s


@pytest.fixture(autouse=True)
def _engines():
    with patch("accounts.official_call._callable_engines", return_value={"TREND", "SCALP"}):
        yield


@pytest.mark.django_db
def test_open_official_call_of_any_paper_engine_is_the_card():
    s = _sig("SCALP", _at(11, 45), outcome="WIN_T1", resolved=_at(12, 15), pnl=22.4)
    st = _today_call_status("NIFTY", _at(12, 0))
    assert st["open_call"].id == s.id                       # not TREND, still open at 12:00
    assert st["calls"][0]["result"] == "Open" and st["calls"][0]["pnl_pct"] is None


@pytest.mark.django_db
def test_after_the_call_closes_card_says_last_call_and_result():
    _sig("TREND", _at(11, 45), outcome="WIN_T1", resolved=_at(12, 15), pnl=22.4)
    st = _today_call_status("NIFTY", _at(12, 30))
    assert st["open_call"] is None
    assert st["headline"] == "Last call: BUY PE 22850 — T1 hit"
    assert st["calls"][0]["css"] == "win" and st["calls"][0]["pnl_pct"] == 22.4


@pytest.mark.django_db
def test_later_calls_are_not_known_yet():
    _sig("TREND", _at(13, 35))
    st = _today_call_status("NIFTY", _at(12, 0))
    assert st["calls"] == [] and st["headline"] == "No call yet today"


@pytest.mark.django_db
@pytest.mark.parametrize("hm,headline", [((9, 0), "Pre-open"), ((9, 40), "Opening window"),
                                         ((16, 0), "Market closed")])
def test_session_reasons(hm, headline):
    assert _today_call_status("NIFTY", _at(*hm))["headline"] == headline


@pytest.mark.django_db
def test_holiday_says_market_closed_today():
    with patch("marketdata.holidays.is_trading_day", return_value=False):
        assert _today_call_status("NIFTY", _at(11, 0))["headline"] == "Market closed today"
