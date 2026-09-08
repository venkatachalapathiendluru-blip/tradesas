"""Regression tests:

1. _ltp_from_cache / _ltp_for_trade must NEVER fabricate an LTP.
   Theoretical Black-Scholes values (synthetic chains) are not quotes: a
   position's P&L and the monitor's SL/T1/T2 evaluation may only run on real
   tape. When only synthetic/stale data exists the lookup returns None and
   consumers mark the position stale.
2. api_live_positions must surface "stale" explicitly instead of showing
   entry price with a zeroed P&L as if it were an accurate live quote.
"""
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from unittest.mock import patch

from autotrade.models import AutoTrade, AutoTradeProfile
from autotrade.tasks import _ltp_for_trade, _ltp_from_cache


def _payload(source: str = "upstox", ltp: float = 43.75):
    return {
        "source": source,
        "spot": 23672.3,
        "chain": {23700: {"ce": 37.8, "pe": ltp}},
        "status": "live",
    }


class LtpNoFabricationTests(TestCase):
    """The 2019-era BS fallback that silently returned theoretical premiums."""

    def setUp(self):
        self.user = User.objects.create_user("alice", password="x")
        cache.delete("oc:NIFTY")

    def test_synthetic_chain_never_used_as_ltp(self):
        """A cache whose provider is 'synthetic' must yield None, not a price."""
        with patch("optionchain.data_cache.get", return_value=_payload("synthetic")), \
             patch("optionchain.data_cache.get_age", return_value=5.0), \
             patch.object(cache, "get", return_value=None):
            self.assertIsNone(_ltp_from_cache("NIFTY", 23700, "PE"))

    def test_stale_genuine_chain_never_used(self):
        """Genuine source but older than the 180s freshness window → None."""
        with patch("optionchain.data_cache.get", return_value=_payload("upstox")), \
             patch("optionchain.data_cache.get_age", return_value=300.0), \
             patch.object(cache, "get", return_value=None):
            self.assertIsNone(_ltp_from_cache("NIFTY", 23700, "PE"))

    def test_fresh_genuine_chain_yields_ltp(self):
        """Fresh, genuinely-sourced cache row is the only thing that returns."""
        with patch("optionchain.data_cache.get", return_value=_payload("upstox")), \
             patch("optionchain.data_cache.get_age", return_value=5.0), \
             patch.object(cache, "get", return_value=None):
            self.assertEqual(_ltp_from_cache("NIFTY", 23700, "PE"), 43.75)

    def test_ltp_for_trade_delegates_to_none_when_synthetic(self):
        t = AutoTrade.objects.create(
            user=self.user,
            index="NIFTY",
            strike=23700,
            option_type="PE",
            quantity=130,
            lots=2,
            entry_price=43.05,
            sl_price=33.2,
            target_price=51.0,
            status="OPEN",
            paper_trade=True,
        )
        with patch("optionchain.data_cache.get", return_value=_payload("synthetic")), \
             patch("optionchain.data_cache.get_age", return_value=5.0), \
             patch.object(cache, "get", return_value=None):
            self.assertIsNone(_ltp_for_trade(t))


class LivePositionsStaleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("bob", password="x")
        AutoTradeProfile.objects.get_or_create(user=self.user)
        self.client.force_login(self.user)
        self.trade = AutoTrade.objects.create(
            user=self.user,
            index="NIFTY",
            strike=23700,
            option_type="PE",
            quantity=130,
            lots=2,
            entry_price=43.05,
            sl_price=33.2,
            target_price=51.0,
            status="OPEN",
            paper_trade=True,
        )

    def test_no_quote_marks_stale_instead_of_fake_zero(self):
        with patch("autotrade.tasks._ltp_for_trade", return_value=None):
            resp = self.client.get("/autotrade/api/live-positions/")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            pos = data["positions"][0]
            self.assertIs(pos["is_stale"], True)
            self.assertIsNone(pos["ltp"])
            self.assertEqual(pos["pnl_rs"], 0)
            self.assertEqual(pos["pnl_pct"], 0)

    def test_genuine_quote_math_unaffected(self):
        with patch("autotrade.tasks._ltp_for_trade", return_value=49.95):
            resp = self.client.get("/autotrade/api/live-positions/")
            pos = resp.json()["positions"][0]
            self.assertIs(pos["is_stale"], False)
            self.assertEqual(pos["ltp"], 49.95)
            self.assertEqual(pos["pnl_rs"], round((49.95 - 43.05) * 130, 2))