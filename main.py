"""Job Agent — search, score, apply, e-mail HR, follow up and ask for referrals.

  python main.py login                 # one-time: log in to LinkedIn + Naukri in the opened browser
  python main.py run                   # the full daily pipeline
  python main.py run --dry-run         # everything except actually submitting / sending
  python main.py search | apply | email | followup | referrals | report
  python main.py mark linkedin:123456 interview "HR call on Monday"
"""
import argparse
import datetime as dt

from jobagent.browser import Browser, pause, cookie_logins, save_login_status
from jobagent.config import load_config
from jobagent.db import DB, now
from jobagent.emailer import Mailer, send_hr_emails, send_followups
from jobagent.referrals import request_referrals, check_accepted_connections
from jobagent.pipeline import start_referrals, check_referrals, apply_job
from jobagent.scoring import score_job, extract_emails
from jobagent.sources import linkedin, naukri

SOURCES = {"linkedin": linkedin, "naukri": naukri}


def cmd_login(cfg):
    """Open LinkedIn in a visible browser; mark it connected as soon as the session cookie appears."""
    import time
    with Browser(cfg, headless=False) as b:
        b.page.goto("https://www.linkedin.com/login")
        print(">>> Log in to LinkedIn in the browser (complete any OTP).")
        print(">>> When you're done, simply CLOSE the browser window — your session is saved.", flush=True)
        connected = False
        try:
            while b.ctx.pages:
                if not connected and cookie_logins(b.ctx).get("linkedin"):
                    connected = True
                    save_login_status("linkedin", True)
                    print("✓ LinkedIn connected", flush=True)
                time.sleep(1)
        except Exception:
            pass
        if not connected:
            connected = bool(cookie_logins(b.ctx).get("linkedin"))
            save_login_status("linkedin", connected)
        print("✓ LinkedIn connected — session saved." if connected
              else "✗ LinkedIn not logged in yet — press Connect LinkedIn again to finish.", flush=True)


def cmd_check_login(cfg):
    """Quick headless check of the saved session (used by the dashboard's Refresh button)."""
    with Browser(cfg, headless=True) as b:
        ok = bool(cookie_logins(b.ctx).get("linkedin"))
    save_login_status("linkedin", ok)
    print("✓ LinkedIn connected" if ok else "✗ LinkedIn disconnected — press Connect LinkedIn to log in.", flush=True)


def cmd_search(cfg, db, page):
    s = cfg["search"]
    added = 0
    for src in s["sources"]:
        mod = SOURCES[src]
        ok = mod.logged_in(page)
        if src == "linkedin":
            save_login_status(src, ok)
        if not ok:
            db.log(None, "login_needed", f"{src}: not logged in — run `python main.py login`")
            continue
        for kw in s["keywords"]:
            for loc in s["locations"]:
                try:
                    jobs = mod.search(page, cfg, db, kw, loc)
                except Exception as e:
                    db.log(None, "search_error", f"{src} '{kw}' in {loc}: {e}")
                    continue
                for job in jobs:
                    score, reasons = score_job(job, cfg)
                    emails = extract_emails(job.get("description", ""))
                    job.update(score=score, score_reasons=reasons, hr_email=emails[0] if emails else None,
                               status="shortlisted" if score >= cfg["scoring"]["min_score_to_apply"] else "skipped")
                    if db.add_job(job):
                        added += 1
                pause(cfg)
    db.log(None, "search_done", f"{added} new jobs")


def cmd_apply(cfg, db, page, dry_run=False, only_job=None):
    """Apply directly (no referral step): one job with --job, or every shortlisted job."""
    todo = db.jobs("id=?", (only_job,)) if only_job else db.jobs("status='shortlisted'")
    for job in todo:
        if apply_job(page, db, cfg, job, dry_run) == "limit":
            break
        pause(cfg)


def cmd_report(cfg, db):
    db.export_excel(cfg["tracker"]["excel_path"])
    s = db.summary()
    print("\n===== Job tracker =====")
    for k in ["shortlisted", "applied", "needs_manual", "external", "failed", "interview", "offer", "rejected", "skipped"]:
        if s.get(k):
            print(f"  {k:<14}{s[k]}")
    unanswered = db.conn.execute("SELECT COUNT(*) FROM unanswered").fetchone()[0]
    if unanswered:
        print(f"  ! {unanswered} form questions need an answer rule (see 'Unanswered Questions' sheet)")
    print(f"Tracker saved: {cfg['tracker']['excel_path']}\n")


def main():
    ap = argparse.ArgumentParser(description="Automated job search agent")
    ap.add_argument("command", choices=["login", "check-login", "run", "search", "pipeline", "apply", "email", "followup", "referrals", "report", "mark"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--dry-run", action="store_true", help="do everything except submit applications / send messages")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--job", help="with `apply`: apply to just this job id")
    ap.add_argument("--scheduled", action="store_true", help="started by the daily schedule (records the run date)")
    a = ap.parse_args()

    cfg = load_config(a.config)
    if a.command == "login":
        return cmd_login(cfg)
    if a.command == "check-login":
        return cmd_check_login(cfg)
    db = DB(cfg["tracker"]["db_path"])

    if a.command == "mark":
        job_id, status = a.args[0], a.args[1]
        db.update_job(job_id, status=status, notes=" ".join(a.args[2:]) or None)
        db.log(job_id, "manual_update", status)
        return cmd_report(cfg, db)
    if a.command == "report":
        return cmd_report(cfg, db)

    mailer = Mailer(cfg)
    if a.command in ("email", "followup"):
        (send_hr_emails if a.command == "email" else send_followups)(db, cfg, mailer, a.dry_run)
        return cmd_report(cfg, db)

    started = dt.datetime.now()
    with Browser(cfg, headless=True if a.headless else None) as b:
        p = b.page
        if a.command in ("run", "search"):
            cmd_search(cfg, db, p)
        if a.command in ("run", "pipeline"):
            check_referrals(p, db, cfg, a.dry_run)      # replies / follow-ups / closed openings / apply after no reply
            start_referrals(p, db, cfg, a.dry_run)      # new jobs: referral first if you know someone, else apply
        if a.command == "apply":
            cmd_apply(cfg, db, p, a.dry_run, a.job)
        if a.command in ("run", "referrals") and "linkedin" in cfg["search"]["sources"]:
            check_accepted_connections(p, db, cfg, a.dry_run)
            request_referrals(p, db, cfg, a.dry_run)
    if a.command == "run":
        send_hr_emails(db, cfg, mailer, a.dry_run)
        send_followups(db, cfg, mailer, a.dry_run)
    if a.scheduled:
        import json, pathlib
        sp = pathlib.Path("data/.ui_state.json")
        st = json.loads(sp.read_text()) if sp.exists() else {}
        st["last_scheduled_run"] = dt.date.today().isoformat()
        sp.write_text(json.dumps(st))
    db.log(None, "run_finished", f"{a.command} in {(dt.datetime.now() - started).seconds // 60} min")
    cmd_report(cfg, db)


if __name__ == "__main__":
    main()
