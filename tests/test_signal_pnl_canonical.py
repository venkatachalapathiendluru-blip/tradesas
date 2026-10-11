"""
One canonical definition of a signal's P&L (accounts/signal_pnl.py).

    P&L % = (exit_price - midpoint(entry_lo, entry_hi)) / midpoint * 100, 1 decimal

The tests pin the formula, then prove that every writer (resolvers) and every reader
(Signal Log, War Room table, JSON feed, strategy / trend statistics) goes through it.
Fixtures are deterministic; nothing here touches a broker.
"""
import datetime
import json
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.utils import timezone

from accounts import signal_pnl as sp

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


# ── the formula ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lo,hi,exit_,expected", [
    (126.9, 134.8, 176.6, 35.0),         # T1 level, range midpoint 130.85 (sanity numbers from the audit)
    (126.9, 134.8, 215.9, 65.0),         # T2 level
    (126.9, 134.8, 98.1, -25.0),         # stop-loss level
    (126.9, 134.8, 410.4, 213.6),        # the observed-price exit that produced 213.6%
    (70.1, 75.9, 103.6, 41.9),
    (70.1, 75.9, 86.1, 17.9),
    (100, 100, 100, 0.0),                # flat
    (100, 110, 0, -100.0),               # premium went to zero: a real, valid -100%
])
def test_formula_matches_the_documented_contract(lo, hi, exit_, expected):
    assert sp.signal_pnl_pct(lo, hi, exit_) == expected


def test_ce_and_pe_use_the_same_formula():
    """Both are long options: the premium return does not depend on direction."""
    assert sp.signal_pnl_pct(100, 110, 126) == sp.signal_pnl_pct(100.0, 110.0, 126.0) == 20.0


def test_uses_the_range_midpoint_not_a_bound():
    mid = sp.signal_pnl_pct(100, 120, 132)          # 132 / 110
    lo = sp.signal_pnl_pct(100, 100, 132)           # would be +32.0 if the lower bound were the entry
    hi = sp.signal_pnl_pct(120, 120, 132)
    assert mid == 20.0 and lo == 32.0 and hi == 10.0 and len({mid, lo, hi}) == 3


@pytest.mark.parametrize("lo,hi,exit_", [
    (None, 110, 120), (100, None, 120), (0, 0, 120), (-5, 5, 120), (100, 110, None), (100, 110, -1),
    ("x", 110, 120), (100, 110, "y"), (float("nan"), 110, 120), (100, 110, float("inf")),
])
def test_missing_zero_or_invalid_prices_give_no_pnl(lo, hi, exit_):
    assert sp.signal_pnl_pct(lo, hi, exit_) is None


def test_decimal_and_string_inputs_and_rounding():
    assert sp.signal_pnl_pct(Decimal("126.90"), Decimal("134.80"), Decimal("176.60")) == 35.0
    assert sp.signal_pnl_pct("126.9", "134.8", "176.6") == 35.0
    assert sp.signal_pnl_pct(100, 100, 100.06) == 0.1 and sp.signal_pnl_pct(100, 100, 100.04) == 0.0     # 1 decimal
    assert sp.signal_pnl_pct(3, 3, 4) == 33.3 and sp.signal_pnl_pct(3, 3, 5) == 66.7


def test_display_rule_boundaries():
    assert sp.display_pnl(200) == 200.0 and sp.display_pnl(-200) == -200.0
    assert sp.display_pnl(200.1) is None and sp.display_pnl(-200.1) is None and sp.display_pnl(213.6) is None
    assert sp.display_pnl(None) is None and sp.display_pnl("bad") is None and sp.display_pnl(0) == 0.0


def test_average_uses_only_displayable_values():
    assert sp.average_pnl([213.6, -25.0]) == -25.0                   # Long-Time example: outlier excluded, not averaged in
    assert sp.average_pnl([41.9, 28.3, -15.0]) == 18.4
    assert sp.average_pnl([None, 300]) is None and sp.average_pnl([]) is None


def test_basis_text_explains_the_number():
    assert sp.pnl_basis(126.9, 134.8, 410.4, 213.6) == "(exit 410.4 - entry 130.85) / 130.85 = +213.6%  (hidden: beyond the 200% display limit)"
    assert sp.pnl_basis(126.9, 134.8, 176.6, 35.0) == "(exit 176.6 - entry 130.85) / 130.85 = +35.0%"
    assert sp.pnl_basis(126.9, 134.8, None) == "No exit price recorded"


# ── database fixtures ────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _c(db):
    cache.clear()


def _weekday_ago(n):
    """10:00 IST + n minutes on the most recent weekday before today (statistics ignore weekend rows)."""
    d = timezone.now().astimezone(IST).date() - datetime.timedelta(days=1)
    while d.weekday() >= 5:
        d -= datetime.timedelta(days=1)
    return datetime.datetime.combine(d, datetime.time(10, 0), tzinfo=IST) + datetime.timedelta(minutes=n)


def _sig(source="TREND", outcome="PENDING", lo=100.0, hi=110.0, sl=80.0, t1=130.0, t2=150.0, exit_=None, pnl=None, direction="PE",
         minutes_ago=300, index="NIFTY", at=None):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(
        index=index, direction=direction, confidence="HIGH", confidence_score=80, strategy_source=source, outcome=outcome, spot=22400,
        atm=22400, strike=22400, entry_lo=lo, entry_hi=hi, stop_loss=sl, target1=t1, target2=t2, exit_price=exit_, pnl_pct=pnl,
        valid_until=timezone.now(), vix=14, pcr=1.0, expiry=datetime.date(2026, 10, 6), instrument_key="NSE_FO|1", lot_size=65)
    # stop_loss via update(): these rows model pre-cap history with the
    # authored stop (TradeSignal.save caps new intraday stops at 12%)
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=at or (timezone.now() - datetime.timedelta(minutes=minutes_ago)),
                                               stop_loss=sl)
    s.stop_loss = sl
    return s


# ── writers: every resolver goes through the canonical function ──────────────

def test_live_tracker_books_the_canonical_value(monkeypatch):
    """track_live_signal_outcomes: a T1 hit books exit = observed LTP; P&L from the canonical function."""
    from accounts import tasks
    from accounts.models import TradeSignal

    s = _sig(outcome="PENDING", minutes_ago=10)
    monkeypatch.setattr(tasks, "_live_strike_ltp", lambda *a, **k: 141.0)
    tue_1030 = datetime.datetime(2026, 10, 6, 10, 30, tzinfo=IST)
    with patch("django.utils.timezone.now", return_value=tue_1030.astimezone(datetime.timezone.utc)), \
         patch("django.utils.timezone.localdate", return_value=tue_1030.date()):
        TradeSignal.objects.filter(pk=s.pk).update(generated_at=tue_1030.astimezone(datetime.timezone.utc) - datetime.timedelta(minutes=10))
        tasks.track_live_signal_outcomes.run()
    s.refresh_from_db()
    assert s.outcome == "WIN_T1" and float(s.exit_price) == 141.0
    assert s.pnl_pct == sp.signal_pnl_pct(100, 110, 141.0) == 34.3                # (141 - 105) / 105
    assert "P&L: +34.3%" in s.resolution_note                                     # the note text uses the same value


def test_every_writer_delegates_to_the_canonical_function(monkeypatch):
    """A sentinel in place of the canonical function must appear in what the writers store."""
    from accounts import tasks
    from accounts.models import TradeSignal

    s = _sig(outcome="PENDING", minutes_ago=10)
    monkeypatch.setattr(tasks, "_live_strike_ltp", lambda *a, **k: 90.0)         # inside entry..SL: nothing resolves
    monkeypatch.setattr(tasks, "signal_pnl_pct", lambda *a, **k: 12.3)
    tue = datetime.datetime(2026, 10, 6, 10, 30, tzinfo=IST)
    # live tracker: a stop-loss hit (LTP at/below SL) is booked through the canonical function
    monkeypatch.setattr(tasks, "_live_strike_ltp", lambda *a, **k: 79.0)
    with patch("django.utils.timezone.now", return_value=tue.astimezone(datetime.timezone.utc)), \
         patch("django.utils.timezone.localdate", return_value=tue.date()):
        TradeSignal.objects.filter(pk=s.pk).update(generated_at=tue.astimezone(datetime.timezone.utc) - datetime.timedelta(minutes=10))
        tasks.track_live_signal_outcomes.run()
    s.refresh_from_db()
    assert s.outcome == "LOSS" and float(s.exit_price) == 80.0 and s.pnl_pct == 12.3   # exit at the planned SL, value from the sentinel


def test_loss_is_booked_at_the_planned_stop_not_the_overshoot(monkeypatch):
    from accounts import tasks
    from accounts.models import TradeSignal

    s = _sig(outcome="PENDING", minutes_ago=10)
    monkeypatch.setattr(tasks, "_live_strike_ltp", lambda *a, **k: 70.0)          # gapped through the 80 stop
    tue = datetime.datetime(2026, 10, 6, 10, 30, tzinfo=IST)
    with patch("django.utils.timezone.now", return_value=tue.astimezone(datetime.timezone.utc)), \
         patch("django.utils.timezone.localdate", return_value=tue.date()):
        TradeSignal.objects.filter(pk=s.pk).update(generated_at=tue.astimezone(datetime.timezone.utc) - datetime.timedelta(minutes=10))
        tasks.track_live_signal_outcomes.run()
    s.refresh_from_db()
    assert s.outcome == "LOSS" and float(s.exit_price) == 80.0 and s.pnl_pct == sp.signal_pnl_pct(100, 110, 80.0) == -23.8


def test_open_signal_has_no_pnl():
    s = _sig(outcome="PENDING")
    assert s.pnl_pct is None and s.exit_price is None
    assert sp.signal_pnl_pct(s.entry_lo, s.entry_hi, s.exit_price) is None


# ── readers: Signal Log, War Room table, JSON feed, statistics ───────────────

@pytest.fixture
def admin_client(client):
    u = User.objects.create_user("pnl_admin", "a@example.com", "pw", is_staff=True, is_superuser=True)
    client.force_login(u)
    return client


def _book():
    """Deterministic book: a normal T1, an observed-price T2 beyond the display limit, an SL loss, an open signal."""
    t1 = _sig("TREND", "WIN_T1", exit_=141.0, pnl=sp.signal_pnl_pct(100, 110, 141.0), at=_weekday_ago(0))          # +34.3
    big = _sig("TREND", "WIN_T2", lo=126.9, hi=134.8, t1=176.6, t2=215.9, exit_=410.4, pnl=sp.signal_pnl_pct(126.9, 134.8, 410.4), at=_weekday_ago(20))  # +213.6
    loss = _sig("TREND", "LOSS", exit_=80.0, pnl=sp.signal_pnl_pct(100, 110, 80.0), at=_weekday_ago(40))           # -23.8
    open_ = _sig("TREND", "PENDING", at=_weekday_ago(60))
    return t1, big, loss, open_


def test_war_room_json_rows_match_the_canonical_value_and_hide_the_outlier(admin_client):
    t1, big, loss, open_ = _book()
    d = admin_client.get("/marketdata/api/signal-state/?index=NIFTY").json()
    rows = {(r["strike"], r["outcome"], r["entry_lo"]): r for r in d["recent_signals"]}
    r_t1 = rows[(22400, "WIN_T1", 100.0)]
    assert r_t1["pnl_pct"] == sp.signal_pnl_pct(100, 110, 141.0) == 34.3
    assert "exit 141 - entry 105.00" in r_t1["pnl_basis"]
    r_big = rows[(22400, "WIN_T2", 126.9)]
    assert r_big["pnl_pct"] is None                                   # beyond the display limit, same rule as the Signal Log
    assert "+213.6%" in r_big["pnl_basis"] and "hidden" in r_big["pnl_basis"] and r_big["outcome_label"] == "T2 Hit"
    assert rows[(22400, "LOSS", 100.0)]["pnl_pct"] == -23.8
    assert rows[(22400, "PENDING", 100.0)]["pnl_pct"] is None and rows[(22400, "PENDING", 100.0)]["pnl_basis"] == ""


def test_war_room_statistics_use_the_same_displayable_population(admin_client):
    _book()
    d = admin_client.get("/marketdata/api/signal-state/?index=NIFTY").json()
    # TREND: wins=2 (T1,T2), losses=1 -> 3 closed; win rate = 2/3. Average P&L is over the DISPLAYABLE values only: (34.3 + -23.8) / 2
    st = d["signal_stats"]
    assert (st["total"], st["wins"], st["losses"], st["expired"], st["win_rate"]) == (3, 2, 1, 0, 67)
    assert st["avg_pnl"] == sp.average_pnl([34.3, 213.6, -23.8]) == 5.2
    assert st["avg_win"] == 34.3 and st["avg_loss"] == -23.8           # the outlier is in neither average
    snip = {x["strategy_source"]: x for x in d["strategy_snippets"]}["TREND"]
    assert snip["total"] == 3 and snip["win_rate"] == 67 and snip["avg_pnl"] == 5.2


def test_war_room_table_page_and_signal_log_page_show_the_same_values(admin_client):
    t1, big, loss, open_ = _book()
    page = admin_client.get("/marketdata/war-room/?index=NIFTY")
    rows = {(r["outcome"], r["entry_lo"]): r for r in page.context["recent_signals"]}
    assert rows[("WIN_T1", 100.0)]["pnl_pct"] == 34.3 and rows[("WIN_T2", 126.9)]["pnl_pct"] is None
    html = page.content.decode()
    assert "34.3%" in html and ">213.6%<" not in html and "213.6%</td>" not in html           # the outlier is not a cell value
    assert 'title="(exit 410.4 - entry 130.85) / 130.85 = +213.6%  (hidden' in html          # but its derivation is one hover away
    log = admin_client.get("/signal-log/")
    assert log.status_code == 200
    assert "34.3" in log.content.decode() and "213.6" not in log.content.decode()          # same rule on the Signal Log


def test_stored_history_is_never_rewritten_by_reading_or_displaying_it(admin_client):
    t1, big, loss, open_ = _book()
    before = list(type(t1).objects.order_by("id").values_list("id", "outcome", "exit_price", "pnl_pct"))
    admin_client.get("/marketdata/api/signal-state/?index=NIFTY")
    admin_client.get("/marketdata/war-room/?index=NIFTY")
    admin_client.get("/signal-log/")
    after = list(type(t1).objects.order_by("id").values_list("id", "outcome", "exit_price", "pnl_pct"))
    assert before == after and [r[3] for r in after if r[1] == "WIN_T2"] == [213.6]       # the stored 213.6 is untouched


def test_the_two_display_guards_are_the_same_function():
    import inspect

    from accounts import views as av
    from marketdata import views as mv

    for src in (inspect.getsource(av), inspect.getsource(mv)):
        assert "abs(pnl) > 200" not in src                              # the duplicated inline rule is gone
        assert "display_pnl" in src


def test_stored_pnl_is_exactly_derivable_from_the_stored_exit_price(monkeypatch):
    """The live tracker sees an unrounded LTP but stores a 1-decimal exit price; the stored P&L must be the
    canonical value OF THAT STORED PRICE (otherwise raw DB -> recalculation can differ by 0.1)."""
    from accounts import tasks
    from accounts.models import TradeSignal

    s = _sig(outcome="PENDING", minutes_ago=10, lo=115.4, hi=122.6, t1=145.2, t2=178.5, sl=95.2)
    monkeypatch.setattr(tasks, "_live_strike_ltp", lambda *a, **k: 153.349)         # stored as 153.3
    tue = datetime.datetime(2026, 10, 6, 10, 30, tzinfo=IST)
    with patch("django.utils.timezone.now", return_value=tue.astimezone(datetime.timezone.utc)), \
         patch("django.utils.timezone.localdate", return_value=tue.date()):
        TradeSignal.objects.filter(pk=s.pk).update(generated_at=tue.astimezone(datetime.timezone.utc) - datetime.timedelta(minutes=10))
        tasks.track_live_signal_outcomes.run()
    s.refresh_from_db()
    assert float(s.exit_price) == 153.3
    assert s.pnl_pct == sp.signal_pnl_pct(s.entry_lo, s.entry_hi, s.exit_price) == 28.8
    assert sp.pnl_basis(s.entry_lo, s.entry_hi, s.exit_price, s.pnl_pct).endswith("= +28.8%")


def test_summary_caches_are_versioned_so_a_definition_change_is_not_served_stale():
    import inspect

    from marketdata import views as mv

    src = inspect.getsource(mv)
    assert "ds_stratstats_v2:" in src and "ds_sigstats_v2:" in src and 'f"ds_stratstats:' not in src
