"""manage.py vix_feed_check — read-only check that Upstox is supplying India VIX.

Run AFTER the authorised staff login at /marketdata/upstox/auth/ (this command
never logs in, never asks for or prints credentials). It makes the same
read-only market-quote request the app uses and prints only:

  VIX value · source · quote time (IST) · age · status (available/stale/unavailable)
  plus non-secret error details (HTTP status, Upstox error code/message).

Exit codes: 0 = verified (Upstox returned a current VIX)
            1 = not verified (no VIX / stale / provider error)
            2 = no platform Upstox token present (log in first)
"""
import re

from django.core.management.base import BaseCommand

_SECRETISH = re.compile(r"(?i)(bearer\s+)\S+|(token[\"'=:\s]+)[A-Za-z0-9._-]{8,}")


def _clean(text) -> str:
    return _SECRETISH.sub(lambda m: (m.group(1) or m.group(2)) + "[redacted]", str(text))[:300]


class Command(BaseCommand):
    help = "Read-only India VIX live-feed verification (Upstox primary, NSE fallback shown separately)."

    def add_arguments(self, parser):
        parser.add_argument("--index", default="NIFTY")

    def handle(self, *args, **opts):
        from optionchain import upstox as U
        from optionchain import vix as V

        out = self.stdout.write
        out(f"India VIX feed check — {V.observed_ist(V.VixReading(1.0, 'clock', V.now()))} IST")

        # 1. token present? (presence only — never printed, never validated by login)
        if not U.get_access_token():
            out("Upstox platform token: NOT PRESENT — log in as staff at /marketdata/upstox/auth/ first.")
            out("RESULT: NOT VERIFIED (no token)")
            raise SystemExit(2)
        out("Upstox platform token: present (not shown)")

        # 2. the app's own quote call
        q = U.fetch_market_quotes(opts["index"])
        if q and q.get("vix") is not None:
            r = V.reading(q.get("vix"), "upstox", q.get("vix_observed_at"))
            f = V.display_fields(r)
            out(f"Upstox VIX: {f['vix_last']} · source upstox · quote time {f['vix_observed_ist']} IST · "
                f"age {f['vix_age_s']} s · status {f['vix_status']}")
            verified = f["vix_status"] == V.AVAILABLE
        else:
            verified = False
            out("Upstox VIX: none in the quote response" if q else "Upstox quotes: no usable response")
            # non-secret diagnostics: HTTP status and Upstox error code/message only
            try:
                r = U._session().get(f"{U.BASE_URL}/market-quote/quotes",
                                     params=[("symbol", U.VIX_KEY)], headers=U._headers(), timeout=5)
                body = {}
                try:
                    body = r.json()
                except Exception:
                    pass
                errs = body.get("errors") or []
                e0 = errs[0] if errs else {}
                out(_clean(f"  diagnostic: HTTP {r.status_code} · status {body.get('status')} · "
                           f"error {e0.get('errorCode') or e0.get('error_code') or '-'}: "
                           f"{e0.get('message') or '-'} · keys {sorted((body.get('data') or {}).keys())}"))
            except Exception as exc:
                out(_clean(f"  diagnostic: {type(exc).__name__}: {exc}"))

        # 3. what the app is publishing, and the NSE fallback (shown separately)
        try:
            from optionchain import data_cache

            pf = V.display_fields(V.from_payload(data_cache.get(opts["index"])))
            out(f"App cache ({opts['index']}): vix {pf['vix_display']} · status {pf['vix_status']} · "
                f"source {pf['vix_source']} · observed {pf['vix_observed_ist']} · age {pf['vix_age_s']} s")
        except Exception as exc:
            out(_clean(f"App cache: unreadable ({type(exc).__name__})"))
        try:
            from optionchain.services import fetch_fallback_vix_reading

            nf = V.display_fields(fetch_fallback_vix_reading())
            out(f"NSE fallback: {nf['vix_last']} · status {nf['vix_status']} · observed {nf['vix_observed_ist']}")
        except Exception as exc:
            out(_clean(f"NSE fallback: error {type(exc).__name__}"))

        if verified:
            out("RESULT: VERIFIED — Upstox returned a current India VIX")
            return
        out("RESULT: NOT VERIFIED — do not treat VIX as live")
        raise SystemExit(1)
