"""E-mails HR addresses found in job posts, sends follow-ups, and stops when they reply."""
import datetime as dt
import imaplib
import mimetypes
import smtplib
from email.message import EmailMessage
from pathlib import Path

from .config import fill
from .db import now


class Mailer:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.e = cfg["email"]

    def ready(self) -> bool:
        return bool(self.e.get("enabled") and self.e.get("username") and self.e.get("password"))

    def send(self, to: str, subject: str, body: str, attach: str | None = None):
        msg = EmailMessage()
        msg["From"] = f"{self.cfg['profile']['name']} <{self.e['username']}>"
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        if attach and Path(attach).exists():
            ctype = mimetypes.guess_type(attach)[0] or "application/octet-stream"
            main, sub = ctype.split("/", 1)
            msg.add_attachment(Path(attach).read_bytes(), maintype=main, subtype=sub, filename=Path(attach).name)
        with smtplib.SMTP(self.e["smtp_host"], int(self.e["smtp_port"])) as s:
            s.starttls()
            s.login(self.e["username"], self.e["password"])
            s.send_message(msg)

    def has_reply_from(self, address: str, since_iso: str) -> bool:
        """True if any e-mail from this address (or its company domain) arrived since the date."""
        try:
            since = dt.datetime.fromisoformat(since_iso).strftime("%d-%b-%Y")
            domain = address.split("@")[1]
            with imaplib.IMAP4_SSL(self.e["imap_host"]) as m:
                m.login(self.e["username"], self.e["password"])
                m.select("INBOX", readonly=True)
                free_mail = domain in ("gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "rediffmail.com")
                who = address if free_mail else domain
                _, data = m.search(None, f'(FROM "{who}" SINCE {since})')
                return bool(data and data[0].split())
        except Exception as ex:
            print(f"[imap] could not check replies: {ex}")
            return False


def send_hr_emails(db, cfg, mailer: Mailer, dry_run=False):
    if not mailer.ready():
        print("[email] skipped — email disabled or password env var not set")
        return
    t = cfg["templates"]
    limit = cfg["limits"]["emails_per_day"]
    for job in db.jobs("hr_email IS NOT NULL AND hr_email<>'' AND hr_email_sent_at IS NULL "
                       "AND status IN ('applied','external','needs_manual')"):
        if db.count_today("email_sent") + db.count_today("followup_sent") >= limit:
            print("[email] daily limit reached")
            return
        ctx = dict(title=job["title"], company=job["company"], url=job["url"])
        subject, body = fill(t["hr_email_subject"], cfg, **ctx), fill(t["hr_email_body"], cfg, **ctx)
        if dry_run:
            db.log(job["id"], "email_dry_run", f"to {job['hr_email']}: {subject}")
            continue
        try:
            mailer.send(job["hr_email"], subject, body,
                        cfg["profile"].get("resume_path") if cfg["email"].get("attach_resume") else None)
            db.update_job(job["id"], hr_email_sent_at=now())
            db.log(job["id"], "email_sent", job["hr_email"])
        except Exception as ex:
            db.log(job["id"], "email_error", ex)


def send_followups(db, cfg, mailer: Mailer, dry_run=False):
    if not mailer.ready():
        return
    e, t = cfg["email"], cfg["templates"]
    cutoff = (dt.datetime.now() - dt.timedelta(days=int(e.get("followup_after_days", 5)))).isoformat()
    for job in db.jobs("hr_email_sent_at IS NOT NULL AND replied=0 AND followups_sent < ? "
                       "AND COALESCE(last_followup_at, hr_email_sent_at) < ? "
                       "AND status NOT IN ('rejected','interview','offer')",
                       (int(e.get("max_followups", 2)), cutoff)):
        if mailer.has_reply_from(job["hr_email"], job["hr_email_sent_at"]):
            db.update_job(job["id"], replied=1)
            db.log(job["id"], "reply_detected", job["hr_email"])
            continue
        if db.count_today("email_sent") + db.count_today("followup_sent") >= cfg["limits"]["emails_per_day"]:
            return
        ctx = dict(title=job["title"], company=job["company"], url=job["url"],
                   sent_date=job["hr_email_sent_at"][:10])
        if dry_run:
            db.log(job["id"], "followup_dry_run", job["hr_email"])
            continue
        try:
            mailer.send(job["hr_email"], fill(t["followup_subject"], cfg, **ctx), fill(t["followup_body"], cfg, **ctx))
            db.update_job(job["id"], followups_sent=job["followups_sent"] + 1, last_followup_at=now())
            db.log(job["id"], "followup_sent", f"#{job['followups_sent'] + 1} to {job['hr_email']}")
        except Exception as ex:
            db.log(job["id"], "email_error", ex)
