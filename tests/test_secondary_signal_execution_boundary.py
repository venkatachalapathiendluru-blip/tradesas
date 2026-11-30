"""Secondary signal evidence must not enter the execution pipeline."""

from unittest.mock import Mock, patch

import pytest
from django.utils import timezone

from accounts.models import TradeSignal
from accounts.tasks import generate_trade_signals
from marketdata.secondary_signal_tasks import _gated_create


def _create_args():
    return dict(
        index="NIFTY",
        side="CE",
        strike=23650,
        prem=150.0,
        entry_lo=148.0,
        entry_hi=152.0,
        sl=105.0,
        t1=210.0,
        t2=250.0,
        vix=15.0,
        pcr=0.9,
        spot=23650.0,
        atm=23650,
        confidence="HIGH",
        confidence_score=80,
        signal_type="SCALP",
        strategy_source="SCALP",
        label="Quick Scalp Signal",
        reason="test supporting evidence",
    )


def test_secondary_signal_persists_as_evidence_without_autotrade_dispatch():
    created = Mock()

    with (
        # the 5m momentum tide guard was added to gate_allows_signal after
        # these tests were written, so patching _tape_alignment_ok alone no
        # longer gets a signal through the gate
        patch("marketdata.secondary_signal_tasks.gate_allows_signal", return_value=True),
        patch(
            "marketdata.signal_quality_gate.confirm_signal_quality",
            return_value={"verdict": "APPROVE", "note": "", "used_llm": False},
        ),
        patch("accounts.models.TradeSignal.objects.create", created),
        patch("autotrade.tasks.execute_auto_trade") as execute_auto_trade,
    ):
        result = _gated_create(**_create_args())

    assert result is True
    created.assert_called_once()
    assert created.call_args.kwargs["strategy_source"] == "SCALP"
    execute_auto_trade.delay.assert_not_called()


def test_secondary_signal_does_not_reach_broker_intent():
    with (
        # the 5m momentum tide guard was added to gate_allows_signal after
        # these tests were written, so patching _tape_alignment_ok alone no
        # longer gets a signal through the gate
        patch("marketdata.secondary_signal_tasks.gate_allows_signal", return_value=True),
        patch(
            "marketdata.signal_quality_gate.confirm_signal_quality",
            return_value={"verdict": "APPROVE", "note": "", "used_llm": False},
        ),
        patch("accounts.models.TradeSignal.objects.create"),
        patch("autotrade.tasks.execute_auto_trade") as execute_auto_trade,
        patch("autotrade.services.fast_orders.FastExecEngine.execute_for_user") as broker_intent,
    ):
        assert _gated_create(**_create_args()) is True

    execute_auto_trade.delay.assert_not_called()
    broker_intent.assert_not_called()


def test_intraday_targets_are_clamped_to_reachable_band():
    """SMARTMONEY-style T1 +40%/T2 +80% must be clamped to ~+22%/+50% of the
    entry mid — far targets never resolved (SMARTMONEY 0/34, VOLPROFILE 8%)."""
    args = dict(_create_args())
    args["strategy_source"] = "SMARTMONEY"
    args["signal_type"] = "SMARTMONEY"
    args.update({
        "entry_lo": 148.5, "entry_hi": 151.5,   # mid = 150
        "sl": 120.0,                            # SL -20% from mid — keep
        "t1": 210.0,                            # +40% → clamp ~+22% (183)
        "t2": 270.0,                            # +80% → clamp ~+50% (225)
    })
    created = Mock()
    with (
        # the 5m momentum tide guard was added to gate_allows_signal after
        # these tests were written, so patching _tape_alignment_ok alone no
        # longer gets a signal through the gate
        patch("marketdata.secondary_signal_tasks.gate_allows_signal", return_value=True),
        patch(
            "marketdata.signal_quality_gate.confirm_signal_quality",
            return_value={"verdict": "APPROVE", "note": "", "used_llm": False},
        ),
        patch("accounts.models.TradeSignal.objects.create", created),
    ):
        assert _gated_create(**args) is True

    kw = created.call_args.kwargs
    assert kw["target1"] <= 183.1
    assert kw["target2"] <= 225.1
    assert kw["target1"] > kw["entry_hi"]
    assert kw["target2"] > kw["target1"]
    assert kw["stop_loss"] < kw["entry_lo"] == args["entry_lo"]


def test_nightplan_targets_left_untouched():
    """NIGHTPLAN holds overnight and legitimately targets more — exempt."""
    args = dict(_create_args())
    args["strategy_source"] = "NIGHTPLAN"
    args["signal_type"] = "MAIN"
    args.update({
        "entry_lo": 97.0, "entry_hi": 103.0,   # mid = 100
        "sl": 75.0,
        "t1": 135.0,                            # +35% — must stay
        "t2": 165.0,                            # +65% — must stay
    })
    created = Mock()
    with (
        # the 5m momentum tide guard was added to gate_allows_signal after
        # these tests were written, so patching _tape_alignment_ok alone no
        # longer gets a signal through the gate
        patch("marketdata.secondary_signal_tasks.gate_allows_signal", return_value=True),
        patch(
            "marketdata.signal_quality_gate.confirm_signal_quality",
            return_value={"verdict": "APPROVE", "note": "", "used_llm": False},
        ),
        patch("accounts.models.TradeSignal.objects.create", created),
    ):
        assert _gated_create(**args) is True

    kw = created.call_args.kwargs
    assert kw["target1"] == 135.0
    assert kw["target2"] == 165.0
    assert kw["stop_loss"] == 75.0


@pytest.mark.django_db
def test_canonical_generation_fanout_ignores_recent_secondary_rows():
    trend = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        confidence="HIGH",
        confidence_score=80,
        spot=23650,
        atm=23650,
        strike=23650,
        entry_lo=148,
        entry_hi=152,
        target1=210,
        target2=250,
        stop_loss=105,
        pcr=0.9,
        vix=15,
        outcome="PENDING",
        strategy_source="TREND",
    )
    secondary = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        confidence="HIGH",
        confidence_score=80,
        spot=23650,
        atm=23650,
        strike=23650,
        entry_lo=148,
        entry_hi=152,
        target1=210,
        target2=250,
        stop_loss=105,
        pcr=0.9,
        vix=15,
        outcome="PENDING",
        signal_type="SCALP",
        strategy_source="SMARTMONEY",
    )
    now = timezone.now()
    TradeSignal.objects.filter(pk__in=[trend.pk, secondary.pk]).update(generated_at=now)

    def generate(rapid=False, index=None, created_signal_ids=None):
        created_signal_ids.append(trend.pk)
        return 1

    with (
        patch("accounts.signal_engine.generate_signals_now", side_effect=generate),
        patch("accounts.tasks.send_telegram_alerts.delay"),
        patch("copytrade.tasks.copy_trade_signal.delay") as copy_delay,
        patch("accounts.tasks.fire_webhook_event") as webhook_event,
    ):
        generate_trade_signals()

    copy_delay.assert_called_once_with(trend.pk)
    assert webhook_event.call_count == 1
    assert webhook_event.call_args.args[1]["id"] == trend.pk
    assert webhook_event.call_args.args[1]["strategy_source"] == "TREND"
    assert webhook_event.call_args.args[1]["signal_type"] == "MAIN"


# ── NEWS x FUTURES as a first-class engine ─────────────────────────────────
# The news card computed a direction, a confidence and a full setup, rendered
# it in the war room, and discarded it. "News" could therefore never appear
# against a real engine in the P&L book.

def _news_pred(**over):
    base = dict(
        ok=True, index="NIFTY", option="BUY_CE", direction="BULLISH",
        conf_pct=78, confluence_met=5, confluence_total=5, friction=None,
        news_score=71, news_bias="Bullish", futures_delta=0.42,
        predicted_move=0.55, news_articles=4, news_evidence=True,
    )
    base.update(over)
    return base


def _run_index_with_chain(monkeypatch, chain=None, pred=None):
    """Drive _run_index with a fresh genuine chain and every other engine inert."""
    import datetime

    import marketdata.secondary_signal_tasks as sst
    from marketdata import views as md_views  # noqa: F401  (import parity)

    chain = chain if chain is not None else {
        "spot": 23650, "vix": 14.2, "pcr": 1.05, "change_pct": 0.3,
        "atm_ce": 150.0, "atm_pe": 140.0,
        "source": "upstox", "ce_wall": 24000, "pe_wall": 23000, "max_pain": 23600,
    }
    monkeypatch.setattr("optionchain.data_cache.get", lambda i: dict(chain))
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda i: 1.0)
    monkeypatch.setattr(sst, "_identity_from_cache",
                        lambda *a, **k: (None, "", "", None))
    # the other six engines must not interfere with the NEWS assertions
    for mod, ret in (
        ("marketdata.scalp_engine.compute_scalp_signal", {"action": "WAIT"}),
        ("marketdata.pdvp_signal_engine.get_pdvp_signal", {"action": "WAIT"}),
        ("marketdata.night_engine.compute_night_plan", {}),
        ("marketdata.harmonics_engine.detect_harmonic_pattern", None),
        ("marketdata.oc_chain_engine.compute_oc_signal", {"action": "WAIT"}),
    ):
        monkeypatch.setattr(mod, lambda *a, _r=ret, **k: _r)
    monkeypatch.setattr("marketdata.news_predict_engine.predict_signal",
                        lambda **k: (pred if pred is not None else _news_pred()))
    # bypass the quality gate / dedup / circuit breaker so the branch itself is
    # what is under test
    monkeypatch.setattr(sst, "gate_allows_signal", lambda *a, **k: True)
    monkeypatch.setattr("marketdata.signal_quality_gate.confirm_signal_quality",
                        lambda *a, **k: {"verdict": "APPROVE", "note": "", "used_llm": False})
    monkeypatch.setattr(sst, "_dup_exists", lambda *a, **k: False)
    monkeypatch.setattr(sst, "_engine_cold_today", lambda *a, **k: False)
    monkeypatch.setattr(sst, "_tape_alignment_ok", lambda *a, **k: True)
    now = datetime.datetime.now(sst._IST)
    # _run_index memoises the prediction under a 15-minute bucket key in the
    # shared cache, so a positive result would leak into the negative cases.
    # Delete exactly that key (never cache.clear() — it holds Upstox tokens).
    from django.core.cache import cache as _cache

    _cache.delete(f"ds_news:NIFTY:{now.hour}:{now.minute // 15}")
    return sst._run_index("NIFTY", now)


@pytest.mark.django_db
def test_news_engine_persists_a_signal(monkeypatch):
    from accounts.models import TradeSignal

    saved = _run_index_with_chain(monkeypatch)
    assert "NIFTY:NEWS" in saved

    sig = TradeSignal.objects.get(strategy_source="NEWS")
    assert sig.direction == "CE"
    assert sig.signal_type == "NEWS"
    assert sig.strike == 23650
    assert sig.confidence == "HIGH"
    assert sig.confidence_score == 78
    assert sig.outcome == "PENDING"
    assert "5/5 gates" in sig.reason


@pytest.mark.django_db
def test_news_signal_levels_are_coherent_after_the_intraday_clamp(monkeypatch):
    from accounts.models import TradeSignal

    _run_index_with_chain(monkeypatch)
    sig = TradeSignal.objects.get(strategy_source="NEWS")
    # SL authored at -30% of the 150 ATM premium, capped to 12% below the
    # entry-zone mid on save (autotrade/services/stop_cap.py)
    mid = (sig.entry_lo + sig.entry_hi) / 2
    assert sig.stop_loss == round(mid * 0.88, 1) and "stop capped at 12%" in sig.reason
    # T1 authored at +35% but clamped to the reachable intraday band
    assert sig.entry_lo < sig.target1 < sig.target2
    assert sig.target1 <= 183.1
    assert sig.stop_loss < sig.entry_lo


@pytest.mark.django_db
@pytest.mark.parametrize(
    "over",
    [
        {"confluence_met": 2},                    # noise, not confluence
        {"conf_pct": 40},                         # weak prediction
        {"friction": {"title": "counter-headline", "score": 4.5}},  # opposing headline
        {"option": "WAIT"},                       # engine says stand aside
        {"ok": False, "reason": "no news bundle"},
    ],
    ids=["low_confluence", "low_conf", "friction", "wait", "engine_error"],
)
def test_news_engine_stays_silent_when_gates_are_not_met(monkeypatch, over):
    from accounts.models import TradeSignal

    saved = _run_index_with_chain(monkeypatch, pred=_news_pred(**over))
    assert "NIFTY:NEWS" not in saved
    assert not TradeSignal.objects.filter(strategy_source="NEWS").exists()


@pytest.mark.django_db
def test_news_never_creates_an_order_on_its_own(monkeypatch):
    """NEWS joins the war-room engines, not the primary execution path."""
    with patch("autotrade.tasks.execute_auto_trade") as execute_auto_trade, \
         patch("autotrade.services.fast_orders.FastExecEngine.execute_for_user") as broker:
        _run_index_with_chain(monkeypatch)
    execute_auto_trade.delay.assert_not_called()
    broker.assert_not_called()


def test_news_is_a_declared_strategy_source_everywhere():
    from accounts.models import TradeSignal
    from autotrade.signal_tracking import engine_label_from_ref, source_label
    from optionchain import views as oc_views
    from marketdata import views as md_views

    assert "NEWS" in dict(TradeSignal.STRATEGY_SOURCE_CHOICES)
    assert "OCCHAIN" in dict(TradeSignal.STRATEGY_SOURCE_CHOICES)
    assert source_label("NEWS") == "News"
    assert md_views.STRATEGY_LABELS["NEWS"] == "News Signal"
    # refs written by the war room auto-paper button
    assert engine_label_from_ref("WAR_ROOM_AUTO:NEWS:901") == "News"
    # option-chain quick-execute passes display labels through the ref
    assert engine_label_from_ref("OC_ALGO:News") == "News"


@pytest.mark.django_db
def test_news_signal_not_persisted_without_news_evidence(monkeypatch):
    """Zero-article / futures-Gift-only reads must not become a NEWS TradeSignal."""
    from accounts.models import TradeSignal

    saved = _run_index_with_chain(
        monkeypatch, pred=_news_pred(news_articles=0, news_evidence=False)
    )
    assert "NIFTY:NEWS" not in saved
    assert not TradeSignal.objects.filter(strategy_source="NEWS").exists()


@pytest.mark.django_db
def test_news_signal_reason_states_uncalibrated_score_not_probability(monkeypatch):
    from accounts.models import TradeSignal

    _run_index_with_chain(monkeypatch)
    sig = TradeSignal.objects.get(strategy_source="NEWS")
    assert "uncalibrated" in sig.reason and "News score 78/100" in sig.reason
    assert "78%" not in sig.reason
