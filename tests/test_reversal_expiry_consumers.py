"""Expiry consumer contracts, pinned to dates and without market-data I/O."""

from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from marketdata import expiry_calendar as calendar
from option_reversal import calculators, expiry_helper, option_utils


@pytest.fixture
def pinned_today():
    today = date(2026, 9, 14)
    with patch.object(calendar, "_today", return_value=today), \
         patch.object(expiry_helper, "date", wraps=date) as helper_date, \
         patch.object(calculators, "date", wraps=date) as calculator_date, \
         patch.object(option_utils, "datetime", wraps=datetime) as utils_datetime:
        helper_date.today.return_value = today
        calculator_date.today.return_value = today
        utils_datetime.now.return_value = datetime(2026, 9, 14, 12)
        yield today


@pytest.mark.parametrize("index,expected", [
    ("NIFTY", date(2026, 9, 15)),
    ("SENSEX", date(2026, 9, 17)),
    ("BANKNIFTY", date(2026, 9, 29)),
])
def test_default_and_list_consumers_agree(pinned_today, index, expected):
    assert expiry_helper.get_nearest_expiry(index=index) == expected
    assert option_utils.get_nearest_expiry(index) == expected
    dates = expiry_helper.get_next_n_expiries(index, 6)
    assert option_utils.get_next_expiry_dates(index, 6) == dates
    assert [calendar.expiry_str(d) for d in dates] == calendar.expiry_list(
        index, today=pinned_today, count=6
    )
    assert dates == sorted(set(dates))
    assert expiry_helper.get_auto_expiry_for_view(None, index)[0] == expected
    assert expiry_helper.get_auto_expiry_for_view("invalid", index)[0] == expected


@pytest.mark.parametrize("index,today,expected", [
    ("NIFTY", date(2026, 9, 14), date(2026, 9, 15)),
    ("NIFTY", date(2026, 9, 15), date(2026, 9, 15)),
    ("NIFTY", date(2026, 9, 16), date(2026, 9, 22)),
    ("NIFTY", date(2026, 11, 6), date(2026, 11, 9)),
    ("NIFTY", date(2026, 11, 9), date(2026, 11, 9)),
    ("SENSEX", date(2026, 1, 9), date(2026, 1, 14)),
    ("SENSEX", date(2026, 9, 17), date(2026, 9, 17)),
    ("BANKNIFTY", date(2026, 9, 30), date(2026, 10, 27)),
    ("BANKNIFTY", date(2026, 11, 1), date(2026, 11, 23)),
    ("BANKNIFTY", date(2026, 12, 30), date(2027, 1, 26)),
])
def test_reference_date_holidays_and_rollover(index, today, expected):
    assert expiry_helper.get_nearest_expiry(today, index) == expected
    dates = expiry_helper.get_next_n_expiries(index, 6, today)
    assert dates[0] == expected
    assert len(set(dates)) == 6
    assert [calendar.expiry_str(d) for d in dates] == calendar.expiry_list(
        index, today=today, count=6
    )
    assert expiry_helper.days_to_expiry(expected, today) == calendar.dte_from_expiry(
        expected, today=today
    )


def test_september_holiday_does_not_move_tuesday():
    assert calendar.is_nse_holiday(date(2026, 9, 14))
    assert calendar.is_trading_day(date(2026, 9, 15))
    assert expiry_helper.days_to_expiry(date(2026, 9, 15), date(2026, 9, 14)) == 1
    assert expiry_helper.days_to_expiry(date(2026, 9, 15), date(2026, 9, 15)) == 0


@pytest.mark.parametrize("index,strength,expected", [
    ("NIFTY", "STRONG", date(2026, 9, 15)),
    ("NIFTY", "MODERATE", date(2026, 9, 22)),
    ("NIFTY", "WEAK", date(2026, 9, 29)),
    ("SENSEX", "STRONG", date(2026, 9, 17)),
    ("SENSEX", "MODERATE", date(2026, 9, 24)),
    ("SENSEX", "WEAK", date(2026, 9, 24)),
    ("BANKNIFTY", "STRONG", date(2026, 9, 29)),
    ("BANKNIFTY", "MODERATE", date(2026, 10, 27)),
    ("BANKNIFTY", "WEAK", date(2026, 9, 29)),
])
def test_recommendation_keeps_strength_selection(pinned_today, index, strength, expected):
    assert calculators.recommend_expiry(strength, index=index) == (
        expected, calendar.dte_to_expiry(expected, today=pinned_today)
    )


def test_legacy_signatures_and_explicit_iso_selection(pinned_today):
    assert calculators.recommend_expiry() == (date(2026, 9, 22), 8)
    assert calculators.recommend_expiry("STRONG") == (date(2026, 9, 15), 1)
    assert expiry_helper.get_monthly_expiry(pinned_today) == date(2026, 9, 24)
    assert expiry_helper.get_next_n_expiries(count=0) == []
    assert option_utils.get_next_expiry_dates("NIFTY", count=0) == []
    assert expiry_helper.get_auto_expiry_for_view("2026-09-22") == (
        date(2026, 9, 22), "22 Sep 2026 (Tue)"
    )


@pytest.mark.parametrize("index,today,expected", [
    ("NIFTY", date(2026, 9, 30), date(2026, 10, 27)),
    ("SENSEX", date(2026, 12, 31), date(2026, 12, 31)),
    ("NIFTY", date(2026, 12, 30), date(2027, 1, 26)),
    ("BANKNIFTY", date(2026, 11, 1), date(2026, 11, 23)),
])
def test_monthly_selection_uses_canonical_calendar(index, today, expected):
    assert expiry_helper.get_monthly_expiry(today, index) == expected
    with patch.object(calculators, "date", wraps=date) as clock:
        clock.today.return_value = today
        assert calculators.recommend_expiry("WEAK", index) == (
            expected, calendar.dte_to_expiry(expected, today=today)
        )


def test_expiry_day_and_past_dte():
    assert expiry_helper.is_expiry_day(date(2026, 9, 15))
    assert not expiry_helper.is_expiry_day(date(2026, 9, 17))
    assert expiry_helper.is_expiry_day(date(2026, 9, 17), "SENSEX")
    assert expiry_helper.is_expiry_day(date(2026, 11, 9))
    assert not expiry_helper.is_expiry_day(date(2026, 11, 10))
    assert expiry_helper.days_to_expiry(date(2026, 9, 8), date(2026, 9, 14)) == 0


def test_price_consumer_uses_selected_expiry_without_changing_multipliers(pinned_today):
    expiry = option_utils.get_nearest_expiry("NIFTY")
    with patch.object(option_utils, "get_option_premium_with_fallback",
                      return_value=Decimal("100")) as premium:
        result = option_utils.calculate_entry_target_sl_with_expiry(
            "NIFTY", expiry, 25000, "CE", 25000, "Bullish"
        )
    premium.assert_called_once_with("NIFTY", expiry, 25000, "CE", 25000)
    assert result == {
        "entry_min": Decimal("90"), "entry_max": Decimal("110"),
        "target_1": Decimal("150"), "target_2": Decimal("200"),
        "target_3": Decimal("250"), "stop_loss": Decimal("50"),
        "current_premium": Decimal("100"),
    }
    assert option_utils.format_expiry_for_display(expiry) == "15-Sep-2026 (Tomorrow)"


def test_premium_fallback_receives_canonical_dte(pinned_today):
    expiry = option_utils.get_nearest_expiry("NIFTY")
    with patch.object(option_utils, "fetch_option_premium", return_value=None), \
         patch.object(option_utils, "calculate_theoretical_premium",
                      return_value=Decimal("100")) as estimate:
        option_utils.get_option_premium_with_fallback("NIFTY", expiry, 25000, "CE", 25000)
    assert estimate.call_args.kwargs["days_to_expiry"] == 1


@pytest.mark.parametrize("timezone", ["UTC", "Asia/Kolkata"])
@pytest.mark.parametrize("today", [
    date(2026, 9, 14), date(2026, 9, 15), date(2026, 9, 16),
    date(2026, 11, 6), date(2026, 11, 9), date(2026, 11, 10),
    date(2026, 1, 9),
])
def test_actual_frontend_expiry_matches_python(timezone, today):
    template = (Path(__file__).resolve().parents[1] /
                "marketdata/templates/marketdata/base_trading.html").read_text()
    fragment = template.split("const NSE_HOLIDAYS_2026", 1)[1].split("function setExpEl", 1)[0]
    script = """
const vm = require('vm');
const [source, tz, year, month, day] = JSON.parse(process.argv[1]);
process.env.TZ = tz;
class FixedDate extends Date {
  constructor(...args) { super(...(args.length ? args : [year, month - 1, day, 12])); }
}
const context = {Date: FixedDate};
vm.createContext(context);
vm.runInContext(source + ';result=[getExpiry(2),getExpiry(4)]', context);
console.log(JSON.stringify(context.result.map(x => ({
  date: [x.date.getFullYear(), x.date.getMonth()+1, x.date.getDate()], dte: x.dte
}))));
"""
    result = subprocess.run(
        ["node", "-e", script, json.dumps([
            "const NSE_HOLIDAYS_2026" + fragment, timezone,
            today.year, today.month, today.day,
        ])], check=True, capture_output=True, text=True, timeout=10,
    )
    for index, actual in zip(("NIFTY", "SENSEX"), json.loads(result.stdout)):
        expected = calendar.next_expiry(index, today=today)
        assert date(*actual["date"]) == expected
        assert actual["dte"] == calendar.dte_to_expiry(expected, today=today)
