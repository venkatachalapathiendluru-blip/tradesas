# trade_plans/tests_pattern_insights.py
"""
Tests for Pattern Insights module
"""

from datetime import date, timedelta, datetime
from decimal import Decimal

from django.test import TestCase, Client
from django.urls import reverse

from marketdata.models import MarketRecord, CandlestickPattern
from .pattern_insights_api import compute_pattern_statistics, get_pattern_emoji


class PatternInsightsAPITestCase(TestCase):
    """Test Pattern Insights API endpoint"""
    
    def setUp(self):
        """Create test data"""
        self.client = Client()
        
        # Create market records for last 10 days
        today = date.today()
        for i in range(10):
            test_date = today - timedelta(days=i)
            record = MarketRecord.objects.create(
                index="NIFTY",
                date=test_date,
                interval="15m",
                open=Decimal("24000"),
                high=Decimal("24100"),
                low=Decimal("23900"),
                close=Decimal("24050"),
                points=Decimal("50"),
            )
            
            # Create patterns for each record
            if i % 2 == 0:
                # Bullish pattern
                CandlestickPattern.objects.create(
                    record=record,
                    pattern_type="Bullish Engulfing",
                    timeframe="15m",
                    confidence=70.0,
                    reaction_direction="rise",
                    reaction_magnitude=1.5,
                    success=True,
                    trade_recommendation="TAKE",
                    notes="Strong bullish signal"
                )
            else:
                # Bearish pattern
                CandlestickPattern.objects.create(
                    record=record,
                    pattern_type="Shooting Star",
                    timeframe="15m",
                    confidence=65.0,
                    reaction_direction="fall",
                    reaction_magnitude=1.2,
                    success=True,
                    trade_recommendation="AVOID",
                    notes="Reversal signal"
                )
    
    def test_api_returns_correct_structure(self):
        """Test API returns expected JSON structure"""
        url = reverse('pattern_insights:api')
        response = self.client.get(url, {'days': 10, 'instrument': 'NIFTY'})
        
        self.assertEqual(response.status_code, 200)
        data = response.json()
        
        # Check top-level keys
        self.assertIn('days', data)
        self.assertIn('pattern_counts', data)
        self.assertIn('total_patterns', data)
        self.assertIn('date_range', data)
        self.assertIn('instrument', data)
        
        # Check days structure
        self.assertIsInstance(data['days'], list)
        if len(data['days']) > 0:
            day = data['days'][0]
            self.assertIn('date', day)
            self.assertIn('patterns', day)
            
            # Check pattern structure
            if len(day['patterns']) > 0:
                pattern = day['patterns'][0]
                self.assertIn('pattern', pattern)
                self.assertIn('timeframe', pattern)
                self.assertIn('confidence', pattern)
                self.assertIn('recommendation', pattern)
                self.assertIn('emoji', pattern)
    
    def test_api_grouping_by_date(self):
        """Test patterns are correctly grouped by date"""
        url = reverse('pattern_insights:api')
        response = self.client.get(url, {'days': 10, 'instrument': 'NIFTY'})
        
        data = response.json()
        
        # Should have patterns for multiple days
        self.assertGreater(len(data['days']), 0)

        # Days that have patterns should actually have patterns in the list
        for day in data['days']:
            if day['has_patterns']:
                self.assertGreater(len(day['patterns']), 0)
    
    def test_pattern_counts_computed_correctly(self):
        """Test pattern statistics are computed correctly"""
        url = reverse('pattern_insights:api')
        response = self.client.get(url, {'days': 10, 'instrument': 'NIFTY'})
        
        data = response.json()
        pattern_counts = data['pattern_counts']
        
        # Should have stats for both pattern types
        self.assertIn('Bullish Engulfing', pattern_counts)
        self.assertIn('Shooting Star', pattern_counts)
        
        # Check structure of stats
        for pattern_name, stats in pattern_counts.items():
            self.assertIn('count', stats)
            self.assertIn('success_rate', stats)
            self.assertIn('avg_confidence', stats)
            self.assertIn('tendency', stats)
            self.assertIn('emoji', stats)
            
            # Validate values
            self.assertGreater(stats['count'], 0)
            self.assertGreaterEqual(stats['success_rate'], 0)
            self.assertLessEqual(stats['success_rate'], 100)
    
    def test_success_rate_formula(self):
        """Test success rate is calculated correctly"""
        # Create specific test data
        today = date.today()
        record = MarketRecord.objects.create(
            index="BANKNIFTY",
            date=today,
            interval="5m",
            open=Decimal("45000"),
            high=Decimal("45100"),
            low=Decimal("44900"),
            close=Decimal("45050"),
        )
        
        # Create 10 patterns: 7 successful, 3 failed
        for i in range(10):
            CandlestickPattern.objects.create(
                record=record,
                pattern_type="Hammer",
                timeframe="5m",
                confidence=60.0,
                success=(i < 7),  # First 7 are successful
                trade_recommendation="TAKE"
            )
        
        url = reverse('pattern_insights:api')
        response = self.client.get(url, {'days': 1, 'instrument': 'BANKNIFTY'})
        
        data = response.json()
        hammer_stats = data['pattern_counts'].get('Hammer')
        
        self.assertIsNotNone(hammer_stats)
        self.assertEqual(hammer_stats['count'], 10)
        self.assertEqual(hammer_stats['success_rate'], 70.0)  # 7/10 = 70%
    
    def test_api_filters_by_instrument(self):
        """Test API correctly filters by instrument"""
        # Create BANKNIFTY data
        today = date.today()
        bn_record = MarketRecord.objects.create(
            index="BANKNIFTY",
            date=today,
            interval="15m",
            open=Decimal("45000"),
            high=Decimal("45100"),
            low=Decimal("44900"),
            close=Decimal("45050"),
        )
        CandlestickPattern.objects.create(
            record=bn_record,
            pattern_type="Doji",
            timeframe="15m",
            confidence=55.0,
            trade_recommendation="WAIT"
        )
        
        # Query for NIFTY only
        url = reverse('pattern_insights:api')
        response = self.client.get(url, {'days': 10, 'instrument': 'NIFTY'})
        data = response.json()
        
        # Should not include BANKNIFTY patterns
        self.assertNotIn('Doji', data['pattern_counts'])
        
        # Query for BANKNIFTY
        response = self.client.get(url, {'days': 10, 'instrument': 'BANKNIFTY'})
        data = response.json()
        
        # Should include Doji
        self.assertIn('Doji', data['pattern_counts'])


class PatternStatisticsTestCase(TestCase):
    """Test pattern statistics computation"""
    
    def setUp(self):
        """Create test patterns"""
        today = date.today()
        self.record = MarketRecord.objects.create(
            index="NIFTY",
            date=today,
            interval="15m",
            open=Decimal("24000"),
            high=Decimal("24100"),
            low=Decimal("23900"),
            close=Decimal("24050"),
        )
    
    def test_compute_pattern_statistics(self):
        """Test statistics computation function"""
        # Create patterns
        for i in range(5):
            CandlestickPattern.objects.create(
                record=self.record,
                pattern_type="Hammer",
                timeframe="15m",
                confidence=60.0 + i * 5,
                reaction_direction="rise" if i < 3 else "fall",
                success=(i < 4),
                trade_recommendation="TAKE"
            )
        
        patterns = CandlestickPattern.objects.all()
        stats = compute_pattern_statistics(patterns)
        
        self.assertIn('Hammer', stats)
        hammer_stats = stats['Hammer']
        
        self.assertEqual(hammer_stats['count'], 5)
        self.assertEqual(hammer_stats['success_rate'], 80.0)  # 4/5
        self.assertEqual(hammer_stats['avg_confidence'], 70.0)  # (60+65+70+75+80)/5
        self.assertEqual(hammer_stats['latest_5_rise'], 3)
        self.assertEqual(hammer_stats['latest_5_fall'], 2)
    
    def test_tendency_calculation(self):
        """Test tendency is calculated correctly"""
        # Create 5 patterns with majority rise
        for i in range(5):
            CandlestickPattern.objects.create(
                record=self.record,
                pattern_type="Morning Star",
                timeframe="15m",
                confidence=65.0,
                reaction_direction="rise" if i < 4 else "fall",
                success=True,
                trade_recommendation="TAKE"
            )
        
        patterns = CandlestickPattern.objects.all()
        stats = compute_pattern_statistics(patterns)
        
        self.assertIn('Morning Star', stats)
        self.assertIn('bullish', stats['Morning Star']['tendency'].lower())
    
    def test_get_pattern_emoji(self):
        """Test emoji mapping"""
        self.assertEqual(get_pattern_emoji('Hammer'), '🔨')
        self.assertEqual(get_pattern_emoji('Shooting Star'), '⭐')
        self.assertEqual(get_pattern_emoji('Bullish Engulfing'), '📈')
        self.assertEqual(get_pattern_emoji('Unknown Pattern'), '📊')


class PatternInsightsViewTestCase(TestCase):
    """Test Pattern Insights web view"""
    
    def setUp(self):
        """Create test data"""
        today = date.today()
        record = MarketRecord.objects.create(
            index="NIFTY",
            date=today,
            interval="15m",
            open=Decimal("24000"),
            high=Decimal("24100"),
            low=Decimal("23900"),
            close=Decimal("24050"),
        )
        
        CandlestickPattern.objects.create(
            record=record,
            pattern_type="Hammer",
            timeframe="15m",
            confidence=70.0,
            reaction_direction="rise",
            success=True,
            trade_recommendation="TAKE",
            notes="Test pattern"
        )
    
    def test_view_renders_successfully(self):
        """Test view renders without errors"""
        url = reverse('pattern_insights:index')
        response = self.client.get(url)
        
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Pattern Insights')
    
    def test_view_displays_patterns(self):
        """Test view displays pattern data"""
        url = reverse('pattern_insights:index')
        response = self.client.get(url)
        
        self.assertContains(response, 'Hammer')
        self.assertContains(response, '15m')
        self.assertContains(response, 'TAKE')
    
    def test_view_respects_days_parameter(self):
        """Test view respects days query parameter"""
        url = reverse('pattern_insights:index')
        response = self.client.get(url, {'days': 7})
        
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Last 7 days')
