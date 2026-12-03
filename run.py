#!/usr/bin/env python3
"""Hashfor Email Sender (command line). The same engine powers the web app: python server.py

  python run.py leads/my_leads.csv                    preview only: audits and saves the emails to output/, sends nothing
  python run.py leads/my_leads.csv --test-to me@x.com send every email to YOU instead of the lead (to check how they look)
  python run.py leads/my_leads.csv --send             really send to the leads
Options: --limit 10 (only the first 10 leads), --refresh (re-audit even if audited in the last 30 days)
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from app.engine import LOG, RunOptions, run_campaign  # noqa: E402


def print_event(e: dict):
    t = e["type"]
    if t == "log":
        print(("   " if e["level"] == "muted" else "") + e["text"])
    elif t == "start":
        print(f"\nMode: {e['mode'].upper()} · {e['total']} lead(s) to process\n")
    elif t == "lead":
        st, head = e["stage"], f"[{e['index']}] {e['domain']} ({e['email']})"
        if st == "auditing":
            print(head + "\n   auditing…")
        elif st == "audited":
            print(f"   score {e['score']}/100 → {e['template']} template ({e.get('note', '')})")
        elif st == "previewed":
            print("   preview saved in output/emails/")
        elif st == "sent":
            print(f"   ✉ sent to {e['to']}")
        elif st == "failed":
            print(f"   FAILED: {e.get('note', '')}")
    elif t == "waiting":
        print(f"   waiting {e['seconds']}s before next email…")
    elif t == "done":
        s = e["stats"]
        print(f"\nDone. sent: {s['sent']} · previewed: {s['previewed']} · failed: {s['failed']}"
              f" · skipped: {s['skipped']}\nLog: {LOG.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="+", help="lead CSV file(s)")
    ap.add_argument("--send", action="store_true", help="actually email the leads")
    ap.add_argument("--test-to", metavar="EMAIL", help="send every email to this address instead (testing)")
    ap.add_argument("--limit", type=int, default=0, help="only process this many leads")
    ap.add_argument("--refresh", action="store_true", help="ignore cached audits and re-audit")
    args = ap.parse_args()
    mode = "send" if args.send else ("test" if args.test_to else "preview")
    try:
        run_campaign(args.csv, RunOptions(mode=mode, test_to=args.test_to or "", limit=args.limit,
                                          refresh=args.refresh), emit=print_event)
    except ValueError as e:
        raise SystemExit(f"\n{e}")
    except KeyboardInterrupt:
        print("\nStopped. Progress is saved; already-sent leads will be skipped next time.")


if __name__ == "__main__":
    main()
