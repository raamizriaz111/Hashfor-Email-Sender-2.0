"""Renders the email templates and sends them over SMTP."""
import html
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

import certifi
from jinja2 import Environment, StrictUndefined
from markupsafe import Markup

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
_env = Environment(undefined=StrictUndefined, autoescape=True)


def split_template(text: str) -> tuple[str, str]:
    """'Subject: …' line, '---' line, HTML body  →  (subject_template, body_template)."""
    head, sep, body = text.partition("\n---\n")
    if not sep or not head.lower().startswith("subject:"):
        raise ValueError("A template must start with 'Subject: ...' then a line with '---'")
    return head.split(":", 1)[1].strip(), body


def render(template_name: str, context: dict) -> tuple[str, str]:
    """Returns (subject, full_html) for templates/<name>.html."""
    try:
        return render_text((TEMPLATE_DIR / f"{template_name}.html").read_text(encoding="utf-8"), context)
    except ValueError as e:
        raise SystemExit(f"templates/{template_name}.html: {e}")


def render_text(text: str, context: dict) -> tuple[str, str]:
    """Renders template text. The body is placed inside templates/_layout.html (shared header/footer)."""
    head, body = split_template(text)
    subject_env = Environment(undefined=StrictUndefined, autoescape=False)
    subject = subject_env.from_string(head).render(**context)
    subject = " ".join(subject.split())
    content = _env.from_string(body).render(**context).strip()
    layout = TEMPLATE_DIR / "_layout.html"
    if layout.exists():
        content = _env.from_string(layout.read_text(encoding="utf-8")).render(
            **{**context, "content": Markup(content), "subject": subject})
    return subject, content


def html_to_text(body: str) -> str:
    t = re.sub(r"<head.*?</head>|<!--.*?-->", "", body, flags=re.S | re.I)
    t = re.sub(r"<a [^>]*href=\"mailto:[^\"]*\"[^>]*>(.*?)</a>", r"\1", t, flags=re.S)
    t = re.sub(r"<a [^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", r"\2 (\1)", t, flags=re.S)
    t = re.sub(r"<li[^>]*>", "- ", t)
    t = re.sub(r"<br\s*/?>\s*", "\n", t)
    t = re.sub(r"</(p|ul|li|tr|div)>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", "\n".join(l.strip() for l in t.splitlines())).strip()


IMAGE_CID = "scorecard"


def build_message(sender: dict, to: str, subject: str, html_body: str, pdf_path: str | None = None,
                  image_path: str | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((sender["name"], sender["email"]))
    msg["To"] = to
    msg["Subject"] = subject
    if sender.get("reply_to"):
        msg["Reply-To"] = sender["reply_to"]
    unsub = sender.get("reply_to") or sender["email"]
    msg["List-Unsubscribe"] = f"<mailto:{unsub}?subject=unsubscribe>"
    msg["Message-ID"] = make_msgid(domain=sender["email"].split("@")[-1])
    msg.set_content(html_to_text(html_body))
    if not html_body.lstrip().lower().startswith("<!doctype"):
        html_body = (f"<!doctype html><html><body style=\"font-family:Arial,sans-serif;font-size:14px;"
                     f"line-height:1.5;color:#111\">{html_body}</body></html>")
    msg.add_alternative(html_body, subtype="html")
    if image_path:   # shown inside the email body (not as an attachment), referenced as cid:scorecard
        html_part = msg.get_payload()[1]
        html_part.add_related(Path(image_path).read_bytes(), maintype="image", subtype="png",
                              cid=f"<{IMAGE_CID}>", filename=Path(image_path).name, disposition="inline")
    if pdf_path:
        msg.add_attachment(Path(pdf_path).read_bytes(), maintype="application", subtype="pdf",
                           filename=Path(pdf_path).name)
    return msg


class Mailer:
    def __init__(self):
        self.host = os.getenv("SMTP_HOST", "")
        self.port = int(os.getenv("SMTP_PORT", "587") or 587)
        self.user = os.getenv("SMTP_USER", "")
        self.password = os.getenv("SMTP_PASSWORD", "")
        self.conn = None
        missing = [k for k, v in {"SMTP_HOST": self.host, "SMTP_USER": self.user,
                                  "SMTP_PASSWORD": self.password}.items() if not v]
        if missing:
            raise SystemExit(f"Missing in .env: {', '.join(missing)} (copy .env.example to .env and fill it in)")

    def connect(self):
        # Use certifi's CA bundle: python.org builds on macOS don't see the system certificates.
        ctx = ssl.create_default_context(cafile=certifi.where())
        if self.port == 465:
            self.conn = smtplib.SMTP_SSL(self.host, self.port, context=ctx, timeout=60)
        else:
            self.conn = smtplib.SMTP(self.host, self.port, timeout=60)
            self.conn.starttls(context=ctx)
        self.conn.login(self.user, self.password)

    def send(self, msg: EmailMessage):
        for attempt in range(2):
            try:
                if self.conn is None:
                    self.connect()
                self.conn.send_message(msg)
                return
            except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError):
                self.conn = None       # reconnect once (servers drop idle connections)
                if attempt:
                    raise

    def close(self):
        if self.conn:
            try:
                self.conn.quit()
            except Exception:
                pass
