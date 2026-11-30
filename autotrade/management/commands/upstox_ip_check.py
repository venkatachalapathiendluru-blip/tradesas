"""Show which public IP Upstox will see for ORDER calls — never places an order.

    venv/bin/python manage.py upstox_ip_check            # show only
    venv/bin/python manage.py upstox_ip_check --record   # also unlock live entries

Direct IP = this machine. Order IP = through UPSTOX_ORDER_PROXY when set (a
static-IP server); that is the IP to register as the static IP in the Upstox
developer app (SEBI retail-algo rule: API orders only from a registered IP).

--record: when the IP measured on the current order route equals
UPSTOX_ORDER_EGRESS_IP, store a 6-hour verification that
live_policy.order_egress_block() requires in production; any mismatch or
failure deletes it, so live entries stay refused. It never proves Upstox has
the IP registered — only the Upstox app shows that.
"""
import requests
from django.core.management.base import BaseCommand

from autotrade.services.upstox_orders import order_proxy

IP_URL = "https://api.ipify.org"
UPSTOX_PING = "https://api.upstox.com/v2/user/profile"   # 401 without a token = reachable


class Command(BaseCommand):
    help = "Show the public IP Upstox sees for order calls (direct vs UPSTOX_ORDER_PROXY)."

    def _ip(self, proxies=None):
        try:
            return requests.get(IP_URL, proxies=proxies, timeout=10).text.strip()
        except Exception as exc:
            return f"unreachable ({type(exc).__name__})"

    def add_arguments(self, parser):
        parser.add_argument("--record", action="store_true",
                            help="store the verification live entries need (only on an exact IP match)")

    def _record(self, measured, route):
        import ipaddress
        import time

        from django.conf import settings
        from django.core.cache import cache

        from autotrade.services.live_policy import EGRESS_VERIFIED_KEY, EGRESS_VERIFIED_TTL

        expected = str(getattr(settings, "UPSTOX_ORDER_EGRESS_IP", "") or "").strip()
        try:
            ipaddress.ip_address(measured)
            ok = bool(expected) and measured == expected
        except ValueError:
            ok = False
        if not ok:
            cache.delete(EGRESS_VERIFIED_KEY)
            self.stdout.write(self.style.ERROR(
                f"NOT recorded: measured {measured!r} on the {route} route, "
                f"UPSTOX_ORDER_EGRESS_IP is {expected or 'not set'!r} — live entries stay refused."))
            return
        cache.set(EGRESS_VERIFIED_KEY, {"ip": measured, "route": route, "at": time.time()},
                  EGRESS_VERIFIED_TTL)
        self.stdout.write(self.style.SUCCESS(
            f"Recorded: {route} order route leaves from {measured} (valid {EGRESS_VERIFIED_TTL // 3600} h)."))

    def handle(self, *a, **o):
        direct = self._ip()
        self.stdout.write(f"Direct public IPv4 : {direct}  (home connections change — not registrable)")
        proxy = order_proxy()
        if not proxy:
            self.stdout.write(self.style.WARNING(
                "UPSTOX_ORDER_PROXY is not set — orders go out on the direct IP above."))
            if o.get("record"):
                self._record(direct, "direct")
            return
        shown = proxy.split("@")[-1]
        proxies = {"https": proxy, "http": proxy}
        ip = self._ip(proxies)
        self.stdout.write(f"Order IP via proxy  : {ip}  (proxy {shown}) → register THIS in the Upstox app")
        if o.get("record"):
            self._record(ip, "proxy")
        try:
            r = requests.get(UPSTOX_PING, proxies=proxies, timeout=10)
            ok = r.status_code in (200, 401)
            self.stdout.write((self.style.SUCCESS if ok else self.style.ERROR)(
                f"Upstox reachable through proxy: HTTP {r.status_code}"
                + (" (401 without a token is expected)" if r.status_code == 401 else "")))
        except Exception as exc:
            self.stdout.write(self.style.ERROR(f"Upstox NOT reachable through proxy: {type(exc).__name__}"))
