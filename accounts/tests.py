import datetime
from decimal import Decimal
from django.test import TestCase
from unittest.mock import patch, MagicMock

from accounts.sms_service import (
    send_sms,
    sms_morning_setup,
    sms_trade_alert,
    sms_iv_spike,
    notify_sms_morning,
    notify_sms_alert,
    notify_sms_iv_spike,
    SMS_INDICES
)
from accounts.telegram_service import (
    fmt_setup_summary,
    fmt_alert,
    fmt_status,
    fmt_chain,
    notify_morning_setup,
    notify_alert,
    notify_iv_spike,
    NOTIFY_INDICES
)


class MockAlert:
    def __init__(self, index, direction, strike, entry_lo, entry_hi, target1, target2, stop_loss, confidence, bias, rr_ratio=1.5, reason="Test signal reason", vix_at_signal=15.0):
        self.index = index
        self.direction = direction
        self.strike = strike
        self.entry_lo = entry_lo
        self.entry_hi = entry_hi
        self.target1 = target1
        self.target2 = target2
        self.stop_loss = stop_loss
        self.confidence = confidence
        self.bias = bias
        self.rr_ratio = rr_ratio
        self.reason = reason
        self.vix_at_signal = vix_at_signal


class NotificationServiceTests(TestCase):
    def setUp(self):
        self.sample_setup_data = {
            "spot": 22000.5,
            "vix": 14.5,
            "pcr": 1.15,
            "max_pain": 22000,
            "straddle": 180.25,
            "atm_iv": 15.2,
            "ts": "10:00 AM",
            "signal": {
                "direction_bias": "BULLISH",
                "direction": "CE",
                "strike": 22000,
                "premium": 150.0,
                "confidence": 75,
                "confidence_label": "HIGH",
                "sl": 100.0,
                "t1": 200.0,
                "t2": 250.0,
                "breakeven": 22150,
                "ce_wall": 5000000,
                "pe_wall": 6000000,
            }
        }
        self.alert = MockAlert(
            index="NIFTY",
            direction="CE",
            strike=22000,
            entry_lo=145.0,
            entry_hi=150.0,
            target1=180.0,
            target2=210.0,
            stop_loss=120.0,
            confidence=80,
            bias="BULLISH"
        )

    def test_sms_indices_filtering(self):
        """Ensure only NIFTY and SENSEX indices trigger SMS notifications."""
        self.assertEqual(SMS_INDICES, {"NIFTY", "SENSEX"})

        with patch("accounts.sms_service.send_sms") as mock_send:
            # SENSEX and NIFTY should trigger SMS
            notify_sms_morning("NIFTY", self.sample_setup_data)
            notify_sms_morning("SENSEX", self.sample_setup_data)
            self.assertEqual(mock_send.call_count, 2)
            mock_send.reset_mock()

            notify_sms_alert(self.alert)
            self.assertEqual(mock_send.call_count, 1)
            mock_send.reset_mock()

            notify_sms_iv_spike("NIFTY", 23.5, 22000.0)
            self.assertEqual(mock_send.call_count, 1)
            mock_send.reset_mock()

            # BANKNIFTY should not trigger SMS
            notify_sms_morning("BANKNIFTY", self.sample_setup_data)
            bank_alert = MockAlert(
                index="BANKNIFTY",
                direction="PE",
                strike=47000,
                entry_lo=350,
                entry_hi=360,
                target1=420,
                target2=480,
                stop_loss=300,
                confidence=70,
                bias="BEARISH"
            )
            notify_sms_alert(bank_alert)
            notify_sms_iv_spike("BANKNIFTY", 24.0, 47000.0)
            mock_send.assert_not_called()

    def test_telegram_indices_filtering(self):
        """Ensure only NIFTY and SENSEX indices trigger Telegram broadcasts."""
        self.assertEqual(NOTIFY_INDICES, {"NIFTY", "SENSEX"})

        with patch("accounts.telegram_service.broadcast") as mock_broadcast, \
             patch("accounts.sms_service.send_sms") as mock_send_sms, \
             patch("optionchain.data_cache.get") as mock_cache_get:
            
            # Setup cache mock for setup trigger
            mock_cache_get.return_value = self.sample_setup_data

            # SENSEX and NIFTY should trigger Telegram broadcast + SMS send_sms
            notify_morning_setup("NIFTY")
            self.assertEqual(mock_broadcast.call_count, 1)
            self.assertEqual(mock_send_sms.call_count, 1)
            mock_broadcast.reset_mock()
            mock_send_sms.reset_mock()

            notify_alert(self.alert)
            self.assertEqual(mock_broadcast.call_count, 1)
            self.assertEqual(mock_send_sms.call_count, 1)
            mock_broadcast.reset_mock()
            mock_send_sms.reset_mock()

            notify_iv_spike("SENSEX", 23.5, 73000.0)
            self.assertEqual(mock_broadcast.call_count, 1)
            self.assertEqual(mock_send_sms.call_count, 1)
            mock_broadcast.reset_mock()
            mock_send_sms.reset_mock()

            # BANKNIFTY should not trigger Telegram or SMS
            notify_morning_setup("BANKNIFTY")
            bank_alert = MockAlert(
                index="BANKNIFTY",
                direction="PE",
                strike=47000,
                entry_lo=350,
                entry_hi=360,
                target1=420,
                target2=480,
                stop_loss=300,
                confidence=70,
                bias="BEARISH"
            )
            notify_alert(bank_alert)
            notify_iv_spike("BANKNIFTY", 24.0, 47000.0)

            mock_broadcast.assert_not_called()
            mock_send_sms.assert_not_called()

    def test_sms_formatting(self):
        """Verify the formatted outputs for SMS alerts are concise and correct."""
        morning_msg = sms_morning_setup("NIFTY", self.sample_setup_data)
        self.assertIn("NIFTY MORNING SETUP", morning_msg)
        self.assertIn("Bias:BULLISH 75%", morning_msg)
        self.assertIn("Spot:22000 VIX:14.5 PCR:1.15", morning_msg)
        self.assertIn("Trade:BUY CE 22000 @150", morning_msg)
        self.assertIn("SL:100 T1:200", morning_msg)
        self.assertLessEqual(len(morning_msg), 320)

        alert_msg = sms_trade_alert(self.alert)
        self.assertIn("ALERT: NIFTY CE 22000", alert_msg)
        self.assertIn("Bias:BULLISH Conf:80%", alert_msg)
        self.assertIn("Entry:145-150", alert_msg)
        self.assertIn("T1:180 T2:210 SL:120", alert_msg)
        self.assertLessEqual(len(alert_msg), 320)

        spike_msg = sms_iv_spike("NIFTY", 23.5, 22000.0)
        self.assertIn("CAUTION: NIFTY IV SPIKE", spike_msg)
        self.assertIn("ATM IV:23.5% (danger >22)", spike_msg)
        self.assertIn("Spot:22000", spike_msg)
        self.assertLessEqual(len(spike_msg), 320)

    def test_telegram_formatting(self):
        """Verify the clean formatted outputs for Telegram are correct."""
        morning_msg = fmt_setup_summary("NIFTY", self.sample_setup_data)
        self.assertIn("<b>🔔 NIFTY F&amp;O Setup", morning_msg)
        self.assertIn("🟢 <b>Bias: BULLISH</b>", morning_msg)
        self.assertIn("Spot      <b>₹22,000</b>", morning_msg)
        self.assertIn("VIX       <b>14.5</b>", morning_msg)
        self.assertIn("PCR       <b>1.15</b>", morning_msg)
        self.assertIn("Max Pain  <b>22,000</b>", morning_msg)
        self.assertIn("📈 <b>BUY NIFTY 22000 CE  @  ₹150.00</b>", morning_msg)

        alert_msg = fmt_alert(self.alert)
        self.assertIn("⚡ TRADE ALERT  —  NIFTY", alert_msg)
        self.assertIn("🟢 BUY CALL (CE)", alert_msg)
        self.assertIn("Strike: 22000", alert_msg)
        self.assertIn("Entry     <b>₹145.00 – ₹150.00</b>", alert_msg)
        self.assertIn("Target 1  <b>₹180.00</b>", alert_msg)
        self.assertIn("Stop Loss <b>₹120.00</b>", alert_msg)

        # Test dictionary-based alert argument to fmt_alert
        dict_alert = {
            "index": "SENSEX",
            "direction": "PE",
            "strike": 73000,
            "entry_lo": 450.0,
            "entry_hi": 460.0,
            "target1": 550.0,
            "target2": 650.0,
            "stop_loss": 380.0,
            "confidence": 90,
            "bias": "BEARISH",
            "rr_ratio": 2.0,
            "reason": "Technical breakdown",
            "vix": 16.0
        }
        dict_alert_msg = fmt_alert(dict_alert)
        self.assertIn("⚡ TRADE ALERT  —  SENSEX", dict_alert_msg)
        self.assertIn("🔴 BUY PUT (PE)", dict_alert_msg)
        self.assertIn("Strike: 73000", dict_alert_msg)
        self.assertIn("Entry     <b>₹450.00 – ₹460.00</b>", dict_alert_msg)
