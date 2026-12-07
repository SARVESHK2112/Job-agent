"""Naukri.com: search jobs, read job pages, apply (including the chatbot questionnaire)."""
import re
from urllib.parse import urlencode

from .. import answers
from ..browser import pause, first_text, visible

BASE = "https://www.naukri.com"


def logged_in(page) -> bool:
    page.goto(BASE + "/mnjuser/homepage", wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    return "nlogin" not in page.url and "login" not in page.url


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def search(page, cfg, db, keyword: str, location: str) -> list[dict]:
    s = cfg["search"]
    params = {"experience": int(float(cfg["profile"].get("total_experience_years", 0)))}
    if s.get("posted_within_days"):
        params["jobAge"] = int(s["posted_within_days"])
    if location.lower() == "remote":
        path, params["wfhType"] = f"{_slug(keyword)}-jobs", 2
    else:
        path = f"{_slug(keyword)}-jobs-in-{_slug(location)}"

    max_jobs = s.get("max_jobs_per_query", 25)
    links: list[str] = []
    for pg in range(1, 4):
        page_path = path if pg == 1 else f"{path}-{pg}"      # Naukri paginates as ...-jobs-in-pune-2
        page.goto(f"{BASE}/{page_path}?{urlencode(params)}", wait_until="domcontentloaded")
        page.wait_for_timeout(4000)
        new = page.eval_on_selector_all("a.title, .srp-jobtuple-wrapper a[href*='job-listings']",
                                        "els => els.map(e => e.href)")
        new = [h.split("?")[0] for h in new if "job-listings" in h]
        new = [h for h in dict.fromkeys(new) if h not in links]
        if not new:
            break
        links.extend(new)
        if len(links) >= max_jobs:
            break
        pause(cfg, 0.5)

    jobs = []
    for href in links[:max_jobs]:
        m = re.search(r"-(\d{9,})", href)
        jid = f"naukri:{m.group(1) if m else _slug(href)[-40:]}"
        if db.has_job(jid):
            continue
        try:
            jobs.append(fetch_job(page, href, jid))
        except Exception as e:
            db.log(jid, "fetch_error", e)
        pause(cfg, 0.6)
    return jobs


def fetch_job(page, url: str, jid: str) -> dict:
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    return {
        "id": jid,
        "source": "naukri",
        "url": url,
        "title": first_text(page, ["h1"]),
        "company": first_text(page, ["div[class*='jd-header-comp-name'] a", "div[class*='jd-header-comp-name']",
                                     "a[href*='-jobs-careers-']"]).split("\n")[0],
        "company_url": "",
        "location": first_text(page, ["span[class*='location'] a", "span[class*='location']"]),
        "description": first_text(page, ["section[class*='job-desc']", "div[class*='dang-inner-html']",
                                         "div[class*='JDC']"], 4000),
        "easy_apply": int(visible(page.locator("#apply-button"), 2000)),
        "poster_name": first_text(page, ["div[class*='recruiter'] a", "div[class*='rec-name']"], 800),
        "poster_url": "",
    }


def apply(page, job: dict, cfg: dict, db, dry_run=False):
    page.goto(job["url"], wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    if visible(page.locator("#already-applied, button:has-text('Applied')"), 1200):
        return "applied", "already applied earlier"
    if visible(page.locator("#company-site-button, button:has-text('Apply on company site')"), 1500):
        return "external", "apply on company site"
    btn = page.locator("#apply-button").first
    if not visible(btn, 3000):
        return "external", "no Naukri apply button"
    if dry_run:
        return "dry_run", "apply button found (dry run, not clicked)"
    btn.click()
    page.wait_for_timeout(3500)

    unknown = []
    # Naukri sometimes opens a chatbot drawer with recruiter questions
    for _ in range(10):
        drawer = page.locator("div[class*='chatbot_Drawer'], div[class*='chatbot_DrawerContentWrapper'], div.chatbot_MessageContainer").first
        if not visible(drawer, 2500):
            break
        q = (drawer.locator("li.botItem, div[class*='botMsg']").last.inner_text(timeout=2000) or "").strip()
        chips = drawer.locator("div.ssrc__radio-btn-container label, div[class*='chatbot_Chip'], div.chatbot_Chip")
        if chips.count():
            opts = [c.strip() for c in chips.all_inner_texts()]
            pick = answers.resolve(q, cfg, opts)
            if not pick:
                unknown.append(q)
                break
            chips.nth(opts.index(pick)).click()
        else:
            box = drawer.locator("div[contenteditable='true'], input[type='text'], textarea").first
            ans = answers.resolve(q, cfg)
            if ans is None or not box.count():
                unknown.append(q)
                break
            box.click()
            box.fill(ans)
        drawer.locator("div.sendMsg, button:has-text('Save'), div[class*='sendMsg']").first.click()
        page.wait_for_timeout(2000)

    for q in unknown:
        db.add_unanswered(q, job["id"])
    if unknown:
        return "needs_manual", "unanswered: " + " | ".join(unknown)[:400]
    if visible(page.locator("text=/successfully applied|applied to|You have applied/i"), 5000) or \
            visible(page.locator("#already-applied, button:has-text('Applied')"), 1500):
        return "applied", "Naukri apply"
    return "needs_manual", "couldn't confirm application — please check"
