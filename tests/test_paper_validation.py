"""Local paper-validation tooling (autotrade/paper_validation.py) — read-only."""
import datetime as dt
import json

import pytest
from django.utils import timezone

from autotrade import paper_validation as pv

pytestmark = [pytest.mark.django_db]


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user("pv_user", password="x")


def _levels(res):
    return {c["name"]: c["level"] for c in res["checks"]}


def test_preflight_passes_with_paper_only_profiles(user, monkeypatch):
    from autotrade.models import AutoTradeProfile

    monkeypatch.delenv("ENGINE_LIVE", raising=False)
    AutoTradeProfile.objects.get_or_create(user=user, defaults={"paper_mode": True, "enabled": True})
    res = pv.preflight()
    lv = _levels(res)
    assert res["ok"], res
    assert lv["live_profiles"] == lv["live_deployments"] == lv["engine_live_switch"] == "PASS"


def test_preflight_fails_on_an_enabled_live_profile(user):
    from autotrade.models import AutoTradeProfile

    p, _ = AutoTradeProfile.objects.get_or_create(user=user)
    AutoTradeProfile.objects.filter(pk=p.pk).update(paper_mode=False, enabled=True)
    res = pv.preflight()
    assert not res["ok"] and _levels(res)["live_profiles"] == "FAIL"


def test_preflight_fails_on_engine_live_switch(monkeypatch, settings):
    monkeypatch.setenv("ENGINE_LIVE", "TREND")
    assert _levels(pv.preflight())["engine_live_switch"] == "FAIL"
    monkeypatch.delenv("ENGINE_LIVE")
    settings.ENGINE_STAGE_OVERRIDES = {"SCALP": "LIVE"}
    assert _levels(pv.preflight())["engine_live_switch"] == "FAIL"


def test_preflight_command_exit_code(user, capsys):
    from django.core.management import call_command

    from autotrade.models import AutoTradeProfile

    p, _ = AutoTradeProfile.objects.get_or_create(user=user)
    AutoTradeProfile.objects.filter(pk=p.pk).update(paper_mode=False, enabled=True)
    with pytest.raises(SystemExit) as exc:
        call_command("paper_validation", "preflight")
    assert exc.value.code == 1
    assert "NO-GO" in capsys.readouterr().out


def test_trade_costs_reports_gross_charges_and_net_separately():
    from types import SimpleNamespace

    t = SimpleNamespace(status="CLOSED", entry_price=100, quantity=65, pnl=650, half_exited=False)
    gross, charges, net = pv.trade_costs(t)
    assert gross == 650 and charges > 40 and net == round(650 - charges, 2)
    t.half_exited = True                     # T1 partial = one more sell order
    assert pv.trade_costs(t)[1] > charges
    t.status = "OPEN"
    assert pv.trade_costs(t)[1:] == (None, None)       # never estimated for open trades


def _signal(src="TREND", **kw):
    from accounts.models import TradeSignal

    base = dict(index="NIFTY", direction="CE", confidence="HIGH", strike=22500, spot=22500, atm=22500, pcr=1.0,
                vix=14, entry_lo=100, entry_hi=104, stop_loss=90, target1=120, target2=140, strategy_source=src,
                expiry=dt.date(2026, 10, 20), instrument_key="NSE_FO|1", quote_source="upstox", quote_age_s=4)
    base.update(kw)
    return TradeSignal.objects.create(**base)


def _trade(user, ref, **kw):
    from autotrade.models import AutoTrade

    base = dict(user=user, index="NIFTY", strike=22500, option_type="CE", lots=1, lot_size=65, quantity=65,
                entry_price=100, exit_price=110, sl_price=90, target_price=130, status="CLOSED", paper_trade=True,
                pnl=650, net_pnl=650, exit_reason="TARGET", signal_ref=ref, closed_at=timezone.now(),
                entry_quote_provenance="REAL_LIVE", entry_quote_age_s=0.3)
    base.update(kw)
    return AutoTrade.objects.create(**base)


def test_day_report_counts_costs_attribution_conflicts_and_no_go(user, django_user_model, tmp_path):
    today = timezone.now().astimezone(pv.IST).date()
    good = _signal("TREND", outcome="WIN_T1", pnl_pct=10)
    _trade(user, f"TradeSignal:{good.id}")
    other = django_user_model.objects.create_user("pv_user2", password="x")
    _trade(other, f"TradeSignal:{good.id}")                         # cross-account copy
    loser = _signal("SCALP", outcome="WIN_T1", pnl_pct=5, quote_age_s=95)   # stale quote
    _trade(user, f"TradeSignal:{loser.id}", pnl=-500, net_pnl=-500, exit_price=92, exit_reason="SL")
    gone = _signal("TREND")
    _trade(user, f"TradeSignal:{gone.id}", entry_quote_provenance="")      # no fill provenance
    gone.delete()

    rep = pv.day_report(today, log_path=str(tmp_path / "missing.log"))
    tr = rep["trades"]
    assert tr["count"] == 4 and tr["distinct_signals_traded"] == 3
    assert tr["unattributed"] == 1
    assert tr["all_accounts"]["gross"] == 650 + 650 - 500 + 650
    assert tr["all_accounts"]["est_charges"] > 0
    assert tr["one_per_signal"]["gross"] == 650 - 500 + 650
    assert tr["all_accounts"]["net_after_est_charges"] < tr["all_accounts"]["gross"]
    assert [c["signal_id"] for c in rep["grade_conflicts"]] == [loser.id]
    assert rep["signals_by_engine"]["SCALP"]["quote_stale"] == 1
    assert rep["health_alerts"] is None and rep["health_alerts_observed"] is False
    text = " ".join(rep["no_go"])
    for phrase in ("stale data", "attribution gap", "inconsistent grading", "unverified fills"):
        assert phrase in text, phrase
    assert rep["go"] is False


def test_health_alerts_for_the_day_are_reported(tmp_path):
    day = dt.date(2026, 10, 13)
    log = tmp_path / "healthcheck.log"
    log.write_text("13 Oct 15:12 ALERT 🛑 Celery worker is DOWN\n12 Oct 09:00 ALERT old\n")
    rep = pv.day_report(day, log_path=str(log))
    assert rep["health_alerts"] == ["13 Oct 15:12 ALERT 🛑 Celery worker is DOWN"]
    assert any("service alerts" in n for n in rep["no_go"])


def _write(out, day, no_go=(), complete=True):
    (out / f"{day.isoformat()}_160000.json").write_text(json.dumps(
        {"date": day.isoformat(), "complete_day": complete, "no_go": list(no_go)}))


def test_summary_needs_seven_consecutive_clean_days(tmp_path):
    start = dt.date(2026, 10, 14)
    for i in range(6):
        _write(tmp_path, start + dt.timedelta(days=i))
    assert pv.summary(tmp_path)["status"].startswith("INCOMPLETE — 6/7")
    _write(tmp_path, start + dt.timedelta(days=6))
    assert pv.summary(tmp_path)["status"] == "COMPLETE"


def test_summary_gap_partial_day_and_no_go_block_completion(tmp_path):
    start = dt.date(2026, 10, 14)
    for i in (0, 1, 2, 4, 5, 6, 7):               # day 3 missing
        _write(tmp_path, start + dt.timedelta(days=i))
    assert pv.summary(tmp_path)["status"].startswith("INCOMPLETE")
    _write(tmp_path, start + dt.timedelta(days=3), complete=False)   # mid-day snapshot only
    assert pv.summary(tmp_path)["status"].startswith("INCOMPLETE")
    _write(tmp_path, start + dt.timedelta(days=3), no_go=["stale data"])
    (tmp_path / f"{(start + dt.timedelta(days=3)).isoformat()}_170000.json").write_text(json.dumps(
        {"date": (start + dt.timedelta(days=3)).isoformat(), "complete_day": True, "no_go": ["stale data"]}))
    s = pv.summary(tmp_path)
    assert s["status"] != "COMPLETE" and "NO-GO" in s["status"]


def test_save_report_never_overwrites(tmp_path):
    rep = {"date": "2026-10-14", "no_go": []}
    a, b = pv.save_report(rep, tmp_path), pv.save_report(rep, tmp_path)
    assert a != b and a.exists() and b.exists()
