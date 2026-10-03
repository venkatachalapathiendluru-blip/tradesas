"""Targets must be reachable within the day's expected range (BANKNIFTY ~Rs800 premium case)."""
import pytest

from marketdata.target_reach import cap_targets_to_range, expected_range_pts


def test_banknifty_target_is_lowered_to_a_reachable_distance():
    # entry ~811, old shape: T1 +21%, T2 +50%; spot 54450, VIX 14.4 -> range ~494 pts
    t1, t2 = cap_targets_to_range(805, 817, 982.0, 1216.0, 54450, 14.4)
    assert 880 <= t1 <= 910            # ~+10-12%, not +21%
    assert t1 < 982.0 and t1 > 817 and t2 > t1 and t2 <= 1216.0
    # the index move T1 now needs is <= 35% of the expected range
    assert (t1 - 811) / 0.5 <= 0.35 * expected_range_pts(54450, 14.4) + 1


def test_nifty_target_is_left_alone():
    # entry ~130, T1 +21% (~27 prem pts ~ 55 index pts, ~27% of range): already reachable
    assert cap_targets_to_range(128, 132, 157.3, 195.0, 22422, 14.4) == (157.3, 195.0)


@pytest.mark.parametrize("spot,vix", [(0, 14), (54000, 0), (None, 14), ("x", 14)])
def test_missing_or_bad_inputs_change_nothing(spot, vix):
    assert cap_targets_to_range(805, 817, 982.0, 1216.0, spot, vix) == (982.0, 1216.0)


def test_never_raises_a_target():
    t1, t2 = cap_targets_to_range(805, 817, 840.0, 860.0, 54450, 14.4)   # already modest
    assert t1 <= 840.0 and t2 <= 860.0


def test_target_never_falls_inside_entry_zone():
    t1, t2 = cap_targets_to_range(805, 817, 982.0, 1216.0, 54450, 1.0)   # absurdly low vix
    assert t1 > 817 and t2 > t1


def test_gated_create_applies_cap_but_not_to_nightplan(db, monkeypatch):
    from accounts.models import TradeSignal
    from marketdata import secondary_signal_tasks as t

    monkeypatch.setattr(t, "gate_allows_signal", lambda *a: True)
    monkeypatch.setattr("marketdata.signal_tier_gate.tier_blocked", lambda *a: (False, ""))
    monkeypatch.setattr("marketdata.signal_quality_gate.confirm_signal_quality",
                        lambda *a, **k: {"verdict": "OK", "note": ""})
    for src in ("VOLPROFILE", "NIGHTPLAN"):
        t._gated_create("BANKNIFTY", "PE", 54400, 811, 805, 817, 650, 982, 1216, 14.4, 1.0, 54450, 54400,
                        "HIGH", 70, "x", src, src, "r")
    vp = TradeSignal.objects.get(strategy_source="VOLPROFILE")
    npl = TradeSignal.objects.get(strategy_source="NIGHTPLAN")
    assert vp.target1 < 930            # capped (also by the existing +22% clamp, then range)
    assert npl.target1 == 982          # overnight swing keeps its own room


# ── very-high-quality (multi-engine agreement) signals get more room ─────────

def _sig(source, side="PE", conf="HIGH", minutes_ago=5, index="BANKNIFTY"):
    import datetime

    from django.utils import timezone

    from accounts.models import TradeSignal

    row = TradeSignal.objects.create(
        index=index, direction=side, confidence=conf, strategy_source=source, outcome="PENDING",
        spot=54450, atm=54400, strike=54400, entry_lo=800, entry_hi=820, target1=900, target2=990,
        stop_loss=700, valid_until=timezone.now(),
    )
    TradeSignal.objects.filter(pk=row.pk).update(generated_at=timezone.now() - datetime.timedelta(minutes=minutes_ago))


def test_relaxed_cap_gives_more_room_but_never_exceeds_the_engine_target():
    base = cap_targets_to_range(805, 817, 982.0, 1216.0, 54450, 14.4)
    hq = cap_targets_to_range(805, 817, 982.0, 1216.0, 54450, 14.4, confluence=True)
    assert hq[0] > base[0] and hq[1] > base[1]            # more room than a normal signal
    assert hq[0] <= 982.0 and hq[1] <= 1216.0             # never above what the engine asked for
    assert hq[0] > 817 and hq[1] > hq[0]


def test_reachable_targets_are_not_touched_even_for_high_quality():
    assert cap_targets_to_range(128, 132, 157.3, 195.0, 22422, 14.4, confluence=True) == (157.3, 195.0)


def test_two_different_high_engines_make_a_very_high_quality_signal(db):
    from marketdata.target_reach import confluence_engines

    _sig("VOLPROFILE")
    assert confluence_engines("BANKNIFTY", "PE", "SCALP", "HIGH") == 2
    _sig("SMARTMONEY")
    assert confluence_engines("BANKNIFTY", "PE", "SCALP", "HIGH") == 3


def test_agreement_must_be_same_side_recent_high_and_from_another_engine(db):
    from marketdata.target_reach import confluence_engines

    _sig("VOLPROFILE", side="CE")                       # other side
    _sig("SMARTMONEY", minutes_ago=45)                  # too old
    _sig("OCCHAIN", conf="MEDIUM")                      # not HIGH
    _sig("NIGHTPLAN")                                   # overnight thesis, different horizon
    _sig("SCALP")                                       # same engine as the candidate
    _sig("VOLPROFILE", index="NIFTY")                   # other index
    assert confluence_engines("BANKNIFTY", "PE", "SCALP", "HIGH") == 1
    assert confluence_engines("BANKNIFTY", "PE", "TREND", "MEDIUM") == 1     # candidate itself not HIGH


def test_gated_create_extends_targets_only_when_engines_agree(db, monkeypatch):
    from accounts.models import TradeSignal
    from marketdata import secondary_signal_tasks as t

    monkeypatch.setattr(t, "gate_allows_signal", lambda *a: True)
    monkeypatch.setattr("marketdata.signal_tier_gate.tier_blocked", lambda *a: (False, ""))
    monkeypatch.setattr("marketdata.signal_quality_gate.confirm_signal_quality",
                        lambda *a, **k: {"verdict": "OK", "note": ""})

    def make(src):
        t._gated_create("BANKNIFTY", "PE", 54400, 811, 805, 817, 650, 982, 1216, 14.4, 1.0, 54450, 54400,
                        "HIGH", 70, "x", src, src, "r")
        return TradeSignal.objects.filter(strategy_source=src).latest("id")

    alone = make("SCALP")
    _sig("SMARTMONEY")                                   # a second engine now agrees
    agreed = make("VOLPROFILE")
    assert agreed.target1 > alone.target1 and agreed.target2 > alone.target2
    assert "very high quality" in agreed.reason and "very high quality" not in alone.reason
