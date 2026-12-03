#!/usr/bin/env python3
"""Hashfor Email Sender: web app.

    .venv/bin/python server.py          then open http://127.0.0.1:8787

Runs only on this computer (127.0.0.1). Uses the same engine as run.py.
"""
import base64
import os
import re
import smtplib
import ssl
import sys
import threading
import time
import webbrowser
from pathlib import Path

import certifi
import yaml
from flask import Flask, abort, jsonify, request, send_from_directory

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from app.audit import AuditResult  # noqa: E402
from app.engine import (DO_NOT_CONTACT, EMAILS, LOGIN_HELP, OUT, RunOptions, build_context,  # noqa: E402
                        config_problems, contacted, host, load_config, pick_template, read_log, run_campaign,
                        sent_today)
from app.leads import read_leads  # noqa: E402
from app.mailer import TEMPLATE_DIR, render_text, split_template  # noqa: E402
from app.scorecard import build_scorecard  # noqa: E402

LEADS = ROOT / "leads"
ENV = ROOT / ".env"
CONFIG = ROOT / "config.yaml"
TEMPLATES = ("low", "medium", "high")
PORT = int(os.getenv("PORT", "8787"))

app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024


# ── helpers ────────────────────────────────────────────────────────────────────
def read_env() -> dict:
    out = {}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)\s*$", line)
            if m:
                out[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return out


def write_env(updates: dict):
    """Updates keys in .env, keeping every other line (comments, HF_TOKEN, …) as it is."""
    lines = ENV.read_text().splitlines() if ENV.exists() else []
    done = set()
    for i, line in enumerate(lines):
        m = re.match(r"\s*([A-Z_][A-Z0-9_]*)\s*=", line)
        if m and m.group(1) in updates:
            lines[i] = f"{m.group(1)}={updates[m.group(1)]}"
            done.add(m.group(1))
    lines += [f"{k}={v}" for k, v in updates.items() if k not in done]
    ENV.write_text("\n".join(lines) + "\n")
    os.chmod(ENV, 0o600)
    for k, v in updates.items():
        os.environ[k] = v


def safe_csv_name(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(name).name).strip() or "leads.csv"
    return base if base.lower().endswith(".csv") else base + ".csv"


def lead_file(name: str) -> Path:
    p = (LEADS / safe_csv_name(name)).resolve()
    if p.parent != LEADS.resolve() or not p.is_file():
        abort(404, "Lead file not found")
    return p


def err(msg, code=400):
    return jsonify({"error": msg}), code


@app.errorhandler(404)
@app.errorhandler(400)
def _http_err(e):
    if request.path.startswith("/api/"):
        return jsonify({"error": getattr(e, "description", str(e))}), e.code
    return e


# ── pages ──────────────────────────────────────────────────────────────────────
@app.get("/")
def index():
    return send_from_directory(ROOT / "ui", "index.html")


# ── overview ───────────────────────────────────────────────────────────────────
@app.get("/api/overview")
def overview():
    cfg = load_config()
    env = read_env()
    log = read_log()
    sent = [r for r in log if r["status"] == "sent"]
    scores = [int(r["score"]) for r in sent if r["score"].isdigit()]
    by_template = {t: sum(1 for r in sent if r["template"] == t) for t in TEMPLATES}
    files = sorted(LEADS.glob("*.csv"))
    checks = [
        {"key": "mailbox", "label": "Mailbox connected",
         "ok": bool(env.get("SMTP_HOST") and env.get("SMTP_USER") and env.get("SMTP_PASSWORD"))},
        {"key": "sender", "label": "Sender details filled in", "ok": not config_problems(cfg)},
        {"key": "leads", "label": "Leads uploaded", "ok": bool(files)},
        {"key": "templates", "label": "Email templates ready",
         "ok": all((TEMPLATE_DIR / f"{t}.html").exists() for t in TEMPLATES)},
    ]
    return jsonify({
        "sent_total": len(sent), "sent_today": sent_today(), "daily_limit": cfg["sending"]["daily_limit"],
        "avg_score": round(sum(scores) / len(scores)) if scores else None,
        "by_template": by_template,
        "previewed": sum(1 for r in log if r["status"] == "previewed"),
        "tests": sum(1 for r in log if r["status"] == "test_sent"),
        "failed": sum(1 for r in log if r["status"] in ("audit_failed", "send_failed")),
        "lead_files": len(files), "checks": checks,
        "sender": cfg["sender"]["email"], "run": run_snapshot(brief=True),
    })


# ── settings ───────────────────────────────────────────────────────────────────
@app.get("/api/settings")
def get_settings():
    cfg = load_config()
    env = read_env()
    dnc = DO_NOT_CONTACT.read_text() if DO_NOT_CONTACT.exists() else ""
    return jsonify({
        "config": cfg,
        "smtp": {"host": env.get("SMTP_HOST", ""), "port": env.get("SMTP_PORT", "587"),
                 "user": env.get("SMTP_USER", ""), "password_set": bool(env.get("SMTP_PASSWORD"))},
        "dnc": "\n".join(l for l in dnc.splitlines() if not l.startswith("#")).strip(),
        "problems": config_problems(cfg),
    })


@app.post("/api/settings")
def save_settings():
    data = request.get_json(force=True)
    cfg = load_config()
    for section in ("sender", "company", "score_bands", "audit", "sending"):
        if isinstance(data.get(section), dict):
            cfg.setdefault(section, {}).update(data[section])
    b = cfg["score_bands"]
    try:
        b["low_below"], b["high_from"] = int(b["low_below"]), int(b["high_from"])
        for k in ("daily_limit", "delay_seconds_min", "delay_seconds_max"):
            cfg["sending"][k] = int(cfg["sending"][k])
        for k in ("max_pages", "timeout_minutes", "retries"):
            cfg["audit"][k] = int(cfg["audit"][k])
    except (TypeError, ValueError):
        return err("Numbers only in the limits and score fields.")
    if not 0 < b["low_below"] < b["high_from"] <= 100:
        return err("Score cutoffs must satisfy 0 < low < high ≤ 100.")
    if cfg["sending"]["delay_seconds_min"] > cfg["sending"]["delay_seconds_max"]:
        return err("Minimum wait can't be longer than maximum wait.")
    CONFIG.write_text("# Hashfor Email Sender settings (also editable in the web app → Settings)\n"
                      + yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))

    smtp = data.get("smtp") or {}
    upd = {}
    for k, key in (("host", "SMTP_HOST"), ("port", "SMTP_PORT"), ("user", "SMTP_USER")):
        if k in smtp:
            upd[key] = str(smtp[k]).strip()
    if smtp.get("password"):
        upd["SMTP_PASSWORD"] = str(smtp["password"]).replace(" ", "").strip()
    if upd:
        write_env(upd)

    if "dnc" in data:
        DO_NOT_CONTACT.parent.mkdir(parents=True, exist_ok=True)
        DO_NOT_CONTACT.write_text("# One per line: email addresses, domains or websites that must never be emailed.\n"
                                  + "\n".join(l.strip().lower() for l in str(data["dnc"]).splitlines() if l.strip())
                                  + "\n")
    return get_settings()


@app.post("/api/settings/test-mailbox")
def test_mailbox():
    env = read_env()
    data = request.get_json(silent=True) or {}
    hostname = data.get("host") or env.get("SMTP_HOST")
    port = int(data.get("port") or env.get("SMTP_PORT") or 587)
    user = data.get("user") or env.get("SMTP_USER")
    password = (data.get("password") or "").replace(" ", "") or env.get("SMTP_PASSWORD")
    if not (hostname and user and password):
        return err("Fill in server, email and password first.")
    try:
        ctx = ssl.create_default_context(cafile=certifi.where())
        conn = (smtplib.SMTP_SSL(hostname, port, context=ctx, timeout=20) if port == 465
                else smtplib.SMTP(hostname, port, timeout=20))
        if port != 465:
            conn.starttls(context=ctx)
        conn.login(user, password)
        conn.quit()
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected):
        return err(LOGIN_HELP)
    except Exception as e:  # DNS, timeout, TLS…
        return err(f"Couldn't reach {hostname}:{port} ({e})")
    return jsonify({"ok": True, "message": f"Connected and logged in as {user}."})


# ── leads ──────────────────────────────────────────────────────────────────────
def summarize_file(p: Path) -> dict:
    try:
        leads, problems = read_leads(str(p))
    except SystemExit as e:  # missing email/website columns
        return {"name": p.name, "error": str(e).strip(), "usable": 0, "skipped": 0}
    return {"name": p.name, "usable": len(leads), "skipped": len(problems),
            "modified": int(p.stat().st_mtime), "size": p.stat().st_size}


@app.get("/api/leads")
def list_leads():
    LEADS.mkdir(exist_ok=True)
    return jsonify([summarize_file(p) for p in sorted(LEADS.glob("*.csv"), key=lambda p: -p.stat().st_mtime)])


@app.post("/api/leads")
def upload_leads():
    f = request.files.get("file")
    if not f or not f.filename:
        return err("Choose a CSV file.")
    LEADS.mkdir(exist_ok=True)
    dest = LEADS / safe_csv_name(f.filename)
    f.save(dest)
    info = summarize_file(dest)
    if info.get("error"):
        dest.unlink(missing_ok=True)
        return err(info["error"])
    return jsonify(info)


@app.get("/api/leads/<name>")
def lead_detail(name):
    p = lead_file(name)
    try:
        leads, problems = read_leads(str(p))
    except SystemExit as e:
        return err(str(e).strip())
    emails_done, hosts_done = contacted()
    reasons = {}
    for pr in problems:
        r = pr.split(": ", 1)[-1]
        reasons[r] = reasons.get(r, 0) + 1
    return jsonify({
        "name": p.name, "usable": len(leads), "skipped": len(problems), "reasons": reasons,
        "leads": [{"business": l.business_name, "email": l.email, "website": l.website, "domain": host(l.website),
                   "category": l.category, "city": l.city,
                   "contacted": l.email in emails_done or host(l.website) in hosts_done} for l in leads],
    })


@app.delete("/api/leads/<name>")
def delete_leads(name):
    lead_file(name).unlink()
    return jsonify({"ok": True})


# ── templates ──────────────────────────────────────────────────────────────────
def sample_audit(name: str) -> AuditResult:
    nums = {"low": (34, 52, 28, 22), "medium": (62, 74, 58, 55), "high": (81, 88, 79, 77)}[name]
    return AuditResult(website="https://www.brightsmiledental.com", score=nums[0], findability=nums[1],
                       readability=nums[2], selectability=nums[3], seo_score=nums[1], pages_analyzed=12,
                       issues=[{"title": f"Issue {i}", "fix": "", "severity": "medium"} for i in range(9)])


@app.get("/api/templates")
def get_templates():
    cfg = load_config()
    b = cfg["score_bands"]
    ranges = {"low": f"below {b['low_below']}", "medium": f"{b['low_below']}–{b['high_from'] - 1}",
              "high": f"{b['high_from']} and above"}
    out = {}
    for t in TEMPLATES:
        subject, body = split_template((TEMPLATE_DIR / f"{t}.html").read_text(encoding="utf-8"))
        out[t] = {"subject": subject, "body": body.strip("\n"), "range": ranges[t]}
    return jsonify(out)


@app.put("/api/templates/<name>")
def save_template(name):
    if name not in TEMPLATES:
        abort(404)
    data = request.get_json(force=True)
    text = f"Subject: {data.get('subject', '').strip()}\n---\n{data.get('body', '').strip()}\n"
    try:
        render_text(text, build_context(load_config(), "Bright Smile Dental", "brightsmiledental.com",
                                        "https://www.brightsmiledental.com",
                                        {"city": "Miami", "category": "Dentist"}, sample_audit(name)))
    except Exception as e:
        return err(f"Template has an error, not saved: {e}")
    (TEMPLATE_DIR / f"{name}.html").write_text(text, encoding="utf-8")
    return jsonify({"ok": True})


@app.post("/api/templates/<name>/preview")
def preview_template(name):
    if name not in TEMPLATES:
        abort(404)
    data = request.get_json(force=True)
    cfg = load_config()
    audit = sample_audit(name)
    ctx = build_context(cfg, "Bright Smile Dental", "brightsmiledental.com", "https://www.brightsmiledental.com",
                        {"city": "Miami", "category": "Dentist"}, audit)
    img = build_scorecard(str(OUT / "images" / f"_sample_{name}.png"), "Bright Smile Dental",
                          "brightsmiledental.com", audit.score,
                          {"findability": audit.findability, "readability": audit.readability,
                           "selectability": audit.selectability}, len(audit.issues), brand=cfg["company"]["name"])
    from markupsafe import Markup
    data_uri = "data:image/png;base64," + base64.b64encode(Path(img).read_bytes()).decode()
    ctx["score_image"] = Markup(f'<img src="{data_uri}" width="528" style="display:block;width:100%;'
                                f'max-width:528px;height:auto;border:0;" alt="score card">')
    try:
        subject, html = render_text(f"Subject: {data.get('subject', '')}\n---\n{data.get('body', '')}", ctx)
    except Exception as e:
        return err(str(e))
    return jsonify({"subject": subject, "html": html, "score": audit.score})


# ── sent emails ────────────────────────────────────────────────────────────────
@app.get("/api/emails")
def list_emails():
    rows = read_log()
    out = []
    for i, r in enumerate(rows):
        out.append({"id": i, **{k: r.get(k, "") for k in ("time", "email", "website", "business_name", "score",
                                                          "template", "status", "note")},
                    "domain": host(r.get("website", "")), "has_copy": bool(r.get("email_file"))})
    return jsonify(out[::-1])


@app.get("/api/emails/<int:i>/html")
def email_html(i):
    rows = read_log()
    if i < 0 or i >= len(rows) or not rows[i].get("email_file"):
        abort(404, "No saved copy of this email.")
    p = (ROOT / rows[i]["email_file"]).resolve()
    if p.parent != EMAILS.resolve() or not p.is_file():
        abort(404, "Saved copy is missing.")
    return p.read_text(encoding="utf-8"), 200, {"Content-Type": "text/html; charset=utf-8"}


# ── campaign runs ──────────────────────────────────────────────────────────────
RUN = {"running": False}
RUN_LOCK = threading.Lock()
STOP = threading.Event()


def run_snapshot(brief=False) -> dict:
    with RUN_LOCK:
        snap = {k: v for k, v in RUN.items() if not (brief and k in ("leads", "log"))}
        if not brief:
            snap["leads"] = [dict(l) for l in RUN.get("leads", [])]
            snap["log"] = list(RUN.get("log", []))[-200:]
        return snap


def on_event(e: dict):
    with RUN_LOCK:
        t = e["type"]
        if t == "log":
            RUN["log"].append({"time": time.time(), "level": e["level"], "text": e["text"]})
        elif t == "start":
            RUN["total"] = e["total"]
            RUN["leads"] = [{**l, "stage": "queued"} for l in e["leads"]]
        elif t == "lead":
            idx = e["index"] - 1
            if 0 <= idx < len(RUN["leads"]):
                RUN["leads"][idx].update({k: v for k, v in e.items() if k not in ("type", "index")})
            RUN["current"] = idx
            RUN["waiting_until"] = None
            label = {"auditing": "Auditing", "audited": "Scored", "sending": "Sending", "sent": "Sent",
                     "previewed": "Preview saved", "failed": "Failed"}.get(e["stage"], e["stage"])
            detail = (f" · {e['score']}/100 → {e['template']}" if e.get("score") is not None and e["stage"] in
                      ("audited",) else "") + (f" · {e['note']}" if e.get("note") and e["stage"] == "failed" else "")
            RUN["log"].append({"time": time.time(), "level": "error" if e["stage"] == "failed" else "info",
                               "text": f"{label}: {e['domain']}{detail}"})
        elif t == "waiting":
            RUN["waiting_until"] = e["until"]
        elif t == "done":
            RUN["stats"] = e["stats"]


def _worker(paths, opts):
    try:
        run_campaign(paths, opts, emit=on_event, stop=STOP)
    except Exception as e:
        with RUN_LOCK:
            RUN["error"] = str(e)
            RUN["log"].append({"time": time.time(), "level": "error", "text": str(e)})
    finally:
        with RUN_LOCK:
            RUN["running"] = False
            RUN["finished_at"] = time.time()
            RUN["waiting_until"] = None


@app.get("/api/run")
def run_status():
    return jsonify(run_snapshot())


@app.post("/api/run")
def run_start():
    data = request.get_json(force=True)
    with RUN_LOCK:
        if RUN.get("running"):
            return err("A run is already in progress.")
    name = data.get("file")
    if not name:
        return err("Choose a lead file.")
    path = lead_file(name)
    mode = data.get("mode", "preview")
    if mode not in ("preview", "test", "send"):
        return err("Unknown mode.")
    opts = RunOptions(mode=mode, test_to=(data.get("test_to") or "").strip(),
                      limit=int(data.get("limit") or 0), refresh=bool(data.get("refresh")))
    if mode == "test" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", opts.test_to):
        return err("Enter a valid email address to receive the test emails.")
    if mode in ("test", "send"):
        probs = config_problems(load_config())
        env = read_env()
        if not (env.get("SMTP_HOST") and env.get("SMTP_USER") and env.get("SMTP_PASSWORD")):
            probs.append("Connect your mailbox first (Settings → Mailbox).")
        if probs:
            return err(" ".join(probs))
    STOP.clear()
    with RUN_LOCK:
        RUN.clear()
        RUN.update({"running": True, "mode": mode, "file": path.name, "started_at": time.time(), "total": 0,
                    "leads": [], "log": [], "current": None, "waiting_until": None, "stats": None,
                    "error": None, "test_to": opts.test_to, "stopping": False})
    threading.Thread(target=_worker, args=([str(path)], opts), daemon=True).start()
    return jsonify(run_snapshot())


@app.post("/api/run/stop")
def run_stop():
    STOP.set()
    with RUN_LOCK:
        if RUN.get("running"):
            RUN["stopping"] = True
            RUN["log"].append({"time": time.time(), "level": "warn",
                               "text": "Stopping after the current website…"})
    return jsonify(run_snapshot())


if __name__ == "__main__":
    url = f"http://127.0.0.1:{PORT}"
    print(f"\n  Hashfor Email Sender is running → {url}\n  (Press Ctrl+C to stop)\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
