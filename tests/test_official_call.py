"""accounts.official_call — one open call per index, callable engines only."""
import datetime

import pytest
from django.utils import timezone

from accounts.models import TradeSignal
from accounts.official_call import official_ids

ENGINES = {"TREND", "SCALP"}


def _sig(source, minute, direction="CE", index="NIFTY", resolved_min=None, reason=""):
    base = timezone.now().replace(hour=4, minute=0, second=0, microsecond=0)   # 09:30 IST
    s = TradeSignal.objects.create(
        index=index, direction=direction, confidence="HIGH", confidence_score=70,
        spot=1.0, atm=1, strike=1, entry_lo=1, entry_hi=2, target1=3, target2=4, stop_loss=0.5,
        strategy_source=source, reason=reason,
        outcome="PENDING" if resolved_min is None else "LOSS",
        resolved_at=None if resolved_min is None else base + datetime.timedelta(minutes=resolved_min),
    )
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=base + datetime.timedelta(minutes=minute))
    s.refresh_from_db()
    return s


@pytest.mark.django_db
def test_shadow_engine_and_duplicates_are_not_official():
    a = _sig("VOLPROFILE", 0)
    b = _sig("TREND", 5, reason="[DUP-CONTRACT #1] x")
    c = _sig("TREND", 10)
    assert official_ids([a, b, c], ENGINES) == {c.id}


@pytest.mark.django_db
def test_one_open_call_per_index_then_next_after_it_closes():
    first = _sig("TREND", 0, resolved_min=30)
    stacked = _sig("SCALP", 10, direction="PE")         # first still open at 09:40
    other_index = _sig("SCALP", 10, index="SENSEX")     # other index is independent
    after = _sig("SCALP", 45)                           # first closed at 10:00
    got = official_ids([first, stacked, other_index, after], ENGINES)
    assert got == {first.id, other_index.id, after.id}


@pytest.mark.django_db
def test_open_check_is_causal_for_history():
    """A call resolved later still blocked signals made while it was open."""
    first = _sig("TREND", 0, resolved_min=60)
    during = _sig("TREND", 20)
    assert official_ids([first, during], ENGINES) == {first.id}


def test_consensus_map_reads_other_engines_in_the_window():
    import datetime as dt
    from types import SimpleNamespace as N

    from accounts.official_call import IST, consensus_map, consensus_text

    t = IST.localize(dt.datetime(2026, 10, 21, 11, 45))
    s = lambda i, eng, side, mins: N(id=i, index="NIFTY", direction=side, strategy_source=eng,
                                     generated_at=t + dt.timedelta(minutes=mins))
    rows = [s(1, "TREND", "PE", 0), s(2, "OCCHAIN", "PE", -5), s(3, "HARMONICS", "CE", -10),
            s(4, "VOLPROFILE", "PE", -40), s(5, "SCALP", "PE", 5), s(6, "TREND", "PE", -3)]
    c = consensus_map(rows)[1]
    # OCCHAIN agrees; HARMONICS opposite; VOLPROFILE too old; SCALP after the call; own engine ignored
    assert c == {"agree": ["OCCHAIN"], "conflict": ["HARMONICS"]}
    assert consensus_text(c).startswith("Mixed:") and "backed by" in consensus_text(c)
    assert consensus_text({"agree": [], "conflict": []}) == "No other engine agrees"
