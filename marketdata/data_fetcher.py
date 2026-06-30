# marketdata/data_fetcher.py
"""
Data Fetching Service for Market Indicators
Fetches data from NSE, calculates indicators, and stores in database
"""

import requests

try:
    import pandas as pd
except Exception:
    pd = None
import numpy as np
from datetime import datetime, timedelta, date
from decimal import Decimal
from typing import Dict, List, Optional
from django.utils import timezone
from django.db.models import Avg, Max, Min

# Import models
from .models import MarketRecord
from .models_indicators import (
    ATRIndicator,
    VIXIndicator,
    OpenInterestData,
    ImpliedVolatilityData,
    MarketStructure,
    OptionBuyerSafetyScore,
)
from .safety_calculations import (
    ATRCalculator,
    VIXAnalyzer,
    OIAnalyzer,
    IVAnalyzer,
    MarketStructureDetector,
)
from .safety_engine import OptionBuyerSafetyEngine


class NSEDataFetcher:
    """Fetch data from NSE"""

    BASE_URL = "https://www.nseindia.com/api"
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json",
        "Accept-Language": "en-US,en;q=0.9",
    }

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(self.HEADERS)
        # Get cookies by visiting main page
        self.session.get("https://www.nseindia.com", timeout=10)

    def fetch_vix(self) -> Optional[float]:
        """Fetch current India VIX — NSE first, yfinance fallback."""
        # NSE attempt
        try:
            url = f"{self.BASE_URL}/equity-stockIndices?index=INDIA%20VIX"
            response = self.session.get(url, timeout=10)
            response.raise_for_status()
            data = response.json()
            if data and "data" in data:
                for item in data["data"]:
                    if item.get("index") == "INDIA VIX":
                        val = float(item.get("last", 0))
                        if val > 0:
                            return val
        except Exception:
            pass

        # yfinance fallback
        try:
            import yfinance as yf
            import warnings

            warnings.filterwarnings("ignore")
            hist = yf.Ticker("^INDIAVIX").history(period="5d")
            if not hist.empty:
                return float(hist["Close"].iloc[-1])
        except Exception as e:
            print(f"VIX yfinance fallback error: {e}")

        return None

    def fetch_option_chain(
        self, index: str = "NIFTY", expiry: Optional[str] = None
    ) -> Optional[Dict]:
        """
        Fetch option chain data from NSE

        Args:
            index: NIFTY or SENSEX
            expiry: Expiry date in DD-MMM-YYYY format (e.g., "30-NOV-2023")

        Returns:
            Dict with option chain data
        """
        try:
            # Map index names
            index_map = {
                "NIFTY": "NIFTY",
                "SENSEX": "NIFTY",  # Use NIFTY as proxy for now
            }

            nse_index = index_map.get(index, "NIFTY")
            url = f"{self.BASE_URL}/option-chain-indices?symbol={nse_index}"

            response = self.session.get(url, timeout=15)
            response.raise_for_status()
            data = response.json()

            if not data or "records" not in data:
                return None

            records = data["records"]

            # Get expiry dates
            expiry_dates = records.get("expiryDates", [])
            if not expiry_dates:
                return None

            # Use first expiry if not specified
            if not expiry:
                expiry = expiry_dates[0]

            # Filter data for the expiry
            chain_data = records.get("data", [])
            filtered_data = [
                item for item in chain_data if item.get("expiryDate") == expiry
            ]

            return {
                "spot_price": float(records.get("underlyingValue", 0)),
                "timestamp": records.get("timestamp", ""),
                "expiry_dates": expiry_dates,
                "selected_expiry": expiry,
                "data": filtered_data,
            }

        except Exception as e:
            print(f"Error fetching option chain: {e}")
            return None

    def fetch_spot_price(self, index: str = "NIFTY") -> Optional[float]:
        """Fetch current spot price"""
        try:
            index_map = {"NIFTY": "NIFTY%2050", "SENSEX": "NIFTY%2050"}

            nse_index = index_map.get(index, "NIFTY%2050")
            url = f"{self.BASE_URL}/equity-stockIndices?index={nse_index}"

            response = self.session.get(url, timeout=10)
            response.raise_for_status()
            data = response.json()

            if data and "data" in data and len(data["data"]) > 0:
                return float(data["data"][0].get("last", 0))

            return None
        except Exception as e:
            print(f"Error fetching spot price: {e}")
            return None


class IndicatorUpdater:
    """Update all indicators and safety scores"""

    def __init__(self, index: str = "NIFTY"):
        self.index = index
        self.fetcher = NSEDataFetcher()

    def update_all_indicators(self) -> Dict:
        """
        Main update function - updates all indicators

        Returns:
            Dict with status of each update
        """
        results = {
            "timestamp": timezone.now(),
            "index": self.index,
            "atr": None,
            "vix": None,
            "oi": None,
            "iv": None,
            "structure": None,
            "safety_score": None,
            "errors": [],
        }

        try:
            # 1. Update ATR
            atr_result = self.update_atr()
            results["atr"] = atr_result

            # 2. Update VIX
            vix_result = self.update_vix()
            results["vix"] = vix_result

            # 3. Update OI & PCR
            oi_result = self.update_oi()
            results["oi"] = oi_result

            # 4. Update IV
            iv_result = self.update_iv()
            results["iv"] = iv_result

            # 5. Update Market Structure
            structure_result = self.update_market_structure()
            results["structure"] = structure_result

            # 6. Calculate Safety Score
            safety_result = self.calculate_safety_score()
            results["safety_score"] = safety_result

        except Exception as e:
            results["errors"].append(f"Update error: {str(e)}")

        return results

    def update_atr(self) -> Optional[ATRIndicator]:
        """Update ATR indicator"""
        try:
            # Get recent price data from MarketRecord
            today = date.today()
            lookback = today - timedelta(days=60)

            records = (
                MarketRecord.objects.filter(
                    index=self.index, interval="1d", date__gte=lookback
                )
                .order_by("date")
                .values("date", "open", "high", "low", "close")
            )

            if len(records) < 15:
                print("Insufficient data for ATR calculation")
                return None

            # Convert to DataFrame
            df = pd.DataFrame(list(records))
            df["high"] = df["high"].astype(float)
            df["low"] = df["low"].astype(float)
            df["close"] = df["close"].astype(float)
            df["open"] = df["open"].astype(float)

            # Calculate ATR
            atr_data = ATRCalculator.calculate_atr(df, period=14)

            if not atr_data:
                return None

            # Save to database
            atr_obj, created = ATRIndicator.objects.update_or_create(
                index=self.index,
                date=today,
                interval="1d",
                defaults={
                    "atr_value": Decimal(str(atr_data["atr_value"])),
                    "atr_14": Decimal(str(atr_data["atr_14"])),
                    "atr_average": Decimal(str(atr_data["atr_average"])),
                    "atr_percentage": Decimal(str(atr_data["atr_percentage"])),
                    "vs_average": Decimal(str(atr_data["vs_average"])),
                    "current_day_movement": Decimal(
                        str(atr_data["current_day_movement"])
                    ),
                    "movement_vs_atr": Decimal(str(atr_data["movement_vs_atr"])),
                    "volatility_state": atr_data["volatility_state"],
                    "safe_for_buying": atr_data["safe_for_buying"],
                },
            )

            return atr_obj

        except Exception as e:
            print(f"Error updating ATR: {e}")
            return None

    def update_vix(self) -> Optional[VIXIndicator]:
        """Update VIX indicator"""
        try:
            # Fetch current VIX
            current_vix = self.fetcher.fetch_vix()

            if not current_vix:
                print("Failed to fetch VIX")
                return None

            # Get historical VIX
            historical = list(
                VIXIndicator.objects.order_by("-date").values_list(
                    "vix_value", flat=True
                )[:252]
            )
            historical = [float(v) for v in historical]

            # If no historical data, create first entry
            if not historical:
                historical = [current_vix, current_vix]

            historical.insert(0, current_vix)

            # Analyze VIX
            vix_analysis = VIXAnalyzer.analyze_vix(current_vix, historical)

            if not vix_analysis:
                return None

            # Save to database
            today = date.today()
            vix_obj, created = VIXIndicator.objects.update_or_create(
                date=today,
                defaults={
                    "vix_value": Decimal(str(vix_analysis["vix_value"])),
                    "vix_change": Decimal(str(vix_analysis["vix_change"])),
                    "vix_change_percent": Decimal(
                        str(vix_analysis["vix_change_percent"])
                    ),
                    "vix_5day_avg": Decimal(str(vix_analysis["vix_5day_avg"])),
                    "vix_20day_avg": Decimal(str(vix_analysis["vix_20day_avg"])),
                    "vix_52week_high": Decimal(str(vix_analysis["vix_52week_high"])),
                    "vix_52week_low": Decimal(str(vix_analysis["vix_52week_low"])),
                    "vix_percentile": Decimal(str(vix_analysis["vix_percentile"])),
                    "trend": vix_analysis["trend"],
                    "trend_strength": vix_analysis["trend_strength"],
                    "vix_state": vix_analysis["vix_state"],
                    "safe_for_buying": vix_analysis["safe_for_buying"],
                    "alert_message": vix_analysis["alert_message"],
                },
            )

            return vix_obj

        except Exception as e:
            print(f"Error updating VIX: {e}")
            return None

    def update_oi(self) -> Optional[OpenInterestData]:
        """Update Open Interest and PCR data"""
        try:
            # Fetch option chain
            option_chain = self.fetcher.fetch_option_chain(self.index)

            if not option_chain:
                print("Failed to fetch option chain")
                return None

            spot_price = option_chain["spot_price"]
            data = option_chain["data"]

            # Calculate ATM strike
            atm_strike = round(spot_price / 50) * 50

            # Aggregate OI data
            total_call_oi = 0
            total_put_oi = 0
            total_call_volume = 0
            total_put_volume = 0

            call_oi_by_strike = {}
            put_oi_by_strike = {}
            strike_prices = []

            for item in data:
                strike = item.get("strikePrice")
                strike_prices.append(int(strike))

                if "CE" in item:
                    ce_data = item["CE"]
                    call_oi = ce_data.get("openInterest", 0)
                    call_volume = ce_data.get("totalTradedVolume", 0)
                    total_call_oi += call_oi
                    total_call_volume += call_volume
                    call_oi_by_strike[int(strike)] = call_oi

                if "PE" in item:
                    pe_data = item["PE"]
                    put_oi = pe_data.get("openInterest", 0)
                    put_volume = pe_data.get("totalTradedVolume", 0)
                    total_put_oi += put_oi
                    total_put_volume += put_volume
                    put_oi_by_strike[int(strike)] = put_oi

            # Get previous OI data
            prev_oi = (
                OpenInterestData.objects.filter(index=self.index)
                .order_by("-timestamp")
                .first()
            )

            prev_call_oi = prev_oi.call_oi_total if prev_oi else total_call_oi
            prev_put_oi = prev_oi.put_oi_total if prev_oi else total_put_oi

            # Analyze OI
            oi_analysis = OIAnalyzer.analyze_oi_data(
                call_oi_current=total_call_oi,
                call_oi_prev=prev_call_oi,
                put_oi_current=total_put_oi,
                put_oi_prev=prev_put_oi,
                call_volume=total_call_volume,
                put_volume=total_put_volume,
                spot_price=spot_price,
                strike_prices=strike_prices,
                call_oi_by_strike=call_oi_by_strike,
                put_oi_by_strike=put_oi_by_strike,
            )

            # Save to database
            now = timezone.now()
            today = date.today()
            expiry_date = datetime.strptime(
                option_chain["selected_expiry"], "%d-%b-%Y"
            ).date()

            oi_obj = OpenInterestData.objects.create(
                index=self.index,
                date=today,
                timestamp=now,
                expiry_date=expiry_date,
                spot_price=Decimal(str(spot_price)),
                atm_strike=atm_strike,
                **{k: v for k, v in oi_analysis.items() if k != "notes"},
            )

            return oi_obj

        except Exception as e:
            print(f"Error updating OI: {e}")
            return None

    def update_iv(self) -> Optional[ImpliedVolatilityData]:
        """Update Implied Volatility data"""
        try:
            # Fetch option chain
            option_chain = self.fetcher.fetch_option_chain(self.index)

            if not option_chain:
                return None

            spot_price = option_chain["spot_price"]
            data = option_chain["data"]
            atm_strike = round(spot_price / 50) * 50

            # Find ATM options
            call_iv = None
            put_iv = None

            for item in data:
                if item.get("strikePrice") == atm_strike:
                    if "CE" in item:
                        call_iv = item["CE"].get("impliedVolatility", 0)
                    if "PE" in item:
                        put_iv = item["PE"].get("impliedVolatility", 0)
                    break

            if not call_iv or not put_iv:
                print("Could not find ATM IV")
                return None

            # Get historical IV
            historical_iv = list(
                ImpliedVolatilityData.objects.filter(index=self.index)
                .order_by("-timestamp")
                .values_list("avg_atm_iv", flat=True)[:252]
            )
            historical_iv = [float(v) for v in historical_iv]

            # Get previous IV
            prev_iv = (
                ImpliedVolatilityData.objects.filter(index=self.index)
                .order_by("-timestamp")
                .first()
            )

            prev_call_iv = float(prev_iv.call_iv) if prev_iv else call_iv
            prev_put_iv = float(prev_iv.put_iv) if prev_iv else put_iv

            # If no historical data
            if not historical_iv:
                historical_iv = [(call_iv + put_iv) / 2, (call_iv + put_iv) / 2]

            # Analyze IV
            iv_analysis = IVAnalyzer.analyze_iv(
                call_iv=call_iv,
                put_iv=put_iv,
                historical_iv=historical_iv,
                prev_call_iv=prev_call_iv,
                prev_put_iv=prev_put_iv,
            )

            if not iv_analysis:
                return None

            # Save to database
            now = timezone.now()
            today = date.today()
            expiry_date = datetime.strptime(
                option_chain["selected_expiry"], "%d-%b-%Y"
            ).date()

            # Convert IV analysis data properly
            iv_fields = {}
            for k, v in iv_analysis.items():
                if k == "alert_message":
                    continue
                elif v is None:
                    iv_fields[k] = None
                elif isinstance(v, (int, float)):
                    iv_fields[k] = Decimal(str(v))
                else:
                    iv_fields[k] = v

            iv_obj = ImpliedVolatilityData.objects.create(
                index=self.index,
                date=today,
                timestamp=now,
                expiry_date=expiry_date,
                spot_price=Decimal(str(spot_price)),
                atm_strike=atm_strike,
                alert_message=iv_analysis.get("alert_message", ""),
                **iv_fields,
            )

            return iv_obj

        except Exception as e:
            print(f"Error updating IV: {e}")
            return None

    def update_market_structure(self) -> Optional[MarketStructure]:
        """Update market structure detection"""
        try:
            # Get recent 5-minute data
            today = date.today()
            yesterday = today - timedelta(days=1)

            records = (
                MarketRecord.objects.filter(
                    index=self.index, interval="5m", date__gte=yesterday
                )
                .order_by("date", "hour")
                .values("date", "hour", "open", "high", "low", "close")
            )

            if len(records) < 20:
                print("Insufficient data for structure detection")
                return None

            # Convert to DataFrame
            df = pd.DataFrame(list(records))
            df["high"] = df["high"].astype(float)
            df["low"] = df["low"].astype(float)
            df["close"] = df["close"].astype(float)
            df["volume"] = 0  # Add dummy volume if not available

            # Detect structure
            structure_data = MarketStructureDetector.detect_structure(df)

            if not structure_data:
                return None

            # Save to database
            # Convert numeric values to Decimal, keeping None as is
            defaults = {}
            for k, v in structure_data.items():
                if v is None:
                    defaults[k] = None
                elif isinstance(v, (int, float)) and k != "trend_strength":
                    defaults[k] = Decimal(str(v))
                else:
                    defaults[k] = v

            structure_obj, created = MarketStructure.objects.update_or_create(
                index=self.index, date=today, interval="5m", defaults=defaults
            )

            return structure_obj

        except Exception as e:
            print(f"Error updating market structure: {e}")
            return None

    def calculate_safety_score(self) -> Optional[OptionBuyerSafetyScore]:
        """Calculate overall safety score"""
        try:
            today = date.today()

            # Get latest indicators
            atr_obj = ATRIndicator.objects.filter(index=self.index, date=today).first()

            vix_obj = VIXIndicator.objects.filter(date=today).first()

            oi_obj = (
                OpenInterestData.objects.filter(index=self.index)
                .order_by("-timestamp")
                .first()
            )

            iv_obj = (
                ImpliedVolatilityData.objects.filter(index=self.index)
                .order_by("-timestamp")
                .first()
            )

            structure_obj = MarketStructure.objects.filter(
                index=self.index, date=today
            ).first()

            # Check if we have all data
            if not all([atr_obj, vix_obj, oi_obj, iv_obj, structure_obj]):
                print("Missing indicator data for safety calculation")
                return None

            # Convert to dicts
            atr_data = {
                "atr_14": float(atr_obj.atr_14),
                "volatility_state": atr_obj.volatility_state,
                "vs_average": float(atr_obj.vs_average),
                "atr_percentage": float(atr_obj.atr_percentage),
                "safe_for_buying": atr_obj.safe_for_buying,
            }

            vix_data = {
                "vix_value": float(vix_obj.vix_value),
                "vix_state": vix_obj.vix_state,
                "trend": vix_obj.trend,
                "vix_change_percent": float(vix_obj.vix_change_percent),
            }

            oi_data = {
                "pcr_oi": float(oi_obj.pcr_oi),
                "sentiment": oi_obj.sentiment,
                "oi_interpretation": oi_obj.oi_interpretation,
            }

            iv_data = {
                "avg_atm_iv": float(iv_obj.avg_atm_iv),
                "iv_state": iv_obj.iv_state,
                "iv_trend": iv_obj.iv_trend,
                "iv_crush_detected": iv_obj.iv_crush_detected,
                "iv_rank": float(iv_obj.iv_rank),
            }

            structure_data = {
                "structure_type": structure_obj.structure_type,
                "trend_strength": structure_obj.trend_strength,
                "avoid_trading": structure_obj.avoid_trading,
            }

            # Calculate safety score using engine
            safety_result = OptionBuyerSafetyEngine.evaluate_safety(
                atr_data=atr_data,
                vix_data=vix_data,
                oi_data=oi_data,
                iv_data=iv_data,
                structure_data=structure_data,
                index=self.index,
            )

            # Save to database
            now = timezone.now()
            safety_obj = OptionBuyerSafetyScore.objects.create(
                index=self.index,
                timestamp=now,
                date=today,
                atr_score=safety_result["atr_score"],
                vix_score=safety_result["vix_score"],
                oi_score=safety_result["oi_score"],
                iv_score=safety_result["iv_score"],
                structure_score=safety_result["structure_score"],
                overall_score=safety_result["overall_score"],
                verdict=safety_result["verdict"],
                risk_level=safety_result["risk_level"],
                suggested_side=safety_result["suggested_side"],
                reasoning=safety_result["reasoning"],
                positive_factors=safety_result["positive_factors"],
                negative_factors=safety_result["negative_factors"],
                confidence_level=safety_result["confidence_level"],
                atr_data=atr_obj,
                vix_data=vix_obj,
                oi_data=oi_obj,
                iv_data=iv_obj,
                structure_data=structure_obj,
            )

            return safety_obj

        except Exception as e:
            print(f"Error calculating safety score: {e}")
            return None
