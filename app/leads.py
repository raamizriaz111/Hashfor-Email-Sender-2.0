"""Read lead CSVs (Google Maps exports, scraper exports, hand-made lists)."""
import csv
import re
from dataclasses import dataclass
from urllib.parse import urlparse

# Column names we recognise (compared lower-case, ignoring spaces/underscores).
EMAIL_COLS = ["email", "emails", "emailaddress", "mail", "contactemail", "email1", "businessemail"]
WEBSITE_COLS = ["website", "websiteurl", "site", "url", "domain", "web", "homepage", "webpage"]
NAME_COLS = ["businessname", "name", "title", "company", "companyname", "business", "placename"]
CONTACT_COLS = ["contactname", "firstname", "owner", "ownername", "contact"]
CITY_COLS = ["city", "town", "locality"]
CATEGORY_COLS = ["category", "categories", "type", "industry", "maincategory"]

EMAIL_RE = re.compile(r"[A-Za-z0-9._+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# Websites that are not the business's own site (can't be audited meaningfully).
NOT_OWN_SITE = (
    "facebook.com", "instagram.com", "linkedin.com", "twitter.com", "x.com", "tiktok.com",
    "youtube.com", "google.com", "goo.gl", "g.page", "business.site", "wa.me", "whatsapp.com",
    "yelp.com", "tripadvisor.", "booking.com", "linktr.ee", "maps.app.goo.gl",
)


@dataclass
class Lead:
    row: int
    email: str
    website: str
    business_name: str
    contact_name: str
    city: str
    category: str


def _norm(h: str) -> str:
    return re.sub(r"[\s_\-./]", "", (h or "").lower())


def _pick(headers: dict, wanted: list) -> str | None:
    for w in wanted:
        if w in headers:
            return headers[w]
    return None


def clean_website(raw: str) -> str:
    raw = (raw or "").strip().strip('"').strip()
    if not raw:
        return ""
    raw = raw.split()[0].rstrip(",;")
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    host = urlparse(raw).hostname or ""
    if not host or "." not in host:
        return ""
    if any(bad in host for bad in NOT_OWN_SITE):
        return ""
    # Audit the homepage, drop tracking params like ?utm_source=gmb
    return f"https://{host}"


def first_email(raw: str) -> str:
    # scraped exports sometimes contain URL-encoded text such as "%20info@site.com"
    raw = re.sub(r"%[0-9A-Fa-f]{2}", " ", raw or "")
    m = EMAIL_RE.search(raw)
    return m.group(0).lower() if m else ""


def read_leads(path: str) -> tuple[list[Lead], list[str]]:
    """Returns (good leads, problems found)."""
    problems = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(f, dialect=dialect)
        headers = {_norm(h): h for h in (reader.fieldnames or [])}

        email_col = _pick(headers, EMAIL_COLS)
        site_col = _pick(headers, WEBSITE_COLS)
        if not email_col or not site_col:
            raise SystemExit(
                f"\n{path}: couldn't find the needed columns.\n"
                f"  Found columns: {reader.fieldnames}\n"
                f"  Need one email column (e.g. 'email') and one website column (e.g. 'website').\n"
                f"  Rename them in the CSV and try again."
            )
        name_col = _pick(headers, NAME_COLS)
        contact_col = _pick(headers, CONTACT_COLS)
        city_col = _pick(headers, CITY_COLS)
        cat_col = _pick(headers, CATEGORY_COLS)

        leads, seen = [], set()
        for i, r in enumerate(reader, start=2):  # row 1 is the header
            email = first_email(r.get(email_col, ""))
            website = clean_website(r.get(site_col, ""))
            if not email:
                problems.append(f"row {i}: no valid email, skipped")
                continue
            if not website:
                problems.append(f"row {i} ({email}): no usable website, skipped")
                continue
            if email in seen:
                problems.append(f"row {i} ({email}): duplicate in this file, skipped")
                continue
            seen.add(email)
            leads.append(Lead(
                row=i,
                email=email,
                website=website,
                business_name=(r.get(name_col) or "").strip() if name_col else "",
                contact_name=(r.get(contact_col) or "").strip() if contact_col else "",
                city=(r.get(city_col) or "").strip() if city_col else "",
                category=(r.get(cat_col) or "").strip() if cat_col else "",
            ))
    return leads, problems
