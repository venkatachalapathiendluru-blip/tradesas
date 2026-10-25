"""Regression cases from the 2026-09-17 forensic audit; no provider calls."""
from datetime import datetime, date, timedelta, timezone
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def isolated_execution_claims(monkeypatch):
    idempotency_claims = set()
    daily_claims = set()

    def claim_idempotency(scope, key):
        claim = (scope, key)
        if claim in idempotency_claims:
            return False
        idempotency_claims.add(claim)
        return True

    def claim_daily_contract(user_id, index, strike, option_type):
        claim = (user_id, index, strike, option_type)
        if claim in daily_claims:
            return False
        daily_claims.add(claim)
        return True

    monkeypatch.setattr(
        "autotrade.services.quote_gate.claim_idempotency", claim_idempotency
    )
    monkeypatch.setattr(
        "autotrade.services.quote_gate.claim_daily_contract", claim_daily_contract
    )


@pytest.mark.django_db
def test_coverage_uses_375_real_ist_minutes():
    from traps.models import OrderFlowBar
    from traps.session_coverage import compute_coverage, _session_window_utc
    day = date(2026, 9, 17)
    start, end = _session_window_utc(day)
    assert start == datetime(2026, 9, 17, 3, 45, tzinfo=timezone.utc)
    assert end - start == timedelta(minutes=375)
    OrderFlowBar.objects.bulk_create([
        OrderFlowBar(index="NIFTY", strike=23250, side="CE",
                     timestamp=start + timedelta(minutes=i), provenance="REAL_LIVE")
        for i in range(375)
    ])
    # A closing-boundary sample must not inflate the declared 375-minute window.
    OrderFlowBar.objects.create(index="NIFTY", strike=23250, side="CE",
                               timestamp=end, provenance="REAL_LIVE")
    result = compute_coverage("NIFTY", day)
    assert result["observed_minutes"] == 375
    assert result["missing_minutes"] == 0
    assert result["gaps"] == []
    assert result["completeness_pct"] == 100


@pytest.mark.django_db
def test_oi_capture_preserves_actual_cache_premiums():
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot
    payload = {"source": "upstox", "spot": 56305.5,
               "chain": {56300: {"ce": 669.55, "pe": 505.55}}}
    with patch("optionchain.data_cache.get", return_value=payload), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert take_snapshot("BANKNIFTY") == 1
    row = OISnapshot.objects.get()
    assert row.call_ltp == 669.55
    assert row.put_ltp == 505.55


@pytest.mark.django_db
def test_oi_capture_prefers_canonical_ce_pe_over_ce_ltp_pe_ltp():
    """Cache chain rows supply ce/pe (canonical) — never ce_ltp/pe_ltp.
    When BOTH are present, canonical ce/pe must win (source of truth)."""
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot
    payload = {"source": "upstox", "spot": 56305.5,
               "chain": {56300: {"ce": 669.55, "pe": 505.55,
                                 "ce_ltp": 1.0, "pe_ltp": 2.0}}}
    with patch("optionchain.data_cache.get", return_value=payload), \
         patch("optionchain.data_cache.get_age", return_value=1):
        take_snapshot("BANKNIFTY")
    row = OISnapshot.objects.get()
    assert row.call_ltp == 669.55
    assert row.put_ltp == 505.55


@pytest.mark.django_db
def test_oi_capture_falls_back_to_legacy_ltp_keys_only_when_canonical_absent():
    """Legacy ce_ltp/pe_ltp keys remain a fallback for third-party payloads."""
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot
    payload = {"source": "upstox", "spot": 56305.5,
               "chain": {56300: {"ce_ltp": 669.55, "pe_ltp": 505.55}}}
    with patch("optionchain.data_cache.get", return_value=payload), \
         patch("optionchain.data_cache.get_age", return_value=1):
        take_snapshot("BANKNIFTY")
    row = OISnapshot.objects.get()
    assert row.call_ltp == 669.55
    assert row.put_ltp == 505.55


@pytest.mark.django_db
def test_oi_capture_zeroes_missing_premiums_not_recovers_from_oi():
    """OISnapshot premium fields must reflect the cache premium truth —
    never reconstructed from OI/IV fields of the same row."""
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot
    payload = {"source": "upstox", "spot": 56305.5,
               "chain": {56300: {"ce_oi": 500, "pe_oi": 700}}}
    with patch("optionchain.data_cache.get", return_value=payload), \
         patch("optionchain.data_cache.get_age", return_value=1):
        take_snapshot("BANKNIFTY")
    row = OISnapshot.objects.get()
    assert row.call_ltp == 0
    assert row.put_ltp == 0
    assert row.call_oi == 500
    assert row.put_oi == 700


@pytest.mark.django_db
def test_supporting_rows_cannot_block_canonical_guards():
    from accounts.models import TradeSignal
    from accounts.signal_engine import _already_generated, _is_whipsaw_reversal
    for source, strike in [("SMARTMONEY", 23200), ("SCALP", 23250), ("VOLPROFILE", 23300)]:
        TradeSignal.objects.create(index="NIFTY", direction="CE", strategy_source=source,
            confidence="HIGH", confidence_score=80, spot=strike, atm=strike, strike=strike,
            entry_lo=100, entry_hi=110, stop_loss=80, target1=140, target2=170)
    assert _already_generated("NIFTY", "CE", 80, current_atm=23300) is False
    assert _is_whipsaw_reversal("NIFTY", "PE", 23300, 80) is False


def test_payload_timestamp_cannot_be_refreshed_by_cache_wrapper():
    from optionchain.quote_provenance import payload_age
    now = datetime(2026, 9, 17, 4, 38, tzinfo=timezone.utc)
    assert payload_age({"ts": "10:05:45"}, 1, now=now) == 135
    assert payload_age({"observed_at": "2026-09-17T04:35:45+00:00"}, 1, now=now) == 135
    assert payload_age({"observed_at": "bad"}, 1, now=now) == float('inf')


def test_missing_structure_is_not_a_range():
    from mbie.state import _build_market_structure
    with patch('mbie.state._get_mse', return_value={
        'candle_count': 0, 'structure_type': 'RANGE',
        'narrative': 'Insufficient data for structure analysis.',
    }):
        assert _build_market_structure('BANKNIFTY').structure_type is None


@pytest.fixture
def entry_request():
    from django.contrib.auth.models import User
    from django.test import RequestFactory
    from django.utils import timezone as tz
    from autotrade.models import AutoTradeProfile
    from accounts.models import TradeSignal
    import json
    user = User.objects.create_user('audit_entry')
    AutoTradeProfile.objects.create(user=user, virtual_balance=100000)
    signal = TradeSignal.objects.create(index='NIFTY', direction='CE', strategy_source='SCALP',
        signal_type='SCALP', confidence='HIGH', confidence_score=80, spot=23250, atm=23250,
        strike=23250, entry_lo=100, entry_hi=110, stop_loss=80, target1=140, target2=170)
    def request():
        r = RequestFactory().post('/autotrade/api/quick-execute/', data=json.dumps({
            'index':'NIFTY','strike':23250,'option_type':'CE','entry_price':105,
            'paper':True,'signal_ref':f'WAR_ROOM_AUTO:SCALP:{signal.pk}',
        }), content_type='application/json')
        r.user = user
        return r
    return user, signal, request


@pytest.mark.django_db
def test_paper_entry_is_persistently_idempotent(entry_request):
    from autotrade.api_views import quick_execute
    from autotrade.models import AutoTrade, AutoTradeProfile
    user, signal, request = entry_request
    with patch('autotrade.api_views._entries_allowed_now', return_value=(True,'')), \
         patch('autotrade.services.engine_weights.get_engine_weight', return_value={'weight':1}), \
         patch('autotrade.tasks._quote_from_paper_cache', return_value=(105, {
             'instrument_key':'NSE_FO|123', 'ltp':105, 'age_s':1, 'provenance':'REAL_LIVE',
         })):
        assert quick_execute(request()).status_code == 200
        assert quick_execute(request()).status_code == 409
    assert AutoTrade.objects.count() == 1
    assert AutoTrade.objects.get().instrument_token == 'NSE_FO|123'
    assert float(AutoTradeProfile.objects.get(user=user).virtual_balance) == 100000-105*65


@pytest.mark.django_db
def test_war_room_auto_dedups_same_strike_across_signals():
    """Cross-source dedup: SMARTMONEY+SCALP+OCCHAIN on one strike must open
    exactly ONE paper trade, not one per engine (2026-09-23: trades 49/50/51)."""
    from django.contrib.auth.models import User
    from django.test import RequestFactory
    from autotrade.api_views import quick_execute
    from autotrade.models import AutoTrade, AutoTradeProfile
    from accounts.models import TradeSignal
    import json
    user = User.objects.create_user('cross_src_dup')
    AutoTradeProfile.objects.create(user=user, virtual_balance=100000)
    signals = [
        TradeSignal.objects.create(
            index='NIFTY', direction='CE', strategy_source=src,
            signal_type=src, confidence='HIGH', confidence_score=80,
            spot=23250, atm=23250, strike=23250,
            entry_lo=100, entry_hi=110, stop_loss=80, target1=140, target2=170,
        )
        for src in ('SMARTMONEY', 'SCALP', 'OCCHAIN')
    ]
    def do_execute(sig):
        r = RequestFactory().post('/autotrade/api/quick-execute/', data=json.dumps({
            'index':'NIFTY','strike':23250,'option_type':'CE','entry_price':105,
            'paper':True,'signal_ref':f'WAR_ROOM_AUTO:{sig.strategy_source}:{sig.pk}',
        }), content_type='application/json')
        r.user = user
        return quick_execute(r)
    with patch('autotrade.api_views._entries_allowed_now', return_value=(True,'')), \
         patch('autotrade.services.engine_weights.get_engine_weight', return_value={'weight':1}), \
         patch('autotrade.tasks._quote_from_paper_cache', return_value=(105, {
             'instrument_key':'NSE_FO|123', 'ltp':105, 'age_s':1, 'provenance':'REAL_LIVE',
         })):
        assert do_execute(signals[0]).status_code == 200
        assert do_execute(signals[1]).status_code == 409
        assert do_execute(signals[2]).status_code == 409
    assert AutoTrade.objects.count() == 1
    assert float(AutoTradeProfile.objects.get(user=user).virtual_balance) == 100000-105*65


@pytest.mark.django_db
@pytest.mark.parametrize('case', ['expired','outside','no_quote','timeout'])
def test_automatic_entry_rejects_stale_or_invalid_source(entry_request, case):
    from autotrade.api_views import quick_execute
    from autotrade.models import AutoTrade
    from accounts.models import TradeSignal
    from django.utils import timezone as tz
    user, signal, request = entry_request
    if case=='expired':
        signal.outcome='EXPIRED'; signal.save()
    if case=='timeout':
        TradeSignal.objects.filter(pk=signal.pk).update(generated_at=tz.now()-timedelta(minutes=16))
    quote = (120, {'instrument_key':'NSE_FO|123'}) if case=='outside' else (None,{})
    with patch('autotrade.api_views._entries_allowed_now', return_value=(True,'')), \
         patch('autotrade.services.engine_weights.get_engine_weight', return_value={'weight':1}), \
         patch('autotrade.tasks._quote_from_paper_cache', return_value=quote):
        assert quick_execute(request()).status_code == 409
    assert AutoTrade.objects.count() == 0


@pytest.mark.django_db
def test_new_contract_identity_fields_round_trip():
    """Schema migration (2026-09-17) — immutable identity + quote telemetry."""
    from datetime import datetime, timezone as tz
    from accounts.models import TradeSignal
    from autotrade.models import AutoTrade
    from traps.models import OISnapshot, OrderFlowBar
    from django.contrib.auth.models import User

    observed = datetime(2026, 9, 17, 4, 20, tzinfo=tz.utc)
    sig = TradeSignal.objects.create(
        index='NIFTY', direction='CE', strategy_source='TREND',
        confidence='HIGH', confidence_score=80, spot=23250, atm=23250,
        strike=23250, entry_lo=100, entry_hi=110, stop_loss=80,
        target1=140, target2=170,
        expiry=date(2026, 9, 22), exchange_segment='NSE_FO',
        instrument_key='NSE_FO|69797', lot_size=65,
        quote_observed_at=observed, quote_age_s=41.5, quote_source='upstox',
    )
    sig.refresh_from_db()
    assert sig.expiry == date(2026, 9, 22)
    assert sig.exchange_segment == 'NSE_FO'
    assert sig.instrument_key == 'NSE_FO|69797'
    assert sig.lot_size == 65
    assert sig.quote_observed_at == observed
    assert sig.quote_age_s == 41.5
    assert sig.quote_source == 'upstox'

    user = User.objects.create_user('id_fields')
    trade = AutoTrade.objects.create(
        user=user, index='NIFTY', strike=23250, option_type='CE',
        expiry=date(2026, 9, 22), entry_price=105,
        entry_quote_observed_at=observed, entry_quote_age_s=2.0,
        entry_quote_source='upstox', entry_quote_provenance='FRESH_CACHE',
    )
    trade.refresh_from_db()
    assert trade.expiry == date(2026, 9, 22)
    assert trade.entry_quote_observed_at == observed
    assert trade.entry_quote_age_s == 2.0
    assert trade.entry_quote_source == 'upstox'
    assert trade.entry_quote_provenance == 'FRESH_CACHE'

    ts = observed
    bar = OrderFlowBar.objects.create(
        index='NIFTY', strike=23250, side='CE', timestamp=ts,
        expiry=date(2026, 9, 22), instrument_key='NSE_FO|69797',
    )
    oi = OISnapshot.objects.create(
        index='NIFTY', strike=23250, timestamp=ts,
        expiry=date(2026, 9, 22), instrument_key='NSE_FO|69797',
    )
    bar.refresh_from_db(); oi.refresh_from_db()
    assert bar.expiry == date(2026, 9, 22) and bar.instrument_key == 'NSE_FO|69797'
    assert oi.expiry == date(2026, 9, 22) and oi.instrument_key == 'NSE_FO|69797'


# ─────────────────────────────────────────────────────────────────────
# Phase 10 — Immutable Contract Identity regression tests
# ─────────────────────────────────────────────────────────────────────

@pytest.mark.django_db
def test_exit_fallback_prefers_stored_identity_over_relookup():
    """Phase 6 fix: when a stored immutable identity is available, the
    trade-aware read uses that exact key (no fresh get_instrument_key) and
    marks identity_verified=True."""
    from unittest.mock import patch
    from autotrade.tasks import _quote_from_paper_cache
    from autotrade.services.quote_gate import QuoteDecision

    fake_quote = QuoteDecision(
        allowed=True, ltp=105.0,
        source="upstox",
        received_at="2026-09-17T10:05:00+05:30", age_s=2.0,
        reason=None,
    )
    # When identity is provided, tier-1 lookup uses it directly; no get_instrument_key call
    with patch("autotrade.services.quote_gate.get_live_quote", return_value=fake_quote), \
         patch("autotrade.services.instrument_lookup.get_instrument_key") as mock_gik:
        ltp, meta = _quote_from_paper_cache("NIFTY", 23250, "CE", instrument_key="NSE_FO|42424")
        assert ltp == 105.0
        assert meta["instrument_key"] == "NSE_FO|42424"
        assert meta["identity_verified"] is True
        mock_gik.assert_not_called()


@pytest.mark.django_db
def test_exit_fallback_generic_read_marks_identity_unverified():
    """Phase 6 fix: a generic strike-based read with NO stored identity must
    resolve a quote (display/analytics backward compat) but never claim
    exact-contract verification — identity_verified must be False."""
    from unittest.mock import patch
    from autotrade.tasks import _quote_from_paper_cache
    from autotrade.services.quote_gate import QuoteDecision

    fake_quote = QuoteDecision(
        allowed=True, ltp=105.0,
        source="upstox",
        received_at="2026-09-17T10:05:00+05:30", age_s=2.0,
        reason=None,
    )
    with patch("autotrade.services.instrument_lookup.get_instrument_key",
               return_value=("NSE_FO|42424", 65)), \
         patch("autotrade.services.quote_gate.get_live_quote", return_value=fake_quote):
        ltp, meta = _quote_from_paper_cache("NIFTY", 23250, "CE", instrument_key=None)
        assert ltp == 105.0
        assert meta["instrument_key"] == "NSE_FO|42424"
        assert meta["identity_verified"] is False


@pytest.mark.django_db
def test_exit_fallback_stored_identity_mismatch_returns_no_quote():
    """Phase 6 fix: when immutable identity is provided but the cache row
    disagrees, return no quote with mismatch telemetry — never trade the wrong
    contract. The trade-aware path must NEVER do a fresh nearest-expiry lookup."""
    from unittest.mock import patch
    from autotrade.tasks import _quote_from_paper_cache
    from autotrade.services.quote_gate import QuoteDecision

    _test_payload = {
        "source": "upstox", "data_source": "upstox",
        "expiry": "22-SEP-2026",
        "chain": {23250: {"ce": 105.0, "ce_bid": 104.0, "ce_ask": 106.0, "call_instrument_key": "NSE_FO|42424"}},
    }
    blocked_quote = QuoteDecision(False, "live quote unavailable")
    with patch("optionchain.data_cache.get", return_value=_test_payload), \
         patch("optionchain.data_cache.get_age", return_value=1.0), \
         patch("autotrade.services.quote_gate.get_live_quote", return_value=blocked_quote) as mock_glq, \
         patch("autotrade.services.instrument_lookup.get_instrument_key") as mock_gik:
        ltp, meta = _quote_from_paper_cache("NIFTY", 23250, "CE", instrument_key="NSE_FO|99999")
        assert ltp is None
        assert meta["reason"] == "contract_identity_mismatch"
        assert meta["instrument_key"] == "NSE_FO|42424"
        mock_glq.assert_called_once_with("NSE_FO|99999", "NIFTY")
        mock_gik.assert_not_called()


@pytest.mark.django_db
def test_execute_auto_trade_accepts_identity_kwargs():
    """Phase 3 fix: execute_auto_trade must accept expiry/instrument_key/lot_size
    from the signal engine without raising TypeError."""
    from autotrade.tasks import execute_auto_trade
    import inspect
    sig = inspect.signature(execute_auto_trade)
    params = list(sig.parameters.keys())
    assert "expiry" in params
    assert "instrument_key" in params
    assert "lot_size" in params


@pytest.mark.django_db
def test_paper_trade_signal_skips_terminal_source():
    """Phase 4 fix: paper_trade_signal must return 'skipped' when the source
    signal has already been resolved to a terminal outcome (EXPIRED/LOSS/WIN)."""
    from autotrade.tasks import paper_trade_signal
    from accounts.models import TradeSignal
    from django.contrib.auth.models import User

    # Terminal signal
    sig = TradeSignal.objects.create(
        index='NIFTY', direction='CE', strategy_source='TREND',
        confidence='HIGH', confidence_score=80, spot=23250, atm=23250,
        strike=23250, entry_lo=100, entry_hi=110, stop_loss=80,
        target1=140, target2=170, outcome='EXPIRED',
    )
    # The terminal-source gate must short-circuit before ANY user/paper
    # execution machinery runs — no profiles to iterate.
    from autotrade.tasks import paper_trade_signal as _pts
    result = _pts.run(
        index="NIFTY", strike=23250, option_type="CE",
        entry_price=105, sl_price=80, target_price=140,
        signal_ref=f"TradeSignal:{sig.pk}",
    )
    assert "skipped" in str(result).lower()


@pytest.mark.django_db
def test_quick_execute_persists_expiry_and_entry_quote_from_source():
    """Phase 3 fix: quick_execute must persist expiry + entry_quote telemetry
    on the AutoTrade when the source signal provides them."""
    from autotrade.api_views import quick_execute
    from autotrade.models import AutoTrade
    from accounts.models import TradeSignal
    from django.contrib.auth.models import User
    from django.test import RequestFactory
    from django.utils import timezone as tz
    from autotrade.models import AutoTradeProfile
    from unittest.mock import patch
    import json

    user = User.objects.create_user('qe_phase3')
    AutoTradeProfile.objects.create(user=user, virtual_balance=100000)
    sig = TradeSignal.objects.create(
        index='NIFTY', direction='CE', strategy_source='TREND',
        confidence='HIGH', confidence_score=80, spot=23250, atm=23250,
        strike=23250, entry_lo=100, entry_hi=110, stop_loss=80,
        target1=140, target2=170,
        expiry=date(2026, 9, 22), instrument_key='NSE_FO|42424',
        lot_size=65, quote_observed_at=tz.now(), quote_age_s=1.0, quote_source='upstox',
    )
    entry_meta = {
        'instrument_key': 'NSE_FO|42424', 'expiry': '22-SEP-2026',
        'source': 'upstox', 'data_source': 'upstox',
        'received_at': '2026-09-17T10:05:00+05:30', 'age_s': 2.0,
        'provenance': 'REAL_LIVE', 'identity_verified': True,
    }
    r = RequestFactory().post('/autotrade/api/quick-execute/', data=json.dumps({
        'index': 'NIFTY', 'strike': 23250, 'option_type': 'CE', 'entry_price': 105,
        'paper': True, 'signal_ref': f'WAR_ROOM_AUTO:TREND:{sig.pk}',
    }), content_type='application/json')
    r.user = user
    with patch('autotrade.api_views._entries_allowed_now', return_value=(True, '')), \
         patch('autotrade.services.engine_weights.get_engine_weight', return_value={'weight': 1}), \
         patch('autotrade.tasks._quote_from_paper_cache', return_value=(105, entry_meta)):
        resp = quick_execute(r)
    assert resp.status_code == 200, resp.content.decode()
    trade = AutoTrade.objects.get(user=user, index='NIFTY', strike=23250)
    assert trade.instrument_token == 'NSE_FO|42424'
    assert trade.entry_quote_source == 'upstox'
    assert trade.entry_quote_provenance == 'REAL_LIVE'
    assert float(trade.entry_quote_age_s) == 2.0

    # A cache-tier quote is display/exit data, not an entry fill (trade #213,
    # 14 Oct: cache ₹244.5 vs ~₹120 traded) — the same order is now refused.
    AutoTrade.objects.all().delete()
    r2 = RequestFactory().post('/autotrade/api/quick-execute/', data=json.dumps({
        'index': 'NIFTY', 'strike': 23250, 'option_type': 'CE', 'entry_price': 105,
        'paper': True, 'signal_ref': f'WAR_ROOM_AUTO:TREND:{sig.pk}',
    }), content_type='application/json')
    r2.user = user
    with patch('autotrade.api_views._entries_allowed_now', return_value=(True, '')), \
         patch('autotrade.services.engine_weights.get_engine_weight', return_value={'weight': 1}), \
         patch('autotrade.services.quote_gate.claim_daily_contract', return_value=True), \
         patch('autotrade.tasks._quote_from_paper_cache', return_value=(105, {**entry_meta, 'provenance': 'FRESH_CACHE'})):
        assert quick_execute(r2).status_code == 409
    assert not AutoTrade.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_identity_from_cache_uses_correct_index_lot_size():
    """Phase 1 fix: _identity_from_cache must use the actual index for lot_size,
    not default to NIFTY lot size."""
    from marketdata.secondary_signal_tasks import _identity_from_cache
    dc = {
        "source": "upstox", "expiry": "22-SEP-2026",
        "chain": {23250: {"call_instrument_key": "BSE_FO|12345"}},
    }
    _, ikey, eseg, lot = _identity_from_cache("SENSEX", dc, 23250, "CE")
    assert ikey == "BSE_FO|12345"
    assert eseg == "BSE_FO"
    assert lot == 20  # SENSEX lot size, not NIFTY's 65


@pytest.mark.django_db
def test_buyer_setup_source_signal_expiry_wins_over_browser_selection():
    """Phase 2 fix: buyer_setup identity block must use the source signal's
    expiry, never the browser-selected expiry."""
    from marketdata.buyer_setup import build_buyer_setup
    from datetime import date

    class _FakeSignal:
        pk = 42
        expiry = date(2026, 9, 22)
        instrument_key = "NSE_FO|99999"
        exchange_segment = "NSE_FO"
        lot_size = 65

    result = build_buyer_setup(
        index="NIFTY",
        trade_plan={"side": "CE", "strike": 23650},
        expiry=date(2026, 9, 29),  # browser-selected — must NOT win
        cache_payload={}, cache_age_seconds=None,
        source_signal=_FakeSignal(),
    )
    ident = result["identity"]
    assert ident["expiry"] == date(2026, 9, 22)
    assert ident["instrument_key"] == "NSE_FO|99999"
    assert ident["identity_source"] == "SOURCE_SIGNAL"


@pytest.mark.django_db
def test_trade_memory_signal_id_normalized_to_pk():
    """Phase 7 fix: autotrade bridge normalizes signal_ref to numeric PK
    for TradeMemory.signal_id (review.py consumers expect numeric)."""
    from autotrade.trade_memory_bridge import _canonical_signal_id
    from unittest.mock import MagicMock

    trade1 = MagicMock(signal_ref="TradeSignal:123")
    assert _canonical_signal_id(trade1) == "123"

    trade2 = MagicMock(signal_ref="WAR_ROOM_AUTO:TREND:456")
    assert _canonical_signal_id(trade2) == "456"

    trade3 = MagicMock(signal_ref="MANUAL")
    assert _canonical_signal_id(trade3) is None

    trade4 = MagicMock(signal_ref="")
    assert _canonical_signal_id(trade4) is None

    trade5 = MagicMock(signal_ref=None)
    assert _canonical_signal_id(trade5) is None
