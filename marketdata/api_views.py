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
    OptionBuyerSafetyScore,
)
from .serializers import (
    ATRIndicatorSerializer,
    VIXIndicatorSerializer,
    OpenInterestDataSerializer,
    ImpliedVolatilityDataSerializer,
    MarketStructureSerializer,
    OptionBuyerSafetyScoreSerializer,
    SafetyScoreSummarySerializer,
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
        index = self.request.query_params.get("index", "NIFTY")
        interval = self.request.query_params.get("interval", "1d")

        queryset = queryset.filter(index=index, interval=interval)
        return queryset.order_by("-date")

    @action(detail=False, methods=["get"])
    def latest(self, request):
        """Get latest ATR data"""
        index = request.query_params.get("index", "NIFTY")
        interval = request.query_params.get("interval", "1d")

        atr = (
            ATRIndicator.objects.filter(index=index, interval=interval)
            .order_by("-date")
            .first()
        )

        if not atr:
            return Response(
                {"error": "No ATR data available"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(atr)
        return Response(serializer.data)

    @action(detail=False, methods=["get"])
    def history(self, request):
        """Get ATR history"""
        index = request.query_params.get("index", "NIFTY")
        interval = request.query_params.get("interval", "1d")
        days = int(request.query_params.get("days", 30))

        start_date = date.today() - timedelta(days=days)

        atr_history = ATRIndicator.objects.filter(
            index=index, interval=interval, date__gte=start_date
        ).order_by("date")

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

    @action(detail=False, methods=["get"])
    def latest(self, request):
        """Get latest VIX data"""
        vix = VIXIndicator.objects.order_by("-date").first()

        if not vix:
            return Response(
                {"error": "No VIX data available"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(vix)
        return Response(serializer.data)

    @action(detail=False, methods=["get"])
    def history(self, request):
        """Get VIX history"""
        days = int(request.query_params.get("days", 30))
        start_date = date.today() - timedelta(days=days)

        vix_history = VIXIndicator.objects.filter(date__gte=start_date).order_by("date")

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
        index = self.request.query_params.get("index", "NIFTY")
        queryset = queryset.filter(index=index)
        return queryset.order_by("-timestamp")

    @action(detail=False, methods=["get"])
    def latest(self, request):
        """Get latest OI data"""
        index = request.query_params.get("index", "NIFTY")

        oi = OpenInterestData.objects.filter(index=index).order_by("-timestamp").first()

        if not oi:
            return Response(
                {"error": "No OI data available"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(oi)
        return Response(serializer.data)

    @action(detail=False, methods=["get"])
    def history(self, request):
        """Get OI history"""
        index = request.query_params.get("index", "NIFTY")
        hours = int(request.query_params.get("hours", 24))

        start_time = timezone.now() - timedelta(hours=hours)

        oi_history = OpenInterestData.objects.filter(
            index=index, timestamp__gte=start_time
        ).order_by("timestamp")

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
        index = self.request.query_params.get("index", "NIFTY")
        queryset = queryset.filter(index=index)
        return queryset.order_by("-timestamp")

    @action(detail=False, methods=["get"])
    def latest(self, request):
        """Get latest IV data"""
        index = request.query_params.get("index", "NIFTY")

        iv = (
            ImpliedVolatilityData.objects.filter(index=index)
            .order_by("-timestamp")
            .first()
        )

        if not iv:
            return Response(
                {"error": "No IV data available"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(iv)
        return Response(serializer.data)

    @action(detail=False, methods=["get"])
    def history(self, request):
        """Get IV history"""
        index = request.query_params.get("index", "NIFTY")
        hours = int(request.query_params.get("hours", 24))

        start_time = timezone.now() - timedelta(hours=hours)

        iv_history = ImpliedVolatilityData.objects.filter(
            index=index, timestamp__gte=start_time
        ).order_by("timestamp")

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
        index = self.request.query_params.get("index", "NIFTY")
        interval = self.request.query_params.get("interval", "5m")

        queryset = queryset.filter(index=index, interval=interval)
        return queryset.order_by("-date")

    @action(detail=False, methods=["get"])
    def latest(self, request):
        """Get latest market structure"""
        index = request.query_params.get("index", "NIFTY")
        interval = request.query_params.get("interval", "5m")

        structure = (
            MarketStructure.objects.filter(index=index, interval=interval)
            .order_by("-date")
            .first()
        )

        if not structure:
            return Response(
                {"error": "No structure data available"},
                status=status.HTTP_404_NOT_FOUND,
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
        index = self.request.query_params.get("index", "NIFTY")
        queryset = queryset.filter(index=index)
        return queryset.order_by("-timestamp")

    @action(detail=False, methods=["get"])
    def latest(self, request):
        """Get latest safety score with full details"""
        index = request.query_params.get("index", "NIFTY")

        safety_score = (
            OptionBuyerSafetyScore.objects.filter(index=index)
            .order_by("-timestamp")
            .first()
        )

        if not safety_score:
            return Response(
                {"error": "No safety score available"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = self.get_serializer(safety_score)
        return Response(serializer.data)

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """Get lightweight summary for dashboard"""
        index = request.query_params.get("index", "NIFTY")

        safety_score = (
            OptionBuyerSafetyScore.objects.filter(index=index)
            .order_by("-timestamp")
            .first()
        )

        if not safety_score:
            return Response(
                {"error": "No safety score available"}, status=status.HTTP_404_NOT_FOUND
            )

        serializer = SafetyScoreSummarySerializer(safety_score)
        return Response(serializer.data)

    @action(detail=False, methods=["post"])
    def trigger_update(self, request):
        """Trigger safety engine update"""
        index = request.data.get("index", "NIFTY")

        try:
            updater = IndicatorUpdater(index=index)
            results = updater.update_all_indicators()

            if results.get("safety_score"):
                safety_score = results["safety_score"]
                serializer = self.get_serializer(safety_score)
                return Response(
                    {
                        "status": "success",
                        "message": "Safety engine updated successfully",
                        "data": serializer.data,
                    }
                )
            else:
                return Response(
                    {
                        "status": "partial",
                        "message": "Some indicators failed to update",
                        "results": {
                            "atr": bool(results.get("atr")),
                            "vix": bool(results.get("vix")),
                            "oi": bool(results.get("oi")),
                            "iv": bool(results.get("iv")),
                            "structure": bool(results.get("structure")),
                            "safety_score": bool(results.get("safety_score")),
                        },
                        "errors": results.get("errors", []),
                    },
                    status=status.HTTP_206_PARTIAL_CONTENT,
                )

        except Exception as e:
            return Response(
                {"status": "error", "message": f"Update failed: {str(e)}"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


def _is_rbi_event_day():
    from datetime import date

    from accounts.market_events import event_dates

    return date.today() in set(event_dates("RBI_MPC"))


def _compute_live_safety(index):
    """Compute safety score from live option chain cache. Returns dict matching SafetyScoreSummarySerializer shape."""
    try:
        from optionchain.data_cache import get as dc_get

        data = dc_get(index)
        if not data:
            try:
                import redis as _r, json as _j

                _rc = _r.Redis(host="localhost", port=6379, db=0, decode_responses=True)
                _raw = _rc.get(f"oc:{index}") or _rc.get(f"optionchain:{index}")
                if _raw:
                    data = _j.loads(_raw)
            except Exception:
                pass
        if not data:
            return None

        vix = float(data.get("vix") or 0)
        from optionchain import vix as _vixmod

        _vix_status = _vixmod.status_of(data)       # score maths unchanged; only the TEXT depends on it
        pcr = float(data.get("pcr") or 1.0)
        signal = data.get("signal") or {}
        confidence = int(signal.get("confidence") or 50)
        direction = signal.get("direction", "WAIT")
        regime = signal.get("market_regime", "UNKNOWN")
        spot = float(data.get("spot") or 0)
        ce_wall = float(data.get("ce_wall") or (spot * 1.015))
        pe_wall = float(data.get("pe_wall") or (spot * 0.985))
        signal_iv = float(signal.get("iv") or vix)
        atm_iv = float(data.get("atm_iv") or signal_iv or vix)

        # ── ATR score: use actual daily range from MarketRecord (last 14 sessions) ──
        try:
            from marketdata.models import MarketRecord
            import statistics

            recs = list(
                MarketRecord.objects.filter(interval="1d", index=index)
                .order_by("-date")
                .values("high", "low", "close")[:15]
            )
            if len(recs) >= 5:
                true_ranges = []
                for i in range(len(recs) - 1):
                    h, l, pc = (
                        float(recs[i]["high"]),
                        float(recs[i]["low"]),
                        float(recs[i + 1]["close"]),
                    )
                    true_ranges.append(max(h - l, abs(h - pc), abs(l - pc)))
                atr14 = statistics.mean(true_ranges[:14])
                atr_pct = (atr14 / spot * 100) if spot else 1.0
                # Sweet spot for option buyers: 0.8%–2.5% daily range
                if atr_pct >= 1.2:
                    atr_score = min(85, int(atr_pct * 40))
                elif atr_pct >= 0.8:
                    atr_score = 55
                else:
                    atr_score = 30  # market too quiet for option buying
            else:
                atr_score = min(75, int(vix * 4)) if vix > 10 else 30
        except Exception:
            atr_score = min(75, int(vix * 4)) if vix > 10 else 30

        # ── VIX score (sweet spot 13–22) ──
        if 13 <= vix <= 22:
            vix_score = 80
        elif 11 <= vix < 13:
            vix_score = 45  # IV crush risk — premiums cheap and falling
        elif 22 < vix <= 28:
            vix_score = 65
        elif vix > 28:
            vix_score = 35  # extreme fear — wild swings, hard to time
        else:
            vix_score = 35  # < 11 very low vol

        # ── IV score: actual ATM IV vs VIX baseline ──
        iv_ratio = (atm_iv / vix) if vix > 0 else 1.0
        if 0.85 <= iv_ratio <= 1.3 and atm_iv >= 12:
            iv_score = 75  # fair IV — not crushed, not overpriced
        elif atm_iv < 10:
            iv_score = 30  # very low IV — premiums too cheap, theta kills
        elif atm_iv > 35:
            iv_score = 40  # extremely high — expensive premiums
        elif iv_ratio < 0.7:
            iv_score = 40  # IV below VIX — unusual, likely post-event crush
        else:
            iv_score = 60

        # ── PCR score (balanced = 0.8–1.3) ──
        if 0.8 <= pcr <= 1.3:
            pcr_score = 75
        elif 0.6 <= pcr < 0.8:
            pcr_score = 55  # bearish tilt
        elif 1.3 < pcr <= 1.6:
            pcr_score = 55  # bullish tilt
        elif pcr > 1.6:
            pcr_score = 35  # extreme put writing — possible reversal
        else:
            pcr_score = 40  # very bearish (PCR < 0.6)

        # ── OI wall score: distance from spot to nearest wall (CE or PE) ──
        ce_dist = ((ce_wall - spot) / spot * 100) if spot else 1.5
        pe_dist = ((spot - pe_wall) / spot * 100) if spot else 1.5
        wall_room = min(ce_dist, pe_dist)
        oi_score = min(85, int(wall_room * 25))  # 3% room = 75, 1% = 25

        # ── Structure/confidence score from master engine ──
        structure_score = confidence

        # ── Weighted overall (ATR 20%, VIX 25%, IV 15%, PCR 15%, OI 15%, Structure 10%) ──
        overall = int(
            atr_score * 0.20
            + vix_score * 0.25
            + iv_score * 0.15
            + pcr_score * 0.15
            + oi_score * 0.15
            + structure_score * 0.10
        )

        # ── Build positive/negative factors list ──
        positives, negatives = [], []
        atr_pct_str = f"{(atr14/spot*100):.1f}%" if "atr14" in dir() and spot else "—"
        if atr_score >= 70:
            positives.append(f"Good daily range ({atr_pct_str}) — options can pay off")
        elif atr_score < 45:
            negatives.append(
                f"Low daily movement ({atr_pct_str}) — options may not pay off"
            )
        if _vix_status != _vixmod.AVAILABLE:
            # Never describe a missing VIX as "0.0 … IV crush risk" (low volatility).
            negatives.append(f"VIX {_vix_status} — VIX check not evaluated on a current reading")
        elif vix_score >= 70:
            positives.append(f"VIX {vix:.1f} in sweet spot (13–22) for option buying")
        elif vix_score < 50:
            negatives.append(f"VIX {vix:.1f} outside safe range — IV crush risk")
        if iv_score >= 65:
            positives.append(f"ATM IV {atm_iv:.1f} fairly priced")
        elif iv_score < 45:
            negatives.append(
                f'ATM IV {atm_iv:.1f} — premiums too {"cheap" if atm_iv < 12 else "expensive"}'
            )
        if pcr_score >= 70:
            positives.append(f"PCR {pcr:.2f} balanced — neither side extreme")
        elif pcr_score < 50:
            negatives.append(f"PCR {pcr:.2f} extreme — contrarian risk")
        if wall_room >= 2.5:
            positives.append(f"CE/PE walls give {wall_room:.1f}% room to move")
        elif wall_room < 1.0:
            negatives.append(
                f"DANGER: Nearest OI wall only {wall_room:.1f}% away — move will hit wall"
            )
        elif wall_room < 2.0:
            negatives.append(f"OI walls close ({wall_room:.1f}%) — limited move space")
        if regime == "SIDEWAYS":
            negatives.append("Market in sideways regime — options may expire worthless")
        elif regime in ("BULLISH", "BEARISH"):
            positives.append(f"Clear {regime.lower()} regime — directional move likely")

        # ── RBI MPC event day: hard cap at 50 ──
        is_event_day = _is_rbi_event_day()
        if is_event_day:
            overall = min(overall, 50)
            negatives.insert(
                0, "RBI MPC Decision Day — unpredictable volatility, size down"
            )

        # ── Verdict ──
        if overall >= 65:
            verdict = "SAFE"
            suggested = f"Good conditions — trade {direction} with normal sizing"
        elif overall >= 50:
            verdict = "CAUTION"
            suggested = "Mixed signals — use ½ normal quantity, tight SL"
        else:
            verdict = "AVOID"
            suggested = "Poor conditions for buying — skip or paper trade only"

        return {
            "index": index,
            "overall_score": overall,
            "atr_score": atr_score,
            "vix_score": vix_score,
            "vix_status": _vix_status,
            "iv_score": iv_score,
            "oi_score": oi_score,
            "structure_score": structure_score,
            "pcr_score": pcr_score,
            "verdict": verdict,
            "risk_level": (
                "LOW" if overall >= 65 else "MEDIUM" if overall >= 50 else "HIGH"
            ),
            "suggested_side": suggested,
            "reasoning": f"VIX={vix:.1f}, ATM IV={atm_iv:.1f}, PCR={pcr:.2f}, Regime={regime}, Walls={wall_room:.1f}%",
            "positive_factors": positives,
            "negative_factors": negatives,
            "data_source": "live_cache",
            "direction": direction,
            "is_event_day": is_event_day,
            "components": {
                "ATR": atr_score,
                "VIX": vix_score,
                "IV": iv_score,
                "PCR": pcr_score,
                "OI_Walls": oi_score,
                "Structure": structure_score,
            },
        }
    except Exception:
        return None


class SafetyDashboardAPI(APIView):
    """
    Consolidated API for dashboard — returns safety scores for all indices.
    Falls back to live cache computation when DB indicators are absent.
    GET /api/safety-dashboard/
    """

    def get(self, request):
        INDICES = ["NIFTY", "SENSEX", "BANKNIFTY"]
        scores = []
        _stale_cutoff = timezone.now() - timedelta(hours=4)
        for index in INDICES:
            # Only use DB score if it's fresh (< 4 hours old)
            db_score = (
                OptionBuyerSafetyScore.objects.filter(
                    index=index, timestamp__gte=_stale_cutoff
                )
                .order_by("-timestamp")
                .first()
            )

            if db_score:
                s = SafetyScoreSummarySerializer(db_score).data
                # Inject event day penalty on DB scores too
                if _is_rbi_event_day():
                    s = dict(s)
                    s["overall_score"] = min(s.get("overall_score", 50), 50)
                    s["verdict"] = "CAUTION"
                    s["suggested_side"] = "RBI MPC Day — reduce size"
                    s["is_event_day"] = True
                    s["negative_factors"] = (s.get("negative_factors") or []) + [
                        "RBI MPC Decision Day"
                    ]
                else:
                    s = dict(s)
                    s["is_event_day"] = False
            else:
                s = _compute_live_safety(index)

            if s:
                scores.append(s)

        # Cross-index conflict: if NIFTY and SENSEX signal opposite directions, cap both at 50
        conflict_warning = None
        directions = {
            s["index"]: s.get("direction", "WAIT") for s in scores if "direction" in s
        }
        nifty_dir = directions.get("NIFTY", "WAIT")
        sensex_dir = directions.get("SENSEX", "WAIT")
        if (
            nifty_dir in ("CE", "PE")
            and sensex_dir in ("CE", "PE")
            and nifty_dir != sensex_dir
        ):
            conflict_warning = f"NIFTY ({nifty_dir}) and SENSEX ({sensex_dir}) signals conflict — both capped at CAUTION"
            for s in scores:
                s["overall_score"] = min(s.get("overall_score", 50), 50)
                s["verdict"] = "CAUTION"
                s["suggested_side"] = "Cross-index conflict — wait for alignment"
                s["negative_factors"] = (s.get("negative_factors") or []) + [
                    "Cross-index conflict detected"
                ]

        event_warning = (
            "RBI MPC Decision Day — safety scores auto-downgraded. High event risk."
            if _is_rbi_event_day()
            else None
        )

        return Response(
            {
                "scores": scores,
                "timestamp": timezone.now(),
                "event_warning": event_warning,
                "conflict_warning": conflict_warning,
            }
        )
