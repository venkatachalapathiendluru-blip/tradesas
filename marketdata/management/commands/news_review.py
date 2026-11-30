"""Claude reads the news — CLI side of marketdata/news_verdict.py.

  manage.py news_review stats
  manage.py news_review pending [--limit 40] [--relevant-only]   # JSON on stdout
  manage.py news_review submit FILE.json [--model NAME]          # or '-' for stdin
  manage.py news_review agreement [--show 40]   # current keyword rules vs Claude's reads

Submit format (one object per story; see .claude/skills/news-review/SKILL.md):
  {"verdicts": [{"id": 9703, "sentiment": "BEARISH", "score": -2.5, "impact": 70,
                 "confidence": "HIGH", "horizon": "NEXT_OPEN", "indices": ["NIFTY"],
                 "sectors": ["Aviation"], "market_relevant": true,
                 "option_note": "PE-supportive at the open", "reason": "…"},
                {"id": 9704, "skip": true, "reason": "local politics, no market link"}]}
"""
import json
import sys

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Queue / export / submit Claude's news verdicts"

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)
        sub.add_parser("stats")
        p = sub.add_parser("pending")
        p.add_argument("--limit", type=int, default=40)
        p.add_argument("--relevant-only", action="store_true")
        p.add_argument("--brief", action="store_true", help="title + 160-char excerpt, no url/categories")
        s = sub.add_parser("submit")
        s.add_argument("file")
        s.add_argument("--model", default="")
        s.add_argument("--reader", default="claude-cli")
        g = sub.add_parser("agreement", help="score every Claude-read story with the current rules and compare")
        g.add_argument("--show", type=int, default=40, help="mismatches to list")

    def handle(self, *args, **opts):
        from marketdata import news_verdict as nv

        act = opts["action"]
        if act == "stats":
            nv.enqueue()
            self.stdout.write(json.dumps(nv.stats(), indent=1))
        elif act == "pending":
            nv.enqueue()
            rows = nv.pending(limit=opts["limit"], include_irrelevant=not opts["relevant_only"])
            if opts["brief"]:
                rows = [{"id": r["id"], "title": r["title"], "source": r["source"], "at": r["published_ist"],
                         "excerpt": r["excerpt"][:160], "code": f"{r['code']['sentiment'][:4]} {r['code']['score']:+.1f}"
                         f"{'' if r['code']['market_relevant'] else ' general'}"} for r in rows]
            self.stdout.write(json.dumps({"prompt_version": nv.PROMPT_VERSION, "count": len(rows),
                                          "stories": rows}, ensure_ascii=False, indent=1))
        elif act == "agreement":
            r = nv.code_agreement(limit_mismatches=opts["show"])
            self.stdout.write(
                f"{r['stories']} Claude-read stories · code called a direction on {r['code_calls']}: "
                f"{r['right']} right, {r['flipped']} opposite, {r['no_effect_called']} on stories with no index effect\n"
                f"precision {r['precision_pct']}% · recall {r['recall_pct']}% · "
                f"false BEARISH (PE) calls {r['false_bearish']}")
            for b in r["mismatches"]:
                self.stdout.write(f"  {b['code'][:4]} {b['code_score']:+.1f} vs Claude {b['claude'][:4]} "
                                  f"{(b['claude_score'] or 0):+.1f} [{b['rules']}] {b['title']}")
        elif act == "submit":
            raw = sys.stdin.read() if opts["file"] == "-" else open(opts["file"], encoding="utf-8").read()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise CommandError(f"not valid JSON: {exc}")
            try:
                res = nv.submit(data, reader=opts["reader"], model_name=opts["model"])
            except nv.VerdictError as exc:
                raise CommandError(f"rejected (nothing saved): {exc}")
            self.stdout.write(self.style.SUCCESS(
                f"Saved {res['done']} read, {res['skipped']} skipped · batch {res['batch']} · "
                f"{nv.stats()['waiting']} still waiting"))
