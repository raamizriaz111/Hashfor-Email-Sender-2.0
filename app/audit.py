"""Run a Hashfor audit on a website and compute the same overall score hashfor.com shows.

How hashfor.com does it (found in its website code, Dec 2026):
  1. The audit itself runs on Hashfor's backend on Hugging Face ("moizshah956/HASHFOR_BACKEND"),
     two analyses in parallel: /analyze_seo_stream and /analyze_ai_stream.
  2. The browser combines both into 3 layer scores + an overall score (computeLayerScores):
        Findability   (SEO) = avg(SEO overall, crawlability, rendering, discoverability)        weight 0.3
        Readability   (AEO) = avg(structured data, answer coverage, answer extractability)      weight 0.3
        Selectability (GEO) = avg(topical/entity, trust/authority, % of AI engines mentioning)  weight 0.4
  3. https://www.hashfor.com/api/audits only SAVES finished results and emails them to whoever
     filled in the form. It does not run an audit, so this tool calls the backend directly.
If Hashfor changes its backend, this is the only file that needs updating.
"""
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

HASHFOR_BACKEND_SPACE = "moizshah956/HASHFOR_BACKEND"
HASHFOR_META_URL = "https://www.hashfor.com/api/audit/meta?url="
CACHE_DIR = Path(__file__).resolve().parent.parent / "data" / "audits"
CACHE_DAYS = 30

LAYER_WEIGHTS = {"findability": 0.3, "readability": 0.3, "selectability": 0.4}
LAYER_METRICS = {
    "findability": ["crawlability", "rendering_accessibility", "discoverability"],
    "readability": ["structured_data", "answer_coverage", "answer_extractability"],
    "selectability": ["topical_semantic_entity", "trust_evidence_authority"],
}
SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


class AuditError(Exception):
    pass


@dataclass
class AuditResult:
    website: str
    score: int
    findability: int
    readability: int
    selectability: int
    seo_score: int
    pages_analyzed: int
    issues: list = field(default_factory=list)      # [{title, fix, severity, layer}]
    strengths: list = field(default_factory=list)
    business_name: str = ""
    from_cache: bool = False


# ── score maths (port of hashfor.com's computeLayerScores) ──────────────────────
def _num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _js_round(x: float) -> int:          # JavaScript Math.round (0.5 rounds up)
    return math.floor(x + 0.5)


def _clamp(v) -> int:
    n = _num(v)
    return 0 if n is None else min(100, max(0, _js_round(n)))


def _avg(values):
    nums = [n for n in map(_num, values) if n is not None]
    return sum(nums) / len(nums) if nums else None


def compute_scores(ai: dict | None, seo: dict | None) -> dict:
    ai, seo = ai or {}, seo or {}
    cats = ai.get("category_scores") or {}
    metric = lambda name: cats.get(f"{name}_score")
    fallback = _num(ai.get("ai_readiness_score"))
    if fallback is None:
        fallback = _num(seo.get("overall_score")) or 0
    brand_pct = _num((((ai.get("actual_ai_visibility") or {}).get("cross_engine_summary") or {})
                      .get("brand_mention_visibility") or {}).get("mentioned_in_engine_pct"))
    raw = {
        "findability": _avg([seo.get("overall_score"), *map(metric, LAYER_METRICS["findability"])]),
        "readability": _avg(list(map(metric, LAYER_METRICS["readability"]))),
        "selectability": _avg([*map(metric, LAYER_METRICS["selectability"]), brand_pct]),
    }
    out = {k: _clamp(raw[k] if raw[k] is not None else fallback) for k in LAYER_WEIGHTS}
    out["overall"] = _clamp(sum(out[k] * w for k, w in LAYER_WEIGHTS.items()))
    return out


# ── issues for the email + report ──────────────────────────────────────────────
def _clean_title(t: str) -> str:
    t = re.sub(r"\s*\(Parameter\s*\d+\)", "", str(t or "")).strip()
    return t[:1].upper() + t[1:]


def _layer_for(metric: str) -> str:
    m = str(metric or "").replace("_score", "")
    for layer, names in LAYER_METRICS.items():
        if any(m.startswith(n.split("_")[0]) for n in names):
            return layer
    return "selectability"


def build_issues(ai: dict | None, seo: dict | None) -> list:
    items, seen = [], set()
    for src, entries in (("ai", (ai or {}).get("issues") or []), ("seo", (seo or {}).get("issues") or [])):
        for e in entries:
            title = _clean_title(e.get("title") or e.get("issue"))
            if not title or title.lower() in seen:
                continue
            seen.add(title.lower())
            sev = str(e.get("severity") or "medium").lower()
            fix = e.get("recommended_fix") or e.get("recommendation") or e.get("explanation") or e.get("message") or ""
            items.append({
                "title": title,
                "fix": str(fix).strip().rstrip(".") + "." if fix else "",
                "detail": str(e.get("explanation") or e.get("message") or "").strip(),
                "severity": sev,
                "layer": _layer_for(e.get("metric")) if src == "ai" else "findability",
            })
    items.sort(key=lambda i: SEVERITY_RANK.get(i["severity"], 4))
    return items


def build_strengths(ai: dict | None, seo: dict | None) -> list:
    out = []
    for s in ((ai or {}).get("strengths") or []) + ((seo or {}).get("strengths") or []):
        t = s.get("title") if isinstance(s, dict) else s
        if t:
            out.append(_clean_title(t))
    return out[:6]


# ── backend calls ──────────────────────────────────────────────────────────────
def _final_result(job, timeout_s: float) -> dict:
    job.result(timeout=timeout_s)        # waits for the stream to finish
    for out in reversed(job.outputs()):
        data = out[0] if isinstance(out, list) and out else out
        if isinstance(data, dict):
            if data.get("type") == "error":
                raise AuditError(data.get("message") or "Hashfor analysis failed")
            if data.get("type") == "result":
                res = data.get("data") or {}
                if res.get("status") == "error":
                    raise AuditError(res.get("message") or "Hashfor analysis failed")
                return res
    raise AuditError("Hashfor analysis finished without a result")


def _run_backend(url: str, max_pages: int, timeout_s: float) -> tuple[dict, dict]:
    from gradio_client import Client  # imported here so --help works without it installed

    token = os.getenv("HF_TOKEN") or None
    client = Client(HASHFOR_BACKEND_SPACE, token=token, verbose=False)
    seo_job = client.submit(api_name="/analyze_seo_stream", url=url, max_pages=max_pages,
                            max_concurrent=1, use_ai=True)
    ai_job = client.submit(api_name="/analyze_ai_stream", url=url, max_pages=max_pages,
                           max_concurrent=3, use_ai=True, measure_observed=True)
    start = time.time()
    seo = _final_result(seo_job, timeout_s)
    ai = _final_result(ai_job, max(30, timeout_s - (time.time() - start)))
    return ai, seo


def lookup_business_name(url: str) -> str:
    try:
        req = urllib.request.Request(HASHFOR_META_URL + urllib.parse.quote(url, safe=""),
                                     headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return (json.load(r) or {}).get("businessName") or ""
    except Exception:
        return ""


def _cache_path(url: str) -> Path:
    host = urllib.parse.urlparse(url).hostname or url
    return CACHE_DIR / (re.sub(r"[^a-z0-9.-]", "_", host.lower()) + ".json")


def audit_website(url: str, max_pages: int = 20, timeout_minutes: float = 15,
                  retries: int = 1, use_cache: bool = True) -> AuditResult:
    cache = _cache_path(url)
    raw = None
    if use_cache and cache.exists() and time.time() - cache.stat().st_mtime < CACHE_DAYS * 86400:
        raw = json.loads(cache.read_text())

    from_cache = raw is not None
    if raw is None:
        last_err = None
        for attempt in range(retries + 1):
            try:
                ai, seo = _run_backend(url, max_pages, timeout_minutes * 60)
                raw = {"ai": ai, "seo": seo, "business_name": lookup_business_name(url)}
                break
            except Exception as e:  # network, quota, timeout, backend error
                last_err = e
                if attempt < retries:
                    time.sleep(10 * (attempt + 1))
        if raw is None:
            raise AuditError(str(last_err) or type(last_err).__name__)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(raw))

    ai, seo = raw.get("ai"), raw.get("seo")
    s = compute_scores(ai, seo)
    return AuditResult(
        website=url,
        score=s["overall"],
        findability=s["findability"],
        readability=s["readability"],
        selectability=s["selectability"],
        seo_score=_clamp((seo or {}).get("overall_score")),
        pages_analyzed=max(int((ai or {}).get("pages_analyzed") or 0), int((seo or {}).get("pages_analyzed") or 0)),
        issues=build_issues(ai, seo),
        strengths=build_strengths(ai, seo),
        business_name=raw.get("business_name") or "",
        from_cache=from_cache,
    )
