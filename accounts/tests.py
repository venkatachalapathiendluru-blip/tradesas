import datetime
from decimal import Decimal
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from unittest.mock import patch, MagicMock

from accounts.models import Coupon

from accounts.sms_service import (
    send_sms,
    sms_morning_setup,
    sms_trade_alert,
    sms_iv_spike,
    notify_sms_morning,
    notify_sms_alert,
    notify_sms_iv_spike,
    SMS_INDICES,
)
from accounts.telegram_service import (
    fmt_setup_summary,
    fmt_alert,
    fmt_status,
    fmt_chain,
    notify_morning_setup,
    notify_alert,
    notify_iv_spike,
    VALID_INDICES as NOTIFY_INDICES,
)


class MockAlert:
    def __init__(
        self,
        index,
        direction,
        strike,
        entry_lo,
        entry_hi,
        target1,
        target2,
        stop_loss,
        confidence,
        bias,
        rr_ratio=1.5,
        reason="Test signal reason",
        vix_at_signal=15.0,
    ):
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
            },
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
            bias="BULLISH",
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
                bias="BEARISH",
            )
            notify_sms_alert(bank_alert)
            notify_sms_iv_spike("BANKNIFTY", 24.0, 47000.0)
            mock_send.assert_not_called()

    def test_telegram_indices_filtering(self):
        """Verify all 3 indices (NIFTY, SENSEX, BANKNIFTY) trigger Telegram broadcasts."""
        with patch("accounts.telegram_service.broadcast_to_index") as mock_broadcast, patch(
            "accounts.sms_service.send_sms"
        ) as mock_send_sms, patch("optionchain.data_cache.get") as mock_cache_get:

            mock_cache_get.return_value = self.sample_setup_data

            # NIFTY should trigger broadcast
            notify_morning_setup("NIFTY")
            self.assertGreaterEqual(mock_broadcast.call_count, 1)
            mock_broadcast.reset_mock()
            mock_send_sms.reset_mock()

            # NIFTY alert broadcast
            notify_alert(self.alert)
            self.assertGreaterEqual(mock_broadcast.call_count, 1)
            mock_broadcast.reset_mock()
            mock_send_sms.reset_mock()

            # SENSEX IV spike broadcast
            notify_iv_spike("SENSEX", 23.5, 73000.0)
            self.assertGreaterEqual(mock_broadcast.call_count, 1)
            mock_broadcast.reset_mock()
            mock_send_sms.reset_mock()

            # BANKNIFTY also supported (all 3 indices broadcast)
            notify_morning_setup("BANKNIFTY")
            self.assertGreaterEqual(mock_broadcast.call_count, 1)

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
        self.assertIn("<b>🔔 NIFTY", morning_msg)
        self.assertIn("🟢 <b>Bias: BULLISH</b>", morning_msg)
        self.assertIn("Spot      <b>₹22,000</b>", morning_msg)
        self.assertIn("VIX       <b>14.5</b>", morning_msg)
        self.assertIn("PCR       <b>1.15</b>", morning_msg)
        self.assertIn("Max Pain  <b>22,000</b>", morning_msg)
        self.assertIn("📈 <b>BUY NIFTY 22000 CE  @  ₹150.00</b>", morning_msg)

        alert_msg = fmt_alert(self.alert)
        self.assertIn("NIFTY", alert_msg)
        self.assertIn("22000", alert_msg)
        self.assertIn("145", alert_msg)  # entry lo
        self.assertIn("150", alert_msg)  # entry hi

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
            "vix": 16.0,
        }
        dict_alert_msg = fmt_alert(dict_alert)
        self.assertIn("SENSEX", dict_alert_msg)
        self.assertIn("73000", dict_alert_msg)
        self.assertIn("450", dict_alert_msg)


class CouponCheckoutTests(TestCase):
    """
    Coupons must be fail-explicit: an invalid, expired, inapplicable, or
    recurring-plan coupon is rejected with a real error instead of being
    silently dropped (which used to charge full price after the UI displayed
    a discount). Recurring plans can't be discounted here — only Lifetime.
    """

    def setUp(self):
        self.user = User.objects.create_user("carl", password="x", email="carl@x.com")
        self.client.force_login(self.user)
        from accounts.views import PLAN_PRICES
        self.lifetime_paise = PLAN_PRICES["lifetime"]
        self.coupon = Coupon.objects.create(
            code="TEST50",
            discount_type="pct",
            discount_value=50,
            applicable_plans="lifetime",
        )

    # ── roulette coupon_validate ──────────────────────────────────────────

    def test_validate_ok_for_lifetime(self):
        r = self.client.get("/coupon/validate/?code=TEST50&plan=lifetime")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["valid"])

    def test_validate_rejects_recurring_plan(self):
        r = self.client.get("/coupon/validate/?code=TEST50&plan=monthly")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(r.json()["valid"])

    def test_validate_rejects_unknown_code(self):
        r = self.client.get("/coupon/validate/?code=NOPE999&plan=lifetime")
        self.assertEqual(r.status_code, 404)
        self.assertFalse(r.json()["valid"])

    # ── razorpay_subscribe ────────────────────────────────────────────────

    @override_settings(RAZORPAY_KEY_ID="rzp_test_1", RAZORPAY_KEY_SECRET="sk_test_1")
    def test_lifetime_coupon_discount_applied(self):
        client_mock = MagicMock()
        client_mock.order.create.return_value = {"id": "order_x", "amount": 2249950}
        with patch("accounts.views._get_razorpay_client", return_value=client_mock):
            r = self.client.post(
                "/payment/subscribe/",
                data='{"plan":"lifetime","coupon_code":"TEST50"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200)
        expected = int(self.lifetime_paise * 50 / 100)
        call_args = client_mock.order.create.call_args[0][0]
        self.assertEqual(call_args["amount"], expected)
        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.used_count, 1)

    @override_settings(RAZORPAY_KEY_ID="rzp_test_1", RAZORPAY_KEY_SECRET="sk_test_1")
    def test_coupon_on_recurring_plan_rejected(self):
        client_mock = MagicMock()
        with patch("accounts.views._get_razorpay_client", return_value=client_mock):
            r = self.client.post(
                "/payment/subscribe/",
                data='{"plan":"monthly","coupon_code":"TEST50"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 400)
        self.assertIn("not valid for the monthly plan", r.json()["error"])
        client_mock.order.create.assert_not_called()
        client_mock.subscription.create.assert_not_called()

    @override_settings(RAZORPAY_KEY_ID="rzp_test_1", RAZORPAY_KEY_SECRET="sk_test_1")
    def test_unknown_coupon_rejected_not_silent(self):
        client_mock = MagicMock()
        with patch("accounts.views._get_razorpay_client", return_value=client_mock):
            r = self.client.post(
                "/payment/subscribe/",
                data='{"plan":"lifetime","coupon_code":"FAKE123"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 400)
        self.assertIn("invalid or expired", r.json()["error"])
        client_mock.order.create.assert_not_called()

    @override_settings(RAZORPAY_KEY_ID="rzp_test_1", RAZORPAY_KEY_SECRET="sk_test_1")
    def test_coupon_inapplicable_to_lifetime_rejected(self):
        self.coupon.applicable_plans = "monthly,yearly"
        self.coupon.save()
        client_mock = MagicMock()
        with patch("accounts.views._get_razorpay_client", return_value=client_mock):
            r = self.client.post(
                "/payment/subscribe/",
                data='{"plan":"lifetime","coupon_code":"TEST50"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 400)
        client_mock.order.create.assert_not_called()
