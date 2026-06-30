# Generated migration for Option Buyer Safety System

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("marketdata", "0007_candlestickpattern"),
    ]

    operations = [
        # ATR Indicator
        migrations.CreateModel(
            name="ATRIndicator",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "index",
                    models.CharField(
                        choices=[
                            ("NIFTY", "Nifty 50"),
                            ("SENSEX", "Sensex 30"),
                            ("BANKNIFTY", "Bank Nifty"),
                        ],
                        default="NIFTY",
                        max_length=20,
                    ),
                ),
                ("date", models.DateField()),
                (
                    "interval",
                    models.CharField(
                        choices=[
                            ("1d", "Daily"),
                            ("5m", "5 Minute"),
                            ("1h", "Hourly"),
                            ("30m", "30 Minute"),
                        ],
                        default="1d",
                        max_length=10,
                    ),
                ),
                (
                    "atr_value",
                    models.DecimalField(
                        decimal_places=2, help_text="Current ATR value", max_digits=10
                    ),
                ),
                (
                    "atr_14",
                    models.DecimalField(
                        decimal_places=2, help_text="14-period ATR", max_digits=10
                    ),
                ),
                (
                    "atr_average",
                    models.DecimalField(
                        decimal_places=2, help_text="30-day average ATR", max_digits=10
                    ),
                ),
                (
                    "atr_percentage",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="ATR as % of current price",
                        max_digits=5,
                    ),
                ),
                (
                    "vs_average",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="Current ATR vs 30-day average (%)",
                        max_digits=5,
                    ),
                ),
                (
                    "current_day_movement",
                    models.DecimalField(
                        decimal_places=2, help_text="Points moved today", max_digits=10
                    ),
                ),
                (
                    "movement_vs_atr",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="Today's movement as % of ATR",
                        max_digits=5,
                    ),
                ),
                (
                    "volatility_state",
                    models.CharField(
                        choices=[
                            ("LOW", "Low Volatility"),
                            ("NORMAL", "Normal Volatility"),
                            ("HIGH", "High Volatility"),
                            ("EXTREME", "Extreme Volatility"),
                        ],
                        default="NORMAL",
                        max_length=20,
                    ),
                ),
                (
                    "safe_for_buying",
                    models.BooleanField(
                        default=False, help_text="Is ATR good for option buying?"
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["-date", "index"],
                "unique_together": {("index", "date", "interval")},
            },
        ),
        # VIX Indicator
        migrations.CreateModel(
            name="VIXIndicator",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("date", models.DateField(unique=True)),
                (
                    "vix_value",
                    models.DecimalField(
                        decimal_places=2, help_text="Current VIX value", max_digits=6
                    ),
                ),
                (
                    "vix_change",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="Change from previous day",
                        max_digits=6,
                    ),
                ),
                (
                    "vix_change_percent",
                    models.DecimalField(
                        decimal_places=2, help_text="% change", max_digits=5
                    ),
                ),
                (
                    "vix_5day_avg",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=6, null=True
                    ),
                ),
                (
                    "vix_20day_avg",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=6, null=True
                    ),
                ),
                (
                    "vix_52week_high",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=6, null=True
                    ),
                ),
                (
                    "vix_52week_low",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=6, null=True
                    ),
                ),
                (
                    "vix_percentile",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="VIX percentile rank (0-100)",
                        max_digits=5,
                    ),
                ),
                (
                    "trend",
                    models.CharField(
                        choices=[
                            ("RISING", "Rising"),
                            ("FALLING", "Falling"),
                            ("STABLE", "Stable"),
                        ],
                        default="STABLE",
                        max_length=20,
                    ),
                ),
                (
                    "trend_strength",
                    models.IntegerField(
                        default=0, help_text="Positive = rising, Negative = falling"
                    ),
                ),
                (
                    "vix_state",
                    models.CharField(
                        choices=[
                            ("LOW", "Low VIX (<15)"),
                            ("MEDIUM", "Medium VIX (15-20)"),
                            ("HIGH", "High VIX (20-30)"),
                            ("EXTREME", "Extreme VIX (>30)"),
                        ],
                        default="MEDIUM",
                        max_length=20,
                    ),
                ),
                (
                    "safe_for_buying",
                    models.BooleanField(
                        default=False,
                        help_text="Is VIX condition good for option buying?",
                    ),
                ),
                (
                    "alert_message",
                    models.TextField(
                        blank=True, help_text="Warning message for traders", null=True
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["-date"],
            },
        ),
        # Open Interest Data
        migrations.CreateModel(
            name="OpenInterestData",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "index",
                    models.CharField(
                        choices=[
                            ("NIFTY", "Nifty 50"),
                            ("SENSEX", "Sensex 30"),
                            ("BANKNIFTY", "Bank Nifty"),
                        ],
                        default="NIFTY",
                        max_length=20,
                    ),
                ),
                ("date", models.DateField()),
                ("timestamp", models.DateTimeField()),
                (
                    "expiry_date",
                    models.DateField(help_text="Option expiry being tracked"),
                ),
                ("spot_price", models.DecimalField(decimal_places=2, max_digits=10)),
                ("atm_strike", models.IntegerField()),
                (
                    "call_oi_total",
                    models.BigIntegerField(help_text="Total Call Open Interest"),
                ),
                (
                    "call_oi_change",
                    models.BigIntegerField(help_text="Change in Call OI"),
                ),
                (
                    "call_oi_change_percent",
                    models.DecimalField(decimal_places=2, max_digits=6),
                ),
                (
                    "put_oi_total",
                    models.BigIntegerField(help_text="Total Put Open Interest"),
                ),
                ("put_oi_change", models.BigIntegerField(help_text="Change in Put OI")),
                (
                    "put_oi_change_percent",
                    models.DecimalField(decimal_places=2, max_digits=6),
                ),
                (
                    "pcr_oi",
                    models.DecimalField(
                        decimal_places=3, help_text="Put OI / Call OI", max_digits=5
                    ),
                ),
                (
                    "pcr_volume",
                    models.DecimalField(
                        blank=True,
                        decimal_places=3,
                        help_text="Put Volume / Call Volume",
                        max_digits=5,
                        null=True,
                    ),
                ),
                ("call_volume_total", models.BigIntegerField(blank=True, null=True)),
                ("call_volume_change", models.BigIntegerField(blank=True, null=True)),
                ("put_volume_total", models.BigIntegerField(blank=True, null=True)),
                ("put_volume_change", models.BigIntegerField(blank=True, null=True)),
                ("max_pain_strike", models.IntegerField(blank=True, null=True)),
                (
                    "oi_interpretation",
                    models.CharField(
                        choices=[
                            ("CALL_BUILDUP", "Call Long Buildup"),
                            ("CALL_UNWINDING", "Call Long Unwinding"),
                            ("CALL_SHORT_BUILDUP", "Call Short Buildup"),
                            ("CALL_SHORT_COVERING", "Call Short Covering"),
                            ("PUT_BUILDUP", "Put Long Buildup"),
                            ("PUT_UNWINDING", "Put Long Unwinding"),
                            ("PUT_SHORT_BUILDUP", "Put Short Buildup"),
                            ("PUT_SHORT_COVERING", "Put Short Covering"),
                            ("NEUTRAL", "Neutral"),
                        ],
                        default="NEUTRAL",
                        max_length=50,
                    ),
                ),
                (
                    "sentiment",
                    models.CharField(
                        choices=[
                            ("BULLISH", "Bullish"),
                            ("BEARISH", "Bearish"),
                            ("NEUTRAL", "Neutral"),
                        ],
                        default="NEUTRAL",
                        max_length=20,
                    ),
                ),
                ("safe_for_call_buying", models.BooleanField(default=False)),
                ("safe_for_put_buying", models.BooleanField(default=False)),
                ("notes", models.TextField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-timestamp"],
                "unique_together": {("index", "timestamp", "expiry_date")},
            },
        ),
        # Implied Volatility Data
        migrations.CreateModel(
            name="ImpliedVolatilityData",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "index",
                    models.CharField(
                        choices=[
                            ("NIFTY", "Nifty 50"),
                            ("SENSEX", "Sensex 30"),
                            ("BANKNIFTY", "Bank Nifty"),
                        ],
                        default="NIFTY",
                        max_length=20,
                    ),
                ),
                ("date", models.DateField()),
                ("timestamp", models.DateTimeField()),
                ("expiry_date", models.DateField()),
                ("spot_price", models.DecimalField(decimal_places=2, max_digits=10)),
                ("atm_strike", models.IntegerField()),
                (
                    "call_iv",
                    models.DecimalField(
                        decimal_places=2, help_text="ATM Call IV", max_digits=6
                    ),
                ),
                (
                    "call_iv_change",
                    models.DecimalField(
                        decimal_places=2, help_text="IV change", max_digits=6
                    ),
                ),
                (
                    "call_iv_percentile",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="IV percentile (0-100)",
                        max_digits=5,
                    ),
                ),
                (
                    "put_iv",
                    models.DecimalField(
                        decimal_places=2, help_text="ATM Put IV", max_digits=6
                    ),
                ),
                (
                    "put_iv_change",
                    models.DecimalField(
                        decimal_places=2, help_text="IV change", max_digits=6
                    ),
                ),
                (
                    "put_iv_percentile",
                    models.DecimalField(
                        decimal_places=2,
                        help_text="IV percentile (0-100)",
                        max_digits=5,
                    ),
                ),
                ("avg_atm_iv", models.DecimalField(decimal_places=2, max_digits=6)),
                (
                    "avg_atm_iv_change",
                    models.DecimalField(decimal_places=2, max_digits=6),
                ),
                (
                    "iv_rank",
                    models.DecimalField(
                        decimal_places=2, help_text="IV Rank (0-100)", max_digits=5
                    ),
                ),
                (
                    "iv_52week_high",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=6, null=True
                    ),
                ),
                (
                    "iv_52week_low",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=6, null=True
                    ),
                ),
                (
                    "iv_state",
                    models.CharField(
                        choices=[
                            ("EXTREMELY_LOW", "Extremely Low IV"),
                            ("LOW", "Low IV"),
                            ("NORMAL", "Normal IV"),
                            ("HIGH", "High IV"),
                            ("EXTREMELY_HIGH", "Extremely High IV"),
                        ],
                        default="NORMAL",
                        max_length=20,
                    ),
                ),
                (
                    "iv_trend",
                    models.CharField(
                        choices=[
                            ("RISING", "Rising"),
                            ("FALLING", "Falling"),
                            ("STABLE", "Stable"),
                        ],
                        default="STABLE",
                        max_length=20,
                    ),
                ),
                (
                    "iv_crush_detected",
                    models.BooleanField(
                        default=False, help_text="Has IV crush occurred?"
                    ),
                ),
                (
                    "iv_crush_severity",
                    models.CharField(
                        choices=[
                            ("NONE", "No Crush"),
                            ("MILD", "Mild Crush"),
                            ("MODERATE", "Moderate Crush"),
                            ("SEVERE", "Severe Crush"),
                        ],
                        default="NONE",
                        max_length=20,
                    ),
                ),
                (
                    "safe_for_buying",
                    models.BooleanField(
                        default=False, help_text="Is IV favorable for option buying?"
                    ),
                ),
                ("alert_message", models.TextField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-timestamp"],
                "unique_together": {("index", "timestamp", "expiry_date")},
            },
        ),
        # Market Structure
        migrations.CreateModel(
            name="MarketStructure",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "index",
                    models.CharField(
                        choices=[
                            ("NIFTY", "Nifty 50"),
                            ("SENSEX", "Sensex 30"),
                            ("BANKNIFTY", "Bank Nifty"),
                        ],
                        default="NIFTY",
                        max_length=20,
                    ),
                ),
                ("date", models.DateField()),
                (
                    "interval",
                    models.CharField(
                        choices=[
                            ("5m", "5 Minute"),
                            ("15m", "15 Minute"),
                            ("30m", "30 Minute"),
                            ("1h", "Hourly"),
                            ("1d", "Daily"),
                        ],
                        default="5m",
                        max_length=10,
                    ),
                ),
                ("current_price", models.DecimalField(decimal_places=2, max_digits=10)),
                (
                    "last_higher_high",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "last_higher_low",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "last_lower_high",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "last_lower_low",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "structure_type",
                    models.CharField(
                        choices=[
                            ("UPTREND", "Uptrend (HH + HL)"),
                            ("DOWNTREND", "Downtrend (LH + LL)"),
                            ("CONSOLIDATION", "Consolidation"),
                            ("RANGE_BOUND", "Range Bound"),
                            ("BREAKOUT_UP", "Breakout (Upside)"),
                            ("BREAKDOWN", "Breakdown (Downside)"),
                            ("REVERSAL_UP", "Reversal (Bullish)"),
                            ("REVERSAL_DOWN", "Reversal (Bearish)"),
                            ("NEUTRAL", "Neutral"),
                        ],
                        default="NEUTRAL",
                        max_length=30,
                    ),
                ),
                (
                    "trend_strength",
                    models.IntegerField(
                        default=0, help_text="0-100, higher = stronger trend"
                    ),
                ),
                (
                    "nearest_support",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "nearest_resistance",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "breakout_level",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                ("breakout_confirmed", models.BooleanField(default=False)),
                (
                    "breakout_direction",
                    models.CharField(
                        choices=[
                            ("UP", "Upside"),
                            ("DOWN", "Downside"),
                            ("NONE", "No Breakout"),
                        ],
                        default="NONE",
                        max_length=10,
                    ),
                ),
                (
                    "consolidation_upper",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "consolidation_lower",
                    models.DecimalField(
                        blank=True, decimal_places=2, max_digits=10, null=True
                    ),
                ),
                (
                    "consolidation_duration",
                    models.IntegerField(
                        default=0, help_text="Number of candles in consolidation"
                    ),
                ),
                ("volume_spike", models.BooleanField(default=False)),
                (
                    "volume_vs_average",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text="Current volume vs 20-period average",
                        max_digits=5,
                        null=True,
                    ),
                ),
                ("safe_for_call_buying", models.BooleanField(default=False)),
                ("safe_for_put_buying", models.BooleanField(default=False)),
                (
                    "avoid_trading",
                    models.BooleanField(
                        default=False, help_text="Range-bound, avoid options"
                    ),
                ),
                ("structure_notes", models.TextField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["-date", "index"],
                "unique_together": {("index", "date", "interval")},
            },
        ),
        # Option Buyer Safety Score
        migrations.CreateModel(
            name="OptionBuyerSafetyScore",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "index",
                    models.CharField(
                        choices=[
                            ("NIFTY", "Nifty 50"),
                            ("SENSEX", "Sensex 30"),
                            ("BANKNIFTY", "Bank Nifty"),
                        ],
                        default="NIFTY",
                        max_length=20,
                    ),
                ),
                ("timestamp", models.DateTimeField()),
                ("date", models.DateField()),
                ("atr_score", models.IntegerField(default=0)),
                ("vix_score", models.IntegerField(default=0)),
                ("oi_score", models.IntegerField(default=0)),
                ("iv_score", models.IntegerField(default=0)),
                ("structure_score", models.IntegerField(default=0)),
                (
                    "overall_score",
                    models.IntegerField(default=0, help_text="Final safety score"),
                ),
                (
                    "verdict",
                    models.CharField(
                        choices=[
                            ("SAFE_CALL", "SAFE TO BUY CALLS"),
                            ("SAFE_PUT", "SAFE TO BUY PUTS"),
                            ("UNSAFE_RANGEBOUND", "UNSAFE - RANGE-BOUND DAY"),
                            ("UNSAFE_LOW_VOL", "UNSAFE - LOW VOLATILITY"),
                            ("UNSAFE_LOW_ATR", "UNSAFE - LOW ATR"),
                            ("UNSAFE_OI_CONFLICT", "UNSAFE - CONTRADICTING OI SIGNALS"),
                            ("UNSAFE_IV_CRUSH", "UNSAFE - IV CRUSH DETECTED"),
                            ("UNSAFE_VIX_FALLING", "UNSAFE - VIX COLLAPSING"),
                            ("NEUTRAL", "NEUTRAL - WAIT & WATCH"),
                        ],
                        default="NEUTRAL",
                        max_length=50,
                    ),
                ),
                (
                    "risk_level",
                    models.CharField(
                        choices=[
                            ("LOW", "Low Risk"),
                            ("MEDIUM", "Medium Risk"),
                            ("HIGH", "High Risk"),
                            ("EXTREME", "Extreme Risk"),
                        ],
                        default="MEDIUM",
                        max_length=20,
                    ),
                ),
                (
                    "suggested_side",
                    models.CharField(
                        choices=[
                            ("CALL", "Buy Call Options"),
                            ("PUT", "Buy Put Options"),
                            ("BOTH", "Both Sides Risky"),
                            ("NONE", "Stay Out"),
                        ],
                        default="NONE",
                        max_length=20,
                    ),
                ),
                (
                    "reasoning",
                    models.TextField(help_text="Detailed explanation of the score"),
                ),
                (
                    "positive_factors",
                    models.JSONField(
                        default=list, help_text="List of positive signals"
                    ),
                ),
                (
                    "negative_factors",
                    models.JSONField(
                        default=list, help_text="List of negative signals"
                    ),
                ),
                (
                    "confidence_level",
                    models.IntegerField(default=50, help_text="0-100"),
                ),
                (
                    "atr_data",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to="marketdata.atrindicator",
                    ),
                ),
                (
                    "vix_data",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to="marketdata.vixindicator",
                    ),
                ),
                (
                    "oi_data",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to="marketdata.openinterestdata",
                    ),
                ),
                (
                    "iv_data",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to="marketdata.impliedvolatilitydata",
                    ),
                ),
                (
                    "structure_data",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to="marketdata.marketstructure",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-timestamp"],
                "unique_together": {("index", "timestamp")},
            },
        ),
        # Add indexes
        migrations.AddIndex(
            model_name="atrindicator",
            index=models.Index(
                fields=["index", "date"], name="marketdata_atr_idx_date_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="atrindicator",
            index=models.Index(
                fields=["volatility_state"], name="marketdata_atr_vol_state_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="vixindicator",
            index=models.Index(fields=["date"], name="marketdata_vix_date_idx"),
        ),
        migrations.AddIndex(
            model_name="vixindicator",
            index=models.Index(fields=["vix_state"], name="marketdata_vix_state_idx"),
        ),
        migrations.AddIndex(
            model_name="openinterestdata",
            index=models.Index(
                fields=["index", "date"], name="marketdata_oi_idx_date_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="openinterestdata",
            index=models.Index(
                fields=["timestamp"], name="marketdata_oi_timestamp_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="impliedvolatilitydata",
            index=models.Index(
                fields=["index", "date"], name="marketdata_iv_idx_date_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="impliedvolatilitydata",
            index=models.Index(
                fields=["timestamp"], name="marketdata_iv_timestamp_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="impliedvolatilitydata",
            index=models.Index(fields=["iv_state"], name="marketdata_iv_state_idx"),
        ),
        migrations.AddIndex(
            model_name="marketstructure",
            index=models.Index(
                fields=["index", "date"], name="marketdata_struct_idx_date_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="marketstructure",
            index=models.Index(
                fields=["structure_type"], name="marketdata_struct_type_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="optionbuyersafetyscore",
            index=models.Index(
                fields=["index", "date"], name="marketdata_safety_idx_date_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="optionbuyersafetyscore",
            index=models.Index(
                fields=["timestamp"], name="marketdata_safety_timestamp_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="optionbuyersafetyscore",
            index=models.Index(
                fields=["verdict"], name="marketdata_safety_verdict_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="optionbuyersafetyscore",
            index=models.Index(
                fields=["overall_score"], name="marketdata_safety_score_idx"
            ),
        ),
    ]
