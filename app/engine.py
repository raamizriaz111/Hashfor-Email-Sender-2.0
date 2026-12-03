"""Campaign engine shared by run.py (command line) and server.py (web app).

leads CSV → Hashfor audit → pick template by score → score-card image → email → log
"""
import base64
import csv
import html
import random
import re
import smtplib
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

import yaml
from dotenv import load_dotenv
from markupsafe import Markup

from app.audit import AuditError, audit_website
from app.leads import read_leads
from app.mailer import Mailer, build_message, render
from app.report import build_pdf
from app.scorecard import build_scorecard

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "sent_log.csv"
DO_NOT_CONTACT = ROOT / "data" / "do_not_contact.txt"
OUT = ROOT / "output"
EMAILS = OUT / "emails"          # a copy of every email previewed / sent, for the app's "Sent emails" view
LOG_FIELDS = ["time", "email", "website", "business_name", "score", "template", "status", "note", "email_file"]
_log_lock = threading.Lock()

LOGIN_HELP = ("Email login failed. Check the mailbox address and password in Settings. Gmail and Google Workspace "
              "need a 16-letter App Password (Google Account → Security → 2-Step Verification → App passwords), "
              "not your normal password.")


# ── config ─────────────────────────────────────────────────────────────────────
def load_config() -> dict:
    load_dotenv(ROOT / ".env", override=True)
    return yaml.safe_load((ROOT / "config.yaml").read_text())


def config_problems(cfg: dict) -> list[str]:
    probs = []
    if "yourdomain.com" in cfg["sender"]["email"] or not cfg["sender"]["email"].strip():
        probs.append("Sender email is not set (Settings → Sender).")
    if "Your street" in (cfg["company"].get("address") or ""):
        probs.append("Company address still has the placeholder text.")
    return probs


def pick_template(score: int, bands: dict) -> str:
    if score < bands["low_below"]:
        return "low"
    if score < bands["high_from"]:
        return "medium"
    return "high"


def host(url: str) -> str:
    return (urlparse(url).hostname or "").removeprefix("www.")


# ── log ────────────────────────────────────────────────────────────────────────
def read_log() -> list[dict]:
    if not LOG.exists():
        return []
    with open(LOG, newline="", encoding="utf-8") as f:
        return [{k: (v or "") for k, v in r.items() if k} for r in csv.DictReader(f)]


def _migrate_log_header():
    """Older logs have fewer columns; rewrite them with the current header."""
    if not LOG.exists():
        return
    with open(LOG, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f), [])
    if header == LOG_FIELDS:
        return
    rows = read_log()
    with open(LOG, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def write_log(row: dict) -> dict:
    with _log_lock:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        _migrate_log_header()
        new = not LOG.exists()
        full = {"time": datetime.now().isoformat(timespec="seconds"), **row}
        with open(LOG, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=LOG_FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow(full)
        return full


def blocked_set() -> set[str]:
    if not DO_NOT_CONTACT.exists():
        return set()
    return {l.strip().lower() for l in DO_NOT_CONTACT.read_text().splitlines()
            if l.strip() and not l.startswith("#")}


def contacted() -> tuple[set, set]:
    log = read_log()
    return ({r["email"].lower() for r in log if r["status"] == "sent"},
            {host(r["website"]) for r in log if r["status"] == "sent"})


def sent_today() -> int:
    today = datetime.now().date().isoformat()
    return sum(1 for r in read_log() if r["status"] == "sent" and r["time"].startswith(today))


# ── building one email ─────────────────────────────────────────────────────────
def build_context(cfg: dict, business: str, domain: str, website: str, lead_fields: dict, audit) -> dict:
    company_site = cfg["company"]["website"]
    first = (lead_fields.get("contact_name") or "").split()[0] if lead_fields.get("contact_name") else ""
    reply_to = cfg["sender"].get("reply_to") or cfg["sender"]["email"]
    reply_link = ("mailto:" + reply_to + "?subject=" + quote(f"YES - free fix plan for {domain}")
                  + "&body=" + quote("YES, please send the free fix plan."))
    return {
        "greeting": f"Hi {first}" if first else f"Hi {business} team",
        "business_name": business, "contact_name": lead_fields.get("contact_name", ""), "first_name": first,
        "website": website, "domain": domain, "city": lead_fields.get("city", ""),
        "category": (lead_fields.get("category") or "").lower(),
        "score": audit.score, "findability": audit.findability, "readability": audit.readability,
        "selectability": audit.selectability, "seo_score": audit.seo_score,
        "top_issues": audit.issues, "issue_count": len(audit.issues), "pages_analyzed": audit.pages_analyzed,
        "sender_name": cfg["sender"]["name"], "company_name": cfg["company"]["name"],
        "company_website": company_site,
        "company_website_display": company_site.split("//")[-1].rstrip("/"),
        "company_address": (cfg["company"].get("address") or "").strip(),
        "reply_link": reply_link,
        "cta_button": Markup(
            '<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:22px 0 0 0;">'
            '<tr><td style="border-radius:999px;background:#2f3e46;">'
            f'<a href="{reply_link}" style="display:inline-block;padding:13px 28px;border-radius:999px;'
            'font-family:Poppins,\'Avenir Next\',\'Helvetica Neue\',Arial,sans-serif;font-size:15px;'
            'font-weight:600;color:#ffffff;text-decoration:none;">Get my free fix plan &rarr;</a>'
            '</td></tr></table>'),
        "score_image": "",
    }


def build_email(cfg: dict, to: str, business: str, domain: str, website: str, lead_fields: dict, audit,
                image_name: str | None = None):
    """Returns (EmailMessage, subject, template, html_for_viewing)."""
    s = cfg["sending"]
    template = pick_template(audit.score, cfg["score_bands"])
    ctx = build_context(cfg, business, domain, website, lead_fields, audit)
    image = None
    if s.get("score_image", True):
        image = build_scorecard(str(OUT / "images" / f"{image_name or domain}.png"), business, domain, audit.score,
                                {"findability": audit.findability, "readability": audit.readability,
                                 "selectability": audit.selectability},
                                len(audit.issues), brand=cfg["company"]["name"])
        ctx["score_image"] = Markup(
            f'<a href="{ctx["reply_link"]}" style="text-decoration:none;">'
            f'<img src="cid:scorecard" width="528" style="display:block;width:100%;max-width:528px;'
            f'height:auto;border:0;" alt="{Markup.escape(business)}: AI visibility score {audit.score}/100"></a>')
    subject, body = render(template, ctx)
    pdf = None
    if s.get("attach_pdf_report"):
        (OUT / "reports").mkdir(parents=True, exist_ok=True)
        pdf = build_pdf(str(OUT / "reports" / f"AI-Visibility-Audit-{domain}.pdf"), audit, business, domain,
                        cfg["company"])
    msg = build_message(cfg["sender"], to, subject, body, pdf, image)
    viewable = body
    if image:
        viewable = body.replace("cid:scorecard",
                                "data:image/png;base64," + base64.b64encode(Path(image).read_bytes()).decode())
    return msg, subject, template, viewable


def save_copy(domain: str, to: str, subject: str, viewable_html: str, status: str) -> str:
    """Saves the email as a standalone HTML file; returns its path relative to the project."""
    EMAILS.mkdir(parents=True, exist_ok=True)
    name = f"{datetime.now():%Y%m%d-%H%M%S}_{re.sub(r'[^a-z0-9.-]', '_', domain.lower())}.html"
    meta = (f'<!-- to: {html.escape(to)} | subject: {html.escape(subject)} | status: {status} -->\n')
    (EMAILS / name).write_text(meta + viewable_html, encoding="utf-8")
    return str((EMAILS / name).relative_to(ROOT))


# ── a whole run ────────────────────────────────────────────────────────────────
@dataclass
class RunOptions:
    mode: str = "preview"          # preview | test | send
    test_to: str = ""
    limit: int = 0
    refresh: bool = False


def run_campaign(csv_paths: list[str], opts: RunOptions, emit=lambda e: None,
                 stop: threading.Event | None = None) -> dict:
    """Runs a campaign. `emit` receives progress events (dicts). Setting `stop` ends it after the current lead."""
    stop = stop or threading.Event()
    cfg = load_config()
    mode = opts.mode
    sending = mode in ("send", "test")
    stats = {"sent": 0, "previewed": 0, "failed": 0, "skipped": 0, "total": 0}

    def say(text, level="info"):
        emit({"type": "log", "level": level, "text": text})

    if mode == "test" and not opts.test_to:
        raise ValueError("Enter the address the test emails should go to.")
    if sending:
        probs = config_problems(cfg)
        if probs:
            raise ValueError(" ".join(probs))

    leads = []
    for path in csv_paths:
        if not Path(path).is_file():
            raise ValueError(f"File not found: {path}")
        found, problems = read_leads(path)
        say(f"{Path(path).name}: {len(found)} usable leads" + (f", {len(problems)} rows skipped" if problems else ""))
        reasons = {}
        for p in problems:
            reasons.setdefault(p.split(": ", 1)[-1], 0)
            reasons[p.split(": ", 1)[-1]] += 1
        for reason, n in reasons.items():
            say(f"{n} × {reason}", "muted")
        leads += found

    emails_done, hosts_done = contacted()
    blocked = blocked_set()
    queue = []
    for lead in leads:
        if lead.email in blocked or host(lead.website) in blocked or lead.email.split("@")[-1] in blocked:
            say(f"Skipped {lead.email}: on do-not-contact list", "muted")
            stats["skipped"] += 1
            continue
        if mode == "send" and cfg["sending"]["skip_already_contacted"] and (
                lead.email in emails_done or host(lead.website) in hosts_done):
            say(f"Skipped {lead.email}: already contacted", "muted")
            stats["skipped"] += 1
            continue
        queue.append(lead)
    if opts.limit:
        queue = queue[:opts.limit]
    if mode == "send":
        room = max(0, cfg["sending"]["daily_limit"] - sent_today())
        if len(queue) > room:
            say(f"Daily limit reached soon: sending {room} now. Run again tomorrow for the rest.", "warn")
            queue = queue[:room]

    stats["total"] = len(queue)
    emit({"type": "start", "mode": mode, "total": len(queue),
          "leads": [{"email": l.email, "domain": host(l.website), "business": l.business_name} for l in queue]})
    if not queue:
        say("Nothing to process.", "warn")
        emit({"type": "done", "stats": stats})
        return stats

    mailer = Mailer() if sending else None
    if mailer:
        try:
            mailer.connect()
        except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected):
            raise ValueError(LOGIN_HELP)

    a, s = cfg["audit"], cfg["sending"]
    try:
        for n, lead in enumerate(queue, 1):
            if stop.is_set():
                say("Stopped. Leads not reached yet can be processed in a later run.", "warn")
                break
            domain = host(lead.website)
            emit({"type": "lead", "index": n, "email": lead.email, "domain": domain, "stage": "auditing"})
            t0 = time.time()
            try:
                audit = audit_website(lead.website, max_pages=a["max_pages"], timeout_minutes=a["timeout_minutes"],
                                      retries=a["retries"], use_cache=not opts.refresh)
            except AuditError as e:
                write_log({"email": lead.email, "website": lead.website, "business_name": lead.business_name,
                           "status": "audit_failed", "note": str(e)[:300]})
                emit({"type": "lead", "index": n, "email": lead.email, "domain": domain, "stage": "failed",
                      "note": f"Audit failed: {e}"})
                stats["failed"] += 1
                continue
            took = "cached" if audit.from_cache else f"{time.time() - t0:.0f}s"
            business = lead.business_name or audit.business_name or domain.split(".")[0].title()
            to = opts.test_to if mode == "test" else lead.email
            msg, subject, template, viewable = build_email(
                cfg, to, business, domain, lead.website,
                {"contact_name": lead.contact_name, "city": lead.city, "category": lead.category}, audit)
            emit({"type": "lead", "index": n, "email": lead.email, "domain": domain, "stage": "audited",
                  "score": audit.score, "template": template, "note": f"audit {took}"})
            row = {"email": lead.email, "website": lead.website, "business_name": business,
                   "score": audit.score, "template": template}

            if not sending:
                copy = save_copy(domain, lead.email, subject, viewable, "previewed")
                write_log({**row, "status": "previewed", "email_file": copy})
                stats["previewed"] += 1
                emit({"type": "lead", "index": n, "email": lead.email, "domain": domain, "stage": "previewed",
                      "score": audit.score, "template": template, "subject": subject})
                continue

            emit({"type": "lead", "index": n, "email": lead.email, "domain": domain, "stage": "sending",
                  "score": audit.score, "template": template})
            try:
                mailer.send(msg)
            except Exception as e:
                write_log({**row, "status": "send_failed", "note": str(e)[:300]})
                stats["failed"] += 1
                emit({"type": "lead", "index": n, "email": lead.email, "domain": domain, "stage": "failed",
                      "score": audit.score, "template": template, "note": f"Send failed: {e}"})
                continue
            status = "sent" if mode == "send" else "test_sent"
            copy = save_copy(domain, to, subject, viewable, status)
            write_log({**row, "status": status, "note": "" if mode == "send" else f"test copy to {to}",
                       "email_file": copy})
            stats["sent"] += 1
            emit({"type": "lead", "index": n, "email": lead.email, "domain": domain, "stage": "sent",
                  "score": audit.score, "template": template, "subject": subject, "to": to})

            if n < len(queue) and not stop.is_set():
                wait = random.randint(s["delay_seconds_min"], s["delay_seconds_max"])
                emit({"type": "waiting", "seconds": wait, "until": time.time() + wait})
                if stop.wait(wait):
                    say("Stopped during the wait between emails.", "warn")
                    break
    finally:
        if mailer:
            mailer.close()

    emit({"type": "done", "stats": stats})
    return stats
