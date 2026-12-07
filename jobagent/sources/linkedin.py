"""LinkedIn: search jobs, read job pages, Easy Apply, messages and connection requests."""
import re
from pathlib import Path
from urllib.parse import urlencode, quote

from .. import answers
from ..browser import pause, first_text, first_attr, visible

BASE = "https://www.linkedin.com"


def logged_in(page) -> bool:
    page.goto(BASE + "/feed/", wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    return "/feed" in page.url and "login" not in page.url and "authwall" not in page.url


# ------------------------------------------------------------------ search
CARD_IDS_JS = """() => {
  const ids = [];
  document.querySelectorAll("[componentkey^='job-card-component-ref-'], [data-occludable-job-id], [data-job-id]").forEach(e => {
    const v = e.getAttribute('data-occludable-job-id') || e.getAttribute('data-job-id')
              || (e.getAttribute('componentkey') || '').split('-').pop();
    if (v && /^\\d+$/.test(v) && !ids.includes(v)) ids.push(v);
  });
  return ids;
}"""


def search(page, cfg, db, keyword: str, location: str) -> list[dict]:
    s = cfg["search"]
    params = {"keywords": keyword, "sortBy": "DD"}
    if location.lower() == "remote":
        params.update(location="India", f_WT="2")
    else:
        params["location"] = f"{location}, India" if "india" not in location.lower() else location
    if s.get("posted_within_days"):
        params["f_TPR"] = f"r{int(s['posted_within_days']) * 86400}"
    if s.get("linkedin_easy_apply_only", True):
        params["f_AL"] = "true"

    max_jobs = s.get("max_jobs_per_query", 25)
    ids: list[str] = []
    for start in range(0, max_jobs + 25, 25):
        page.goto(f"{BASE}/jobs/search/?{urlencode(params)}&start={start}", wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
        _scroll_job_list(page)
        new = [i for i in page.evaluate(CARD_IDS_JS) if i not in ids]
        if not new:
            break
        ids.extend(new)
        if len(ids) >= max_jobs:
            break
        pause(cfg, 0.5)

    jobs = []
    for jid in ids[:max_jobs]:
        if db.has_job(f"linkedin:{jid}"):
            continue
        try:
            jobs.append(fetch_job(page, jid))
        except Exception as e:
            db.log(f"linkedin:{jid}", "fetch_error", e)
        pause(cfg, 0.6)
    return jobs


def _scroll_job_list(page):
    page.evaluate("""async () => {
        const card = document.querySelector("[componentkey^='job-card-component-ref-'], [data-occludable-job-id], [data-job-id]");
        let el = card;
        while (el && el !== document.body && el.scrollHeight <= el.clientHeight + 5) el = el.parentElement;
        const box = el || document.scrollingElement;
        for (let i = 0; i < 12; i++) { box.scrollBy(0, 600); await new Promise(r => setTimeout(r, 350)); }
    }""")


JOB_PAGE_JS = """() => {
  const main = document.querySelector('main') || document.body;
  const text = main.innerText;
  const lines = text.split('\\n').map(l => l.trim()).filter(Boolean);
  const about = text.indexOf('About the job');
  let poster = null;
  const all = [...main.querySelectorAll('*')];
  const hdr = all.find(e => e.childElementCount === 0 && /Meet the hiring team/i.test(e.textContent));
  if (hdr) {
    let box = hdr; for (let i = 0; i < 5 && box && !box.querySelector('a[href*="/in/"]'); i++) box = box.parentElement;
    const a = box && box.querySelector('a[href*="/in/"]');
    if (a) poster = {url: a.href.split('?')[0], name: a.innerText.split('\\n')[0].trim()};
  }
  const co = main.querySelector('a[href*="/company/"]');
  return {
    title: document.title, lines: lines.slice(0, 8),
    description: about >= 0 ? text.slice(about + 13, about + 4200).trim() : '',
    closed: /No longer accepting applications|This job is no longer available/i.test(text),
    applied: /Applied \\d+ \\w+ ago|Application submitted|You applied/i.test(text),
    company_url: co ? co.href.split('?')[0] : '',
    poster,
  };
}"""


def _read_job_page(page) -> dict:
    return page.evaluate(JOB_PAGE_JS)


def fetch_job(page, jid: str) -> dict:
    url = f"{BASE}/jobs/view/{jid}/"
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    try:
        page.locator("button[aria-label*='see more description' i], button:has-text('See more')").first.click(timeout=1500)
    except Exception:
        pass
    info = _read_job_page(page)
    parts = [x.strip() for x in info["title"].split("|")]          # "Title (may contain |) | Company | LinkedIn"
    if parts and parts[-1].lower() == "linkedin":
        parts = parts[:-1]
    company = parts[-1] if len(parts) >= 2 else ""
    title = " | ".join(parts[:-1]) if len(parts) >= 2 else (parts[0] if parts else "")
    location = ""
    for line in info["lines"]:
        if "·" in line and ("ago" in line or "applicant" in line or "India" in line):
            location = line.split("·")[0].strip()
            break
    poster = info.get("poster") or {}
    return {
        "id": f"linkedin:{jid}",
        "source": "linkedin",
        "url": url,
        "title": title,
        "company": company,
        "company_url": info.get("company_url", ""),
        "location": location,
        "description": info.get("description", "")[:4000],
        "easy_apply": int(visible(page.locator("button[aria-label*='Easy Apply'], button.jobs-apply-button:has-text('Easy Apply')"), 2000)),
        "poster_name": poster.get("name", ""),
        "poster_url": poster.get("url", "") if "/in/" in poster.get("url", "") else "",
    }


def job_state(page, url: str) -> str:
    """'open' | 'closed' | 'applied' for a job page."""
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    info = _read_job_page(page)
    if info["closed"]:
        return "closed"
    if info["applied"]:
        return "applied"
    return "open"


# ------------------------------------------------------------------ easy apply
EASY_BTN = "button[aria-label*='Easy Apply'], button.jobs-apply-button:has-text('Easy Apply')"
MODAL_HEADING = "h2:has-text('Apply to'), h3:has-text('Apply to')"

FORM_JS = r"""(h) => {
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  let m = h;
  while (m && ![...m.querySelectorAll('button')].some(b => /^(Next|Review|Submit application|Continue to next step)$/i.test(clean(b.innerText)))) m = m.parentElement;
  if (!m) return null;
  const labelFor = el => {
    if (el.id) { const l = m.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l && clean(l.innerText)) return clean(l.innerText); }
    const wrap = el.closest('label'); if (wrap && clean(wrap.innerText)) return clean(wrap.innerText);
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = lb.split(' ').map(i => (document.getElementById(i) || {}).innerText || '').join(' '); if (clean(t)) return clean(t); }
    return '';
  };
  const optText = r => {
    const wrap = r.closest('label'); if (wrap && clean(wrap.innerText)) return clean(wrap.innerText);
    if (r.id) { const l = m.querySelector(`label[for="${CSS.escape(r.id)}"]`); if (l) { const t = clean(l.innerText); if (t) return t; } }
    // newer layout: <div><input aria-label="question"><label/></div><div><p>Yes</p></div> -> climb until text appears,
    // but never past a box that holds another radio of the same group
    let c = r.parentElement;
    for (let i = 0; i < 5 && c && c !== m; i++, c = c.parentElement) {
      if ([...c.querySelectorAll('input[type=radio]')].filter(x => x.name === r.name).length > 1) break;
      if (clean(c.innerText)) return clean(c.innerText);
    }
    return r.value;
  };
  const groupQuestion = (els, opts) => {
    const al = els.map(e => clean(e.getAttribute('aria-label')));
    if (al[0] && al.every(a => a === al[0])) return al[0];
    const fs = els[0].closest('fieldset');
    if (fs) { const lg = fs.querySelector('legend'); if (lg && clean(lg.innerText)) return clean(lg.innerText.split('\n')[0]); }
    let c = els[0].parentElement;
    while (c && c !== m && !els.every(x => c.contains(x))) c = c.parentElement;
    for (let i = 0; i < 3 && c && c !== m; i++, c = c.parentElement) {
      let t = c.innerText || '';
      for (const o of opts) t = t.split(o).join('\n');
      t = t.split('\n').map(clean).filter(x => x && !/^(Required|Please make a selection|Select an option)$/i.test(x));
      if (t.length) return t[0];
    }
    return '';
  };
  let n = 0; const tag = el => { const id = 'ja' + (n++); el.setAttribute('data-ja', id); return id; };
  const out = [], seen = new Set();
  m.querySelectorAll('input, select, textarea').forEach(el => {
    if (el.type === 'hidden') return;
    if (el.type === 'file') { out.push({kind: 'file', id: tag(el)}); return; }
    if (el.type === 'radio') {
      if (seen.has(el.name)) return; seen.add(el.name);
      const rs = [...m.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)];
      let opts = rs.map(optText);
      const q = groupQuestion(rs, opts);
      opts = opts.map(o => o.startsWith(q) && o.length > q.length ? clean(o.slice(q.length)) : o);
      out.push({kind: 'radio', q, opts, ids: rs.map(tag), checked: rs.some(r => r.checked)});
      return;
    }
    if (el.type === 'checkbox') { out.push({kind: 'checkbox', q: labelFor(el) || optText(el), id: tag(el), checked: el.checked}); return; }
    if (el.offsetParent === null) return;
    if (el.tagName === 'SELECT') {
      const cur = el.options[el.selectedIndex];
      out.push({kind: 'select', q: labelFor(el), id: tag(el), opts: [...el.options].map(o => clean(o.text)),
                val: cur ? clean(cur.text) : '', required: el.required || el.getAttribute('aria-required') === 'true'});
      return;
    }
    out.push({kind: el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text'), q: labelFor(el), id: tag(el), val: el.value,
              numeric: el.type === 'number' || /numeric/i.test(el.id) || el.inputMode === 'numeric',
              combo: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete')});
  });
  m.querySelectorAll('[data-ja-btn]').forEach(b => b.removeAttribute('data-ja-btn'));
  const btns = [...m.querySelectorAll('button')];
  for (const [k, re] of [['submit', /^Submit application$/i], ['review', /^Review( your application)?$/i], ['next', /^(Next|Continue to next step)$/i]]) {
    const b = btns.find(b => re.test(clean(b.innerText)) || re.test(clean(b.getAttribute('aria-label'))));
    if (b) b.setAttribute('data-ja-btn', k);
  }
  const errors = [...m.querySelectorAll('[role=alert], .artdeco-inline-feedback--error')].map(e => clean(e.innerText)).filter(Boolean);
  return {fields: out, progress: (clean(m.innerText).match(/\d+\/\d+ pages|\d+%/) || [''])[0], errors,
          resume_names: [...m.querySelectorAll('h3, h4, p, span')].map(e => clean(e.innerText)).filter(t => /\.pdf$/i.test(t)).slice(0, 10)};
}"""


def easy_apply(page, job: dict, cfg: dict, db, dry_run=False):
    """Returns (status, detail): applied | needs_manual | external | failed | closed | dry_run"""
    page.goto(job["url"], wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    info = _read_job_page(page)
    if info["closed"]:
        return "closed", "no longer accepting applications"
    if info["applied"]:
        return "applied", "already applied earlier"
    btn = page.locator(EASY_BTN).first
    if not visible(btn, 4000):
        return "external", "no Easy Apply button (company site application)"
    btn.click()
    heading = page.locator(MODAL_HEADING).first
    # LinkedIn sometimes shows a "Job search safety reminder" first
    cont = page.locator("button:has-text('Continue applying'), a:has-text('Continue applying')").first
    if not visible(heading, 3000) and visible(cont, 3000):
        cont.click()
    if not visible(heading, 10000):
        return "failed", "Easy Apply window didn't open"

    unknown: list[str] = []
    answered: list[str] = []
    last_progress, same = None, 0
    for _ in range(15):
        form = None
        for _wait in (1500, 1500, 2500, 3000):
            page.wait_for_timeout(_wait)
            form = heading.evaluate(FORM_JS) if heading.count() else None
            if form:
                break
        if not form:
            _discard(page)
            return "failed", "could not read the Easy Apply form"
        step_unknown = _fill_form(page, form, cfg, db, job, answered)
        unknown += step_unknown

        if page.locator("[data-ja-btn='submit']").count():
            if unknown:      # never submit with questions left unanswered
                break
            _untick_follow(page)
            if dry_run:
                _discard(page)
                return "dry_run", "reached Submit (dry run, not sent)" + (f"; answered: {' | '.join(answered)[:300]}" if answered else "")
            page.locator("[data-ja-btn='submit']").first.click()
            page.wait_for_timeout(4000)
            _close_dialogs(page)
            return "applied", "Easy Apply submitted"

        nxt = page.locator("[data-ja-btn='review'], [data-ja-btn='next']").first
        if not nxt.count():
            break
        nxt.click()
        page.wait_for_timeout(2000)
        form2 = heading.evaluate(FORM_JS) if heading.count() else None
        progress = (form2 or {}).get("progress") if form2 else None
        if form2 and progress == form.get("progress") and form2.get("errors"):
            same += 1
            if same >= 2 or step_unknown:
                unknown += [f"(form error) {e}" for e in form2["errors"][:3]]
                break
        else:
            same = 0

    _discard(page)
    detail = "unanswered: " + " | ".join(dict.fromkeys(unknown))[:400] if unknown else "form could not be completed"
    return "needs_manual", detail


def _fill_form(page, form, cfg, db, job, answered) -> list[str]:
    unknown = []
    resume_file = Path(cfg["profile"].get("resume_path") or "").name
    for f in form["fields"]:
        kind, q = f["kind"], (f.get("q") or "").strip()
        try:
            if kind == "file":
                continue
            if kind == "radio":
                if f["checked"]:
                    continue
                opts = f["opts"]
                if all(o.lower().endswith(".pdf") for o in opts if o):      # resume picker
                    pick = next((i for i, o in enumerate(opts) if resume_file and resume_file.lower().split(".pdf")[0] in o.lower()), None)
                    if pick is None:
                        pick = next((i for i, o in enumerate(opts) if "amazon" in o.lower()), 0)
                    page.locator(f"[data-ja='{f['ids'][pick]}']").evaluate("e => { e.scrollIntoView({block: 'center'}); if (!e.checked) e.click(); }")
                    continue
                ans = answers.resolve(q, cfg, opts, job=job)
                if ans is None or ans not in opts:
                    unknown.append(q or "(unlabelled choice)")
                    continue
                page.locator(f"[data-ja='{f['ids'][opts.index(ans)]}']").evaluate("e => { e.scrollIntoView({block: 'center'}); if (!e.checked) e.click(); }")
                answered.append(f"{q[:50]} → {ans}")
            elif kind == "select":
                cur = f.get("val") or ""
                if cur and not cur.lower().startswith("select"):
                    continue
                opts = [o for o in f["opts"] if o and not o.lower().startswith("select")]
                ans = answers.resolve(q, cfg, opts, job=job)
                if not ans:
                    unknown.append(q)
                    continue
                page.locator(f"[data-ja='{f['id']}']").select_option(label=ans)
                answered.append(f"{q[:50]} → {ans}")
            elif kind == "checkbox":
                if re.search(r"agree|terms|confirm|acknowledge|consent", q, re.I) and not f["checked"]:
                    page.locator(f"[data-ja='{f['id']}']").evaluate("e => { e.scrollIntoView({block: 'center'}); if (!e.checked) e.click(); }")
            else:
                if (f.get("val") or "").strip():
                    continue
                ans = answers.resolve(q, cfg, None, job=job)
                if ans is None:
                    unknown.append(q)
                    continue
                if f.get("numeric"):
                    ans = (re.findall(r"\d+(?:\.\d+)?", ans) or ["0"])[0]
                box = page.locator(f"[data-ja='{f['id']}']")
                box.fill(ans)
                if f.get("combo"):
                    page.wait_for_timeout(1200)
                    box.press("ArrowDown")
                    box.press("Enter")
                answered.append(f"{q[:50]} → {ans[:40]}")
        except Exception as e:
            unknown.append(f"{q} (error: {str(e)[:60]})")
    for q in unknown:
        db.add_unanswered(q, job["id"])
    return unknown


def _untick_follow(page):
    try:
        cb = page.locator("#follow-company-checkbox, input[type='checkbox'][id*='follow']").first
        if cb.count() and cb.is_checked():
            cb.evaluate("e => { if (e.checked) e.click(); }")
    except Exception:
        pass


def _discard(page):
    try:
        page.locator("button[aria-label='Dismiss']").first.click(timeout=2500)
        page.locator("button[data-control-name='discard_application_confirm_btn'], button:has-text('Discard')").first.click(timeout=3000)
    except Exception:
        pass


def _close_dialogs(page):
    for _ in range(2):
        try:
            page.locator("button[aria-label='Dismiss']").first.click(timeout=1500)
        except Exception:
            break


# ------------------------------------------------------------------ people / referrals
def find_people(page, company: str, degree: str = "F") -> list[dict]:
    """degree: F = 1st-degree, S = 2nd-degree. Returns people whose result text mentions the company."""
    url = f"{BASE}/search/results/people/?keywords={quote(company)}&network=%5B%22{degree}%22%5D&origin=FACETED_SEARCH"
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(4000)
    rows = page.evaluate("""() => {
        const out = {};
        document.querySelectorAll('main a[href*="/in/"]').forEach(a => {
            const u = a.href.split('?')[0];
            const li = a.closest('li') || a.parentElement;
            if (!out[u] || (li && li.innerText.length > out[u].length)) out[u] = li ? li.innerText : a.innerText;
        });
        return Object.entries(out).map(([url, text]) => ({url, text}));
    }""")
    people, cname = [], company.lower().split(" (")[0].strip()
    for r in rows:
        lines = [l.strip() for l in r["text"].split("\n") if l.strip()]
        current = "\n".join(l for l in lines if not l.lower().startswith("past:")).lower()
        if not lines or cname not in current:          # must work there now, not only in the past
            continue
        if degree == "F" and not re.search(r"•\s*1st", r["text"]):
            continue
        name = re.sub(r"\s*(View .*profile|•|·).*$", "", lines[0]).strip()
        headline = next((l for l in lines[1:] if len(l) > 12 and not re.match(r"^[•·]?\s*\d(st|nd|rd)", l)), "")
        people.append({"url": r["url"], "name": name, "headline": headline,
                       "degree": "1st" if degree == "F" else "2nd"})
    return people


def is_first_degree(page, profile_url: str) -> bool:
    page.goto(profile_url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    top = (page.locator("main section").first.inner_text(timeout=5000) or "")[:800]
    return bool(re.search(r"·\s*1st", top))


def send_message(page, profile_url: str, text: str) -> bool:
    page.goto(profile_url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    btn = page.locator("main button:has-text('Message'), main a:has-text('Message')").first
    if not visible(btn, 4000):
        return False
    btn.click()
    box = page.locator("div.msg-form__contenteditable").last
    if not visible(box, 6000):
        return False
    box.click()
    box.fill(text)
    page.wait_for_timeout(800)
    page.locator("button.msg-form__send-button").last.click()
    page.wait_for_timeout(2000)
    try:
        page.locator("button:has-text('Close your'), .msg-overlay-bubble-header__control--close").last.click(timeout=1500)
    except Exception:
        pass
    return True


def send_connection(page, profile_url: str, note: str) -> bool:
    page.goto(profile_url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    main = page.locator("main section").first
    if visible(main.locator("button:has-text('Pending')"), 800):
        return True
    btn = main.locator("button[aria-label*='to connect'], button:has-text('Connect')").first
    if not visible(btn, 2000):
        try:
            main.locator("button[aria-label='More actions']").first.click(timeout=2000)
            btn = page.locator("div[role='button'][aria-label*='to connect']").first
            if not visible(btn, 2000):
                return False
        except Exception:
            return False
    btn.click()
    page.wait_for_timeout(1500)
    if note and visible(page.locator("button[aria-label='Add a note']"), 2000):
        page.locator("button[aria-label='Add a note']").click()
        ta = page.locator("textarea[name='message'], textarea#custom-message").first
        if visible(ta, 2500):
            ta.fill(note[:300])
            page.locator("button[aria-label='Send invitation'], button[aria-label='Send now'], div[role='dialog'] button:has-text('Send')").first.click()
            page.wait_for_timeout(2000)
            if not visible(page.locator("div[role='dialog']:has-text('note')"), 800):
                return True
    # free accounts run out of notes — send without one
    try:
        page.locator("button[aria-label='Send without a note'], div[role='dialog'] button:has-text('Send without')").first.click(timeout=3000)
        page.wait_for_timeout(1500)
        return True
    except Exception:
        try:
            page.locator("div[role='dialog'] button:has-text('Send')").first.click(timeout=2000)
            return True
        except Exception:
            return False


THREAD_JS = r"""() => {
  const evs = [...document.querySelectorAll('.msg-s-message-list__event')];
  let sender = '';
  return evs.map(e => {
    const n = e.querySelector('.msg-s-message-group__name');
    if (n && n.innerText.trim()) sender = n.innerText.trim();
    const body = [...e.querySelectorAll('.msg-s-event-listitem__body, p')].map(x => x.innerText).join(' ') || e.innerText;
    const t = e.querySelector('time');
    return {sender, text: body.replace(/\s+/g, ' ').trim(), time: t ? t.innerText.trim() : ''};
  });
}"""


def thread_status(page, profile_url: str, my_name: str, markers: list[str]) -> dict:
    """Open the chat with a connection and tell whether they replied after our message.
    Returns {found: bool, replied: bool, reply: str}. found=False when our message isn't in the thread."""
    page.goto(profile_url, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    btn = page.locator("main button:has-text('Message'), main a:has-text('Message')").first
    if not visible(btn, 4000):
        return {"found": False, "replied": False, "reply": "", "error": "no Message button"}
    btn.click()
    page.wait_for_timeout(4000)
    events = page.evaluate(THREAD_JS)
    me = (my_name or "").strip().lower()
    keys = [" ".join(m.split())[:40].lower() for m in markers if m]
    start = next((i for i, e in enumerate(events) if any(k and k in e["text"].lower() for k in keys)), None)
    res = {"found": start is not None, "replied": False, "reply": ""}
    if start is not None:
        theirs = [e for e in events[start + 1:] if e["sender"] and e["sender"].lower() != me]
        if theirs:
            res.update(replied=True, reply=theirs[-1]["text"][:300])
    try:
        page.locator("button:has-text('Close your'), .msg-overlay-bubble-header__control--close").last.click(timeout=1500)
    except Exception:
        pass
    return res
