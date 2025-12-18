# trade_plans/api_views.py
"""
API Views for Trade Plans
"""

from decimal import Decimal
from datetime import date

from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from django.utils import timezone
from django.db.models import Q

from .models import TradePlan, TradeExecution, TradePlanSettings
from .serializers import (
    TradePlanSerializer,
    TradePlanListSerializer,
    TradePlanLatestSerializer,
    TradeExecutionSerializer,
    TradePlanSettingsSerializer,
    ExecutePlanSerializer,
    DismissPlanSerializer,
    GeneratePastPlansSerializer
)
from .plan_generator import generate_trade_plan


class TradePlanViewSet(viewsets.ModelViewSet):
    """
    API endpoint for trade plans
    
    GET /api/trade-plans/ - List all plans
    GET /api/trade-plans/{id}/ - Get specific plan
    GET /api/trade-plans/latest/ - Get latest pending/ready plan
    POST /api/trade-plans/{id}/execute/ - Execute a plan
    POST /api/trade-plans/{id}/dismiss/ - Dismiss/cancel a plan
    POST /api/trade-plans/generate/ - Generate new plan
    """
    queryset = TradePlan.objects.all()
    serializer_class = TradePlanSerializer
    
    def get_serializer_class(self):
        if self.action == "list":
            return TradePlanListSerializer
        if self.action == "latest":
            return TradePlanLatestSerializer
        return TradePlanSerializer
    
    def get_queryset(self):
        queryset = TradePlan.objects.all()
        
        # Filter by instrument
        instrument = self.request.query_params.get("instrument")
        if instrument:
            queryset = queryset.filter(instrument=instrument)
        
        # Filter by status
        status_filter = self.request.query_params.get("status")
        if status_filter:
            queryset = queryset.filter(status=status_filter)
        
        # Filter by date range
        date_from = self.request.query_params.get("date_from")
        date_to = self.request.query_params.get("date_to")
        if date_from:
            queryset = queryset.filter(created_at__date__gte=date_from)
        if date_to:
            queryset = queryset.filter(created_at__date__lte=date_to)
        
        # Filter by confidence bucket
        confidence = self.request.query_params.get("confidence")
        if confidence:
            queryset = queryset.filter(confidence_bucket=confidence)
        
        return queryset.order_by("-created_at")
    
    @action(detail=False, methods=["get"])
    def latest(self, request):
        """Get the most recent PENDING or READY trade plan"""
        instrument = request.query_params.get("instrument", "NIFTY")
        
        plan = TradePlan.objects.filter(
            instrument=instrument,
            status__in=["PENDING", "READY"]
        ).order_by("-created_at").first()
        
        if not plan:
            return Response(
                {"detail": "No pending plans available"},
                status=status.HTTP_404_NOT_FOUND
            )
        
        serializer = TradePlanLatestSerializer(plan)
        return Response(serializer.data)
    
    @action(detail=True, methods=["post"])
    def execute(self, request, pk=None):
        """Execute a trade plan (simulate or trigger broker)"""
        plan = self.get_object()
        
        if plan.status not in ["PENDING", "READY"]:
            return Response(
                {"detail": f"Cannot execute plan with status {plan.status}"},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        serializer = ExecutePlanSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        # Get execution parameters
        entry_price = serializer.validated_data.get("entry_price")
        if not entry_price:
            entry_price = plan.entry_price_est or Decimal("100")
        
        quantity = serializer.validated_data.get("quantity")
        if not quantity:
            quantity = plan.suggested_lots
        
        # Create execution record
        execution = TradeExecution.objects.create(
            tradeplan=plan,
            actual_entry_time=timezone.now(),
            actual_entry_price=entry_price,
            quantity=quantity
        )
        
        # Update plan status
        plan.status = "EXECUTED"
        plan.executed_at = timezone.now()
        plan.executed_price = entry_price
        plan.save(update_fields=["status", "executed_at", "executed_price", "updated_at"])
        
        return Response({
            "detail": "Plan executed successfully",
            "execution_id": execution.id,
            "entry_price": str(entry_price),
            "quantity": quantity,
            "plan": TradePlanSerializer(plan).data
        })
    
    @action(detail=True, methods=["post"])
    def dismiss(self, request, pk=None):
        """Dismiss/cancel a trade plan"""
        plan = self.get_object()
        
        if plan.status not in ["PENDING", "READY"]:
            return Response(
                {"detail": f"Cannot dismiss plan with status {plan.status}"},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        serializer = DismissPlanSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        reason = serializer.validated_data.get("reason", "User dismissed")
        
        plan.status = "CANCELLED"
        plan.result_reason = reason
        plan.notes = f"Dismissed: {reason}"
        plan.save(update_fields=["status", "result_reason", "notes", "updated_at"])
        
        return Response({
            "detail": "Plan dismissed",
            "plan_id": plan.id
        })
    
    @action(detail=False, methods=["post"])
    def generate(self, request):
        """Manually trigger plan generation"""
        instrument = request.data.get("instrument", "NIFTY")
        force = request.data.get("force", False)
        
        try:
            plan = generate_trade_plan(instrument=instrument, force=force)
            
            if plan:
                return Response({
                    "detail": "Plan generated successfully",
                    "plan": TradePlanSerializer(plan).data
                })
            else:
                return Response({
                    "detail": "No plan generated (conditions not met)"
                }, status=status.HTTP_204_NO_CONTENT)
                
        except Exception as e:
            return Response({
                "detail": f"Error generating plan: {str(e)}"
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    
    @action(detail=False, methods=["get"])
    def stats(self, request):
        """Get trade plan statistics"""
        instrument = request.query_params.get("instrument", "NIFTY")
        days = int(request.query_params.get("days", 30))
        
        from datetime import timedelta
        start_date = date.today() - timedelta(days=days)
        
        plans = TradePlan.objects.filter(
            instrument=instrument,
            created_at__date__gte=start_date
        )
        
        total = plans.count()
        wins = plans.filter(result="WIN").count()
        losses = plans.filter(result="LOSS").count()
        pending = plans.filter(status__in=["PENDING", "READY", "EXECUTED"]).count()
        
        win_rate = (wins / (wins + losses) * 100) if (wins + losses) > 0 else 0
        
        # Calculate total P&L
        closed_plans = plans.exclude(final_pnl=None)
        total_pnl = sum(float(p.final_pnl or 0) for p in closed_plans)
        avg_pnl = total_pnl / closed_plans.count() if closed_plans.count() > 0 else 0
        
        # Confidence breakdown
        high_conf = plans.filter(confidence_bucket="HIGH").count()
        med_conf = plans.filter(confidence_bucket="MEDIUM").count()
        low_conf = plans.filter(confidence_bucket="LOW").count()
        
        return Response({
            "instrument": instrument,
            "period_days": days,
            "total_plans": total,
            "wins": wins,
            "losses": losses,
            "pending": pending,
            "win_rate": round(win_rate, 2),
            "total_pnl": round(total_pnl, 2),
            "avg_pnl": round(avg_pnl, 2),
            "confidence_breakdown": {
                "high": high_conf,
                "medium": med_conf,
                "low": low_conf
            }
        })
    
    @action(detail=False, methods=["post"])
    def generate_past_plans(self, request):
        """
        Generate historical trade plans for backtesting
        
        POST /api/trade-plans/generate-past-plans/
        Body: { "days": 30, "instrument": "NIFTY" }
        """
        serializer = GeneratePastPlansSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        days = serializer.validated_data.get("days", 30)
        instrument = serializer.validated_data.get("instrument", "NIFTY")
        start_date_str = serializer.validated_data.get("start_date")
        end_date_str = serializer.validated_data.get("end_date")
        
        try:
            from datetime import timedelta
            from django.core.management import call_command
            from io import StringIO
            
            # Prepare command arguments
            cmd_args = [
                f"--instrument={instrument}",
            ]
            
            if start_date_str and end_date_str:
                cmd_args.append(f"--start-date={start_date_str}")
                cmd_args.append(f"--end-date={end_date_str}")
            else:
                cmd_args.append(f"--days={days}")
            
            # Capture command output
            out = StringIO()
            
            # Count before
            count_before = TradePlan.objects.filter(
                instrument=instrument,
                plan_origin="HISTORICAL"
            ).count()
            
            # Call the management command
            call_command("generate_past_trade_plans", *cmd_args, stdout=out)
            
            # Count after
            count_after = TradePlan.objects.filter(
                instrument=instrument,
                plan_origin="HISTORICAL"
            ).count()
            
            created = count_after - count_before
            
            # Get stats for the generated plans
            if start_date_str:
                from datetime import datetime
                filter_start = datetime.strptime(start_date_str, "%Y-%m-%d").date()
            else:
                filter_start = date.today() - timedelta(days=days)
            
            if end_date_str:
                from datetime import datetime
                filter_end = datetime.strptime(end_date_str, "%Y-%m-%d").date()
            else:
                filter_end = date.today()
            
            historical_plans = TradePlan.objects.filter(
                instrument=instrument,
                plan_origin="HISTORICAL",
                predicted_at__date__gte=filter_start,
                predicted_at__date__lte=filter_end
            )
            
            wins = historical_plans.filter(result="WIN").count()
            losses = historical_plans.filter(result="LOSS").count()
            win_rate = (wins / (wins + losses) * 100) if (wins + losses) > 0 else 0
            
            return Response({
                "detail": "Historical plans generated successfully",
                "created": created,
                "skipped": 0,  # Command handles this internally
                "total_historical": count_after,
                "stats": {
                    "instrument": instrument,
                    "date_range": f"{filter_start} to {filter_end}",
                    "total_plans": historical_plans.count(),
                    "wins": wins,
                    "losses": losses,
                    "win_rate": round(win_rate, 2)
                }
            })
            
        except Exception as e:
            return Response({
                "detail": f"Error generating historical plans: {str(e)}"
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class TradePlanSettingsView(APIView):
    """
    API endpoint for trade plan settings
    
    GET /api/trade-plans/settings/ - Get current settings
    PUT /api/trade-plans/settings/ - Update settings
    """
    
    def get(self, request):
        settings = TradePlanSettings.get_settings()
        serializer = TradePlanSettingsSerializer(settings)
        return Response(serializer.data)
    
    def put(self, request):
        settings = TradePlanSettings.get_settings()
        serializer = TradePlanSettingsSerializer(settings, data=request.data, partial=True)
        
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class MarketIntelligenceLatestView(APIView):
    """
    GET /api/market-intelligence/latest/
    
    Returns current market intelligence summary with latest trade plan
    """
    
    def get(self, request):
        instrument = request.query_params.get("instrument", "NIFTY")
        
        from marketdata.models_indicators import OptionBuyerSafetyScore, VIXIndicator
        
        # Get safety score
        safety = OptionBuyerSafetyScore.objects.filter(
            index=instrument
        ).order_by("-timestamp").first()
        
        # Get VIX
        vix = VIXIndicator.objects.order_by("-date").first()
        
        # Get latest trade plan
        latest_plan = TradePlan.objects.filter(
            instrument=instrument,
            status__in=["PENDING", "READY"]
        ).order_by("-created_at").first()
        
        response_data = {
            "instrument": instrument,
            "timestamp": timezone.now(),
            "market_mode": "UNKNOWN",
            "safety_score": None,
            "vix": None,
            "latest_plan": None,
            "next_expiry": None
        }
        
        if safety:
            response_data["safety_score"] = {
                "overall": safety.overall_score,
                "verdict": safety.verdict,
                "risk_level": safety.risk_level,
                "suggested_side": safety.suggested_side
            }
            
            # Determine market mode
            if safety.verdict in ["SAFE_CALL", "SAFE_PUT"]:
                response_data["market_mode"] = "SAFE"
            elif "UNSAFE" in safety.verdict:
                response_data["market_mode"] = "DANGER"
            else:
                response_data["market_mode"] = "WARNING"
        
        if vix:
            response_data["vix"] = {
                "value": float(vix.vix_value),
                "state": vix.vix_state,
                "trend": vix.trend
            }
        
        if latest_plan:
            response_data["latest_plan"] = TradePlanLatestSerializer(latest_plan).data
        
        # Calculate next expiry
        from .plan_generator import get_next_weekly_expiry
        response_data["next_expiry"] = str(get_next_weekly_expiry())
        
        return Response(response_data)
