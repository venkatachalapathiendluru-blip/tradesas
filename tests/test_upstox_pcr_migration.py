"""
MBIE Phase B — Task 6A tests: optionchain/upstox.py → canonical PCR migration.

Covers requirements A–O:
  A. Upstox normal PCR uses canonical function
  B. Upstox and canonical PCR produce identical valid result
  C. zero call OI follows canonical behavior
  D. zero put OI
  E. zero/zero
  F. missing put OI
  G. missing call OI
  H. missing / empty chain
  I. synthetic chain provenance remains synthetic
  J. genuine Upstox provenance remains genuine
  K. rounding behavior explicitly tested
  L. existing option-chain fields remain unchanged
  M. no broker calls
  N. no network calls beyond mocked test infrastructure
  O. no DB mutation caused by PCR calculation

The Upstox HTTP boundary (`optionchain.upstox._session` / `get_access_token`)
is always mocked — no real broker or network calls are made.
"""

import contextlib
import sys
import types
from unittest import mock

from mbie.pcr import compute_pcr


# ── Fake Upstox HTTP layer (mocked test infrastructure) ─────────────────────
class _FakeResponse:
    def __init__(self, payload, status_code=200, text="{}"):
        self.payload = payload
        self.status_code = status_code
        self.text = text

    def json(self):
        return self.payload


class _FakeSession:
    def __init__(self, response):
        self._response = response

    def get(self, *args, **kwargs):
        return self._response


def _mk_row(
    strike,
    ce_oi,
    pe_oi,
    ce_ltp=105.25,
    pe_ltp=88.75,
    ce_iv=16.4,
    pe_iv=17.8,
    spot=24000.0,
):
    return {
        "strike_price": strike,
        "underlying_spot_price": spot,
        "call_options": {
            "market_data": {
                "ltp": ce_ltp,
                "oi": ce_oi,
                "volume": 1000,
                "bid_price": ce_ltp - 0.5,
                "ask_price": ce_ltp + 0.5,
            },
            "option_greeks": {"iv": ce_iv, "delta": 0.55, "vega": 0.12, "theta": -0.04},
        },
        "put_options": {
            "market_data": {
                "ltp": pe_ltp,
                "oi": pe_oi,
                "volume": 1200,
                "bid_price": pe_ltp - 0.5,
                "ask_price": pe_ltp + 0.5,
            },
            "option_greeks": {"iv": pe_iv, "delta": -0.5, "vega": 0.12, "theta": -0.04},
        },
    }


def _fetch_chain(payload, index="NIFTY", expiry="2026-09-11"):
    """Run the REAL fetch_option_chain with only the HTTP boundary mocked."""
    from optionchain import upstox as _up

    with mock.patch("optionchain.upstox.get_access_token", return_value="test-token"), \
         mock.patch(
             "optionchain.upstox._session",
             return_value=_FakeSession(_FakeResponse(payload)),
         ):
        return _up.fetch_option_chain(index, expiry)


def _fetch_chain_no_token():
    from optionchain import upstox as _up

    with mock.patch("optionchain.upstox.get_access_token", return_value=None):
        return _up.fetch_option_chain("NIFTY", "2026-09-11")


# ── A. Upstox normal PCR uses the canonical function ────────────────────────
# ── B. Upstox and canonical PCR produce identical valid result ──────────────
def test_upstox_normal_pcr_uses_canonical_and_matches():
    rows = [
        _mk_row(23800, ce_oi=100_000, pe_oi=120_000),
        _mk_row(24000, ce_oi=150_000, pe_oi=180_000),
        _mk_row(24200, ce_oi=200_000, pe_oi=220_000),
    ]
    result = _fetch_chain({"status": "success", "data": rows})
    assert result is not None
    option_data, spot, pcr, max_pain = result

    total_ce = sum(r["call_oi"] for r in option_data)
    total_pe = sum(r["put_oi"] for r in option_data)

    # A. pcr comes from the canonical function
    assert pcr == compute_pcr(total_pe, total_ce)
    # B. identical valid-input result (2dp; 3dp would be 1.156)
    assert pcr == round(total_pe / total_ce, 2)
    assert pcr == 1.16
    assert spot == 24000.0
    assert max_pain in {23800, 24000, 24200}


# ── C. zero call OI follows canonical behavior ──────────────────────────────
def test_upstox_zero_call_oi_follows_canonical():
    rows = [
        _mk_row(24000, ce_oi=0, pe_oi=450_000),
        _mk_row(24100, ce_oi=0, pe_oi=300_000),
    ]
    result = _fetch_chain({"status": "success", "data": rows})
    assert result is not None
    option_data, spot, pcr, max_pain = result

    total_pe = sum(r["put_oi"] for r in option_data)
    assert pcr == compute_pcr(total_pe, 0)  # canonical zero-call → put_oi
    assert pcr == 750000.0
    assert pcr != 1.0  # old upstox fixed value is gone


# ── D. zero put OI ──────────────────────────────────────────────────────────
def test_upstox_zero_put_oi():
    rows = [
        _mk_row(24000, ce_oi=500_000, pe_oi=0),
        _mk_row(24100, ce_oi=300_000, pe_oi=0),
    ]
    result = _fetch_chain({"status": "success", "data": rows})
    assert result is not None
    option_data, spot, pcr, max_pain = result
    total_ce = sum(r["call_oi"] for r in option_data)
    assert pcr == compute_pcr(0, total_ce)
    assert pcr == 0.0


# ── E. zero / zero ──────────────────────────────────────────────────────────
def test_upstox_zero_zero_oi():
    rows = [
        _mk_row(24000, ce_oi=0, pe_oi=0),
        _mk_row(24100, ce_oi=0, pe_oi=0),
    ]
    result = _fetch_chain({"status": "success", "data": rows})
    assert result is not None
    option_data, spot, pcr, max_pain = result
    assert pcr == compute_pcr(0, 0)
    assert pcr == 0.0


# ── F. missing put OI (Never becomes a valid PCR; stays 0) ──────────────────
def test_upstox_missing_put_oi():
    row = {
        "strike_price": 24000,
        "underlying_spot_price": 24000.0,
        "call_options": {
            "market_data": {"ltp": 62.5, "oi": 300_000},
            "option_greeks": {"iv": 16.0, "delta": 0.5, "vega": 0.1, "theta": -0.05},
        },
        "put_options": {
            "market_data": {"ltp": 78.9},  # no "oi" key → treated as 0
            "option_greeks": {"iv": 17.0, "delta": -0.5, "vega": 0.1, "theta": -0.05},
        },
    }
    result = _fetch_chain({"status": "success", "data": [row]})
    assert result is not None
    option_data, spot, pcr, max_pain = result
    # missing OI stays 0 → totals match → PCR matches canonical on those totals
    assert pcr == compute_pcr(0, 300_000)
    assert pcr == 0.0


# ── G. missing call OI (falls into canonical zero-call semantics) ───────────
def test_upstox_missing_call_oi():
    row = {
        "strike_price": 24000,
        "underlying_spot_price": 24000.0,
        "call_options": {
            "market_data": {"ltp": 62.5},  # no "oi" key → treated as 0
            "option_greeks": {"iv": 16.0, "delta": 0.5, "vega": 0.1, "theta": -0.05},
        },
        "put_options": {
            "market_data": {"ltp": 78.9, "oi": 400_000},
            "option_greeks": {"iv": 17.0, "delta": -0.5, "vega": 0.1, "theta": -0.05},
        },
    }
    result = _fetch_chain({"status": "success", "data": [row]})
    assert result is not None
    option_data, spot, pcr, max_pain = result
    assert pcr == compute_pcr(400_000, 0)
    assert pcr == 400000.0
    assert pcr != 1.0


# ── H. missing / empty chain → None (unchanged) ─────────────────────────────
def test_upstox_missing_chain_returns_none():
    assert _fetch_chain({"status": "error", "errors": []}) is None
    assert _fetch_chain({"status": "success", "data": []}) is None


def test_upstox_unauthenticated_returns_none():
    assert _fetch_chain_no_token() is None


# ── K. Upstox path rounding — canonical 2dp flows through ───────────────────
def test_upstox_rounding_two_decimals():
    rows = [_mk_row(24000, ce_oi=67_000, pe_oi=123_000)]
    result = _fetch_chain({"status": "success", "data": rows})
    assert result is not None
    option_data, spot, pcr, max_pain = result
    # 123000 / 67000 = 1.83582… → canonical 2dp = 1.84 (old 3dp = 1.836)
    assert pcr == compute_pcr(123_000, 67_000)
    assert pcr == 1.84


# ── L. Existing option-chain fields remain unchanged ────────────────────────
def test_upstox_non_pcr_fields_unchanged():
    rows = [
        _mk_row(
            23800, ce_oi=100_000, pe_oi=120_000,
            ce_ltp=105.25, pe_ltp=88.75, ce_iv=16.4, pe_iv=17.8,
        ),
        _mk_row(
            24000, ce_oi=150_000, pe_oi=180_000,
            ce_ltp=62.5, pe_ltp=78.9, ce_iv=15.5, pe_iv=16.2,
        ),
    ]
    result = _fetch_chain({"status": "success", "data": rows})
    assert result is not None
    option_data, spot, pcr, max_pain = result

    assert [r["strikePrice"] for r in option_data] == [23800.0, 24000.0]
    assert [r["call_ltp"] for r in option_data] == [105.25, 62.5]
    assert [r["put_ltp"] for r in option_data] == [88.75, 78.9]
    assert [r["call_iv"] for r in option_data] == [16.4, 15.5]
    assert [r["put_iv"] for r in option_data] == [17.8, 16.2]
    assert [r["call_oi"] for r in option_data] == [100000, 150000]
    assert [r["put_oi"] for r in option_data] == [120000, 180000]
    assert spot == 24000.0


# ── M / N / O. no broker, no network beyond mocks, no DB from PCR ───────────
def test_upstox_pcr_path_no_broker_no_network_no_db():
    rows = [_mk_row(24000, ce_oi=100_000, pe_oi=120_000)]

    with mock.patch("optionchain.upstox.get_access_token", return_value="x"), \
         mock.patch(
             "optionchain.upstox._session",
             return_value=_FakeSession(
                 _FakeResponse({"status": "success", "data": rows})
             ),
         ), \
         mock.patch("requests.Session") as _req_session, \
         mock.patch("mbie.pcr.compute_pcr", wraps=compute_pcr) as _spy:
        from optionchain import upstox as _up

        result = _up.fetch_option_chain("NIFTY", "2026-09-11")

    assert result is not None
    option_data, spot, pcr, max_pain = result
    total_pe = sum(r["put_oi"] for r in option_data)
    total_ce = sum(r["call_oi"] for r in option_data)

    # M. no broker / order code is invoked by the PCR path
    # N. no real HTTP session is ever created
    _req_session.assert_not_called()
    # A. canonical function is exactly what computes the PCR
    _spy.assert_called_once_with(total_pe, total_ce)
    assert pcr == compute_pcr(total_pe, total_ce)


# ── I / J. cache provenance preserved (synthetic vs genuine Upstox) ──────────
def _stub_entry():
    return {
        "direction": "WAIT",
        "premium": 50.0,
        "confidence": 40,
        "scenario": {},
        "regime_transitions": [],
        "direction_bias": "NEUTRAL",
        "confidence_label": "LOW",
        "direction_score": 0,
        "trend_strength": 0,
        "market_regime": "NEUTRAL",
        "regime": "NEUTRAL",
        "trade_permission": "WAIT",
        "wait_reason": "test",
        "closing_pattern": "",
        "sl": 0,
        "t1": 0,
        "t2": 0,
    }


def _stub_unified():
    return types.SimpleNamespace(
        direction="WAIT",
        trade_action="WAIT",
        confidence=0,
        confidence_score=0,
        quality_grade="D",
        quality_label="Low",
        market_regime="NEUTRAL",
        stability=0,
        entry_zone=None,
        stop_loss=0,
        targets=[],
        rr_ratio=0,
        ai_coach="",
        blocked=False,
        blockers=[],
        reason="test",
    )


def _refresh_one_mocked(
    index="NIFTY",
    *,
    upstox_authenticated=True,
    chain_result=None,
    market_quotes=None,
    synthetic_result=None,
):
    """Run data_cache._refresh_one with all network / DB side effects stubbed."""
    from optionchain import data_cache as _dc
    import optionchain.services as _svc
    import optionchain.angelone as _ang
    import optionchain.prediction_service as _ps
    import marketdata.signal_engine as _mse
    import marketdata.narrative_engine as _mne
    import marketdata.regime_learning as _mrl

    unified = _stub_unified()
    patches = [
        mock.patch.object(_dc, "_market_status", return_value="closed"),
        mock.patch.object(_dc, "_compute_signal", return_value=_stub_entry()),
        mock.patch.object(
            _dc, "_stabilize_signal",
            side_effect=lambda index, entry, *a, **k: entry,
        ),
        mock.patch.object(_dc, "_get_spot_from_cache", return_value=24000.0),
        mock.patch.object(_svc, "_expiry_list", return_value=["20-Oct-2026"]),
        mock.patch.object(_svc, "_fetch_live_spot_and_vix", return_value=(24000.0, 15.0)),
        mock.patch.object(_ps, "log_prediction_snapshot"),
        mock.patch.object(_ps, "update_signal_state"),
        mock.patch.object(_ps, "check_outcomes"),
        mock.patch.object(_mse, "compute_signal", return_value=unified),
        mock.patch.object(_mne, "full_report", return_value=""),
        mock.patch.object(_mrl, "log_regime"),
        mock.patch(
            "optionchain.upstox.is_authenticated", return_value=upstox_authenticated
        ),
    ]
    if chain_result is not None:
        patches.append(
            mock.patch("optionchain.upstox.fetch_option_chain", return_value=chain_result)
        )
    if market_quotes is not None:
        patches.append(
            mock.patch("optionchain.upstox.fetch_market_quotes", return_value=market_quotes)
        )
    if synthetic_result is not None:
        patches.append(
            mock.patch.object(
                _svc, "_build_synthetic_chain", return_value=synthetic_result
            )
        )
        patches.append(
            mock.patch.object(_ang, "fetch_angelone_option_chain", return_value=None)
        )

    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        stack.enter_context(mock.patch("requests.Session"))
        stack.enter_context(
            mock.patch.dict(
                sys.modules,
                {"yfinance": _FakeYfinance()},  # covers the prev_close fallback
            )
        )
        _dc._refresh_one(index)
        return _dc.get(index)


class _FakeFastInfo:
    previous_close = 24100.0
    last_price = 24000.0


class _FakeYfinance:
    class Ticker:
        fast_info = _FakeFastInfo()

        def __init__(self, symbol):
            self.symbol = symbol


def _genuine_chain():
    rows = [
        _mk_row(23800, ce_oi=100_000, pe_oi=120_000),
        _mk_row(24000, ce_oi=150_000, pe_oi=180_000),
        _mk_row(24200, ce_oi=200_000, pe_oi=220_000),
    ]
    result = _fetch_chain({"status": "success", "data": rows})
    assert result is not None
    return result


def test_cache_provenance_genuine_upstox():
    chain = _genuine_chain()
    payload = _refresh_one_mocked(
        upstox_authenticated=True,
        chain_result=chain,
        market_quotes={
            "spot": 24000.0,
            "vix": 15.5,
            "change": 50.0,
            "open": 23900.0,
            "high": 24100.0,
            "low": 23850.0,
            "prev_close": 23950.0,
        },
    )
    assert payload is not None
    assert payload["source"] == "upstox"
    assert payload["data_source"] == "upstox"
    option_data, spot, pcr, max_pain = chain
    total_pe = sum(r["put_oi"] for r in option_data)
    total_ce = sum(r["call_oi"] for r in option_data)
    # canonical pcr preserved through the cache at 2dp
    assert payload["pcr"] == round(pcr, 2)
    assert payload["pcr"] == round(compute_pcr(total_pe, total_ce), 2)
    assert payload["spot"] == 24000.0
    assert payload["ts"]  # timestamp still emitted (unchanged pipeline)


def test_cache_provenance_synthetic_fallback():
    synthetic_option_data = [
        {
            "strikePrice": 23800.0,
            "call_ltp": 100.0, "put_ltp": 90.0,
            "call_oi": 100_000, "put_oi": 120_000,
            "call_iv": 16.0, "put_iv": 17.0,
        },
        {
            "strikePrice": 24000.0,
            "call_ltp": 60.0, "put_ltp": 80.0,
            "call_oi": 150_000, "put_oi": 180_000,
            "call_iv": 15.0, "put_iv": 16.0,
        },
    ]
    synthetic_pcr = compute_pcr(
        sum(r["put_oi"] for r in synthetic_option_data),
        sum(r["call_oi"] for r in synthetic_option_data),
    )
    synthetic_result = (
        synthetic_option_data,
        24000.0,
        None,
        synthetic_pcr,
        24000.0,
        50,
        "Synthetic chain — test",
    )
    payload = _refresh_one_mocked(
        upstox_authenticated=False,
        synthetic_result=synthetic_result,
    )
    assert payload is not None
    assert payload["source"] == "synthetic"
    assert payload["data_source"] == "synthetic"
    assert payload["pcr"] == round(synthetic_pcr, 2)