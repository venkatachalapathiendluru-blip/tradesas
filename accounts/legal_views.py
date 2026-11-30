"""Legal & contact pages required before taking paid subscriptions (Razorpay
activation asks for Terms, Privacy, Refund/Cancellation and Contact pages;
an F&O signal service also needs a risk disclosure). Public — no login.

Details come from Django Admin → Site settings (accounts.SiteSettings). A
value still in [brackets] is a dummy: it is passed to the template as empty,
so the page shows a visible "to be filled" marker — never the dummy itself.
"""
from django.http import Http404
from django.shortcuts import render

from accounts.models import get_site_settings, is_placeholder

PAGES = {
    "terms": "Terms of Service",
    "privacy": "Privacy Policy",
    "refund": "Refund & Cancellation Policy",
    "risk-disclosure": "Risk Disclosure",
    "contact": "Contact & Grievances",
}


def _real(value):
    return "" if is_placeholder(value) else value


def legal_context():
    s = get_site_settings()
    return {
        "brand": s.brand,
        "company": _real(s.company_name),
        "address": _real(s.address),
        "email": s.support_email,
        "phone": _real(s.support_phone),
        "grievance_officer": _real(s.grievance_officer),
        "sebi_ra_number": _real(s.sebi_ra_number),
        "jurisdiction": _real(s.jurisdiction),
        "updated": s.legal_updated.strftime("%-d %B %Y") if s.legal_updated else "",
        "reviewed": s.legal_reviewed,
    }, s.missing


def legal_page(request, slug):
    if slug not in PAGES:
        raise Http404
    legal, missing = legal_context()
    return render(request, f"accounts/legal/{slug.replace('-', '_')}.html", {
        "title": PAGES[slug], "slug": slug, "pages": PAGES, "L": legal, "missing": missing,
    })
