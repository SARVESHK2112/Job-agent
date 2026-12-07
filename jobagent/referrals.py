"""Referral flow on LinkedIn, for every job you applied to:
  1. 1st-degree connections at the company  -> send referral request message right away
  2. Job poster / HR / recruiters (2nd-degree) -> send connection request with a short note
  3. Next runs: when a pending request is accepted -> send the referral request message
"""
from .browser import pause
from .config import fill
from .db import now
from .sources import linkedin as li


def _first_name(name: str) -> str:
    return (name or "there").split()[0].title()


def _can(db, cfg, action, key) -> bool:
    return db.count_today(action) < cfg["limits"][key]


def request_referrals(page, db, cfg, dry_run=False):
    r = cfg.get("referrals", {})
    if not r.get("enabled"):
        return
    t = cfg["templates"]
    kws = [k.lower() for k in r.get("hr_headline_keywords", [])]
    max_people = int(r.get("max_people_per_company", 2))
    done_companies = set()

    for job in db.jobs("status='applied' AND referral_status IS NULL AND company<>''", order="applied_at DESC"):
        company = job["company"].strip()
        if company.lower() in done_companies:
            db.update_job(job["id"], referral_status="same_company_handled")
            continue
        done_companies.add(company.lower())
        ctx = dict(title=job["title"], company=company, url=job["url"])
        contacted = []

        try:
            # 1) people you already know there
            firsts = li.find_people(page, company, "F") if r.get("message_any_first_degree", True) else []
            for p in firsts[:max_people]:
                if db.get_contact(p["url"]) or not _can(db, cfg, "referral_message", "messages_per_day"):
                    continue
                msg = fill(t["referral_message"], cfg, first_name=_first_name(p["name"]), **ctx)
                ok = dry_run or li.send_message(page, p["url"], msg)
                db.upsert_contact(p["url"], name=p["name"], headline=p["headline"], company=company,
                                  job_id=job["id"], degree="1st", status="messaged" if ok else "failed",
                                  messaged_at=now())
                db.log(job["id"], "referral_message" if ok else "referral_error",
                       f"{p['name']} ({'dry run' if dry_run else 'sent'})")
                if ok:
                    contacted.append(p["name"])
                pause(cfg)

            # 2) job poster + HR/recruiters you are not yet connected to
            if len(contacted) < max_people:
                targets = []
                if job.get("poster_url"):
                    targets.append({"url": job["poster_url"], "name": job.get("poster_name") or "", "headline": "Job poster"})
                pause(cfg, 0.5)
                for p in li.find_people(page, company, "S"):
                    if any(k in f" {p['headline'].lower()} " for k in kws):
                        targets.append(p)
                for p in targets[: max_people - len(contacted)]:
                    if db.get_contact(p["url"]):
                        continue
                    if not _can(db, cfg, "connection_request", "connection_requests_per_day"):
                        break
                    note = fill(t["connection_note"], cfg, first_name=_first_name(p["name"]), **ctx)
                    ok = dry_run or li.send_connection(page, p["url"], note)
                    db.upsert_contact(p["url"], name=p["name"], headline=p["headline"], company=company,
                                      job_id=job["id"], degree="2nd",
                                      status="connection_pending" if ok else "failed", requested_at=now())
                    db.log(job["id"], "connection_request" if ok else "connection_error",
                           f"{p['name']} ({'dry run' if dry_run else 'sent'})")
                    if ok:
                        contacted.append(p["name"] + " (pending)")
                    pause(cfg)
        except Exception as ex:
            db.log(job["id"], "referral_error", ex)

        status = ("requested" if any("pending" not in c for c in contacted)
                  else "connection_pending" if contacted else "none_found")
        db.update_job(job["id"], referral_status=status, referral_contact=", ".join(contacted),
                      referral_updated_at=now())


def check_accepted_connections(page, db, cfg, dry_run=False):
    """Pending requests that were accepted get the referral message."""
    t = cfg["templates"]
    for c in db.contacts("connection_pending"):
        if not _can(db, cfg, "referral_message", "messages_per_day"):
            return
        try:
            if not li.is_first_degree(page, c["profile_url"]):
                continue
            job = db.get_job(c["job_id"]) or {}
            msg = fill(t["referral_message"], cfg, first_name=_first_name(c["name"]),
                       title=job.get("title", ""), company=c["company"], url=job.get("url", ""))
            ok = dry_run or li.send_message(page, c["profile_url"], msg)
            db.upsert_contact(c["profile_url"], degree="1st", status="messaged" if ok else "failed", messaged_at=now())
            db.log(c["job_id"], "referral_message" if ok else "referral_error",
                   f"{c['name']} accepted → referral asked")
            if ok and job:
                db.update_job(job["id"], referral_status="requested", referral_updated_at=now())
        except Exception as ex:
            db.log(c["job_id"], "referral_error", ex)
        pause(cfg)
