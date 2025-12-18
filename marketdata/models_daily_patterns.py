# marketdata/models_daily_patterns.py
"""
Daily Market Pattern Model
Stores daily market movement patterns and their outcomes
"""

from django.db import models


class DailyMarketPattern(models.Model):
    """
    Daily market movement pattern analysis
    Categorizes each day's market behavior and tracks outcomes
    """
    
    PATTERN_CHOICES = [
        ('STRONG_UPTREND', 'Strong Uptrend'),
        ('MODERATE_UPTREND', 'Moderate Uptrend'),
        ('STRONG_DOWNTREND', 'Strong Downtrend'),
        ('MODERATE_DOWNTREND', 'Moderate Downtrend'),
        ('TIGHT_CONSOLIDATION', 'Tight Consolidation'),
        ('WIDE_CONSOLIDATION', 'Wide Consolidation'),
        ('BULLISH_REVERSAL', 'Bullish Reversal'),
        ('BEARISH_REVERSAL', 'Bearish Reversal'),
        ('BREAKOUT_UP', 'Breakout Up'),
        ('BREAKOUT_DOWN', 'Breakout Down'),
        ('CONSOLIDATION', 'Consolidation'),
    ]
    
    TREND_CHOICES = [
        ('BULLISH', 'Bullish'),
        ('BEARISH', 'Bearish'),
        ('NEUTRAL', 'Neutral'),
    ]
    
    VOLATILITY_CHOICES = [
        ('LOW', 'Low'),
        ('MEDIUM', 'Medium'),
        ('HIGH', 'High'),
    ]
    
    RESULT_CHOICES = [
        ('UP', 'Up'),
        ('DOWN', 'Down'),
        ('FLAT', 'Flat'),
        ('PENDING', 'Pending'),
    ]
    
    # Basic Info
    date = models.DateField(db_index=True)
    instrument = models.CharField(max_length=20, default='NIFTY', db_index=True)
    
    # Pattern Classification
    pattern_type = models.CharField(max_length=30, choices=PATTERN_CHOICES, db_index=True)
    trend = models.CharField(max_length=10, choices=TREND_CHOICES)
    volatility = models.CharField(max_length=10, choices=VOLATILITY_CHOICES)
    strength = models.FloatField(help_text="Pattern strength (0-5)")
    
    # Description
    description = models.TextField(help_text="Human-readable pattern description")
    
    # Metrics
    body_pct = models.FloatField(help_text="Body percentage (close - open)")
    range_pct = models.FloatField(help_text="Range percentage (high - low)")
    
    # Next Day Outcome
    next_day_result = models.CharField(
        max_length=10,
        choices=RESULT_CHOICES,
        default='PENDING',
        help_text="What happened next day"
    )
    next_day_change_pct = models.FloatField(
        null=True,
        blank=True,
        help_text="Next day percentage change"
    )
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-date']
        unique_together = ['date', 'instrument']
        indexes = [
            models.Index(fields=['date', 'instrument']),
            models.Index(fields=['pattern_type', 'instrument']),
            models.Index(fields=['trend', 'date']),
        ]
    
    def __str__(self):
        return f"{self.date} - {self.instrument} - {self.pattern_type}"
    
    @property
    def pattern_emoji(self):
        """Visual emoji for pattern type"""
        emoji_map = {
            'STRONG_UPTREND': '🚀',
            'MODERATE_UPTREND': '📈',
            'STRONG_DOWNTREND': '💥',
            'MODERATE_DOWNTREND': '📉',
            'TIGHT_CONSOLIDATION': '😴',
            'WIDE_CONSOLIDATION': '🎢',
            'BULLISH_REVERSAL': '🔄📈',
            'BEARISH_REVERSAL': '🔄📉',
            'BREAKOUT_UP': '⬆️💪',
            'BREAKOUT_DOWN': '⬇️💔',
            'CONSOLIDATION': '➡️',
        }
        return emoji_map.get(self.pattern_type, '📊')
    
    @property
    def trend_color(self):
        """CSS color for trend"""
        return {
            'BULLISH': 'green',
            'BEARISH': 'red',
            'NEUTRAL': 'gray',
        }.get(self.trend, 'gray')
    
    @property
    def volatility_color(self):
        """CSS color for volatility"""
        return {
            'HIGH': 'red',
            'MEDIUM': 'yellow',
            'LOW': 'green',
        }.get(self.volatility, 'gray')
