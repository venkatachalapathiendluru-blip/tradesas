# trade_plans/serializers.py
"""
Serializers for Trade Plans API
"""

from rest_framework import serializers
from .models import TradePlan, TradeExecution, TradePlanSettings


class TradeExecutionSerializer(serializers.ModelSerializer):
    """Serializer for trade execution details"""
    
    class Meta:
        model = TradeExecution
        fields = [
            "id", "actual_entry_time", "actual_entry_price", "quantity",
            "exit_time", "exit_price", "pnl", "pnl_pct",
            "sl_hit", "target_hit", "target_level",
            "closed_by_user", "auto_closed", "expired",
            "max_profit_reached", "max_drawdown", "reason_text"
        ]


class TradePlanSerializer(serializers.ModelSerializer):
    """Full trade plan serializer"""
    
    executions = TradeExecutionSerializer(many=True, read_only=True)
    days_to_expiry = serializers.IntegerField(read_only=True)
    wait_time_est_text = serializers.CharField(read_only=True)
    is_entry_window_active = serializers.BooleanField(read_only=True)
    entry_window_remaining = serializers.FloatField(read_only=True)
    confidence_color = serializers.CharField(read_only=True)
    signal_emoji = serializers.CharField(read_only=True)
    
    class Meta:
        model = TradePlan
        fields = [
            "id", "created_at", "predicted_at",
            "instrument", "expiry_date", "side", "strike", "spot_price",
            "entry_price_est", "entry_window_from", "entry_window_to",
            "wait_time_est_seconds", "wait_time_est_text",
            "stop_loss_price", "stop_loss_pct",
            "target_price", "target_pct",
            "target_1_pct", "target_2_pct", "target_3_pct",
            "suggested_lots", "lot_size",
            "confidence_score", "confidence_bucket", "confidence_color",
            "reason_text", "backtest_matches", "backtest_result_stats",
            "market_context", "status", "plan_origin",
            "executed_at", "executed_price",
            "result", "result_reason", "final_pnl", "final_pnl_pct",
            "auto_execute", "notes",
            "days_to_expiry", "is_entry_window_active", "entry_window_remaining",
            "signal_emoji", "executions"
        ]


class TradePlanListSerializer(serializers.ModelSerializer):
    """Lightweight serializer for list views"""
    
    days_to_expiry = serializers.IntegerField(read_only=True)
    confidence_color = serializers.CharField(read_only=True)
    signal_emoji = serializers.CharField(read_only=True)
    backtest_success_rate = serializers.SerializerMethodField()
    
    class Meta:
        model = TradePlan
        fields = [
            "id", "created_at", "instrument", "expiry_date",
            "side", "strike", "confidence_score", "confidence_bucket",
            "confidence_color", "signal_emoji",
            "status", "plan_origin", "result", "final_pnl_pct",
            "days_to_expiry", "backtest_success_rate"
        ]
    
    def get_backtest_success_rate(self, obj):
        stats = obj.backtest_result_stats or {}
        return stats.get("success_rate")


class TradePlanLatestSerializer(serializers.ModelSerializer):
    """Serializer for latest pending/ready plan"""
    
    days_to_expiry = serializers.IntegerField(read_only=True)
    wait_time_est_text = serializers.CharField(read_only=True)
    is_entry_window_active = serializers.BooleanField(read_only=True)
    entry_window_remaining = serializers.FloatField(read_only=True)
    confidence_color = serializers.CharField(read_only=True)
    signal_emoji = serializers.CharField(read_only=True)
    
    class Meta:
        model = TradePlan
        fields = [
            "id", "created_at",
            "instrument", "expiry_date", "side", "strike",
            "entry_price_est", "wait_time_est_text",
            "stop_loss_price", "stop_loss_pct",
            "target_price", "target_pct",
            "suggested_lots",
            "confidence_score", "confidence_bucket", "confidence_color",
            "reason_text", "backtest_result_stats",
            "status", "days_to_expiry",
            "is_entry_window_active", "entry_window_remaining",
            "signal_emoji", "auto_execute"
        ]


class TradePlanSettingsSerializer(serializers.ModelSerializer):
    """Serializer for trade plan settings"""
    
    class Meta:
        model = TradePlanSettings
        fields = [
            "base_lot", "max_lots", "risk_per_trade_pct", "account_size",
            "default_sl_pct", "default_target_pct",
            "entry_window_minutes", "min_confidence_for_plan",
            "min_confidence_for_auto", "max_vix_threshold",
            "skip_first_n_minutes", "max_days_to_expiry",
            "enabled", "auto_execute_enabled",
            "backtest_lookback_days", "min_backtest_samples"
        ]


class ExecutePlanSerializer(serializers.Serializer):
    """Serializer for plan execution request"""
    
    entry_price = serializers.DecimalField(
        max_digits=10, decimal_places=2,
        required=False,
        help_text="Override entry price (optional)"
    )
    quantity = serializers.IntegerField(
        required=False,
        help_text="Number of lots (optional, defaults to suggested_lots)"
    )


class DismissPlanSerializer(serializers.Serializer):
    """Serializer for plan dismissal"""
    
    reason = serializers.CharField(
        required=False,
        max_length=500,
        help_text="Reason for dismissing the plan"
    )


class GeneratePastPlansSerializer(serializers.Serializer):
    """Serializer for historical plan generation request"""
    
    days = serializers.IntegerField(
        required=False,
        default=30,
        min_value=1,
        max_value=365,
        help_text="Number of days to look back (default: 30)"
    )
    instrument = serializers.CharField(
        required=False,
        default="NIFTY",
        max_length=20,
        help_text="Instrument to generate plans for (default: NIFTY)"
    )
    start_date = serializers.DateField(
        required=False,
        help_text="Start date (YYYY-MM-DD format, overrides days parameter)"
    )
    end_date = serializers.DateField(
        required=False,
        help_text="End date (YYYY-MM-DD format, default: today)"
    )
