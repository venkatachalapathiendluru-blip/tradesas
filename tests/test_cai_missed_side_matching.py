"""Missed-reversal detection must compare the move with signals by option side.

Window direction is "up"/"down"; active signals carry "CE"/"PE". Comparing them
directly never matched, so every move was 'missed' and every signal 'opposed'.
"""

import datetime
from unittest import mock

import pytest

from cai import audit_engine
from cai.models import MissedOpportunity

DAY = datetime.date(2026, 9, 30)


def _bars(closes):
    out = []
    for i, c in enumerate(closes):
        m = 9 * 60 + 30 + 5 * i
        out.append({"t": f"{m // 60:02d}:{m % 60:02d}", "c": c, "h": c + 5, "l": c - 5})
    return out


UP = [72000 + 40 * i for i in range(14)]  # ~0.75% up-move over 65 min


def _run(active):
    with mock.patch.object(audit_engine.evidence, "build_missed_reversal_bundle",
                           return_value={"bar_path": _bars(UP)}), \
         mock.patch.object(audit_engine, "_active_signals_at", return_value=active), \
         mock.patch.object(audit_engine.evidence, "build_pre_signal_context", return_value={}):
        return audit_engine.detect_missed_reversals("SENSEX", DAY)


@pytest.mark.django_db
def test_up_move_with_active_ce_is_not_missed():
    assert _run([{"generated_at": 570, "direction": "CE", "strike": 72000}]) == []
    assert MissedOpportunity.objects.count() == 0


@pytest.mark.django_db
def test_up_move_with_only_pe_is_missed_and_stored_as_ce():
    out = _run([{"generated_at": 570, "direction": "PE", "strike": 72000}])
    assert out and out[0]["opposed_by_signal"] is True and out[0]["direction"] == "up"
    assert list(MissedOpportunity.objects.values_list("direction", flat=True)) == ["CE"]
