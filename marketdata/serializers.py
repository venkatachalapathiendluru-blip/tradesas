# marketdata/serializers.py
"""
Serializers for Safety System API
"""

from rest_framework import serializers
from .models_indicators import (
    ATRIndicator,
    VIXIndicator,
    OpenInterestData,
    ImpliedVolatilityData,
    MarketStructure,
    OptionBuyerSafetyScore,
)


class ATRIndicatorSerializer(serializers.ModelSerializer):
    class Meta:
        model = ATRIndicator
        fields = [
            "id",
            "index",
            "date",
            "interval",
            "atr_value",
            "atr_14",
            "atr_average",
            "atr_percentage",
            "vs_average",
            "current_day_movement",
            "movement_vs_atr",
            "volatility_state",
            "safe_for_buying",
            "created_at",
            "updated_at",
        ]


class VIXIndicatorSerializer(serializers.ModelSerializer):
    class Meta:
        model = VIXIndicator
        fields = [
            "id",
            "date",
            "vix_value",
            "vix_change",
            "vix_change_percent",
            "vix_5day_avg",
            "vix_20day_avg",
            "vix_52week_high",
            "vix_52week_low",
            "vix_percentile",
            "trend",
            "trend_strength",
            "vix_state",
            "safe_for_buying",
            "alert_message",
            "created_at",
            "updated_at",
        ]


class OpenInterestDataSerializer(serializers.ModelSerializer):
    class Meta:
        model = OpenInterestData
        fields = [
            "id",
            "index",
            "date",
            "timestamp",
            "expiry_date",
            "spot_price",
            "atm_strike",
            "call_oi_total",
            "call_oi_change",
            "call_oi_change_percent",
            "put_oi_total",
            "put_oi_change",
            "put_oi_change_percent",
            "pcr_oi",
            "pcr_volume",
            "call_volume_total",
            "call_volume_change",
            "put_volume_total",
            "put_volume_change",
            "max_pain_strike",
            "oi_interpretation",
            "sentiment",
            "safe_for_call_buying",
            "safe_for_put_buying",
            "notes",
            "created_at",
        ]


class ImpliedVolatilityDataSerializer(serializers.ModelSerializer):
    class Meta:
        model = ImpliedVolatilityData
        fields = [
            "id",
            "index",
            "date",
            "timestamp",
            "expiry_date",
            "spot_price",
            "atm_strike",
            "call_iv",
            "call_iv_change",
            "call_iv_percentile",
            "put_iv",
            "put_iv_change",
            "put_iv_percentile",
            "avg_atm_iv",
            "avg_atm_iv_change",
            "iv_rank",
            "iv_52week_high",
            "iv_52week_low",
            "iv_state",
            "iv_trend",
            "iv_crush_detected",
            "iv_crush_severity",
            "safe_for_buying",
            "alert_message",
            "created_at",
        ]


class MarketStructureSerializer(serializers.ModelSerializer):
    class Meta:
        model = MarketStructure
        fields = [
            "id",
            "index",
            "date",
            "interval",
            "current_price",
            "last_higher_high",
            "last_higher_low",
            "last_lower_high",
            "last_lower_low",
            "structure_type",
            "trend_strength",
            "nearest_support",
            "nearest_resistance",
            "breakout_level",
            "breakout_confirmed",
            "breakout_direction",
            "consolidation_upper",
            "consolidation_lower",
            "consolidation_duration",
            "volume_spike",
            "volume_vs_average",
            "safe_for_call_buying",
            "safe_for_put_buying",
            "avoid_trading",
            "structure_notes",
            "created_at",
            "updated_at",
        ]


class OptionBuyerSafetyScoreSerializer(serializers.ModelSerializer):
    # Nested serializers for detailed view
    atr_data_detail = ATRIndicatorSerializer(source="atr_data", read_only=True)
    vix_data_detail = VIXIndicatorSerializer(source="vix_data", read_only=True)
    oi_data_detail = OpenInterestDataSerializer(source="oi_data", read_only=True)
    iv_data_detail = ImpliedVolatilityDataSerializer(source="iv_data", read_only=True)
    structure_data_detail = MarketStructureSerializer(
        source="structure_data", read_only=True
    )

    class Meta:
        model = OptionBuyerSafetyScore
        fields = [
            "id",
            "index",
            "timestamp",
            "date",
            "atr_score",
            "vix_score",
            "oi_score",
            "iv_score",
            "structure_score",
            "overall_score",
            "verdict",
            "risk_level",
            "suggested_side",
            "reasoning",
            "positive_factors",
            "negative_factors",
            "confidence_level",
            "atr_data",
            "vix_data",
            "oi_data",
            "iv_data",
            "structure_data",
            "atr_data_detail",
            "vix_data_detail",
            "oi_data_detail",
            "iv_data_detail",
            "structure_data_detail",
            "created_at",
        ]


class SafetyScoreSummarySerializer(serializers.ModelSerializer):
    """Lightweight serializer for dashboard summary"""

    class Meta:
        model = OptionBuyerSafetyScore
        fields = [
            "id",
            "index",
            "timestamp",
            "date",
            "overall_score",
            "verdict",
            "risk_level",
            "suggested_side",
            "confidence_level",
            "atr_score",
            "vix_score",
            "oi_score",
            "iv_score",
            "structure_score",
        ]
