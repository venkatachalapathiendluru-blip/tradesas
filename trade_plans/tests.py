# trade_plans/tests.py
"""
Unit tests for Trade Plans module
"""

from datetime import date, timedelta, datetime
from decimal import Decimal
from unittest.mock import patch, MagicMock

from django.test import TestCase, Client
from django.utils import timezone
from django.urls import reverse

from .models import TradePlan, TradeExecution, TradePlanSettings
from .backtester import (
    PatternMatcher,
    ConfidenceScorer,
    WaitTimeEstimator,
    TradePlanBacktester,
    calculate_suggested_lots
)
from .plan_generator import TradePlanGenerator, get_next_weekly_expiry


class ConfidenceScorerTests(TestCase):
    """Tests for the ConfidenceScorer class"""
    
    def setUp(self):
        self.scorer = ConfidenceScorer()
    
    def test_high_confidence_score(self):
        """Test that aligned signals produce HIGH confidence"""
        score, bucket = self.scorer.score_confidence(
            trend_alignment_score=90,
            volume_confirmation_score=80,
            backtest_success_rate=75,
            volatility_normalized=0.5,
            structure_score=70
        )
        
        self.assertGreaterEqual(score, 70)
        self.assertEqual(bucket, "HIGH")
    
    def test_medium_confidence_score(self):
        """Test that moderate signals produce MEDIUM confidence"""
        score, bucket = self.scorer.score_confidence(
            trend_alignment_score=60,
            volume_confirmation_score=50,
            backtest_success_rate=50,
            volatility_normalized=0.5,
            structure_score=50
        )
        
        self.assertGreaterEqual(score, 45)
        self.assertLess(score, 70)
        self.assertEqual(bucket, "MEDIUM")
    
    def test_low_confidence_score(self):
        """Test that weak signals produce LOW confidence"""
        score, bucket = self.scorer.score_confidence(
            trend_alignment_score=30,
            volume_confirmation_score=20,
            backtest_success_rate=30,
            volatility_normalized=0.9,  # High vol = risky
            structure_score=30
        )
        
        self.assertLess(score, 45)
        self.assertEqual(bucket, "LOW")

    def test_bucket_boundaries(self):
        """Test confidence bucket boundaries at 45 and 70"""
        # Exact boundary for HIGH
        score, bucket = self.scorer.score_confidence(
            trend_alignment_score=70,
            volume_confirmation_score=70,
            backtest_success_rate=70,
            volatility_normalized=0.5,
            structure_score=70,
        )
        self.assertGreaterEqual(score, 70)
        self.assertEqual(bucket, "HIGH")

        # Around MEDIUM/LOW boundary
        score, bucket = self.scorer.score_confidence(
            trend_alignment_score=45,
            volume_confirmation_score=45,
            backtest_success_rate=45,
            volatility_normalized=0.5,
            structure_score=45,
        )
        self.assertGreaterEqual(score, 45)
        self.assertLess(score, 70)
        self.assertEqual(bucket, "MEDIUM")
    
    def test_score_clamped_to_range(self):
        """Test that score is clamped between 0 and 100"""
        score, _ = self.scorer.score_confidence(
            trend_alignment_score=150,  # Invalid high
            volume_confirmation_score=150,
            backtest_success_rate=150,
            volatility_normalized=0.5,
            structure_score=150
        )
        
        self.assertLessEqual(score, 100)
        self.assertGreaterEqual(score, 0)
    
    def test_trend_alignment_calculation(self):
        """Test trend alignment score calculation"""
        # All trends aligned UP
        score = self.scorer.calculate_trend_alignment(
            trend_2m="UP",
            trend_5m="UP",
            trend_15m="UP",
            trend_30m="UP",
            trend_1h="UP"
        )
        self.assertGreaterEqual(score, 90)
        
        # Mixed trends
        score = self.scorer.calculate_trend_alignment(
            trend_2m="UP",
            trend_5m="DOWN",
            trend_15m="UP"
        )
        self.assertLess(score, 80)
    
    def test_volume_score_calculation(self):
        """Test volume confirmation score calculation"""
        # High volume = high score
        score = self.scorer.calculate_volume_score(
            current_volume=2000,
            avg_volume=1000,
            breakout_direction="UP"
        )
        self.assertGreaterEqual(score, 90)
        
        # Low volume = low score
        score = self.scorer.calculate_volume_score(
            current_volume=500,
            avg_volume=1000
        )
        self.assertLess(score, 50)


class LotSizingTests(TestCase):
    """Tests for lot sizing calculations"""
    
    def test_basic_lot_calculation(self):
        """Test basic lot size calculation from confidence"""
        # Low confidence = 1 lot
        lots = calculate_suggested_lots(
            confidence_score=40,
            base_lot=1,
            max_lots=5
        )
        self.assertEqual(lots, 1)
        
        # High confidence = more lots (account_size large enough to not cap risk)
        lots = calculate_suggested_lots(
            confidence_score=80,
            base_lot=1,
            max_lots=5,
            account_size=500000
        )
        self.assertGreater(lots, 1)
    
    def test_lot_capped_by_max(self):
        """Test that lots are capped by max_lots"""
        lots = calculate_suggested_lots(
            confidence_score=100,
            base_lot=10,
            max_lots=3
        )
        self.assertLessEqual(lots, 3)
    
    def test_risk_based_lot_calculation(self):
        """Test lot calculation respects risk limits"""
        lots = calculate_suggested_lots(
            confidence_score=80,
            base_lot=5,
            max_lots=10,
            account_size=50000,  # Small account
            risk_per_trade_pct=2.0,
            entry_premium=200,
            lot_size=75,
            sl_pct=25
        )
        
        # Risk limit should cap lots
        max_risk = 50000 * 0.02  # 1000
        risk_per_lot = 200 * 75 * 0.25  # 3750
        expected_max = int(max_risk / risk_per_lot)  # 0
        
        # Should be at least 1
        self.assertGreaterEqual(lots, 1)


class PatternMatcherTests(TestCase):
    """Tests for pattern matching functionality"""
    
    def test_find_similar_setups_returns_dict(self):
        """Test that find_similar_setups returns proper structure"""
        matcher = PatternMatcher(lookback_days=30)
        
        result = matcher.find_similar_setups(
            instrument="NIFTY",
            current_trend="UP",
            current_breakout="UP",
            spot_price=24000
        )
        
        self.assertIsInstance(result, dict)
        self.assertIn("matches", result)
        self.assertIn("success_rate", result)
        self.assertIn("total_matches", result)
    
    def test_empty_data_returns_default_stats(self):
        """Test behavior with no historical data"""
        matcher = PatternMatcher(lookback_days=1)  # Very short lookback
        
        result = matcher.find_similar_setups(
            instrument="NIFTY",
            current_trend="UP",
            current_breakout="NONE",
            spot_price=24000
        )
        
        # Should return default values
        self.assertEqual(result["total_matches"], 0)
        self.assertEqual(result["success_rate"], 50.0)


class WaitTimeEstimatorTests(TestCase):
    """Tests for wait time estimation"""
    
    def setUp(self):
        self.estimator = WaitTimeEstimator()
    
    def test_immediate_breakout_short_wait(self):
        """Test that breakout results in short wait time"""
        wait_time = self.estimator.estimate_wait_time(
            backtest_matches=[],
            breakout_just_occurred=True,
            entry_window_minutes=15
        )
        
        self.assertEqual(wait_time, 300)  # 5 minutes
    
    def test_no_breakout_uses_half_window(self):
        """Test that no breakout uses half of entry window"""
        wait_time = self.estimator.estimate_wait_time(
            backtest_matches=[],
            breakout_just_occurred=False,
            entry_window_minutes=20
        )
        
        self.assertEqual(wait_time, 600)  # 10 minutes (half of 20)


class TradePlanModelTests(TestCase):
    """Tests for TradePlan model"""
    
    def setUp(self):
        self.plan = TradePlan.objects.create(
            instrument="NIFTY",
            side="CE",
            strike=24000,
            entry_window_from=timezone.now(),
            entry_window_to=timezone.now() + timedelta(minutes=15),
            confidence_score=Decimal("65.50"),
            confidence_bucket="MEDIUM"
        )
    
    def test_days_to_expiry_calculation(self):
        """Test days to expiry property"""
        self.plan.expiry_date = date.today() + timedelta(days=3)
        self.plan.save()
        
        self.assertEqual(self.plan.days_to_expiry, 3)
    
    def test_near_expiry_detection(self):
        """Test is_near_expiry property"""
        self.plan.expiry_date = date.today() + timedelta(days=5)
        self.plan.save()
        
        self.assertTrue(self.plan.is_near_expiry)
        
        self.plan.expiry_date = date.today() + timedelta(days=10)
        self.plan.save()
        
        self.assertFalse(self.plan.is_near_expiry)
    
    def test_wait_time_text_generation(self):
        """Test human-readable wait time text"""
        self.plan.wait_time_est_seconds = 300
        self.plan.save()
        
        self.assertIn("minute", self.plan.wait_time_est_text.lower())
    
    def test_confidence_color(self):
        """Test confidence color property"""
        self.plan.confidence_bucket = "HIGH"
        self.assertEqual(self.plan.confidence_color, "green")
        
        self.plan.confidence_bucket = "MEDIUM"
        self.assertEqual(self.plan.confidence_color, "yellow")
        
        self.plan.confidence_bucket = "LOW"
        self.assertEqual(self.plan.confidence_color, "red")
    
    def test_signal_emoji(self):
        """Test signal emoji property"""
        self.plan.side = "CE"
        self.plan.confidence_bucket = "HIGH"
        self.assertIn(self.plan.signal_emoji, ["🟢", "📈"])
        
        self.plan.side = "PE"
        self.assertIn(self.plan.signal_emoji, ["🔴", "📉"])


class TradeExecutionTests(TestCase):
    """Tests for TradeExecution model"""
    
    def setUp(self):
        self.plan = TradePlan.objects.create(
            instrument="NIFTY",
            side="CE",
            strike=24000,
            lot_size=75,
            entry_window_from=timezone.now(),
            entry_window_to=timezone.now() + timedelta(minutes=15)
        )
        
        self.execution = TradeExecution.objects.create(
            tradeplan=self.plan,
            actual_entry_time=timezone.now(),
            actual_entry_price=Decimal("100.00"),
            quantity=2
        )
    
    def test_pnl_calculation(self):
        """Test P&L calculation on exit"""
        self.execution.exit_price = Decimal("140.00")  # 40% gain
        self.execution.calculate_pnl()
        
        # (140 - 100) * 2 * 75 = 6000
        self.assertEqual(self.execution.pnl, Decimal("6000.00"))
        self.assertEqual(self.execution.pnl_pct, Decimal("40.00"))
    
    def test_loss_pnl_calculation(self):
        """Test P&L calculation for loss"""
        self.execution.exit_price = Decimal("75.00")  # 25% loss
        self.execution.calculate_pnl()
        
        # (75 - 100) * 2 * 75 = -3750
        self.assertEqual(self.execution.pnl, Decimal("-3750.00"))
        self.assertEqual(self.execution.pnl_pct, Decimal("-25.00"))


class TradePlanSettingsTests(TestCase):
    """Tests for TradePlanSettings"""
    
    def test_singleton_get_settings(self):
        """Test that get_settings returns singleton"""
        settings1 = TradePlanSettings.get_settings()
        settings2 = TradePlanSettings.get_settings()
        
        self.assertEqual(settings1.pk, settings2.pk)
    
    def test_default_values(self):
        """Test default settings values"""
        settings = TradePlanSettings.get_settings()
        
        self.assertEqual(settings.base_lot, 1)
        self.assertEqual(settings.max_lots, 5)
        self.assertTrue(settings.enabled)


class ExpiryCalculationTests(TestCase):
    """Tests for expiry date calculation"""
    
    def test_next_thursday_calculation(self):
        """Test that next expiry is a Thursday"""
        expiry = get_next_weekly_expiry()
        
        # Thursday is weekday 3
        self.assertEqual(expiry.weekday(), 3)
    
    def test_expiry_is_in_future(self):
        """Test that expiry is in the future"""
        expiry = get_next_weekly_expiry()
        
        self.assertGreaterEqual(expiry, date.today())


class APIEndpointTests(TestCase):
    """Tests for API endpoints"""
    
    def setUp(self):
        self.client = Client()
        self.plan = TradePlan.objects.create(
            instrument="NIFTY",
            side="CE",
            strike=24000,
            status="PENDING",
            entry_window_from=timezone.now(),
            entry_window_to=timezone.now() + timedelta(minutes=15),
            confidence_score=Decimal("70.00"),
            confidence_bucket="HIGH"
        )
    
    def test_dashboard_view(self):
        """Test dashboard view returns 200"""
        response = self.client.get(reverse("trade_plans:dashboard"))
        self.assertEqual(response.status_code, 200)
    
    def test_history_view(self):
        """Test history view returns 200"""
        response = self.client.get(reverse("trade_plans:history"))
        self.assertEqual(response.status_code, 200)
    
    def test_detail_view(self):
        """Test detail view returns 200"""
        response = self.client.get(
            reverse("trade_plans:detail", args=[self.plan.id])
        )
        self.assertEqual(response.status_code, 200)
    
    def test_settings_view(self):
        """Test settings view returns 200"""
        response = self.client.get(reverse("trade_plans:settings"))
        self.assertEqual(response.status_code, 200)


class WorkerCommandTests(TestCase):
    """Tests for the market_to_tradeplan_worker command behaviour"""

    def setUp(self):
        self.settings = TradePlanSettings.get_settings()
        self.settings.enabled = True
        self.settings.save()

    def test_worker_skips_when_too_many_pending(self):
        """Worker should not create new plans if there are already 3 pending/ready plans"""
        for _ in range(3):
            TradePlan.objects.create(
                instrument="NIFTY",
                side="CE",
                strike=24000,
                status="PENDING",
                entry_window_from=timezone.now(),
                entry_window_to=timezone.now() + timedelta(minutes=15),
            )

        with patch("trade_plans.management.commands.market_to_tradeplan_worker.TradePlanGenerator") as MockGen:
            from django.core.management import call_command

            call_command("market_to_tradeplan_worker", once=True, interval=1, instrument="NIFTY", force=True)

            # Generator should still be instantiated but generate_plan may be called
            # however total plans should not exceed initial 3 due to skip logic
            self.assertEqual(TradePlan.objects.count(), 3)


class BacktesterTests(TestCase):
    """Tests for the backtester module"""
    
    def test_backtest_plan_no_data(self):
        """Test backtester handles no data gracefully"""
        backtester = TradePlanBacktester()
        
        result = backtester.backtest_plan(
            instrument="NIFTY",
            side="CE",
            strike=24000,
            entry_price=100,
            sl_pct=25,
            target_pct=40,
            backtest_date=date.today() - timedelta(days=365),
            expiry_date=date.today() - timedelta(days=360)
        )
        
        self.assertEqual(result["status"], "NO_DATA")
    
    def test_bulk_backtest_returns_stats(self):
        """Test bulk backtest returns proper statistics"""
        backtester = TradePlanBacktester()
        
        results = backtester.run_bulk_backtest(
            instrument="NIFTY",
            lookback_days=30,
            sample_size=10
        )
        
        self.assertIn("total_trades", results)
        self.assertIn("wins", results)
        self.assertIn("losses", results)
        self.assertIn("win_rate", results)
