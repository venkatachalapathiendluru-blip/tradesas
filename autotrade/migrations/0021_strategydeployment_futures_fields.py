"""
Migration 0021: Add futures strategy fields to StrategyDeployment.

New fields (all additive, nullable/defaulted — fully backward-compatible):
  strategy_plugin    — BaseStrategy plugin name, e.g. "orb", "vwap_cross"
  futures_instrument — which futures contract, e.g. "NIFTY_FUT"
  futures_lots       — lot count for futures execution
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("autotrade", "0020_add_trade_note_journal"),
    ]

    operations = [
        migrations.AddField(
            model_name="strategydeployment",
            name="strategy_plugin",
            field=models.CharField(
                blank=True,
                default="",
                help_text="BaseStrategy plugin name (e.g. 'orb', 'vwap_cross', 'wyckoff'). "
                          "Used when strategy_type is FUTURES_L, FUTURES_S, or CUSTOM.",
                max_length=64,
            ),
        ),
        migrations.AddField(
            model_name="strategydeployment",
            name="futures_instrument",
            field=models.CharField(
                blank=True,
                default="NIFTY_FUT",
                help_text="Futures instrument key (e.g. 'NIFTY_FUT', 'BANKNIFTY_FUT').",
                max_length=32,
            ),
        ),
        migrations.AddField(
            model_name="strategydeployment",
            name="futures_lots",
            field=models.IntegerField(
                default=1,
                help_text="Number of lots for futures strategy execution.",
            ),
        ),
    ]
