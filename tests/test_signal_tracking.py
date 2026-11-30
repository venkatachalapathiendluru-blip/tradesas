"""Signal tracking: fired vs traded, per-engine denominators, fidelity.

The P&L book previously attributed P&L to engines with no signal-side
denominator — you could see that "Smart Money" made ₹4,000 but not that the
engine fired 40 signals and you took 3.
"""
import datetime as dt

import pytest
from django.utils import timezone

from accounts.models import TradeSignal
from autotrade.models import AutoTrade
from autotrade.signal_tracking import get_signal_coverage


def _signal(index="NIFTY", source="TREND", outcome="WIN_T1", pnl_pct=40.0,
            lo=100.0, hi=110.0, lot=65, age_h=2, pk=None):
    ts = timezone.now() - dt.timedelta(hours=age_h)
    kwargs = dict(
        index=index, direction="CE", confidence="HIGH", confidence_score=80,
        spot=23000, atm=23000, strike=23000, entry_lo=lo, entry_hi=hi,
        target1=140, target2=170, stop_loss=80, vix=14, pcr=1.1,
        outcome=outcome, pnl_pct=pnl_pct, lot_size=lot,
        strategy_source=source, signal_type="MAIN", expiry=ts.date(),
    )
    if pk is not None:
        kwargs["id"] = pk
    s = TradeSignal.objects.create(**kwargs)
    # generated_at is auto_now_add — force the age we asked for
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=ts)
    s.refresh_from_db()
    return s


def _trade(user, ref, status="CLOSED", pnl=0.0, age_h=3, lots=1, lot_size=65):
    t = AutoTrade.objects.create(
        user=user, index="NIFTY", strike=23000, option_type="CE",
        signal_ref=ref, lots=lots, lot_size=lot_size, quantity=lots * lot_size,
        entry_price=100, status=status, paper_trade=True,
        created_at=timezone.now() - dt.timedelta(hours=age_h),
        closed_at=(timezone.now() - dt.timedelta(hours=age_h - 1)) if status == "CLOSED" else None,
    )
    t.pnl = pnl
    t.save(update_fields=["pnl"])
    return t


@pytest.fixture
def user(db):
    from django.contrib.auth import get_user_model

    return get_user_model().objects.create_user("siguser", password="x")


# ── coverage math ──────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_coverage_counts_only_traded_signals(user):
    taken = _signal(pk=101)
    _signal(pk=102)                       # fired, never traded
    _trade(user, f"TradeSignal:{taken.pk}", pnl=1200)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["fired"] == 2
    assert cov["executed"] == 1
    assert cov["missed"] == 1
    assert cov["coverage_pct"] == 50.0
    assert cov["captured"] == 1200


@pytest.mark.django_db
def test_all_ref_formats_link_to_the_same_signal(user):
    """TradeSignal:12, WAR_ROOM_AUTO:SMARTMONEY:12 and bare 12 are one signal."""
    sig = _signal(pk=201)
    _trade(user, f"TradeSignal:{sig.pk}", pnl=300)
    _trade(user, f"WAR_ROOM_AUTO:SMARTMONEY:{sig.pk}", pnl=400)
    _trade(user, str(sig.pk), pnl=500)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["fired"] == 1
    assert cov["executed"] == 1, "one signal traded 3x is still one covered signal"
    assert cov["captured"] == 1200, "all three fills' P&L is captured"
    assert cov["unlinked"] == 0


@pytest.mark.django_db
def test_refs_without_a_signal_pk_are_unlinked_not_guessed(user):
    sig = _signal(pk=301)
    _trade(user, "TERMINAL:NIFTY", pnl=200)
    _trade(user, "OC_MANUAL", pnl=100)
    _trade(user, f"TradeSignal:{sig.pk}", pnl=50)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["unlinked"] == 2
    assert cov["executed"] == 1
    assert cov["missed"] == 0


@pytest.mark.django_db
def test_signals_outside_window_are_ignored(user):
    _signal(age_h=24 * 45)               # 45 days old
    sig = _signal(pk=401, age_h=3)
    _trade(user, f"TradeSignal:{sig.pk}", pnl=100)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["fired"] == 1
    assert cov["executed"] == 1


@pytest.mark.django_db
def test_coverage_is_scoped_to_the_users_indices(user):
    _signal(index="SENSEX", pk=501)
    _signal(index="NIFTY", pk=502)

    cov = get_signal_coverage(user, paper_mode=True, days=30, indices="NIFTY")
    assert cov["fired"] == 1, "a SENSEX signal is not this user's denominator"
    assert cov["indexes"] == ["NIFTY"]


@pytest.mark.django_db
def test_zero_signals_returns_safe_empty_shape(user):
    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["fired"] == 0 and cov["executed"] == 0
    assert cov["engines"] == [] and cov["recent"] == []
    assert cov["coverage_pct"] == 0.0


# ── missed signals ─────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_missed_upside_values_the_signal_entry_band(user):
    # 40% of the 105 midpoint on a 65 lot = 2,730 that was never booked
    _signal(pk=601, outcome="WIN_T2", pnl_pct=40.0, lo=100.0, hi=110.0, lot=65)
    _signal(pk=602, outcome="LOSS", pnl_pct=-20.0)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["missed_wins"] == 1, "only the winner counts as upside left"
    assert cov["missed_upside"] == 2730


# ── fidelity ───────────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_trade_against_its_signal_is_flagged_as_contradiction(user):
    sig = _signal(pk=701, outcome="WIN_T1", pnl_pct=30.0)   # signal says target hit
    _trade(user, f"TradeSignal:{sig.pk}", pnl=-500)          # trade lost anyway

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["fidelity_total"] == 1
    assert cov["fidelity_bad"] == 1
    assert cov["fidelity_ok"] == 0
    c = cov["contradictions"][0]
    assert c["signal_id"] == sig.pk and c["trade_pnl"] == -500.0
    assert c["trade_pnl_txt"] == "−₹500", "signed display string, no '₹-500'"


@pytest.mark.django_db
def test_contradiction_pnl_text_signs(user):
    win = _signal(pk=751, outcome="LOSS", pnl_pct=-10.0)
    _trade(user, f"TradeSignal:{win.pk}", pnl=1250.4)        # made money on a losing signal
    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["contradictions"][0]["trade_pnl_txt"] == "+₹1250"


@pytest.mark.django_db
def test_trade_agreeing_with_its_signal_is_clean(user):
    sig = _signal(pk=801, outcome="WIN_T1", pnl_pct=30.0)
    _trade(user, f"TradeSignal:{sig.pk}", pnl=900)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["fidelity_ok"] == 1 and cov["fidelity_bad"] == 0
    assert cov["contradictions"] == []


@pytest.mark.django_db
def test_unresolved_signals_do_not_count_against_fidelity(user):
    sig = _signal(pk=901, outcome="PENDING", pnl_pct=None)
    _trade(user, f"TradeSignal:{sig.pk}", pnl=400)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["fidelity_total"] == 0
    assert cov["executed"] == 1


# ── per-engine breakdown ───────────────────────────────────────────────────

@pytest.mark.django_db
def test_per_engine_denominators_and_realized_pnl(user):
    sm = _signal(source="SMARTMONEY", pk=1001)
    _signal(source="SMARTMONEY", pk=1002)
    _signal(source="TREND", pk=1003, outcome="LOSS", pnl_pct=-15.0)
    _trade(user, f"TradeSignal:{sm.pk}", pnl=800)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    by = {e["source"]: e for e in cov["engines"]}
    assert by["SMARTMONEY"]["fired"] == 2
    assert by["SMARTMONEY"]["executed"] == 1
    assert by["SMARTMONEY"]["missed"] == 1
    assert by["SMARTMONEY"]["coverage_pct"] == 50.0
    assert by["SMARTMONEY"]["realized"] == 800
    assert by["TREND"]["executed"] == 0
    # short display name, matching the sidebar/daily-setup wording — the model
    # choice says "Short-Term Signal" but the app calls it Trend everywhere
    assert by["TREND"]["label"] == "Trend Signal"


@pytest.mark.django_db
def test_engine_win_rate_denominator_excludes_pending(user):
    _signal(source="TREND", pk=1101, outcome="WIN_T1")
    _signal(source="TREND", pk=1102, outcome="LOSS")
    _signal(source="TREND", pk=1103, outcome="PENDING")
    _signal(source="TREND", pk=1104, outcome="EXPIRED")

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    eng = cov["engines"][0]
    assert eng["win_rate"] == 50.0, "1 win / 1 loss — PENDING and EXPIRED excluded"
    assert eng["pending"] == 1 and eng["expired"] == 1


@pytest.mark.django_db
def test_paper_and_live_books_are_separate(user):
    sig = _signal(pk=1201)
    _trade(user, f"TradeSignal:{sig.pk}", pnl=100)

    assert get_signal_coverage(user, paper_mode=True)["executed"] == 1
    assert get_signal_coverage(user, paper_mode=False)["executed"] == 0


@pytest.mark.django_db
def test_net_pnl_is_used_when_known(user):
    """Realized must be net of charges, matching the KPI strip."""
    from autotrade.models import AutoTrade as AT

    sig = _signal(pk=1301)
    t = _trade(user, f"TradeSignal:{sig.pk}", pnl=1000)
    AT.objects.filter(pk=t.pk).update(net_pnl=900.0)

    cov = get_signal_coverage(user, paper_mode=True, days=30)
    assert cov["captured"] == 900.0
    assert cov["engines"][0]["realized"] == 900.0


# ── view wiring ────────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_portfolio_page_exposes_signal_coverage(user, monkeypatch):
    from unittest.mock import patch

    from accounts.models import Subscription
    from autotrade import views as at_views
    from django.test import RequestFactory

    sub = Subscription.objects.create(
        user=user, plan=Subscription.PLAN_MONTHLY, status="active"
    )
    sub.activate(Subscription.PLAN_MONTHLY, days=30)
    sig = _signal(pk=1401)
    _signal(pk=1402, outcome="LOSS", pnl_pct=-20.0)
    _trade(user, f"TradeSignal:{sig.pk}", pnl=250)

    captured = {}

    def fake_render(req, template, ctx):
        captured.update(ctx)
        return "ok"

    monkeypatch.setattr(at_views, "render", fake_render)
    monkeypatch.setattr(at_views, "_get_or_create_profile", lambda u: None)
    rf = RequestFactory()
    request = rf.get("/autotrade/pnl-book/")
    request.user = user
    request.session = {}
    at_views.portfolio_page(request)

    assert "signal_coverage" in captured, "template would render no signal section"
    cov = captured["signal_coverage"]
    assert cov["fired"] == 2 and cov["executed"] == 1
    assert cov["engines"] and "label" in cov["engines"][0]
    assert cov["recent"] and "executed" in cov["recent"][0]


# ── engine attribution taxonomy ────────────────────────────────────────────
# The old resolver substring-matched engine names and checked WAR_ROOM_AUTO
# last, so `WAR_ROOM_AUTO:OCCHAIN:109` — which names its engine in segment 2 —
# fell through to the generic "Auto Paper" bucket and Option Chain never
# appeared in the ₹ by Engine table.

@pytest.mark.parametrize(
    "ref,expected",
    [
        # engine named in segment 2 of a war-room ref
        ("WAR_ROOM_AUTO:OCCHAIN:109", "Option Chain"),
        ("WAR_ROOM_AUTO:VOLPROFILE:184", "Volume Profile"),
        ("WAR_ROOM_AUTO:SMARTMONEY:412", "Smart Money"),
        ("WAR_ROOM_AUTO:SCALP:12", "Quick Scalp"),
        ("WAR_ROOM_AUTO:NIGHTPLAN:9", "Night Plan"),
        ("WAR_ROOM_AUTO:HARMONICS:5", "Harmonics"),
        # a bare TradeSignal pk takes its engine from the signal row; with no
        # readable row the engine is unknown, never assumed TREND (C-2). The
        # TREND-row case is in tests/test_engine_attribution.py.
        ("TradeSignal:182", "Unknown engine"),
        # option-chain quick execute passes the *display* label, not the enum
        ("OC_ALGO:Vol Profile", "Volume Profile"),
        ("OC_ALGO:Smart Money", "Smart Money"),
        ("OC_ALGO:OCCHAIN", "Option Chain"),
        ("OC_ALGO:SIGNAL", "Option Chain"),
        ("OC_MANUAL", "Option Chain"),
        # execution surfaces, not engines
        ("TERMINAL:NIFTY", "Trade Terminal"),
        ("0DTE_WAR_ROOM:NIFTY", "0DTE War Room"),
        ("SIMULATOR", "Simulator"),
        ("BOT:1:option_buying", "Bot · Option Buying"),
        ("algo:vwap_breakout", "Algo · Vwap Breakout"),
        # engine-less refs must not borrow an engine's name
        ("WAR_ROOM_AUTO:MANUAL:7", "Auto Paper"),
        ("WAR_ROOM_TICKET:MANUAL", "Manual"),
        ("Signal:NIFTY:CE", "Manual"),
        ("MANUAL", "Manual"),
        ("", "Manual"),
        (None, "Manual"),
    ],
)
def test_engine_label_parses_every_ref_format(ref, expected):
    from autotrade.signal_tracking import engine_label_from_ref

    assert engine_label_from_ref(ref) == expected


def test_engine_label_is_case_insensitive_on_the_engine_segment():
    from autotrade.signal_tracking import engine_label_from_ref

    assert engine_label_from_ref("war_room_auto:occhain:9") == "Option Chain"
    assert engine_label_from_ref("oc_algo:smart_money") == "Smart Money"


def test_journal_and_pnl_book_share_one_label_taxonomy():
    """auto_journal kept its own copy of the table and drifted from views."""
    from autotrade.services.auto_journal import _strategy_label
    from autotrade.views import _strategy_label_from_ref

    for ref in ("WAR_ROOM_AUTO:OCCHAIN:109", "0DTE_WAR_ROOM:NIFTY",
                "TERMINAL:NIFTY", "TradeSignal:7", "OC_MANUAL"):
        assert _strategy_label(ref) == _strategy_label_from_ref(ref), ref


@pytest.mark.django_db
def test_option_chain_trade_is_not_bucketed_as_auto_paper(user):
    from accounts.models import Subscription
    from autotrade import views as at_views
    from django.test import RequestFactory

    sub = Subscription.objects.create(
        user=user, plan=Subscription.PLAN_MONTHLY, status="active"
    )
    sub.activate(Subscription.PLAN_MONTHLY, days=30)
    _signal(pk=1501, source="OCCHAIN")
    _trade(user, "WAR_ROOM_AUTO:OCCHAIN:1501", pnl=8600)
    _trade(user, "WAR_ROOM_AUTO:MANUAL:1502", pnl=-100)

    captured = {}
    from unittest.mock import patch
    with patch.object(at_views, "render",
                      lambda req, template, ctx: captured.update(ctx) or "ok"), \
         patch.object(at_views, "_get_or_create_profile", lambda u: None):
        rf = RequestFactory()
        request = rf.get("/autotrade/pnl-book/")
        request.user = user
        request.session = {}
        at_views.portfolio_page(request)

    rows = {e["label"]: e for e in captured["engine_attribution"]}
    assert "Option Chain" in rows, sorted(rows)
    assert rows["Option Chain"]["trades"] == 1
    assert rows["Option Chain"]["pnl"] == 8600
    assert "Auto Paper" in rows and rows["Auto Paper"]["trades"] == 1
