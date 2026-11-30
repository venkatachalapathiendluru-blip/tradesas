"""C-2: unknown engine attribution is never counted as TREND.

Covers deleted signal rows, null/malformed ids, blank sources, refs that name
an engine disagreeing with their row, cross-account copies of one signal, the
stage cache, calibration and display labels.
"""
import datetime as dt

import pytest
from django.utils import timezone

pytestmark = [pytest.mark.engine_stage, pytest.mark.django_db]


def _sig(src="TREND", pnl=10.0, i=0):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", strike=22500 + i, spot=22500,
                                   atm=22500, pcr=1.0, vix=14, entry_lo=100, entry_hi=103, stop_loss=90, target1=120,
                                   target2=140, strategy_source=src,
                                   outcome="WIN_T1" if pnl > 0 else "LOSS", pnl_pct=pnl)
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=timezone.now() - dt.timedelta(days=1))
    return s


def _trade(user, ref, pnl=500, i=0):
    from autotrade.models import AutoTrade

    return AutoTrade.objects.create(user=user, index="NIFTY", strike=22500 + i, option_type="CE", lots=1,
                                    lot_size=65, quantity=65, entry_price=100, sl_price=88, target_price=130,
                                    status="CLOSED", paper_trade=True, pnl=pnl, net_pnl=pnl,
                                    signal_ref=ref, closed_at=timezone.now())


@pytest.fixture(autouse=True)
def _fresh_cache():
    from django.core.cache import cache

    cache.delete_pattern("engine_stage:*")
    cache.delete("conf_calibration:v1")
    from autotrade.signal_tracking import _TS_SOURCE_CACHE

    _TS_SOURCE_CACHE.clear()
    yield
    cache.delete_pattern("engine_stage:*")
    cache.delete("conf_calibration:v1")


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user("attr_user", password="x")


# ── trade_engine (pure) ──────────────────────────────────────────────────────

@pytest.mark.parametrize("ref,row,expected", [
    ("TradeSignal:5", "SCALP", "SCALP"),
    ("TradeSignal:5", "trend", "TREND"),
    ("TradeSignal:5", None, "UNKNOWN"),          # row deleted
    ("TradeSignal:5", "", "UNKNOWN"),            # blank source
    ("TradeSignal:5", "MYSTERY", "UNKNOWN"),     # not an engine
    ("WAR_ROOM_AUTO:SMARTMONEY:5", None, "SMARTMONEY"),   # named on the trade itself
    ("WAR_ROOM_AUTO:SMARTMONEY:5", "SMARTMONEY", "SMARTMONEY"),
    ("WAR_ROOM_AUTO:SMARTMONEY:5", "SCALP", "UNKNOWN"),   # trade and row disagree
    ("WAR_ROOM_AUTO:SOURCE:5", "TREND", "UNKNOWN"),       # junk engine token
    ("WAR_ROOM_AUTO:5", "TREND", "UNKNOWN"),               # malformed
    ("", None, "UNKNOWN"),
])
def test_trade_engine(ref, row, expected):
    from autotrade.services.engine_stage import trade_engine

    assert trade_engine(ref, row) == expected


# ── paper record / go-live gate ──────────────────────────────────────────────

def test_deleted_signal_trades_are_excluded_from_trend_and_counted(user):
    from autotrade.services.engine_stage import _paper_record

    kept = _sig("TREND", i=1)
    gone = _sig("TREND", i=2)
    _trade(user, f"TradeSignal:{kept.id}", pnl=400, i=1)
    _trade(user, f"TradeSignal:{gone.id}", pnl=9000, i=2)
    gone.delete()
    rec = _paper_record("TREND")
    assert rec["n"] == 1 and rec["net"] == 400
    assert rec["unattributed"] == 1


def test_unknown_trades_cannot_make_trend_live(user):
    """60 profitable trades on deleted signals used to satisfy the PAPER->LIVE
    rule for TREND; now they count for no engine."""
    from accounts.models import TradeSignal
    from autotrade.services.engine_stage import stage_info

    ids = []
    for i in range(60):
        s = _sig("TREND", i=i)
        _trade(user, f"TradeSignal:{s.id}", pnl=500 if i % 4 else -300, i=i)
        ids.append(s.id)
    TradeSignal.objects.filter(id__in=ids).delete()
    info = stage_info("TREND")
    assert info["stage"] == "PAPER" and not info["live_ready"]
    assert info["paper"]["n"] == 0 and info["paper"]["unattributed"] == 60


def test_blank_and_conflicting_sources_are_unattributed(user):
    from autotrade.services.engine_stage import ENGINES, _paper_record

    blank = _sig("", i=1)
    conflict = _sig("SCALP", i=2)
    _trade(user, f"TradeSignal:{blank.id}", i=1)
    _trade(user, f"WAR_ROOM_AUTO:SMARTMONEY:{conflict.id}", i=2)
    for eng in ENGINES:
        assert _paper_record(eng)["n"] == 0, eng
    assert _paper_record("TREND")["unattributed"] == 2


def test_engine_named_in_ref_counts_for_that_engine_even_if_row_deleted(user):
    from autotrade.services.engine_stage import _paper_record

    s = _sig("SMARTMONEY", i=1)
    _trade(user, f"WAR_ROOM_AUTO:SMARTMONEY:{s.id}", pnl=700, i=1)
    s.delete()
    assert _paper_record("SMARTMONEY")["n"] == 1
    assert _paper_record("TREND")["n"] == 0


def test_null_and_malformed_ids_count_for_no_engine(user):
    from autotrade.services.engine_stage import ENGINES, _paper_record

    for ref in ("TradeSignal:", "TradeSignal:abc", "", "SIGNAL:NIFTY"):
        _trade(user, ref)
    assert all(_paper_record(e)["n"] == 0 for e in ENGINES)


def test_cross_account_copies_of_one_signal_count_once(user, django_user_model):
    from autotrade.services.engine_stage import _paper_record

    other = django_user_model.objects.create_user("attr_user2", password="x")
    s = _sig("SCALP", i=1)
    _trade(user, f"TradeSignal:{s.id}", pnl=300, i=1)
    _trade(other, f"TradeSignal:{s.id}", pnl=300, i=1)
    rec = _paper_record("SCALP")
    assert rec["n"] == 1 and rec["net"] == 300


def test_stale_pre_fix_stage_cache_is_not_used(settings):
    """Stage records cached by the old code (key v1) counted unknown trades as
    TREND; the new key version ignores them."""
    from django.core.cache import cache

    from autotrade.services.engine_stage import stage_info

    cache.set("engine_stage:v1:TREND::True", {"engine": "TREND", "stage": "LIVE", "live_ready": True,
                                              "reason": "stale", "signals": None, "paper": None}, 600)
    assert stage_info("TREND")["stage"] == "PAPER"


def test_unknown_engine_is_never_traded():
    from autotrade.services.engine_stage import allows, stage_info

    assert stage_info("UNKNOWN")["stage"] == "SHADOW"
    assert allows("UNKNOWN", live=False)[0] is False
    assert allows("UNKNOWN", live=True)[0] is False


# ── execution-path lookup ────────────────────────────────────────────────────

def test_source_for_signal_ref_reports_unknown_instead_of_trend(user, monkeypatch):
    from accounts.models import TradeSignal
    from autotrade.models import AutoTradeProfile
    from autotrade.services.signal_sources import UNKNOWN_SOURCE, profile_wants, source_for_signal_ref

    s = _sig("SCALP", i=1)
    assert source_for_signal_ref(f"TradeSignal:{s.id}") == "SCALP"
    assert source_for_signal_ref("MANUAL:x") is None                    # non-canonical: unchanged
    s.delete()
    assert source_for_signal_ref(f"TradeSignal:{s.id}") == UNKNOWN_SOURCE  # deleted row
    assert source_for_signal_ref("TradeSignal:abc") == UNKNOWN_SOURCE      # malformed id

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(TradeSignal.objects, "filter", boom)
    assert source_for_signal_ref("TradeSignal:1") == UNKNOWN_SOURCE        # lookup failure

    p, _ = AutoTradeProfile.objects.get_or_create(user=user)
    assert profile_wants(p, UNKNOWN_SOURCE) is False                       # no fan-out


# ── calibration and labels ───────────────────────────────────────────────────

def test_blank_source_signals_do_not_feed_trend_calibration():
    from accounts.confidence_calibration import table

    for i in range(5):
        _sig("", pnl=-10.0, i=i)
    _sig("TREND", pnl=10.0, i=99)
    t = table(refresh=True)
    assert t["engine"]["TREND"][:2] == (1, 1)
    assert "" not in t["engine"] and "TREND" in t["engine"]
    assert t["global"][1] == 6          # still part of the all-engines prior


def test_deleted_signal_trade_is_labelled_unknown_not_trend():
    from autotrade.signal_tracking import engine_label_from_ref

    s = _sig("VOLPROFILE", i=1)
    ref = f"TradeSignal:{s.id}"
    s.delete()
    assert engine_label_from_ref(ref) == "Unknown engine"


def test_existing_signal_rows_keep_their_engine_label():
    from autotrade.signal_tracking import engine_label_from_ref

    assert engine_label_from_ref(f"TradeSignal:{_sig('TREND', i=1).id}") == "Trend Signal"
    assert engine_label_from_ref(f"TradeSignal:{_sig('SCALP', i=2).id}") == "Quick Scalp"
