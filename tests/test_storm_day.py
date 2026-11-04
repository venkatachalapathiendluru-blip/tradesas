"""
Storm-Day forecaster engine tests — Phase A overnight QI → Phase B live storm.

Deterministic & hermetic — safe to run at any hour (pre-open, live, night):
every network/database seam the engine can touch (Upstox live feed,
velocity, prev-session store, overnight fallback) is mocked, so a quiet day
NEVER fabricates a storm and a confirmed storm is a strong ∓12 PE/CE
sub-signal the master engine folds in.

Contract under test (matches what master_signal_engine.py consumes):
  • storm_state("NIFTY") — stable dict: confirmed/side/level/strength/
    headline/gates; every gate is `_sig`-shaped (key/bias/value/reason/score).
  • sub_signal("NIFTY")  — None when there is NO storm (never invent one);
    a confirmed BEAR storm → strong PE sub-signal (score ≤ −12).
"""

from unittest.mock import patch

from django.test import SimpleTestCase

from marketdata.storm_day import storm_state, sub_signal

STORM_PE_CARD = {
    "index": "NIFTY",
    "as_of": "2026-09-24 11:04",
    "market_open": True,
    "data_fresh": True,
    "confirmed": True,
    "side": "PE",
    "level": 5,
    "strength": "STRONG",
    "headline": "BEAR STORM — PE confirmed (5/6 gates)",
    "gates": [
        {"key": "GAP", "bias": "BEARISH", "value": "-1.2%",
         "reason": "Gap down", "score": -2, "met": True},
        {"key": "NO_RECLAIM", "bias": "BEARISH", "value": "0.5%",
         "reason": "No reclaim", "score": -2, "met": True},
        {"key": "VELOCITY", "bias": "BEARISH", "value": "-0.6%/10m",
         "reason": "Fast fall", "score": -2, "met": True},
        {"key": "BREAK", "bias": "BEARISH", "value": "prev low",
         "reason": "Broke prev low", "score": -2, "met": True},
        {"key": "PCR", "bias": "BEARISH", "value": "0.68",
         "reason": "Put-heavy PCR", "score": -2, "met": True},
        {"key": "MAXPAIN", "bias": "BEARISH", "value": "below spot",
         "reason": "Max pain below spot", "score": -2, "met": True},
    ],
}


class StormDayEngineTests(SimpleTestCase):
    """storm_state() — contract shape (registry + UI-safe); gates `_sig`-shaped.
    DB/network seams fully mocked so the suite is green at ANY hour."""

    @patch(
        "marketdata.storm_day._live",
        return_value={
            "spot": 23048.0,
            "day_open": 23050.0,
            "prev_close": 23447.9,
            "change_pct": -1.71,
            "pcr": 0.68,
            "max_pain": 23020.0,
            "age_s": 30,
        },
    )
    @patch("marketdata.storm_day._velocity", return_value=None)
    @patch(
        "marketdata.storm_day._prev_session",
        return_value={
            "date": "2026-09-23",
            "close": 23447.9,
            "low": 23052.0,
            "high": 23610.0,
        },
    )
    def test_state_shape_is_shaped(self, _prev, _vel, _live):
        st = storm_state("NIFTY")
        for key in ("confirmed", "side", "level", "strength", "headline",
                    "gates"):
            self.assertIn(key, st)
        self.assertIsInstance(st["gates"], list)

    @patch(
        "marketdata.storm_day._live",
        return_value={
            "spot": 23048.0,
            "day_open": 23050.0,
            "prev_close": 23447.9,
            "change_pct": -1.71,
            "pcr": 0.68,
            "max_pain": 23020.0,
            "age_s": 30,
        },
    )
    @patch("marketdata.storm_day._velocity", return_value=None)
    @patch(
        "marketdata.storm_day._prev_session",
        return_value={
            "date": "2026-09-23",
            "close": 23447.9,
            "low": 23052.0,
            "high": 23610.0,
        },
    )
    def test_every_gate_is_sig_shaped(self, _prev, _vel, _live):
        for gate in storm_state("NIFTY")["gates"] or []:
            for key in ("key", "label", "met", "value", "detail"):
                self.assertIn(key, gate)
            self.assertIsInstance(gate["met"], bool)

    @patch(
        "marketdata.storm_day._live",
        return_value={
            "spot": 23848.0,
            "day_open": 23846.0,
            "prev_close": 23447.9,
            "change_pct": 1.71,
            "pcr": 1.45,
            "max_pain": 23880.0,
            "age_s": 30,
        },
    )
    @patch("marketdata.storm_day._velocity", return_value=None)
    @patch(
        "marketdata.storm_day._prev_session",
        return_value={
            "date": "2026-09-23",
            "close": 23447.9,
            "low": 23300.0,
            "high": 23843.0,
        },
    )
    def test_bull_storm_headline_says_bull(self, _prev, _vel, _live):
        # 2026-10-27 War Room showed "BEAR STORM — CE confirmed" beside "Lean → CE".
        # Gates are only evaluated while the market is open, so fix that, not the clock.
        with patch("marketdata.storm_day._market_open", return_value=True):
            st = storm_state("NIFTY")
        self.assertTrue(st["confirmed"])
        self.assertEqual(st["side"], "CE")
        self.assertTrue(st["headline"].startswith("BULL STORM — CE confirmed"))


class StormDaySubSignalTests(SimpleTestCase):
    """sub_signal() — #25 contract: quiet/flat day → None (never fabricate a
    storm); confirmed storm → strong PE/CE sub-signal (|score| ≥ 12)."""

    def test_confirmed_storm_is_strong_pe(self):
        with patch("marketdata.storm_day.storm_state",
                   return_value=STORM_PE_CARD):
            sig = sub_signal("NIFTY")
        self.assertIsNotNone(sig)
        self.assertEqual(sig.get("bias"), "BEARISH")
        self.assertTrue(abs(sig.get("score", 0)) >= 12)

    def test_quiet_day_returns_none(self):
        with patch("marketdata.storm_day.storm_state", return_value={
            "confirmed": False, "side": None, "gates": [],
        }), patch("marketdata.overnight_engine.sub_signal", return_value=None):
            self.assertIsNone(sub_signal("NIFTY"))
