"""Single tracker for everything: jobs, contacts, activity log, unanswered questions.
Stored in SQLite and exported to an Excel workbook after every run."""
import datetime as dt
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, source TEXT, title TEXT, company TEXT, location TEXT, url TEXT,
  company_url TEXT, description TEXT, easy_apply INTEGER DEFAULT 0,
  score REAL, score_reasons TEXT,
  status TEXT DEFAULT 'found',          -- found, shortlisted, skipped, applied, needs_manual, external, failed, interview, rejected, offer
  applied_at TEXT, status_detail TEXT,
  hr_email TEXT, hr_email_sent_at TEXT, followups_sent INTEGER DEFAULT 0, last_followup_at TEXT,
  replied INTEGER DEFAULT 0,
  poster_name TEXT, poster_url TEXT,
  referral_status TEXT,                 -- searched, connection_pending, requested, none_found
  referral_contact TEXT, referral_updated_at TEXT,
  notes TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS contacts(
  profile_url TEXT PRIMARY KEY, name TEXT, headline TEXT, company TEXT, job_id TEXT,
  degree TEXT, status TEXT,             -- connection_pending, messaged, failed
  requested_at TEXT, messaged_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, job_id TEXT, action TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS unanswered(
  question TEXT PRIMARY KEY, times_seen INTEGER DEFAULT 1, last_job TEXT, last_seen TEXT);
"""


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class DB:
    def __init__(self, path: str):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self):
        """Add columns introduced after the first version (safe to run every time)."""
        want = {
            "contacts": {"followed_up_at": "TEXT", "replied_at": "TEXT", "reply_text": "TEXT",
                         "last_checked_at": "TEXT", "message_text": "TEXT"},
            "jobs": {"stage_updated_at": "TEXT", "closed_at": "TEXT"},
        }
        for table, cols in want.items():
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")

    # ---------- jobs ----------
    def has_job(self, job_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is not None

    def add_job(self, job: dict) -> bool:
        if self.has_job(job["id"]):
            return False
        job = {**job, "created_at": now(), "updated_at": now()}
        cols = ",".join(job)
        self.conn.execute(f"INSERT INTO jobs({cols}) VALUES({','.join('?' * len(job))})", list(job.values()))
        self.conn.commit()
        self.log(job["id"], "found", f"{job.get('title')} @ {job.get('company')}")
        return True

    def update_job(self, job_id: str, **fields):
        fields["updated_at"] = now()
        sets = ",".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE jobs SET {sets} WHERE id=?", [*fields.values(), job_id])
        self.conn.commit()

    def get_job(self, job_id: str):
        r = self.conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(r) if r else None

    def jobs(self, where: str = "1=1", params=(), order: str = "score DESC") -> list[dict]:
        return [dict(r) for r in self.conn.execute(f"SELECT * FROM jobs WHERE {where} ORDER BY {order}", params)]

    # ---------- contacts ----------
    def get_contact(self, url: str):
        r = self.conn.execute("SELECT * FROM contacts WHERE profile_url=?", (url,)).fetchone()
        return dict(r) if r else None

    def upsert_contact(self, url: str, **fields):
        fields["updated_at"] = now()
        if self.get_contact(url):
            sets = ",".join(f"{k}=?" for k in fields)
            self.conn.execute(f"UPDATE contacts SET {sets} WHERE profile_url=?", [*fields.values(), url])
        else:
            fields["profile_url"] = url
            cols = ",".join(fields)
            self.conn.execute(f"INSERT INTO contacts({cols}) VALUES({','.join('?' * len(fields))})", list(fields.values()))
        self.conn.commit()

    def contacts(self, status: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM contacts WHERE status=?", (status,))]

    def company_contacts(self, company: str, statuses=("messaged", "followed_up")) -> list[dict]:
        q = f"SELECT * FROM contacts WHERE lower(company)=lower(?) AND status IN ({','.join('?' * len(statuses))})"
        return [dict(r) for r in self.conn.execute(q, (company, *statuses))]

    # ---------- log / limits ----------
    def log(self, job_id, action, detail=""):
        self.conn.execute("INSERT INTO events(ts,job_id,action,detail) VALUES(?,?,?,?)",
                          (now(), job_id, action, str(detail)[:500]))
        self.conn.commit()
        print(f"[{action}] {job_id or ''} {str(detail)[:120]}")

    def count_today(self, action: str) -> int:
        today = dt.date.today().isoformat()
        return self.conn.execute("SELECT COUNT(*) FROM events WHERE action=? AND ts>=?", (action, today)).fetchone()[0]

    def add_unanswered(self, question: str, job_id: str):
        q = " ".join(question.split())[:300]
        self.conn.execute(
            """INSERT INTO unanswered(question,last_job,last_seen) VALUES(?,?,?)
               ON CONFLICT(question) DO UPDATE SET times_seen=times_seen+1,last_job=excluded.last_job,last_seen=excluded.last_seen""",
            (q, job_id, now()))
        self.conn.commit()

    # ---------- export ----------
    def export_excel(self, path: str):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment
        from openpyxl.utils import get_column_letter

        colours = {"applied": "C6EFCE", "interview": "9BC2E6", "offer": "70AD47", "needs_manual": "FFEB9C",
                   "external": "FCE4D6", "failed": "F4B084", "rejected": "D9D9D9", "skipped": "EDEDED"}
        wb = Workbook()
        sheets = [
            ("Tracker", ["id", "status", "score", "title", "company", "location", "source", "url", "applied_at",
                         "status_detail", "hr_email", "hr_email_sent_at", "followups_sent", "replied",
                         "referral_status", "referral_contact", "poster_name", "score_reasons", "notes", "created_at"],
             "SELECT * FROM jobs ORDER BY COALESCE(applied_at, created_at) DESC"),
            ("Referral Contacts", ["name", "headline", "company", "degree", "status", "profile_url", "job_id",
                                   "requested_at", "messaged_at"], "SELECT * FROM contacts ORDER BY updated_at DESC"),
            ("Activity Log", ["ts", "action", "job_id", "detail"], "SELECT * FROM events ORDER BY id DESC LIMIT 5000"),
            ("Unanswered Questions", ["question", "times_seen", "last_job", "last_seen"],
             "SELECT * FROM unanswered ORDER BY times_seen DESC"),
        ]
        for i, (name, cols, sql) in enumerate(sheets):
            ws = wb.active if i == 0 else wb.create_sheet()
            ws.title = name
            ws.append(cols)
            for c in ws[1]:
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="1F4E78")
            for row in self.conn.execute(sql):
                ws.append([row[c] for c in cols])
            for col_idx, col in enumerate(cols, 1):
                width = 60 if col in ("score_reasons", "detail", "question", "status_detail") else 22
                if col in ("url", "profile_url"):
                    width = 45
                ws.column_dimensions[get_column_letter(col_idx)].width = width
                if col in ("url", "profile_url"):
                    for cell in ws.iter_cols(min_col=col_idx, max_col=col_idx, min_row=2):
                        for c in cell:
                            if c.value:
                                c.hyperlink = c.value
                                c.font = Font(color="0563C1", underline="single")
            if name == "Tracker":
                for r in range(2, ws.max_row + 1):
                    fill = colours.get(ws.cell(r, 2).value)
                    if fill:
                        ws.cell(r, 2).fill = PatternFill("solid", fgColor=fill)
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
            for row in ws.iter_rows(min_row=2):
                for c in row:
                    c.alignment = Alignment(vertical="top", wrap_text=False)
        wb.save(path)

    def summary(self) -> dict:
        return {r["status"]: r["n"] for r in self.conn.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status")}
