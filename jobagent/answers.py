"""Matches application-form questions to your configured answers; asks the AI when no rule fits."""
import re

from . import ai
from .config import fill

YES_NO = {"yes", "no"}


def _ctc_answer(q: str, cfg: dict):
    """Salary questions: current vs expected, in LPA or in rupees depending on how it's asked."""
    if not re.search(r"\bctc\b|salary|compensation|package|remuneration", q):
        return None
    prof = cfg.get("profile", {})
    expected = re.search(r"expect|desired|asking", q) is not None
    lpa = str(prof.get("expected_ctc_lpa" if expected else "current_ctc_lpa") or "").strip()
    if not lpa:
        return None
    if re.search(r"lpa|lakh|lac\b|in lakhs", q):
        return lpa
    try:
        return str(int(round(float(lpa) * 100000)))          # rupees per year
    except ValueError:
        return lpa


def _rule_answer(q: str, cfg: dict):
    ans = _ctc_answer(q, cfg)
    if ans is not None:
        return ans
    a_cfg = cfg.get("answers", {})
    skill_specific = re.search(r"experience (do you have )?(with|in|using|on|of working with) ", q) is not None
    for rule in a_cfg.get("rules", []):
        if skill_specific and "total_experience_years" in str(rule.get("answer", "")):
            continue          # "years of experience with Kubernetes" is not your total experience
        if any(m.lower() in q for m in rule.get("match", [])):
            return fill(str(rule.get("answer", "")), cfg) or None   # blank = not set yet -> unknown
    if re.search(r"how many years|years of (work )?experience", q) and not ai.enabled(cfg):
        return str(a_cfg.get("default_years_for_skill", "2"))     # AI off: fall back to a flat default
    return None


def _pick_option(answer: str, opts: list[str]):
    al = answer.lower()
    for o in opts:
        if o.lower() == al:
            return o
    for o in opts:
        if o.lower().startswith(al) or al in o.lower():
            return o
    # numeric answer vs range options like "5-7 years"
    if al.replace(".", "").isdigit():
        n = float(al)
        for o in opts:
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", o)]
            if len(nums) >= 2 and nums[0] <= n <= nums[1]:
                return o
            if len(nums) == 1 and "+" in o and n >= nums[0]:
                return o
    return None


def resolve(question: str, cfg: dict, options: list[str] | None = None, job: dict | None = None):
    """Returns the answer text (or the option to pick), or None if unknown."""
    q = " ".join((question or "").lower().split())
    policy = cfg.get("answers", {}).get("unknown_question_policy", "skip")
    opts = None
    if options is not None:
        opts = [o.strip() for o in options if o and o.strip() and not o.lower().startswith("select")]
        if not opts:
            return None

    answer = _rule_answer(q, cfg) if q else None
    if answer is not None:
        if opts is None:
            return answer
        picked = _pick_option(answer, opts)
        if picked:
            return picked

    # no rule (or rule didn't match any option) -> ask the AI, which answers from your resume
    if q:
        ai_ans = ai.answer_question(question, cfg, opts, job)
        if ai_ans is not None:
            return _pick_option(ai_ans, opts) if opts else ai_ans

    if policy == "best_guess":
        return opts[0] if opts else "Yes"
    return None
