"""Decides how well a job fits you, and pulls HR e-mail addresses out of job text."""
import re

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
BAD_EMAIL = ("noreply", "no-reply", "donotreply", "example.", "sentry", "@linkedin.com", "@naukri.com", ".png", ".jpg")
GOOD_EMAIL = ("hr", "career", "recruit", "talent", "jobs", "hiring", "people")


def extract_emails(text: str) -> list[str]:
    found = []
    for e in EMAIL_RE.findall(text or ""):
        e = e.strip(".").lower()
        if any(b in e for b in BAD_EMAIL) or e in found:
            continue
        found.append(e)
    return sorted(found, key=lambda e: 0 if any(g in e.split("@")[0] for g in GOOD_EMAIL) else 1)


def parse_experience(text: str):
    """Returns (min_years, max_years) asked for in the posting, or (None, None)."""
    t = (text or "").lower()
    m = re.search(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*(?:years|yrs|yr)", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(?:minimum|min\.?|at least)?\s*(\d{1,2})\s*\+?\s*(?:years|yrs)", t)
    if m:
        return int(m.group(1)), None
    return None, None


def _has(word: str, text: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(word.lower()) + r"(?![a-z0-9])", text) is not None


def score_job(job: dict, cfg: dict):
    """Returns (score 0-100, reasons text)."""
    s = cfg["scoring"]
    my_exp = float(cfg["profile"].get("total_experience_years", 0))
    title = (job.get("title") or "").lower()
    text = f"{title}\n{(job.get('description') or '').lower()}"
    reasons = []

    for w in s.get("title_exclude", []):
        if _has(w, title):
            return 0, f"title contains excluded word '{w}'"
    for w in s.get("exclude_keywords", []):
        if _has(w, text):
            return 0, f"contains excluded keyword '{w}'"

    score = 40.0
    must = s.get("must_have", [])
    if must:
        hit = [w for w in must if _has(w, text)]
        score += 40 * len(hit) / len(must)
        miss = [w for w in must if w not in hit]
        reasons.append(f"must-have {len(hit)}/{len(must)}" + (f" (missing: {', '.join(miss)})" if miss else ""))
    else:
        score += 40
    nice = s.get("nice_to_have", [])
    if nice:
        hit = [w for w in nice if _has(w, text)]
        score += 20 * len(hit) / len(nice)
        if hit:
            reasons.append("nice: " + ", ".join(hit))

    inc = s.get("title_must_include_any", [])
    if inc and not any(_has(w, title) for w in inc):
        score -= 30
        reasons.append("title doesn't match preferred titles (-30)")

    lo, hi = parse_experience(job.get("description", ""))
    if lo is not None:
        if lo > my_exp + 1:
            score -= 35
            reasons.append(f"asks {lo}+ yrs, you have {my_exp:g} (-35)")
        elif hi is not None and hi < my_exp - 4:
            score -= 15
            reasons.append(f"aimed at {lo}-{hi} yrs, you may be overqualified (-15)")
        else:
            reasons.append(f"experience {lo}-{hi or '+'} yrs fits")

    return max(0, min(100, round(score))), "; ".join(reasons)
