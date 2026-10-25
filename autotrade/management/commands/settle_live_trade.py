"""
Settle a live trade that blocks new live entries (services.live_policy) using
facts the operator read from the broker — never a guessed price.

Why (24 Oct 2026): unresolved states (unpriced close, P&L booked before the
entry fill was confirmed, a lost exit SELL, a kill-switch position, an
unknown T1 SELL) correctly block every live entry, but settling them meant
hand-editing rows in the admin, where the daily loss limit was easy to get
wrong. This command applies the same arithmetic as tasks._close_trade.

Dry run by default; ``--apply`` writes. ``--evidence`` (broker order id /
screenshot reference) is required and is stored in the notes and the audit log.

  manage.py settle_live_trade 123 --entry-fill 104.5 --evidence "BUY 2410..."
  manage.py settle_live_trade 123 --exit-price 118 --evidence "SELL 2410..." --apply
      (CLOSED with no exit price, or OPEN here but closed at the broker)
  manage.py settle_live_trade 123 --clear EXIT_SELL_UNKNOWN --evidence "TAX123 filled" --apply
  manage.py settle_live_trade 123 --t1-rejected --evidence "no TAT123 in order book" --apply
"""
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

CLEARABLE = ("EXIT_SELL_UNKNOWN", "KILL_UNRESOLVED", "PNL_BASIS_UNRESOLVED",
             "follow-up BUY outcome UNKNOWN", "PARTIAL_FOLLOWUP sent")


class Command(BaseCommand):
    help = "Settle a blocking live trade from broker evidence (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("trade_id", type=int)
        parser.add_argument("--entry-fill", type=Decimal, help="broker average BUY price")
        parser.add_argument("--exit-price", type=Decimal, help="broker average SELL price of the remainder")
        parser.add_argument("--clear", action="append", default=[], choices=CLEARABLE,
                            help="notes marker resolved at the broker")
        parser.add_argument("--t1-rejected", action="store_true",
                            help="the T1 SELL is confirmed absent/rejected at the broker")
        parser.add_argument("--evidence", required=True, help="broker order id(s) / reference")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **o):
        from autotrade.models import AutoTrade, AutoTradeProfile
        from autotrade.services.live_policy import account_entry_block

        evidence = o["evidence"].strip()
        if len(evidence) < 4:
            raise CommandError("--evidence must name the broker order(s) or reference")
        with transaction.atomic():
            t = AutoTrade.objects.select_for_update().filter(pk=o["trade_id"]).first()
            if t is None:
                raise CommandError("no such trade")
            if t.paper_trade:
                raise CommandError("paper trades are never settled here")
            changes, fields = [], set()
            booked_delta = Decimal("0")

            if o["entry_fill"] is not None:
                fill = o["entry_fill"]
                if fill <= 0:
                    raise CommandError("--entry-fill must be > 0")
                old_basis = Decimal(str(t.pnl_entry_price()))
                # P&L already booked on the old basis: re-base it on the fill.
                booked_qty = 0
                if t.status == "CLOSED" and t.exit_price is not None:
                    booked_qty = int(t.quantity)
                elif t.t1_exit_fill_qty_actual:
                    booked_qty = int(t.t1_exit_fill_qty_actual)
                booked_delta = ((old_basis - fill) * booked_qty).quantize(Decimal("0.01"))
                t.fill_price_actual = fill
                fields.add("fill_price_actual")
                if booked_delta:
                    t.pnl = (Decimal(str(t.pnl or 0)) + booked_delta).quantize(Decimal("0.01"))
                    fields.add("pnl")
                changes.append(f"entry fill {old_basis} → {fill}; booked P&L re-based by {booked_delta} "
                               f"on {booked_qty} qty")

            record_close = None
            if o["exit_price"] is not None:
                closing_now = t.status == "OPEN"
                if not closing_now and (t.status != "CLOSED" or t.exit_price is not None):
                    raise CommandError("--exit-price settles an OPEN trade the broker shows closed, or a "
                                       "CLOSED trade whose exit price is unresolved")
                if not (t.fill_price_actual and Decimal(str(t.fill_price_actual)) > 0):
                    raise CommandError("entry fill unknown — pass --entry-fill from the broker too")
                px = o["exit_price"]
                if px <= 0:
                    raise CommandError("--exit-price must be > 0")
                rem = int(t.remaining_open_qty())
                rem_pnl = ((px - Decimal(str(t.fill_price_actual))) * rem).quantize(Decimal("0.01"))
                t.exit_price = px
                t.pnl = (Decimal(str(t.pnl or 0)) + rem_pnl).quantize(Decimal("0.01"))
                t.apply_net_pnl()
                fields |= {"exit_price", "pnl", "net_pnl"}
                record_close = float(t.pnl)
                if closing_now:
                    t.status, t.exit_reason, t.closed_at = "CLOSED", "MANUAL", timezone.now()
                    fields |= {"status", "exit_reason", "closed_at"}
                changes.append(f"exit price {px} for remaining {rem} → remainder P&L {rem_pnl}; total {t.pnl}")

            notes = t.notes or ""
            for mark in o["clear"]:
                if mark not in notes:
                    raise CommandError(f"marker '{mark}' is not on this trade")
                # the replacement must not contain the marker (live_policy matches substrings)
                notes = notes.replace(mark, f"[settled: {mark.lower().replace('_', '-')}]")
                changes.append(f"marker {mark.lower().replace('_', '-')} settled")
            if o["t1_rejected"]:
                if t.t1_exit_state not in ("UNKNOWN", "SUBMITTING"):
                    raise CommandError("T1 state is not unresolved")
                t.t1_exit_state = "REJECTED"
                fields.add("t1_exit_state")
                changes.append("T1 SELL marked REJECTED (absent at broker)")
            if not changes:
                raise CommandError("nothing to settle — pass --entry-fill / --exit-price / --clear / --t1-rejected")
            t.notes = notes + f" | SETTLED {timezone.now():%Y-%m-%d %H:%M} ({'; '.join(changes)}) evidence: {evidence}"
            fields.add("notes")

            for c in changes:
                self.stdout.write(f"  {c}")
            if not o["apply"]:
                self.stdout.write(self.style.WARNING("DRY RUN — nothing written (add --apply)"))
                transaction.set_rollback(True)
                return
            t.save(update_fields=sorted(fields))

            prof = AutoTradeProfile.objects.select_for_update().filter(user_id=t.user_id).first()
            if prof is not None:
                same_day = t.closed_at and timezone.localdate(t.closed_at) == timezone.localdate()
                if record_close is not None and same_day:
                    # The unpriced close was never counted: count it now (daily P&L,
                    # trade counter, loss streak) exactly as tasks._close_trade does.
                    # A close from an earlier day belongs to that day's (reset) counters.
                    prof.record_trade_result(record_close)
                elif booked_delta and same_day:
                    prof.reset_daily_pnl_if_needed()
                    prof.daily_pnl = float(prof.daily_pnl) + float(booked_delta)
                    prof.save(update_fields=["daily_pnl"])
            try:
                from accounts.models import UserAuditLog

                UserAuditLog.objects.create(user_id=t.user_id, action="ADMIN_ACTION", detail={
                    "kind": "settle_live_trade", "trade": t.id, "changes": changes, "evidence": evidence,
                })
            except Exception as exc:  # noqa: BLE001
                self.stderr.write(f"audit log not written: {exc}")
        left = account_entry_block(t.user_id)
        self.stdout.write(self.style.SUCCESS(f"trade #{t.id} settled."))
        self.stdout.write(f"live entries now: {'BLOCKED — ' + left if left else 'not blocked by unsettled trades'}")
