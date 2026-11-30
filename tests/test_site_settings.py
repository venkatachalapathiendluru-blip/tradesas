"""Admin-editable site settings (accounts.SiteSettings): legal details, SEBI
number, legal review and plan prices — 20 Oct 2026."""
from unittest import mock

import pytest
from django.core.exceptions import ValidationError

from accounts.context_processors import _inr, plan_prices
from accounts.models import SiteSettings, get_site_settings, is_placeholder


@pytest.fixture
def site(db):
    from django.core.cache import cache

    from accounts.models import SITE_SETTINGS_CACHE_KEY

    SiteSettings.objects.all().delete()
    cache.delete(SITE_SETTINGS_CACHE_KEY)
    yield get_site_settings()
    cache.delete(SITE_SETTINGS_CACHE_KEY)


def test_placeholders():
    assert is_placeholder("") and is_placeholder("[Company name]")
    assert not is_placeholder("Acme Pvt Ltd") and not is_placeholder("INH000012345")


def test_seeded_with_bracketed_dummies_and_current_prices(site):
    assert site.company_name.startswith("[") and site.sebi_ra_number == "[INH000000000]"
    assert (site.price_monthly, site.price_yearly, site.price_lifetime) == (2999, 27999, 44999)
    assert "company_name" in site.missing and "sebi_ra_number" in site.missing


def test_singleton(site):
    SiteSettings(brand="X").save()
    assert SiteSettings.objects.count() == 1 and get_site_settings().brand == "X"


def test_sebi_number_must_be_real_format_or_placeholder(site):
    site.sebi_ra_number = "INH000012345"
    site.full_clean()
    for bad in ("12345", "INH12", "SEBI-RA-1", "INA000012345"):
        site.sebi_ra_number = bad
        with pytest.raises(ValidationError):
            site.full_clean()


def test_price_math_matches_current_pages():
    p = plan_prices(2999, 27999, 44999)
    assert (p["monthly_day"], p["yearly_month"], p["yearly_day"], p["yearly_save"]) == ("100", "2,333", "77", "7,989")
    assert p["yearly_save_pct"] == 22 and p["lifetime_breakeven_months"] == 19
    assert _inr(125000) == "1,25,000" and _inr(999) == "999"


def test_charged_amount_follows_admin_price(site):
    from accounts.views import PLAN_PRICES, _plan_amount

    site.price_monthly = 1499
    site.save()
    assert _plan_amount("monthly") == 149900
    assert _plan_amount("pro") == PLAN_PRICES["pro"]  # legacy plans unchanged


def test_new_price_gets_a_new_razorpay_plan(site, monkeypatch):
    from accounts import views

    monkeypatch.setenv("RAZORPAY_PLAN_MONTHLY_ID", "plan_env_default")
    client = mock.Mock()
    client.plan.create.return_value = {"id": "plan_1499"}
    assert views._razorpay_plan_id(client, "monthly", 299900) == "plan_env_default"  # default price
    assert views._razorpay_plan_id(client, "monthly", 149900) == "plan_1499"
    assert client.plan.create.call_args.args[0]["item"]["amount"] == 149900
    assert views._razorpay_plan_id(client, "monthly", 149900) == "plan_1499"  # reused, not re-created
    assert client.plan.create.call_count == 1


def test_legal_pages_never_show_dummies(client, site):
    r = client.get("/contact/")
    body = r.content.decode()
    assert r.status_code == 200 and "[Registered" not in body and "to be filled" in body
    site.company_name, site.sebi_ra_number = "Acme Analytics Pvt Ltd", "INH000012345"
    site.save()
    body = client.get("/contact/").content.decode()
    assert "Acme Analytics Pvt Ltd" in body and "INH000012345" in body
    assert "INH000012345" in client.get("/risk-disclosure/").content.decode()


def test_pricing_page_shows_admin_price(client, site):
    site.price_monthly = 1499
    site.save()
    body = client.get("/pricing/").content.decode()
    assert "₹1,499" in body and "₹2,999" not in body
