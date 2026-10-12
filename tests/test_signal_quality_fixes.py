"""2026-10-11 signal-quality fixes: stop cap, grading on the algo's result,
stuck signals, same-contract duplicates, repeatable report."""
import datetime as dt
from types import SimpleNamespace

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")


# ── 1. Intraday stop cap ────────────────────────────────────────────────────

def test_cap_stop_raises_wide_stop_only():
    from autotrade.services.stop_cap import cap_stop

    assert cap_stop(100, 75, "VOLPROFILE") == 88.0       # 25% → capped at 12%
    assert cap_stop(100, 92, "SCALP") == 92               # already tighter: unchanged
    assert cap_stop(100, 70, "NIGHTPLAN") == 70           # overnight hold exempt
    assert cap_stop(100, 120, "TREND") == 120             # incoherent input untouched
    assert cap_stop(None, 70, "TREND") == 70


def test_cap_signal_stop_uses_zone_mid_and_stays_below_entry_lo():
    from autotrade.services.stop_cap import cap_signal_stop

    assert cap_signal_stop(97, 103, 75, "TREND") == 88.0
    # absurdly wide zone: the cap would land above entry_lo → leave the stop
    assert cap_signal_stop(60, 140, 50, "TREND") == 50


@pytest.mark.django_db
def test_tradesignal_create_caps_stop_but_update_never_rewrites():
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", strike=22500,
                                   entry_lo=97, entry_hi=103, stop_loss=75, target1=120, target2=140,
                                   strategy_source="VOLPROFILE", reason="x", spot=22500, atm=22500, pcr=1.0, vix=14)
    assert s.stop_loss == 88.0 and "stop capped at 12%" in s.reason
    s.stop_loss = 70
    s.save()
    s.refresh_from_db()
    assert s.stop_loss == 70                                # existing rows are not rewritten
    n = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", strike=22500,
                                   entry_lo=97, entry_hi=103, stop_loss=75, target1=120, target2=140,
                                   strategy_source="NIGHTPLAN", spot=22500, atm=22500, pcr=1.0, vix=14)
    assert n.stop_loss == 75


# ── 2. Grade on the algo's own trade ────────────────────────────────────────

def _sig(**kw):
    base = dict(id=1, target1=120.0, target2=140.0, strategy_source="TREND")
    base.update(kw)
    return SimpleNamespace(**base)


def _trade(**kw):
    base = dict(id=9, entry_price=100, quantity=65, pnl=0, exit_price=100, exit_reason="TIMESTOP",
                half_exited=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_grade_from_trade_maps_exits():
    from accounts.signal_grading import grade_from_trade

    g = grade_from_trade(_sig(), _trade(half_exited=True, exit_reason="TRAIL_SL", exit_price=112, pnl=65 * 8))
    assert g["outcome"] == "WIN_T1" and g["pnl_pct"] == 8.0
    assert grade_from_trade(_sig(), _trade(exit_reason="TARGET", exit_price=141, pnl=65 * 30))["outcome"] == "WIN_T2"
    assert grade_from_trade(_sig(), _trade(exit_reason="SL", exit_price=85, pnl=-65 * 15))["outcome"] == "LOSS"
    # time stop before T1 = neither T1 nor SL, with the real (small) P&L
    g = grade_from_trade(_sig(), _trade(exit_reason="TIMESTOP", exit_price=98, pnl=-65 * 2))
    assert g["outcome"] == "EXPIRED" and g["pnl_pct"] == -2.0


def test_signal_id_from_ref_formats():
    from accounts.signal_grading import signal_id_from_ref

    assert signal_id_from_ref("TradeSignal:338") == 338
    assert signal_id_from_ref("WAR_ROOM_AUTO:VOLPROFILE:338") == 338
    assert signal_id_from_ref("WAR_ROOM_TICKET:TREND") is None


def _path_sig(**kw):
    t0 = IST.localize(dt.datetime(2026, 10, 9, 9, 33))
    base = dict(id=2, generated_at=t0, entry_lo=150.0, entry_hi=160.0, stop_loss=141.0, target1=170.0,
                target2=190.0, expiry=dt.date(2026, 10, 13), strategy_source="SCALP", direction="CE",
                index="NIFTY", strike=22350)
    base.update(kw)
    return SimpleNamespace(**base)


def _marks(*pairs):
    return [(IST.localize(dt.datetime(2026, 10, 9, h, m)), p) for (h, m), p in pairs]


def test_grade_from_path_first_touch(monkeypatch):
    from accounts import signal_grading as sg

    after = IST.localize(dt.datetime(2026, 10, 9, 16, 0))
    monkeypatch.setattr(sg, "_path", lambda *a: _marks(((9, 35), 155), ((10, 0), 171), ((10, 30), 140), ((14, 25), 150)))
    assert sg.grade_from_path(_path_sig(), now=after)["outcome"] == "WIN_T1"      # T1 before the dip
    monkeypatch.setattr(sg, "_path", lambda *a: _marks(((9, 35), 155), ((10, 0), 140), ((11, 0), 195), ((14, 25), 150)))
    assert sg.grade_from_path(_path_sig(), now=after)["outcome"] == "LOSS"        # SL first
    monkeypatch.setattr(sg, "_path", lambda *a: _marks(((9, 35), 155), ((12, 0), 158), ((14, 25), 158)))
    g = sg.grade_from_path(_path_sig(), now=after)
    assert g["outcome"] == "EXPIRED" and g["pnl_pct"] == round((158 / 155 - 1) * 100, 1)
    # path stops hours before the exit (capture outage) → not gradeable
    monkeypatch.setattr(sg, "_path", lambda *a: _marks(((9, 35), 155), ((10, 0), 156), ((11, 0), 157)))
    assert sg.grade_from_path(_path_sig(), now=after) is None
    # exit time not reached yet
    assert sg.grade_from_path(_path_sig(), now=IST.localize(dt.datetime(2026, 10, 9, 13, 0))) is None


# ── 3. Stuck signals show "Not graded", not "Open" ──────────────────────────

@pytest.mark.real_calendar
def test_is_ungraded():
    from accounts.signal_grading import is_ungraded

    note = "Outcome unresolved: exact contract identity is missing."
    assert not is_ungraded(_path_sig(outcome="PENDING", resolution_note=""),
                           now=IST.localize(dt.datetime(2026, 10, 11, 10, 0)))   # resolver hasn't tried yet
    s = _path_sig(outcome="PENDING", resolution_note=note)
    assert is_ungraded(s, now=IST.localize(dt.datetime(2026, 10, 11, 10, 0)))
    assert not is_ungraded(s, now=IST.localize(dt.datetime(2026, 10, 9, 15, 0)))
    np_ = _path_sig(outcome="PENDING", strategy_source="NIGHTPLAN", resolution_note=note)
    assert not is_ungraded(np_, now=IST.localize(dt.datetime(2026, 10, 11, 10, 0)))   # exits Mon 12 Oct
    assert is_ungraded(np_, now=IST.localize(dt.datetime(2026, 10, 13, 10, 0)))
    assert not is_ungraded(_path_sig(outcome="LOSS"), now=IST.localize(dt.datetime(2026, 10, 11, 10, 0)))


# ── 4. Same-contract duplicates ─────────────────────────────────────────────

@pytest.mark.django_db
def test_same_contract_signal_found_across_engines_only():
    from accounts.models import TradeSignal
    from marketdata.secondary_signal_tasks import _same_contract_signal

    first = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", strike=22350,
                                       entry_lo=150, entry_hi=160, stop_loss=141, target1=170, target2=190,
                                       strategy_source="SCALP", spot=22500, atm=22500, pcr=1.0, vix=14)
    now = dt.datetime.now(IST)
    assert _same_contract_signal("NIFTY", "CE", 22350, "OCCHAIN", now).id == first.id
    assert _same_contract_signal("NIFTY", "CE", 22350, "SCALP", now) is None       # same engine: own dedupe
    assert _same_contract_signal("NIFTY", "CE", 22400, "OCCHAIN", now) is None     # other strike
    assert _same_contract_signal("NIFTY", "CE", 22350, "OCCHAIN", now + dt.timedelta(minutes=45)) is None


@pytest.mark.django_db
def test_tagged_duplicate_is_not_dispatched_to_autotrade():
    from autotrade.services.signal_sources import dispatch_opted_in_signal

    sig = SimpleNamespace(strategy_source="OCCHAIN", direction="CE", outcome="PENDING", expiry=dt.date(2026, 10, 13),
                          instrument_key="NSE_FO|44600", reason="[DUP-CONTRACT #401 SCALP] setup")
    assert dispatch_opted_in_signal(sig) is False


# ── 5. Report ───────────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_report_builds_on_empty_db():
    from accounts.signal_quality_report import build_report

    text = build_report(7)
    assert "Signal quality report" in text and "No graded signals" in text and "No closed trades" in text


def test_paper_stop_capped_against_the_actual_fill():
    """12 Oct: NIFTY 22400 PE zone 98.9-107.2, stop 90.7, paper fill 105.52 → 14% risk."""
    from autotrade.tasks import _rescale_levels_if_incoherent

    sl, tgt, _ = _rescale_levels_if_incoherent(105.52, 98.9, 90.7, 115.1, "TREND")
    assert sl == round(105.52 * 0.88, 1) and tgt == 115.1
    # NIGHTPLAN is exempt; no source = old behaviour
    assert _rescale_levels_if_incoherent(105.52, 98.9, 90.7, 115.1, "NIGHTPLAN")[0] == 90.7
    assert _rescale_levels_if_incoherent(105.52, 98.9, 90.7, 115.1)[0] == 90.7


def test_scalp_stop_never_tighter_than_8pct():
    """12 Oct: a SCALP stop 4 % below entry was noise; minimum is now 8 %."""
    from autotrade.services.stop_cap import cap_stop

    assert cap_stop(104.62, 100.4, "SCALP") == round(104.62 * 0.92, 1)   # widened
    assert cap_stop(100.0, 90.0, "SCALP") == 90.0                          # 10 %: inside the band
    assert cap_stop(100.0, 70.0, "SCALP") == 88.0                          # still capped at 12 %
    assert cap_stop(104.62, 100.4, "TREND") == 100.4                       # other engines unchanged
