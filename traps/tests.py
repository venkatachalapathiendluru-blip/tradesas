"""Tests for traps.orderflow capture integrity."""

import time
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from .cvd_engine import capture_orderflow
from .models import OISnapshot, OrderFlowBar
from .oi_flow import get_oi_flow


_CHAIN = {
    "spot": 24000.0,
    "source": "upstox",
    "chain": {
        "24000": {
            "ce": 120.0, "pe": 110.0,
            "call_bid": 119.5, "call_ask": 120.5,
            "put_bid": 109.5, "put_ask": 110.5,
            "call_vol": 1000, "put_vol": 900,
            "ce_oi": 5000, "put_oi": 4800,
            "ce_iv": 14.0, "put_iv": 14.2,
        },
        "24100": {
            "ce": 35.0, "pe": 200.0,
            "call_bid": 34.8, "call_ask": 35.4,
            "put_bid": 199.5, "put_ask": 200.5,
            "call_vol": 400, "put_vol": 1200,
            "ce_oi": 3000, "put_oi": 7000,
            "ce_iv": 13.0, "put_iv": 15.0,
        },
    },
}


class OrderflowCaptureTest(TestCase):
    def setUp(self):
        OrderFlowBar.objects.all().delete()

    def _seed_baseline(self, vol_delta=10):
        now = timezone.now()
        OrderFlowBar.objects.bulk_create(
            [
                OrderFlowBar(
                    index="NIFTY", strike=24000, side="CE", timestamp=now,
                    ltp=120, volume=900, volume_delta=5, delta=5,
                    aggression=1.0, is_block=False,
                ),
                OrderFlowBar(
                    index="NIFTY", strike=24000, side="CE",
                    timestamp=now - timezone.timedelta(seconds=60),
                    ltp=120, volume=895, volume_delta=vol_delta, delta=vol_delta,
                    aggression=1.0, is_block=False,
                ),
            ]
        )

    def test_rejects_synthetic_chain(self):
        chain = dict(_CHAIN, source="synthetic")
        with mock.patch("optionchain.data_cache.get", return_value=chain):
            n = capture_orderflow("NIFTY")
        self.assertEqual(n, 0)
        self.assertEqual(OrderFlowBar.objects.count(), 0)

    def test_captures_bars_from_genuine_chain(self):
        self._seed_baseline()
        with mock.patch("optionchain.data_cache.get", return_value=_CHAIN):
            n = capture_orderflow("NIFTY")
        self.assertEqual(n, 4)  # 24000-CE/PE + 24100-CE/PE (radius = 8 strikes)
        fresh = OrderFlowBar.objects.filter(
            index="NIFTY", strike=24000, side="CE", volume=1000
        ).first()
        self.assertIsNotNone(fresh)
        self.assertEqual(fresh.volume_delta, 1000 - 900)  # vs latest baseline vol
        self.assertEqual(fresh.aggression, 1.0)  # ltp >= ask*0.995 → buy aggressor

    def test_block_detected_on_delta_spike(self):
        self._seed_baseline(vol_delta=10)
        with mock.patch("optionchain.data_cache.get", return_value=_CHAIN):
            capture_orderflow("NIFTY")
        fresh = OrderFlowBar.objects.filter(
            index="NIFTY", strike=24000, side="CE", volume=1000
        ).first()
        # 100-volume_delta vs 3x avg recent delta — old code compared against
        # cumulative volume (never true); now vs per-bar deltas.
        self.assertIsNotNone(fresh)
        self.assertTrue(fresh.is_block)

    def test_no_block_on_normal_delta(self):
        self._seed_baseline(vol_delta=50)
        chain = dict(_CHAIN)
        chain["chain"]["24000"]["call_vol"] = 960  # delta 60 ≈ typical recent (5..50)
        with mock.patch("optionchain.data_cache.get", return_value=chain):
            capture_orderflow("NIFTY")
        fresh = OrderFlowBar.objects.filter(
            index="NIFTY", strike=24000, side="CE", volume=960
        ).first()
        self.assertIsNotNone(fresh)
        self.assertEqual(fresh.volume_delta, 60)
        self.assertFalse(fresh.is_block)


class OIFlowRegressionTest(TestCase):
    """Sparse-batch regression: two OI snapshots ~5 min apart must yield
    a genuine flow (additions computed), and an empty table must yield the
    explicit has_data=False payload — never an exception."""

    def setUp(self):
        OISnapshot.objects.all().delete()

    def _batch(self, ts_delta_minutes, ce_oi_by_strike, put_oi_by_strike, spot):
        ts = timezone.now() - timezone.timedelta(minutes=ts_delta_minutes)
        rows = []
        for strike, ce_oi in ce_oi_by_strike.items():
            rows.append(
                OISnapshot(
                    index="NIFTY",
                    strike=strike,
                    timestamp=ts,
                    spot=spot,
                    call_oi=ce_oi,
                    put_oi=put_oi_by_strike[strike],
                    call_volume=100,
                    put_volume=90,
                    call_iv=14.0,
                    put_iv=14.2,
                    call_ltp=120,
                    put_ltp=110,
                    pcr_overall=1.1,
                    max_pain=spot,
                )
            )
        OISnapshot.objects.bulk_create(rows)

    def test_two_batches_five_minutes_apart_compute_additions(self):
        # Latest batch at t=0, past batch at t=-5 (within default 10-min lookback).
        self._batch(
            0,
            {24000: 5400, 24050: 2600},
            {24000: 4600, 24050: 7600},
            spot=24010,
        )
        self._batch(
            5,
            {24000: 5000, 24050: 2400},
            {24000: 4800, 24050: 7000},
            spot=23990,
        )

        flow = get_oi_flow("NIFTY", lookback_minutes=10)

        self.assertTrue(flow["has_data"])
        self.assertEqual(flow["per_strike"][24000]["ce_delta"], 400)
        self.assertEqual(flow["per_strike"][24000]["pe_delta"], -200)
        self.assertEqual(flow["per_strike"][24050]["ce_delta"], 200)
        self.assertEqual(flow["per_strike"][24050]["pe_delta"], 600)
        self.assertEqual(flow["total_ce_add"], 600)
        self.assertEqual(flow["total_pe_add"], 600)
        self.assertEqual(flow["atm"], 24000)  # anchored on latest spot
        self.assertIn(24000, [k for k, _ in flow["near_atm"]])

    def test_single_batch_yields_flow_with_zero_deltas(self):
        self._batch(0, {24000: 5400}, {24000: 4600}, spot=24010)

        flow = get_oi_flow("NIFTY", lookback_minutes=10)

        self.assertTrue(flow["has_data"])
        self.assertEqual(flow["per_strike"][24000]["ce_delta"], 0)
        self.assertEqual(flow["per_strike"][24000]["pe_delta"], 0)

    def test_no_snapshots_returns_empty_flow_without_exception(self):
        flow = get_oi_flow("NIFTY", lookback_minutes=10)

        self.assertFalse(flow["has_data"])
        self.assertEqual(flow["per_strike"], {})
        self.assertEqual(flow["total_ce_add"], 0)
        self.assertEqual(flow["flow_direction"], "neutral")