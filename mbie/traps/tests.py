"""
Tests for MBIE Trap Intelligence - Phase 4 Trap Episode implementation

Tests cover:
- TrapEpisode model creation and fields
- Service functions for building episodes from TrapSignal
- Idempotency of episode creation
- Lifecycle status determination
- Data quality assessment
- Deterministic episode ID generation
- Integration with HistoricalMarketState and TemporalContext
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from mbie.models import HistoricalMarketState
from mbie.schemas import MarketState, Identity, Price, MarketStructure, VwapProfile, Options, Orderflow, Traps, Institutional, SignalContext, DataQuality, FieldMeta, Provenance, _present, _missing
from traps.models import TrapSignal
from mbie.traps.models import TrapEpisode
from mbie.traps.services import build_trap_episode_from_signal, get_trap_episodes_for_index, get_trap_episode_by_id, TrapEpisodeServiceError


class TrapEpisodeModelTest(TestCase):
    """Test the TrapEpisode model itself."""

    def setUp(self):
        """Create test data."""
        # Create a basic TrapSignal for testing
        self.trap_signal = TrapSignal.objects.create(
            index="NIFTY",
            trap_type="BUYER_TRAP",
            action="BUY_PE",
            confidence=75,
            status="ACTIVE",
            spot=24000.0,
            strike=24100,
            entry_lo=100.0,
            entry_hi=110.0,
            target1=145.0,
            target2=200.0,
            stop_loss=75.0,
            trigger_reasons=["Strong upper wick", "PCR bearish"],
            missed_reasons=["Lower wick not dominant"],
            oi_flow_score=-20
        )

    def test_trap_episode_creation(self):
        """Test that a TrapEpisode can be created from a TrapSignal."""
        episode = build_trap_episode_from_signal(self.trap_signal)

        self.assertIsInstance(episode, TrapEpisode)
        self.assertEqual(episode.trap_signal, self.trap_signal)
        self.assertEqual(episode.index, "NIFTY")
        self.assertEqual(episode.trap_type, "BUYER_TRAP")
        self.assertEqual(episode.action, "BUY_PE")
        self.assertEqual(episode.confidence, 75)
        self.assertEqual(episode.spot, 24000.0)
        self.assertEqual(episode.strike, 24100)
        self.assertEqual(episode.entry_lo, 100.0)
        self.assertEqual(episode.entry_hi, 110.0)
        self.assertEqual(episode.target1, 145.0)
        self.assertEqual(episode.target2, 200.0)
        self.assertEqual(episode.stop_loss, 75.0)
        self.assertEqual(episode.trigger_reasons, ["Strong upper wick", "PCR bearish"])
        self.assertEqual(episode.missed_reasons, ["Lower wick not dominant"])
        self.assertEqual(episode.provenance, "mbie.traps.phase4")

    def test_episode_id_generation_is_deterministic(self):
        """Test that episode ID generation is deterministic."""
        id1 = TrapEpisode.generate_episode_id(self.trap_signal)
        id2 = TrapEpisode.generate_episode_id(self.trap_signal)

        self.assertEqual(id1, id2)
        self.assertTrue(id1.startswith("TRAP_NIFTY_BUYER_TRAP_"))
        # Should contain timestamp in format YYYYMMDD_HHMMSS
        self.assertRegex(id1, r"TRAP_NIFTY_BUYER_TRAP_\d{8}_\d{6}")

    def test_idempotency(self):
        """Test that calling build_trap_episode_from_signal twice returns same episode."""
        episode1 = build_trap_episode_from_signal(self.trap_signal)
        episode2 = build_trap_episode_from_signal(self.trap_signal)

        self.assertEqual(episode1.id, episode2.id)
        self.assertEqual(episode1.episode_id, episode2.episode_id)

        # Verify only one record exists in DB
        count = TrapEpisode.objects.filter(episode_id=episode1.episode_id).count()
        self.assertEqual(count, 1)

    def test_lifecycle_status_initial(self):
        """Test that initial lifecycle status is DETECTED."""
        episode = build_trap_episode_from_signal(self.trap_signal)
        # Should start as DETECTED since we haven't proven trigger/invalidation yet
        self.assertEqual(episode.lifecycle_status, "DETECTED")

    def test_is_active_property(self):
        """Test the is_active property."""
        episode = build_trap_episode_from_signal(self.trap_signal)

        # Should be active if within validity window
        self.assertTrue(episode.is_active)

        # Test with expired signal
        expired_signal = TrapSignal.objects.create(
            index="NIFTY",
            trap_type="SELLER_TRAP",
            action="BUY_CE",
            confidence=60,
            status="ACTIVE",
            spot=24000.0,
            strike=23900,
            entry_lo=90.0,
            entry_hi=100.0,
            target1=65.0,
            target2=45.0,
            stop_loss=110.0,
            expires_at=timezone.now() - timedelta(minutes=10)  # Already expired
        )
        expired_episode = build_trap_episode_from_signal(expired_signal)
        self.assertFalse(expired_episode.is_active)

    def test_to_dict_serialization(self):
        """Test that to_dict() returns expected structure."""
        episode = build_trap_episode_from_signal(self.trap_signal)
        episode_dict = episode.to_dict()

        # Check required fields are present
        required_fields = [
            'episode_id', 'trap_signal_id', 'index', 'trap_type', 'action',
            'confidence', 'detection_timestamp', 'spot', 'strike', 'entry_lo',
            'entry_hi', 'target1', 'target2', 'stop_loss', 'lifecycle_status',
            'trigger_reasons', 'missed_reasons', 'provenance', 'data_quality',
            'is_synthetic', 'created_at', 'updated_at'
        ]

        for field in required_fields:
            self.assertIn(field, episode_dict)

        # Check specific values
        self.assertEqual(episode_dict['index'], "NIFTY")
        self.assertEqual(episode_dict['trap_type'], "BUYER_TRAP")
        self.assertEqual(episode_dict['action'], "BUY_PE")
        self.assertEqual(episode_dict['confidence'], 75)


class TrapEpisodeServiceTest(TestCase):
    """Test the service functions."""

    def setUp(self):
        """Create test data."""
        self.trap_signal = TrapSignal.objects.create(
            index="BANKNIFTY",
            trap_type="SELLER_TRAP",
            action="BUY_CE",
            confidence=80,
            status="ACTIVE",
            spot=48000.0,
            strike=47900,
            entry_lo=95.0,
            entry_hi=105.0,
            target1=70.0,
            target2=50.0,
            stop_loss=120.0,
            trigger_reasons=["Strong lower wick", "PCR bullish"],
            missed_reasons=["Upper wick not dominant"],
            oi_flow_score=25
        )

    def test_get_trap_episodes_for_index(self):
        """Test retrieving episodes for a specific index."""
        # Create episode
        episode = build_trap_episode_from_signal(self.trap_signal)

        # Retrieve episodes
        episodes = get_trap_episodes_for_index("BANKNIFTY", limit=10)

        self.assertEqual(len(episodes), 1)
        self.assertEqual(episodes[0].id, episode.id)
        self.assertEqual(episodes[0].index, "BANKNIFTY")

    def test_get_trap_episode_by_id(self):
        """Test retrieving episode by deterministic ID."""
        # Create episode
        episode = build_trap_episode_from_signal(self.trap_signal)

        # Retrieve by ID
        retrieved = get_trap_episode_by_id(episode.episode_id)

        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.id, episode.id)
        self.assertEqual(retrieved.episode_id, episode.episode_id)

        # Test non-existent ID
        non_existent = get_trap_episode_by_id("NON_EXISTENT_ID")
        self.assertIsNone(non_existent)

    def test_get_trap_episodes_with_time_filter(self):
        """Test retrieving episodes with time filters."""
        # Create episode
        episode = build_trap_episode_from_signal(self.trap_signal)
        detection_time = episode.detection_timestamp

        # Filter with start_time after detection - should return empty
        start_after = detection_time + timedelta(minutes=10)
        episodes_after = get_trap_episodes_for_index(
            "BANKNIFTY",
            limit=10,
            start_time=start_after
        )
        self.assertEqual(len(episodes_after), 0)

        # Filter with end_time before detection - should return empty
        end_before = detection_time - timedelta(minutes=10)
        episodes_before = get_trap_episodes_for_index(
            "BANKNIFTY",
            limit=10,
            end_time=end_before
        )
        self.assertEqual(len(episodes_before), 0)

        # Filter that includes detection time - should return episode
        start_before = detection_time - timedelta(minutes=10)
        end_after = detection_time + timedelta(minutes=10)
        episodes_in_range = get_trap_episodes_for_index(
            "BANKNIFTY",
            limit=10,
            start_time=start_before,
            end_time=end_after
        )
        self.assertEqual(len(episodes_in_range), 1)
        self.assertEqual(episodes_in_range[0].id, episode.id)


class TrapEpisodeIntegrationTest(TestCase):
    """Test integration with HistoricalMarketState and TemporalContext."""

    def setUp(self):
        """Create test data including historical market states."""
        self.trap_signal = TrapSignal.objects.create(
            index="SENSEX",
            trap_type="LIQUIDITY_SWEEP_HIGH",
            action="BUY_PE",
            confidence=70,
            status="ACTIVE",
            spot=80000.0,
            strike=80100,
            entry_lo=120.0,
            entry_hi=130.0,
            target1=175.0,
            target2=220.0,
            stop_loss=90.0,
            trigger_reasons=["Equal highs swept", "Price closed below"],
            missed_reasons=["Volume not confirming"],
            oi_flow_score=-10
        )

        # Create some historical market states around the detection time
        detection_time = self.trap_signal.created_at
        base_time = detection_time - timedelta(minutes=10)

        # Create 3 historical states: before, at, and after detection
        for i in range(3):
            state_time = base_time + timedelta(minutes=i*5)

            # Create a minimal MarketState
            identity = Identity(
                index="SENSEX",
                timestamp=state_time.isoformat(),
                trading_date=state_time.date().isoformat()
            )

            price = Price(
                ltp=_present(80000.0 + i*10, "test_source", state_time.isoformat()),
                change_pct=_present(i*0.1, "test_source", state_time.isoformat())
            )

            # Minimal other domains
            market_structure = MarketStructure()
            vwap_profile = VwapProfile()
            options = Options()
            orderflow = Orderflow()
            traps = Traps()
            institutional = Institutional()
            signal_context = SignalContext()
            data_quality = DataQuality(overall_freshness="FRESH")

            market_state = MarketState(
                identity=identity,
                price=price,
                market_structure=market_structure,
                vwap_profile=vwap_profile,
                options=options,
                orderflow=orderflow,
                traps=traps,
                institutional=institutional,
                signal_context=signal_context,
                data_quality=data_quality
            )

            # Persist to HistoricalMarketState
            historical_state = HistoricalMarketState.objects.create(
                index="SENSEX",
                timestamp=state_time,
                state_json=market_state.to_dict()
            )

    def test_historical_state_integration(self):
        """Test that TrapEpisode building integrates with historical states."""
        # This test verifies that the service can work with historical states
        # Even if it doesn't yet use them for lifecycle determination

        episode = build_trap_episode_from_signal(self.trap_signal)

        self.assertIsInstance(episode, TrapEpisode)
        self.assertEqual(episode.index, "SENSEX")
        self.assertEqual(episode.trap_type, "LIQUIDITY_SWEEP_HIGH")

        # Verify that historical states exist for this index
        historical_count = HistoricalMarketState.objects.filter(index="SENSEX").count()
        self.assertGreaterEqual(historical_count, 3)

    def test_data_quality_assessment(self):
        """Test that data quality is properly assessed."""
        episode = build_trap_episode_from_signal(self.trap_signal)

        # Should have some data quality assessment
        self.assertIn(episode.data_quality, ["FRESH", "STALE", "SYNTHETIC", "MISSING", "HISTORICAL"])
        # is_synthetic should be boolean
        self.assertIsInstance(episode.is_synthetic, bool)


if __name__ == '__main__':
    import os
    import sys
    import django
    from django.conf import settings

    # Configure Django settings
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'trading_assistant.settings')
    django.setup()

    # Run tests
    from django.test.utils import get_runner
    TestRunner = get_runner(settings)
    test_runner = TestRunner()
    failures = test_runner.run_tests(['mbie.traps.tests'])
    sys.exit(bool(failures))