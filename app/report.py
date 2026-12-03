"""Builds the PDF audit report attached to each email."""
from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

BRAND = colors.HexColor("#4F46E5")
INK = colors.HexColor("#111827")
MUTED = colors.HexColor("#6B7280")
LINE = colors.HexColor("#E5E7EB")
SEV_COLORS = {"critical": "#B91C1C", "high": "#DC2626", "medium": "#D97706", "low": "#6B7280"}
LAYERS = [
    ("findability", "Findability", "SEO: can search engines and AI crawlers find your pages?"),
    ("readability", "Readability", "AEO: can AI understand your content and pull answers from it?"),
    ("selectability", "Selectability", "GEO: does AI trust you enough to recommend you?"),
]


def _score_color(score: int) -> colors.Color:
    if score < 50:
        return colors.HexColor("#DC2626")
    if score < 70:
        return colors.HexColor("#D97706")
    return colors.HexColor("#16A34A")


def _verdict(score: int) -> str:
    if score < 50:
        return "AI search engines are unlikely to recommend this website."
    if score < 70:
        return "AI can find this website, but usually recommends competitors."
    return "This website is in good shape for AI search, with a few gaps left."


def _bar(score: int, width: float) -> Table:
    filled = max(1, width * score / 100)
    t = Table([["", ""]], colWidths=[filled, max(0.1, width - filled)], rowHeights=[6])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), _score_color(score)),
        ("BACKGROUND", (1, 0), (1, 0), LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return t


def build_pdf(path: str, audit, business_name: str, domain: str, company: dict) -> str:
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontSize=20, leading=24, textColor=INK, alignment=0, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontSize=13, textColor=INK, spaceBefore=14, spaceAfter=6)
    body = ParagraphStyle("b", parent=ss["BodyText"], fontSize=9.5, leading=13, textColor=INK)
    small = ParagraphStyle("s", parent=body, fontSize=8.5, leading=11, textColor=MUTED)
    big = ParagraphStyle("big", parent=body, fontSize=40, leading=44, textColor=_score_color(audit.score))

    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"AI Visibility Audit: {business_name}", author=company.get("name", ""))
    W = doc.width
    els = [
        Paragraph(f'<font color="#4F46E5"><b>{escape(company.get("name", ""))}</b></font>'
                  f'&nbsp;&nbsp;<font color="#6B7280">AI Visibility Audit</font>', body),
        Spacer(1, 8),
        Paragraph(escape(business_name), h1),
        Paragraph(f"{escape(domain)} · {audit.pages_analyzed} page(s) analysed · {date.today():%d %B %Y}", small),
        Spacer(1, 12),
    ]

    head = Table([[Paragraph(f"<b>{audit.score}</b><font size=14 color='#6B7280'>/100</font>", big),
                   Paragraph(f"<b>Overall AI visibility score</b><br/>{escape(_verdict(audit.score))}", body)]],
                 colWidths=[45 * mm, W - 45 * mm])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                              ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 10),
                              ("BOTTOMPADDING", (0, 0), (-1, -1), 12)]))
    els += [head, Paragraph("Score breakdown", h2)]

    rows = []
    for key, label, desc in LAYERS:
        val = getattr(audit, key)
        rows.append([Paragraph(f"<b>{label}</b><br/><font color='#6B7280' size=8>{desc}</font>", body),
                     _bar(val, 60 * mm), Paragraph(f"<b>{val}</b>/100", body)])
    lt = Table(rows, colWidths=[W - 60 * mm - 22 * mm, 60 * mm, 22 * mm])
    lt.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                            ("LINEBELOW", (0, 0), (-1, -2), 0.4, LINE),
                            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                            ("LEFTPADDING", (2, 0), (2, -1), 10)]))
    els.append(lt)

    if audit.strengths:
        els.append(Paragraph("What's working", h2))
        for s in audit.strengths:
            els.append(Paragraph(f"• {escape(s)}", body))

    els.append(Paragraph(f"Issues found ({len(audit.issues)})", h2))
    if not audit.issues:
        els.append(Paragraph("No issues found.", body))
    for i, issue in enumerate(audit.issues[:25], 1):
        sev = issue["severity"]
        block = [Paragraph(f'<b>{i}. {escape(issue["title"])}</b> '
                           f'<font color="{SEV_COLORS.get(sev, "#6B7280")}" size=8>{sev.upper()}</font>', body)]
        if issue.get("detail") and issue["detail"].rstrip(".") not in issue.get("fix", ""):
            block.append(Paragraph(escape(issue["detail"]), small))
        if issue.get("fix"):
            block.append(Paragraph(f"<b>How to fix:</b> {escape(issue['fix'])}", body))
        block.append(Spacer(1, 7))
        els.append(KeepTogether(block))
    if len(audit.issues) > 25:
        els.append(Paragraph(f"…and {len(audit.issues) - 25} more.", small))

    els += [Spacer(1, 14),
            Paragraph(f'Want these fixed? <b>{escape(company.get("name", ""))}</b> fixes SEO, AEO and GEO issues '
                      f'so AI recommends your business. Reply to the email or visit '
                      f'<font color="#4F46E5">{escape(company.get("website", ""))}</font>.', body)]
    doc.build(els)
    return path
