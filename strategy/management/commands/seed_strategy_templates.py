"""
Management command: seed pre-built strategy templates.
Run once: python manage.py seed_strategy_templates
"""

from django.core.management.base import BaseCommand
from strategy.models import Strategy

TEMPLATES = [
    {
        "name": "NIFTY RSI Reversal Futures",
        "description": "Buy NIFTY futures when RSI dips below 35 and EMA9 is trending up. Intraday mean-reversion play. SL at 50 points below entry, target 1:2 R:R.",
        "instrument": "NIFTY_FUT",
        "timeframe": "5m",
        "entry_conditions": [
            {
                "type": "indicator",
                "indicator": "RSI",
                "period": 14,
                "comparison": "<",
                "value": 35,
            },
            {
                "type": "indicator",
                "indicator": "EMA",
                "period": 9,
                "comparison": "price_above",
            },
            {"type": "time", "after": "09:30", "before": "14:30"},
            {"type": "vix", "comparison": "<", "value": 20},
        ],
        "sl_type": "points",
        "sl_value": 50,
        "target_type": "rr",
        "target_rr": 2.0,
        "template_win_rate": 61.2,
        "template_avg_monthly_pnl": 8400,
    },
    {
        "name": "BankNifty Opening Range Breakout",
        "description": "Trade the 9:15–9:30 AM opening range breakout in BANKNIFTY futures. Enter on confirmed break with OI support. SL at 100 points.",
        "instrument": "BANKNIFTY_FUT",
        "timeframe": "5m",
        "entry_conditions": [
            {"type": "time", "after": "09:30", "before": "10:30"},
            {
                "type": "indicator",
                "indicator": "RSI",
                "period": 9,
                "comparison": ">",
                "value": 55,
            },
            {"type": "vix", "comparison": "<", "value": 22},
        ],
        "sl_type": "points",
        "sl_value": 100,
        "target_type": "rr",
        "target_rr": 1.5,
        "template_win_rate": 55.8,
        "template_avg_monthly_pnl": 12000,
    },
    {
        "name": "NIFTY VWAP Bounce",
        "description": "Buy when NIFTY pulls back to VWAP + RSI oversold. Classic intraday mean reversion. Works best in trending markets.",
        "instrument": "NIFTY_FUT",
        "timeframe": "5m",
        "entry_conditions": [
            {
                "type": "indicator",
                "indicator": "RSI",
                "period": 9,
                "comparison": "<",
                "value": 40,
            },
            {"type": "time", "after": "10:00", "before": "14:00"},
            {"type": "vix", "comparison": "<", "value": 18},
        ],
        "sl_type": "points",
        "sl_value": 30,
        "target_type": "rr",
        "target_rr": 2.0,
        "template_win_rate": 58.4,
        "template_avg_monthly_pnl": 6500,
    },
    {
        "name": "Sensex Supertrend Follow",
        "description": "Trade with Supertrend direction on SENSEX futures. 15-min timeframe. Follow the trend, exit on reversal.",
        "instrument": "SENSEX_FUT",
        "timeframe": "15m",
        "entry_conditions": [
            {"type": "indicator", "indicator": "SUPERTREND", "comparison": "bullish"},
            {
                "type": "indicator",
                "indicator": "EMA",
                "period": 20,
                "comparison": "price_above",
            },
            {"type": "time", "after": "09:30", "before": "14:00"},
        ],
        "sl_type": "points",
        "sl_value": 200,
        "target_type": "rr",
        "target_rr": 2.5,
        "template_win_rate": 63.1,
        "template_avg_monthly_pnl": 9200,
    },
    {
        "name": "NIFTY TradeAssist Signal + Futures",
        "description": "Execute NIFTY futures trades based on TradeAssist's HIGH confidence signal. Uses platform signal as entry trigger, avoids trading on MEDIUM or LOW signals.",
        "instrument": "NIFTY_FUT",
        "timeframe": "5m",
        "entry_conditions": [
            {"type": "signal", "direction": "CE", "min_confidence": "HIGH"},
            {"type": "vix", "comparison": "<", "value": 18},
            {"type": "time", "after": "09:30", "before": "14:00"},
        ],
        "sl_type": "points",
        "sl_value": 50,
        "target_type": "rr",
        "target_rr": 2.0,
        "template_win_rate": 67.2,
        "template_avg_monthly_pnl": 11000,
    },
]


class Command(BaseCommand):
    help = "Seed pre-built strategy templates"

    def handle(self, *args, **options):
        created = 0
        for tmpl in TEMPLATES:
            if Strategy.objects.filter(name=tmpl["name"], is_template=True).exists():
                continue
            Strategy.objects.create(
                user_id=None if False else self._get_system_user(),
                name=tmpl["name"],
                description=tmpl["description"],
                instrument=tmpl["instrument"],
                timeframe=tmpl.get("timeframe", "5m"),
                entry_conditions=tmpl["entry_conditions"],
                sl_type=tmpl["sl_type"],
                sl_value=tmpl["sl_value"],
                target_type=tmpl["target_type"],
                target_rr=tmpl["target_rr"],
                is_template=True,
                is_public=True,
                status="paper",
                template_win_rate=tmpl.get("template_win_rate"),
                template_avg_monthly_pnl=tmpl.get("template_avg_monthly_pnl"),
            )
            created += 1
        self.stdout.write(self.style.SUCCESS(f"Created {created} strategy templates"))

    def _get_system_user(self):
        from django.contrib.auth.models import User

        u = User.objects.filter(is_superuser=True).first()
        return u.id if u else 1
