"""Answers application-form questions with OpenAI, using your resume as the only source of facts.

Used only when no rule in config.yaml (answers.rules) fits. Answers are cached in data/ai_answers.json,
so the same question is never paid for twice, and you can review/override them on the dashboard."""
import json
import os
import ssl
import urllib.request
from pathlib import Path

from .config import _secret

CACHE = Path("data/ai_answers.json")
URL = "https://api.openai.com/v1/chat/completions"

SYSTEM = """You fill in job application forms for the candidate described below. Rules:
- Use ONLY facts from the candidate profile. Never invent experience, skills, degrees or numbers.
- If the question asks about a skill/tool not in the profile, answer truthfully (e.g. "No", or 0 years).
- Years-of-experience questions: give a whole number based on the profile.
- Yes/No eligibility questions (relocation, onsite, commute, shifts, background check): the candidate is flexible -> "Yes",
  unless the profile says otherwise.
- If options are given, reply with exactly one option, copied verbatim.
- Free-text answers: at most 2 short sentences, first person.
- If the answer cannot be known from the profile (ID numbers, date of birth, references, personal data not given),
  reply exactly: UNKNOWN
Reply with the answer only."""


def _key() -> str:
    return os.environ.get("OPENAI_API_KEY") or _secret("openai_api_key")


def enabled(cfg: dict) -> bool:
    return bool(cfg.get("ai", {}).get("enabled", True) and _key())


def _profile(cfg: dict) -> str:
    p = cfg.get("profile", {})
    facts = (f"Name: {p.get('name')}\nCity: {p.get('city')}, India\nTotal experience: {p.get('total_experience_years')} years\n"
             f"Notice period: {p.get('notice_period_days')} days\nCurrent CTC: {p.get('current_ctc_lpa')} LPA\n"
             f"Expected CTC: {p.get('expected_ctc_lpa')} LPA\nWork authorization: India (citizen), no sponsorship needed for India; "
             f"needs sponsorship for other countries\n")
    path = cfg.get("ai", {}).get("resume_text_path", "resume/resume_text.txt")
    try:
        resume = Path(path).read_text(encoding="utf-8")[:9000]
    except Exception:
        resume = ""
    return facts + "\nResume:\n" + resume


def _load_cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(c: dict):
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(c, indent=1, ensure_ascii=False), encoding="utf-8")


def answer_question(question: str, cfg: dict, options: list[str] | None = None, job: dict | None = None):
    """Returns an answer string, or None if AI is off / unsure / failed."""
    if not enabled(cfg):
        return None
    q = " ".join(question.split())
    key = q.lower() + (" || " + " | ".join(options) if options else "")
    cache = _load_cache()
    if key in cache:
        a = cache[key].get("answer")
        return None if a in (None, "UNKNOWN") else a

    user = f"Candidate profile:\n{_profile(cfg)}\n\n"
    if job:
        user += f"Job: {job.get('title')} at {job.get('company')}\n\n"
    user += f"Form question: {q}\n"
    if options:
        user += "Options:\n" + "\n".join(f"- {o}" for o in options) + "\n"
    body = {"model": cfg.get("ai", {}).get("model", "gpt-5-mini"),
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
            "reasoning_effort": "minimal"}
    req = urllib.request.Request(URL, data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"})
    try:
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
            ans = json.loads(r.read())["choices"][0]["message"]["content"].strip().strip('"')
    except Exception as e:
        print(f"[ai_error] {q[:80]}: {e}")
        return None
    if options and ans != "UNKNOWN" and ans not in options:
        # tolerate small formatting differences
        ans = next((o for o in options if o.lower() == ans.lower() or ans.lower() in o.lower()), "UNKNOWN")
    cache[key] = {"question": q, "options": options, "answer": ans,
                  "job": f"{(job or {}).get('title', '')} @ {(job or {}).get('company', '')}"}
    _save_cache(cache)
    print(f"[ai_answer] {q[:70]} -> {ans[:60]}")
    return None if ans == "UNKNOWN" else ans
