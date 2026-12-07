"""Referral-first pipeline (LinkedIn).

For every shortlisted job:
  - you have a 1st-degree connection at the company -> send them the referral message, hold the application
  - no connection                                     -> apply directly (Easy Apply)

Every daily run, for jobs waiting on a referral:
  - the opening closed                     -> drop it (status 'closed'; company dropped when nothing is open)
  - the connection replied                 -> status 'referral_replied' (your move: reply / share CV)
  - no reply, message is >= 1 day old      -> send one follow-up
  - no reply, follow-up is >= 1 day old    -> apply directly

Job statuses used: shortlisted -> referral_asked -> referral_followed_up -> referral_replied | applied | closed
"""
import datetime as dt
from collections import defaultdict

from .browser import pause
from .config import fill
from .db import now
from .sources import linkedin as li

REFERRAL_STAGES = ("referral_asked", "referral_followed_up")


def _first_name(name: str) -> str:
    return (name or "there").split()[0].title()


def _messages_left(db, cfg) -> bool:
    used = db.count_today("referral_message") + db.count_today("referral_followup")
    return used < cfg["limits"]["messages_per_day"]


def _older_than(ts: str | None, days: float) -> bool:
    if not ts:
        return False
    return dt.datetime.now() - dt.datetime.fromisoformat(ts) >= dt.timedelta(days=days)


# ------------------------------------------------------------------ applying
def apply_job(page, db, cfg, job, dry_run=False, reason=""):
    """Easy Apply to one job and record the outcome. Returns the status."""
    from .sources import linkedin, naukri
    if db.count_today("applied") >= cfg["limits"]["applications_per_day"]:
        db.log(job["id"], "limit", "daily application limit reached — will apply on the next run")
        return "limit"
    mod = linkedin if job["source"] == "linkedin" else naukri
    try:
        fn = mod.easy_apply if job["source"] == "linkedin" else mod.apply
        status, detail = fn(page, job, cfg, db, dry_run=dry_run)
    except Exception as e:
        status, detail = "failed", str(e)[:300]
    if reason:
        detail = f"{reason} — {detail}"
    if status == "dry_run":
        db.log(job["id"], "apply_dry_run", f"{job['title']} @ {job['company']} — {detail}")
        return status
    fields = dict(status=status, status_detail=detail, stage_updated_at=now())
    if status == "applied":
        fields["applied_at"] = now()
    if status == "closed":
        fields["closed_at"] = now()
    db.update_job(job["id"], **fields)
    db.log(job["id"], status, f"{job['title']} @ {job['company']} — {detail}")
    return status


# ------------------------------------------------------------------ step 1: new shortlisted jobs
def start_referrals(page, db, cfg, dry_run=False):
    r, t = cfg.get("referrals", {}), cfg["templates"]
    referral_first = r.get("enabled", True) and r.get("referral_first", True)
    max_people = int(r.get("max_people_per_company", 2))
    checked = {}   # company -> list of 1st-degree people (searched once per run)

    for job in db.jobs("status='shortlisted'", order="score DESC"):
        company = (job.get("company") or "").strip()
        if not referral_first or job["source"] != "linkedin" or not company:
            apply_job(page, db, cfg, job, dry_run)
            pause(cfg)
            continue

        # another job at this company already waiting on a referral -> join it, don't message twice
        active = db.company_contacts(company)
        if active:
            db.update_job(job["id"], status=active[0]["status"] == "followed_up" and "referral_followed_up" or "referral_asked",
                          referral_status="asked", referral_contact=", ".join(c["name"] for c in active),
                          referral_updated_at=now(), stage_updated_at=now())
            db.log(job["id"], "referral_joined", f"{company}: already asked {', '.join(c['name'] for c in active)}")
            continue

        key = company.lower()
        if key not in checked:
            try:
                checked[key] = li.find_people(page, company, "F")
            except Exception as e:
                db.log(job["id"], "referral_error", f"people search failed: {e}")
                checked[key] = []
            pause(cfg, 0.5)
        people = [p for p in checked[key] if not (db.get_contact(p["url"]) or {}).get("status") in ("messaged", "followed_up", "replied")]

        if not people:
            db.log(job["id"], "no_connection", f"no 1st-degree connection at {company} → applying directly")
            apply_job(page, db, cfg, job, dry_run, reason="no connection at company")
            pause(cfg)
            continue

        sent = []
        for p in people[:max_people]:
            if not _messages_left(db, cfg):
                db.log(job["id"], "limit", "daily message limit reached — continuing next run")
                break
            msg = fill(t["referral_message"], cfg, first_name=_first_name(p["name"]),
                       title=job["title"], company=company, url=job["url"])
            if dry_run:
                db.upsert_contact(p["url"], name=p["name"], headline=p["headline"], company=company, job_id=job["id"],
                                  degree="1st", status="planned", message_text=msg)
                db.log(job["id"], "referral_planned", f"would message {p['name']} ({p['headline'][:60]}) — dry run")
                sent.append(p["name"])
                continue
            ok = li.send_message(page, p["url"], msg)
            db.upsert_contact(p["url"], name=p["name"], headline=p["headline"], company=company, job_id=job["id"],
                              degree="1st", status="messaged" if ok else "failed", messaged_at=now(), message_text=msg)
            db.log(job["id"], "referral_message" if ok else "referral_error", f"{p['name']} — {'sent' if ok else 'could not send'}")
            if ok:
                sent.append(p["name"])
            pause(cfg)

        if dry_run:
            db.update_job(job["id"], referral_status="planned", referral_contact=", ".join(sent))
        elif sent:
            db.update_job(job["id"], status="referral_asked", referral_status="asked", referral_contact=", ".join(sent),
                          referral_updated_at=now(), stage_updated_at=now())
        else:
            apply_job(page, db, cfg, job, dry_run, reason="referral message could not be sent")


# ------------------------------------------------------------------ step 2: daily check
def check_referrals(page, db, cfg, dry_run=False):
    r, t = cfg.get("referrals", {}), cfg["templates"]
    follow_days = float(r.get("followup_after_days", 1))
    apply_days = float(r.get("apply_after_followup_days", 1))
    my_name = cfg["profile"].get("name", "")

    groups = defaultdict(list)
    for j in db.jobs(f"status IN {REFERRAL_STAGES}", order="created_at"):
        groups[(j.get("company") or "").strip()].append(j)

    for company, jobs in groups.items():
        # 1) is the opening still there?
        open_jobs = []
        for j in jobs:
            try:
                state = li.job_state(page, j["url"])
            except Exception as e:
                db.log(j["id"], "check_error", f"job page: {e}")
                state = "open"
            if state == "closed":
                db.update_job(j["id"], status="closed", status_detail="opening closed while waiting for referral",
                              closed_at=now(), stage_updated_at=now())
                db.log(j["id"], "job_closed", f"{j['title']} @ {company} — no longer accepting applications, dropped")
            elif state == "applied":
                db.update_job(j["id"], status="applied", status_detail="applied (seen on LinkedIn)",
                              applied_at=j.get("applied_at") or now(), stage_updated_at=now())
            else:
                open_jobs.append(j)
            pause(cfg, 0.5)
        contacts = db.company_contacts(company)
        if not open_jobs:
            for c in contacts:
                db.upsert_contact(c["profile_url"], status="dropped")
            db.log(None, "company_dropped", f"{company}: all openings closed")
            continue

        # 2) did anyone reply?
        replied = None
        for c in contacts:
            markers = [c.get("message_text") or "",
                       fill(t.get("referral_followup", ""), cfg, first_name=_first_name(c["name"]))]
            try:
                st = li.thread_status(page, c["profile_url"], my_name, markers)
            except Exception as e:
                db.log(c["job_id"], "check_error", f"thread {c['name']}: {e}")
                continue
            db.upsert_contact(c["profile_url"], last_checked_at=now())
            if st.get("replied"):
                replied = (c, st.get("reply", ""))
                db.upsert_contact(c["profile_url"], status="replied", replied_at=now(), reply_text=st.get("reply", ""))
                break
            pause(cfg, 0.5)
        if replied:
            c, text = replied
            for j in open_jobs:
                db.update_job(j["id"], status="referral_replied", referral_status="replied",
                              referral_updated_at=now(), stage_updated_at=now())
            db.log(open_jobs[0]["id"], "referral_reply", f"{c['name']} replied: {text[:200]}")
            continue

        # 3) no reply: follow up once, then apply directly
        to_follow = [c for c in contacts if c["status"] == "messaged" and _older_than(c.get("messaged_at"), follow_days)]
        if to_follow:
            for c in to_follow:
                if not _messages_left(db, cfg):
                    break
                j = next((x for x in open_jobs if x["id"] == c["job_id"]), open_jobs[0])
                msg = fill(t["referral_followup"], cfg, first_name=_first_name(c["name"]),
                           title=j["title"], company=company, url=j["url"])
                if dry_run:
                    db.log(j["id"], "followup_planned", f"would follow up with {c['name']} — dry run")
                    continue
                ok = li.send_message(page, c["profile_url"], msg)
                db.upsert_contact(c["profile_url"], status="followed_up" if ok else c["status"], followed_up_at=now() if ok else None)
                db.log(j["id"], "referral_followup" if ok else "referral_error", f"{c['name']} — follow-up {'sent' if ok else 'failed'}")
                pause(cfg)
            if not dry_run:
                for j in open_jobs:
                    db.update_job(j["id"], status="referral_followed_up", stage_updated_at=now())
            continue

        waiting = [c for c in contacts if c["status"] == "followed_up"]
        if waiting and all(_older_than(c.get("followed_up_at"), apply_days) for c in waiting):
            for j in open_jobs:
                db.update_job(j["id"], referral_status="no_reply", referral_updated_at=now())
                apply_job(page, db, cfg, j, dry_run, reason="no reply to referral request")
                pause(cfg)
        elif not contacts:
            # nobody left to wait for (messages failed / contacts removed) -> apply
            for j in open_jobs:
                apply_job(page, db, cfg, j, dry_run, reason="no active referral contact")
