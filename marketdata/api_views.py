# marketdata/api_views.py
"""
API Views for Option Buyer Safety System
"""

from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from django.utils import timezone
from django.db.models import Q
from datetime import datetime, timedelta, date

from .models_indicators import (
    ATRIndicator,
    VIXIndicator,
    OpenInterestData,
    ImpliedVolatilityData,
    MarketStructure,
    OptionBuyerSafetyScore
)
from .serializers import (
    ATRIndicatorSerializer,
    VIXIndicatorSerializer,
    OpenInterestDataSerializer,
    ImpliedVolatilityDataSerializer,
    MarketStructureSerializer,
    OptionBuyerSafetyScoreSerializer,
    SafetyScoreSummarySerializer
)
from .data_fetcher import IndicatorUpdater


class ATRViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for ATR data
    GET /api/atr/ - List all ATR data
    GET /api/atr/latest/ - Get latest ATR
    GET /api/atr/history/ - Get ATR history
    """
    queryset = ATRIndicator.objects.all()
    serializer_class = ATRIndicatorSerializer

    def get_queryset(self):
        queryset = ATRIndicator.objects.all()
        index = self.request.query_params.get('index', 'NIFTY')
        interval = self.request.query_params.get('interval', '1d')

        queryset = queryset.filter(index=index, interval=interval)
        return queryset.order_by('-date')

    @action(detail=False, methods=['get'])
    def latest(self, request):
        """Get latest ATR data"""
        index = request.query_params.get('index', 'NIFTY')
        interval = request.query_params.get('interval', '1d')

        atr = ATRIndicator.objects.filter(
            index=index,
            interval=interval
        ).order_by('-date').first()

        if not atr:
            return Response(
                {'error': 'No ATR data available'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(atr)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def history(self, request):
        """Get ATR history"""
        index = request.query_params.get('index', 'NIFTY')
        interval = request.query_params.get('interval', '1d')
        days = int(request.query_params.get('days', 30))

        start_date = date.today() - timedelta(days=days)

        atr_history = ATRIndicator.objects.filter(
            index=index,
            interval=interval,
            date__gte=start_date
        ).order_by('date')

        serializer = self.get_serializer(atr_history, many=True)
        return Response(serializer.data)


class VIXViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for VIX data
    GET /api/vix/ - List all VIX data
    GET /api/vix/latest/ - Get latest VIX
    GET /api/vix/history/ - Get VIX history
    """
    queryset = VIXIndicator.objects.all()
    serializer_class = VIXIndicatorSerializer

    @action(detail=False, methods=['get'])
    def latest(self, request):
        """Get latest VIX data"""
        vix = VIXIndicator.objects.order_by('-date').first()

        if not vix:
            return Response(
                {'error': 'No VIX data available'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(vix)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def history(self, request):
        """Get VIX history"""
        days = int(request.query_params.get('days', 30))
        start_date = date.today() - timedelta(days=days)

        vix_history = VIXIndicator.objects.filter(
            date__gte=start_date
        ).order_by('date')

        serializer = self.get_serializer(vix_history, many=True)
        return Response(serializer.data)


class OIViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for Open Interest data
    GET /api/oi/ - List all OI data
    GET /api/oi/latest/ - Get latest OI
    GET /api/oi/history/ - Get OI history
    """
    queryset = OpenInterestData.objects.all()
    serializer_class = OpenInterestDataSerializer

    def get_queryset(self):
        queryset = OpenInterestData.objects.all()
        index = self.request.query_params.get('index', 'NIFTY')
        queryset = queryset.filter(index=index)
        return queryset.order_by('-timestamp')

    @action(detail=False, methods=['get'])
    def latest(self, request):
        """Get latest OI data"""
        index = request.query_params.get('index', 'NIFTY')

        oi = OpenInterestData.objects.filter(
            index=index
        ).order_by('-timestamp').first()

        if not oi:
            return Response(
                {'error': 'No OI data available'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(oi)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def history(self, request):
        """Get OI history"""
        index = request.query_params.get('index', 'NIFTY')
        hours = int(request.query_params.get('hours', 24))

        start_time = timezone.now() - timedelta(hours=hours)

        oi_history = OpenInterestData.objects.filter(
            index=index,
            timestamp__gte=start_time
        ).order_by('timestamp')

        serializer = self.get_serializer(oi_history, many=True)
        return Response(serializer.data)


class IVViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for Implied Volatility data
    GET /api/iv/ - List all IV data
    GET /api/iv/latest/ - Get latest IV
    GET /api/iv/history/ - Get IV history
    """
    queryset = ImpliedVolatilityData.objects.all()
    serializer_class = ImpliedVolatilityDataSerializer

    def get_queryset(self):
        queryset = ImpliedVolatilityData.objects.all()
        index = self.request.query_params.get('index', 'NIFTY')
        queryset = queryset.filter(index=index)
        return queryset.order_by('-timestamp')

    @action(detail=False, methods=['get'])
    def latest(self, request):
        """Get latest IV data"""
        index = request.query_params.get('index', 'NIFTY')

        iv = ImpliedVolatilityData.objects.filter(
            index=index
        ).order_by('-timestamp').first()

        if not iv:
            return Response(
                {'error': 'No IV data available'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(iv)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def history(self, request):
        """Get IV history"""
        index = request.query_params.get('index', 'NIFTY')
        hours = int(request.query_params.get('hours', 24))

        start_time = timezone.now() - timedelta(hours=hours)

        iv_history = ImpliedVolatilityData.objects.filter(
            index=index,
            timestamp__gte=start_time
        ).order_by('timestamp')

        serializer = self.get_serializer(iv_history, many=True)
        return Response(serializer.data)


class MarketStructureViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for Market Structure data
    GET /api/structure/ - List all structure data
    GET /api/structure/latest/ - Get latest structure
    """
    queryset = MarketStructure.objects.all()
    serializer_class = MarketStructureSerializer

    def get_queryset(self):
        queryset = MarketStructure.objects.all()
        index = self.request.query_params.get('index', 'NIFTY')
        interval = self.request.query_params.get('interval', '5m')

        queryset = queryset.filter(index=index, interval=interval)
        return queryset.order_by('-date')

    @action(detail=False, methods=['get'])
    def latest(self, request):
        """Get latest market structure"""
        index = request.query_params.get('index', 'NIFTY')
        interval = request.query_params.get('interval', '5m')

        structure = MarketStructure.objects.filter(
            index=index,
            interval=interval
        ).order_by('-date').first()

        if not structure:
            return Response(
                {'error': 'No structure data available'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(structure)
        return Response(serializer.data)


class SafetyEngineViewSet(viewsets.ReadOnlyModelViewSet):
    """
    API endpoint for Safety Engine scores
    GET /api/safety-engine/ - List all safety scores
    GET /api/safety-engine/latest/ - Get latest safety score
    GET /api/safety-engine/summary/ - Get summary for dashboard
    POST /api/safety-engine/update/ - Trigger update
    """
    queryset = OptionBuyerSafetyScore.objects.all()
    serializer_class = OptionBuyerSafetyScoreSerializer

    def get_queryset(self):
        queryset = OptionBuyerSafetyScore.objects.all()
        index = self.request.query_params.get('index', 'NIFTY')
        queryset = queryset.filter(index=index)
        return queryset.order_by('-timestamp')

    @action(detail=False, methods=['get'])
    def latest(self, request):
        """Get latest safety score with full details"""
        index = request.query_params.get('index', 'NIFTY')

        safety_score = OptionBuyerSafetyScore.objects.filter(
            index=index
        ).order_by('-timestamp').first()

        if not safety_score:
            return Response(
                {'error': 'No safety score available'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(safety_score)
        return Response(serializer.data)

    @action(detail=False, methods=['get'])
    def summary(self, request):
        """Get lightweight summary for dashboard"""
        index = request.query_params.get('index', 'NIFTY')

        safety_score = OptionBuyerSafetyScore.objects.filter(
            index=index
        ).order_by('-timestamp').first()

        if not safety_score:
            return Response(
                {'error': 'No safety score available'},
                status=status.HTTP_404_NOT_FOUND
            )

        serializer = SafetyScoreSummarySerializer(safety_score)
        return Response(serializer.data)

    @action(detail=False, methods=['post'])
    def trigger_update(self, request):
        """Trigger safety engine update"""
        index = request.data.get('index', 'NIFTY')

        try:
            updater = IndicatorUpdater(index=index)
            results = updater.update_all_indicators()

            if results.get('safety_score'):
                safety_score = results['safety_score']
                serializer = self.get_serializer(safety_score)
                return Response({
                    'status': 'success',
                    'message': 'Safety engine updated successfully',
                    'data': serializer.data
                })
            else:
                return Response({
                    'status': 'partial',
                    'message': 'Some indicators failed to update',
                    'results': {
                        'atr': bool(results.get('atr')),
                        'vix': bool(results.get('vix')),
                        'oi': bool(results.get('oi')),
                        'iv': bool(results.get('iv')),
                        'structure': bool(results.get('structure')),
                        'safety_score': bool(results.get('safety_score'))
                    },
                    'errors': results.get('errors', [])
                }, status=status.HTTP_206_PARTIAL_CONTENT)

        except Exception as e:
            return Response({
                'status': 'error',
                'message': f'Update failed: {str(e)}'
            }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class SafetyDashboardAPI(APIView):
    """
    Consolidated API for dashboard - returns all indicators at once
    GET /api/safety-dashboard/?index=NIFTY
    """

    def get(self, request):
        index = request.query_params.get('index', 'NIFTY')
        today = date.today()

        # Get latest data for each indicator
        atr = ATRIndicator.objects.filter(
            index=index, date=today
        ).order_by('-created_at').first()

        vix = VIXIndicator.objects.filter(
            date=today
        ).order_by('-created_at').first()

        oi = OpenInterestData.objects.filter(
            index=index
        ).order_by('-timestamp').first()

        iv = ImpliedVolatilityData.objects.filter(
            index=index
        ).order_by('-timestamp').first()

        structure = MarketStructure.objects.filter(
            index=index, date=today
        ).order_by('-created_at').first()

        safety_score = OptionBuyerSafetyScore.objects.filter(
            index=index
        ).order_by('-timestamp').first()

        # Serialize data
        response_data = {
            'index': index,
            'timestamp': timezone.now(),
            'atr': ATRIndicatorSerializer(atr).data if atr else None,
            'vix': VIXIndicatorSerializer(vix).data if vix else None,
            'oi': OpenInterestDataSerializer(oi).data if oi else None,
            'iv': ImpliedVolatilityDataSerializer(iv).data if iv else None,
            'structure': MarketStructureSerializer(structure).data if structure else None,
            'safety_score': SafetyScoreSummarySerializer(safety_score).data if safety_score else None
        }

        return Response(response_data)
