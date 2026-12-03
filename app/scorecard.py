"""Draws the score-card image shown inside the email.

Styled after the "Overview" dashboard card on hashfor.com: slate → sage gradient, dot texture,
white type at reduced opacity, white ring gauge, translucent stat tiles.

Brand fonts/logo: drop these files in assets/ and they are used automatically:
  assets/fonts/PlusJakartaSans-SemiBold.ttf, PlusJakartaSans-Bold.ttf   (headings, numbers)
  assets/fonts/Poppins-Regular.ttf, Poppins-Medium.ttf, Poppins-SemiBold.ttf   (labels)
  assets/logo.png   (square Hashfor logo, transparent background)
Otherwise Avenir Next (macOS) is used, then Arial / DejaVu.
"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

W, H = 1200, 700          # final PNG (shown ~528px wide in the email → sharp on retina)
S = 2                     # supersampling factor for smooth edges

# hashfor.com brand tokens
SLATE, PINE, SAGE, MIST = (47, 62, 70), (82, 121, 111), (132, 169, 140), (202, 210, 197)
PAGE = (255, 255, 255)    # email body background around the card
STATUS = {"low": (240, 140, 120), "medium": (238, 200, 120), "high": (170, 230, 190)}

AVENIR = "/System/Library/Fonts/Avenir Next.ttc"
FONTS = {  # role: [(brand file in assets/fonts, Avenir index), fallbacks…]
    "heading": ("PlusJakartaSans-SemiBold.ttf", 2),
    "number": ("PlusJakartaSans-Bold.ttf", 2),
    "label": ("Poppins-Regular.ttf", 7),
    "label_md": ("Poppins-Medium.ttf", 5),
    "label_sb": ("Poppins-SemiBold.ttf", 2),
}
FALLBACK = ["/System/Library/Fonts/Supplemental/Arial Bold.ttf", "C:/Windows/Fonts/arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]


def _font(role: str, size: float):
    brand_file, avenir_idx = FONTS[role]
    px = int(size * S)
    p = ASSETS / "fonts" / brand_file
    if p.exists():
        return ImageFont.truetype(str(p), px)
    if Path(AVENIR).exists():
        return ImageFont.truetype(AVENIR, px, index=avenir_idx)
    for f in FALLBACK:
        if Path(f).exists():
            return ImageFont.truetype(f, px)
    return ImageFont.load_default(px)


def _band(score: int) -> str:
    return "low" if score < 50 else "medium" if score < 70 else "high"


VERDICT = {"low": "Invisible to AI search",
           "medium": "Found by AI, not recommended",
           "high": "AI-ready, a few gaps left"}


def _fit(d, text, font, max_w):
    if d.textlength(text, font=font) <= max_w:
        return text
    while text and d.textlength(text + "…", font=font) > max_w:
        text = text[:-1]
    return text.rstrip() + "…"


def _white(a: float):
    return (255, 255, 255, int(255 * a))


def _gradient(w, h):
    """Diagonal slate → pine → sage gradient (to bottom-right), like the site's card."""
    small = Image.new("RGB", (256, 256))
    px = small.load()
    for y in range(256):
        for x in range(256):
            t = (x + y) / 510
            if t < 0.5:
                a, b, k = SLATE, PINE, t / 0.5
            else:
                a, b, k = PINE, SAGE, (t - 0.5) / 0.5
            px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))
    return small.resize((w, h), Image.BICUBIC)


def _logo_mark(size: int) -> Image.Image:
    """Hashfor logo from assets/logo.png, or a drawn slanted-hash mark in the brand colours."""
    p = ASSETS / "logo.png"
    if p.exists():
        return Image.open(p).convert("RGBA").resize((size, size), Image.LANCZOS)
    m = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(m)
    t = size * 0.13
    for x in (0.38, 0.62):   # slanted verticals
        d.line([(size * (x + 0.08), size * 0.12), (size * (x - 0.08), size * 0.88)], fill=(255, 255, 255), width=int(t))
    for y in (0.38, 0.62):   # horizontals
        d.line([(size * 0.14, size * y), (size * 0.86, size * y)], fill=MIST, width=int(t))
    return m


def build_scorecard(path: str, business: str, domain: str, score: int, layers: dict,
                    issue_count: int, brand: str = "Hashfor") -> str:
    w, h = W * S, H * S
    band = _band(score)
    status = STATUS[band]

    # card with rounded corners + soft shadow on the email background
    canvas = Image.new("RGB", (w, h), PAGE)
    m = 14 * S                                   # outer margin for the shadow
    radius = 28 * S
    shadow = Image.new("L", (w, h), 0)
    ImageDraw.Draw(shadow).rounded_rectangle([m, m + 6 * S, w - m, h - m + 2 * S], radius=radius, fill=70)
    shadow = shadow.filter(ImageFilter.GaussianBlur(10 * S))
    canvas.paste(Image.new("RGB", (w, h), (53, 79, 82)), (0, 0), shadow)

    card = _gradient(w - 2 * m, h - 2 * m)
    cw, ch = card.size
    d = ImageDraw.Draw(card, "RGBA")

    # dot texture + soft light glow (top-right)
    step = 22 * S
    for yy in range(step // 2, ch, step):
        for xx in range(step // 2, cw, step):
            d.ellipse([xx - S, yy - S, xx + S, yy + S], fill=_white(0.07))
    glow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([cw * 0.55, -ch * 0.6, cw * 1.3, ch * 0.5], fill=_white(0.10))
    card = Image.alpha_composite(card.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(60 * S))).convert("RGB")
    d = ImageDraw.Draw(card, "RGBA")   # RGBA draw on an RGB image = real alpha blending

    pad = 52 * S

    # Sizes below are in output pixels; the email shows the image at ~44% (528px wide),
    # so nothing is smaller than ~20px here (≈9-10px on screen).
    # ── header: logo + wordmark · report chip
    lm = 46 * S
    logo = _logo_mark(lm)
    card.paste(logo, (pad, pad - 6 * S), logo)
    d.text((pad + lm + 14 * S, pad - 1 * S), brand.upper(), font=_font("heading", 30), fill=_white(1))
    chip_f = _font("label_sb", 18)
    chip_t = "AI VISIBILITY AUDIT"
    track = 2.2 * S
    tw = sum(d.textlength(c, font=chip_f) + track for c in chip_t) - track
    cx1 = cw - pad
    d.rounded_rectangle([cx1 - tw - 44 * S, pad - 6 * S, cx1, pad + 40 * S], radius=23 * S,
                        fill=_white(0.12), outline=_white(0.30), width=S)
    x = cx1 - tw - 22 * S
    for c in chip_t:                              # letter-spaced caps, like the site's labels
        d.text((x, pad + 5 * S), c, font=chip_f, fill=_white(0.9))
        x += d.textlength(c, font=chip_f) + track

    # ── business name + domain + status pill
    y0 = pad + 76 * S
    left_w = cw * 0.62 - pad
    for size in (52, 48, 44, 40):                 # shrink long names before cutting them
        nf = _font("heading", size)
        if d.textlength(business, font=nf) <= left_w:
            break
    d.text((pad, y0 + (52 - size) * S * 0.6), _fit(d, business, nf, left_w), font=nf, fill=_white(1))
    d.text((pad, y0 + 70 * S), domain, font=_font("label", 24), fill=_white(0.75))
    sf = _font("label_md", 21)
    st = VERDICT[band]
    py = y0 + 114 * S
    pw = d.textlength(st, font=sf) + 62 * S
    d.rounded_rectangle([pad, py, pad + pw, py + 44 * S], radius=22 * S, fill=_white(0.12),
                        outline=_white(0.32), width=S)
    d.ellipse([pad + 18 * S, py + 16 * S, pad + 30 * S, py + 28 * S], fill=status)
    d.text((pad + 42 * S, py + 8 * S), st, font=sf, fill=_white(0.97))

    # ── three stat tiles: tag pill · name · score · bar
    ty = py + 66 * S
    gap = 14 * S
    tile_w = (left_w - 2 * gap) / 3
    tile_h = 168 * S
    tiles = [("Findability", "SEO", layers["findability"]),
             ("Readability", "AEO", layers["readability"]),
             ("Selectability", "GEO", layers["selectability"])]
    for i, (name, tag, val) in enumerate(tiles):
        tx = tx0 = pad + i * (tile_w + gap)
        d.rounded_rectangle([tx, ty, tx + tile_w, ty + tile_h], radius=18 * S,
                            fill=_white(0.10), outline=_white(0.26), width=S)
        ix = tx0 + 18 * S
        name_f = _font("label_md", 20)
        d.text((ix, ty + 16 * S), _fit(d, name, name_f, tile_w - 36 * S), font=name_f, fill=_white(0.85))
        tag_f = _font("label_sb", 15)
        tgw = d.textlength(tag, font=tag_f) + 18 * S
        d.rounded_rectangle([ix, ty + 48 * S, ix + tgw, ty + 72 * S], radius=12 * S, fill=_white(0.18))
        d.text((ix + 9 * S, ty + 50 * S), tag, font=tag_f, fill=_white(0.95))
        numf = _font("number", 46)
        d.text((ix, ty + 78 * S), str(val), font=numf, fill=_white(1))
        d.text((ix + d.textlength(str(val), font=numf) + 5 * S, ty + 101 * S), "/100",
               font=_font("label_sb", 18), fill=_white(0.65))
        by = ty + tile_h - 26 * S
        bw = tile_w - 36 * S
        d.rounded_rectangle([ix, by, ix + bw, by + 10 * S], radius=5 * S, fill=_white(0.22))
        if val > 0:
            d.rounded_rectangle([ix, by, ix + max(10 * S, bw * val / 100), by + 10 * S], radius=5 * S,
                                fill=_white(0.96))

    # ── ring gauge (right)
    rcx = cw - pad - 158 * S
    rcy = y0 + 178 * S
    r, ring = 150 * S, 22 * S
    box = [rcx - r, rcy - r, rcx + r, rcy + r]
    d.ellipse([rcx - r + ring, rcy - r + ring, rcx + r - ring, rcy + r - ring], fill=_white(0.06))
    d.arc(box, 0, 360, fill=_white(0.18), width=ring)
    if score > 0:
        end = -90 + 360 * score / 100
        d.arc(box, -90, end, fill=_white(1), width=ring)
        for ang in (-90, end):                    # rounded caps
            a_ = math.radians(ang)
            ex, ey = rcx + (r - ring / 2) * math.cos(a_), rcy + (r - ring / 2) * math.sin(a_)
            d.ellipse([ex - ring / 2, ey - ring / 2, ex + ring / 2, ey + ring / 2], fill=_white(1))
    bf = _font("number", 104)
    sw = d.textlength(str(score), font=bf)
    d.text((rcx - sw / 2, rcy - 86 * S), str(score), font=bf, fill=_white(1))
    lf = _font("label_md", 21)
    lt = "AI visibility score"
    d.text((rcx - d.textlength(lt, font=lf) / 2, rcy + 38 * S), lt, font=lf, fill=_white(0.85))
    of = _font("label", 18)
    ot = "out of 100"
    d.text((rcx - d.textlength(ot, font=of) / 2, rcy + 68 * S), ot, font=of, fill=_white(0.62))

    # ── footer row: findings + CTA pill
    fy = ch - pad - 54 * S
    d.line([(pad, fy - 24 * S), (cw - pad, fy - 24 * S)], fill=_white(0.20), width=S)
    ff = _font("label_md", 22)
    left = f"{issue_count} fixable issues found" if issue_count else "Your free fix plan is ready"
    d.ellipse([pad, fy + 21 * S, pad + 12 * S, fy + 33 * S], fill=status)
    d.text((pad + 24 * S, fy + 11 * S), left, font=ff, fill=_white(0.95))
    ctf = _font("label_sb", 22)
    cta = "Reply YES for your free fix plan"
    cwid = d.textlength(cta, font=ctf) + 96 * S
    bx0 = cw - pad - cwid
    d.rounded_rectangle([bx0, fy, cw - pad, fy + 54 * S], radius=27 * S, fill=(255, 255, 255))
    d.text((bx0 + 30 * S, fy + 12 * S), cta, font=ctf, fill=SLATE)
    ax, ay = cw - pad - 50 * S, fy + 27 * S       # arrow →
    d.line([(ax, ay), (ax + 20 * S, ay)], fill=SLATE, width=3 * S)
    d.line([(ax + 11 * S, ay - 9 * S), (ax + 20 * S, ay), (ax + 11 * S, ay + 9 * S)], fill=SLATE,
           width=3 * S, joint="curve")

    # rounded-corner mask and paste onto the page
    mask = Image.new("L", card.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, cw, ch], radius=radius, fill=255)
    canvas.paste(card, (m, m), mask)

    out = canvas.resize((W, H), Image.LANCZOS)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    out.save(path, "PNG", optimize=True)
    return path
