"""Job Agent dashboard.  Start with:  python ui.py   → opens http://127.0.0.1:8765"""
import datetime as dt
import json
import os
import shutil
import smtplib
import subprocess
import sys
import threading
import time
import webbrowser
from email.message import EmailMessage
from pathlib import Path

import yaml
from flask import Flask, jsonify, request, send_file

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
from jobagent.db import DB, now  # noqa: E402
from jobagent.browser import read_login_status  # noqa: E402

CONFIG = ROOT / "config.yaml"
SECRETS = ROOT / ".secrets.json"
STATE = ROOT / "data" / ".ui_state.json"
PORT = int(os.environ.get("JOB_AGENT_PORT", 8765))
app = Flask(__name__, static_folder=None)
app.json.sort_keys = False


# ------------------------------------------------------------------ config helpers
def _str_rep(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


yaml.SafeDumper.add_representer(str, _str_rep)


def read_cfg() -> dict:
    if not CONFIG.exists():
        shutil.copy(ROOT / "config.example.yaml", CONFIG)
    c = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    c.setdefault("schedule", {"enabled": False, "time": "10:00", "dry_run": False})
    return c


def write_cfg(c: dict):
    c = json.loads(json.dumps(c))
    c.get("email", {}).pop("password", None)
    if CONFIG.exists():
        shutil.copy(CONFIG, CONFIG.with_suffix(".yaml.bak"))
    CONFIG.write_text(yaml.safe_dump(c, sort_keys=False, allow_unicode=True, width=1000), encoding="utf-8")


def get_db() -> DB:
    c = read_cfg()
    path = os.environ.get("JOB_AGENT_DB") or c["tracker"]["db_path"]      # env override is for testing
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return DB(path)


def read_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ------------------------------------------------------------------ process runner
class Runner:
    def __init__(self):
        self.proc, self.lines, self.cmd, self.started, self.finished, self.code = None, [], None, None, None, None
        self.lock = threading.Lock()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, args: list[str]):
        with self.lock:
            if self.running():
                raise RuntimeError("Something is already running — wait for it or press Stop.")
            self.lines, self.cmd, self.started, self.finished, self.code = [], " ".join(args), now(), None, None
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            self.proc = subprocess.Popen([sys.executable, "-u", "main.py", *args], cwd=ROOT, env=env,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         encoding="utf-8", errors="replace", bufsize=1)
            threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.append(line.rstrip("\n"))
            if len(self.lines) > 3000:
                self.lines = self.lines[-2000:]
        self.code = self.proc.wait()
        self.finished = now()
        self.lines.append(f"— finished ({'OK' if self.code == 0 else f'exit code {self.code}'}) —")

    def stop(self):
        if self.running():
            self.proc.terminate()
            self.lines.append("— stopped by you —")

    def state(self, offset: int = 0) -> dict:
        return {"running": self.running(), "cmd": self.cmd, "started": self.started, "finished": self.finished,
                "code": self.code, "offset": len(self.lines), "lines": self.lines[offset:]}


runner = Runner()


LAUNCHD = Path.home() / "Library" / "LaunchAgents" / "com.jobagent.daily.plist"


def scheduler():
    if LAUNCHD.exists():      # macOS background schedule installed -> it handles daily runs (avoids double runs)
        return
    while True:
        try:
            c = read_cfg().get("schedule", {})
            st = read_json(STATE)
            today = dt.date.today().isoformat()
            if c.get("enabled") and dt.datetime.now().strftime("%H:%M") >= str(c.get("time", "10:00")) \
                    and st.get("last_scheduled_run") != today and not runner.running():
                runner.start(["run"] + (["--dry-run"] if c.get("dry_run") else []))
                st["last_scheduled_run"] = today
                STATE.parent.mkdir(parents=True, exist_ok=True)
                STATE.write_text(json.dumps(st))
        except Exception as e:
            print("[scheduler]", e)
        time.sleep(30)


# ------------------------------------------------------------------ API
@app.get("/")
def index():
    return send_file(ROOT / "ui" / "index.html")


@app.get("/api/summary")
def summary():
    c, db = read_cfg(), get_db()
    q = lambda sql, p=(): db.conn.execute(sql, p).fetchone()[0]  # noqa: E731
    lim = c.get("limits", {})
    days = []
    for i in range(13, -1, -1):
        d = (dt.date.today() - dt.timedelta(days=i)).isoformat()
        days.append({"date": d, "applied": q("SELECT COUNT(*) FROM events WHERE action='applied' AND substr(ts,1,10)=?", (d,)),
                     "found": q("SELECT COUNT(*) FROM events WHERE action='found' AND substr(ts,1,10)=?", (d,))})
    return jsonify({
        "status": db.summary(),
        "total": q("SELECT COUNT(*) FROM jobs"),
        "replies": q("SELECT COUNT(*) FROM jobs WHERE replied=1"),
        "hr_emails": q("SELECT COUNT(*) FROM jobs WHERE hr_email_sent_at IS NOT NULL"),
        "followups": q("SELECT COALESCE(SUM(followups_sent),0) FROM jobs"),
        "referrals_asked": q("SELECT COUNT(*) FROM contacts WHERE status IN ('messaged','followed_up','replied')"),
        "connections_pending": q("SELECT COUNT(*) FROM contacts WHERE status='connection_pending'"),
        "unanswered": q("SELECT COUNT(*) FROM unanswered"),
        "today": {
            "applied": [db.count_today("applied"), lim.get("applications_per_day", 25)],
            "connections": [db.count_today("connection_request"), lim.get("connection_requests_per_day", 15)],
            "messages": [db.count_today("referral_message"), lim.get("messages_per_day", 20)],
            "emails": [db.count_today("email_sent") + db.count_today("followup_sent"), lim.get("emails_per_day", 20)],
        },
        "days": days,
        "recent": [dict(r) for r in db.conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 12")],
        "schedule": c.get("schedule", {}),
        "background_schedule": LAUNCHD.exists(),
        "last_scheduled_run": read_json(STATE).get("last_scheduled_run"),
        "email_ready": bool(os.environ.get(c.get("email", {}).get("password_env", "JOB_AGENT_EMAIL_PASSWORD"))
                            or read_json(SECRETS).get("email_password")),
        "resume_ok": Path(c.get("profile", {}).get("resume_path", "") or "-").exists(),
        "logged_in_once": bool(read_login_status().get("linkedin", {}).get("ok")),
        "ai_ready": bool(os.environ.get("OPENAI_API_KEY") or read_json(SECRETS).get("openai_api_key")),
        "config_ready": "your.email@gmail.com" not in CONFIG.read_text(encoding="utf-8"),
    })


@app.get("/api/jobs")
def jobs():
    db = get_db()
    where, params = ["1=1"], []
    if request.args.get("status"):
        where.append("status=?"); params.append(request.args["status"])
    if request.args.get("source"):
        where.append("source=?"); params.append(request.args["source"])
    if request.args.get("q"):
        where.append("(title LIKE ? OR company LIKE ? OR location LIKE ?)"); params += [f"%{request.args['q']}%"] * 3
    rows = db.conn.execute(
        f"SELECT id,source,title,company,location,url,score,status,applied_at,hr_email,hr_email_sent_at,followups_sent,"
        f"replied,referral_status,referral_contact,created_at,notes FROM jobs WHERE {' AND '.join(where)} "
        f"ORDER BY COALESCE(applied_at, created_at) DESC LIMIT 1000", params)
    return jsonify([dict(r) for r in rows])


@app.get("/api/jobs/<path:job_id>")
def job(job_id):
    db = get_db()
    j = db.get_job(job_id)
    if not j:
        return jsonify({"error": "not found"}), 404
    j["events"] = [dict(r) for r in db.conn.execute("SELECT * FROM events WHERE job_id=? ORDER BY id DESC", (job_id,))]
    j["contacts"] = [dict(r) for r in db.conn.execute("SELECT * FROM contacts WHERE job_id=?", (job_id,))]
    return jsonify(j)


@app.post("/api/jobs/<path:job_id>")
def update_job(job_id):
    db, body = get_db(), request.json or {}
    fields = {k: body[k] for k in ("status", "notes", "hr_email", "replied") if k in body}
    if fields.get("status") == "applied" and not (db.get_job(job_id) or {}).get("applied_at"):
        fields["applied_at"] = now()
    db.update_job(job_id, **fields)
    if "status" in fields:
        db.log(job_id, "manual_update", f"status → {fields['status']}")
    return jsonify(db.get_job(job_id))


@app.post("/api/jobs/<path:job_id>/apply")
def apply_now(job_id):
    try:
        runner.start(["apply", "--job", job_id] + (["--dry-run"] if (request.json or {}).get("dry_run") else []))
        return jsonify({"ok": True})
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 409


@app.get("/api/contacts")
def contacts():
    rows = get_db().conn.execute("SELECT c.*, j.title job_title FROM contacts c LEFT JOIN jobs j ON j.id=c.job_id "
                                 "ORDER BY c.updated_at DESC")
    return jsonify([dict(r) for r in rows])


@app.get("/api/events")
def events():
    action = request.args.get("action")
    sql, p = "SELECT * FROM events", []
    if action:
        sql += " WHERE action=?"; p.append(action)
    rows = get_db().conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*p, int(request.args.get("limit", 400))))
    return jsonify([dict(r) for r in rows])


@app.get("/api/questions")
def questions():
    rows = get_db().conn.execute("SELECT * FROM unanswered ORDER BY times_seen DESC, last_seen DESC")
    return jsonify({"unanswered": [dict(r) for r in rows], "rules": read_cfg().get("answers", {}).get("rules", []),
                    "policy": read_cfg().get("answers", {}).get("unknown_question_policy", "skip"),
                    "default_years": read_cfg().get("answers", {}).get("default_years_for_skill", "3")})


@app.post("/api/questions/answer")
def answer_question():
    b = request.json or {}
    match = [m.strip().lower() for m in b.get("match", []) if m.strip()]
    if not match or not str(b.get("answer", "")).strip():
        return jsonify({"error": "Give some words to match and an answer."}), 400
    c = read_cfg()
    c.setdefault("answers", {}).setdefault("rules", []).insert(0, {"match": match, "answer": str(b["answer"]).strip()})
    write_cfg(c)
    db = get_db()
    retried = 0
    if b.get("question"):
        db.conn.execute("DELETE FROM unanswered WHERE question=?", (b["question"],))
        if b.get("retry", True):
            cur = db.conn.execute("UPDATE jobs SET status='shortlisted', status_detail='retry after new answer' "
                                  "WHERE status='needs_manual' AND status_detail LIKE ?", (f"%{b['question'][:80]}%",))
            retried = cur.rowcount
        db.conn.commit()
        db.log(None, "answer_added", f"{match} → {b['answer']} ({retried} jobs re-queued)")
    return jsonify({"ok": True, "retried": retried})


@app.post("/api/questions/dismiss")
def dismiss_question():
    db = get_db()
    db.conn.execute("DELETE FROM unanswered WHERE question=?", ((request.json or {}).get("question"),))
    db.conn.commit()
    return jsonify({"ok": True})


@app.post("/api/answers")
def save_answers():
    b = request.json or {}
    c = read_cfg()
    a = c.setdefault("answers", {})
    a["rules"] = [{"match": [m.strip().lower() for m in r.get("match", []) if m.strip()], "answer": str(r.get("answer", ""))}
                  for r in b.get("rules", []) if r.get("match")]
    if "policy" in b:
        a["unknown_question_policy"] = b["policy"]
    if "default_years" in b:
        a["default_years_for_skill"] = str(b["default_years"])
    write_cfg(c)
    return jsonify({"ok": True})


@app.get("/api/config")
def get_config():
    c = read_cfg()
    c.pop("answers", None)
    return jsonify(c)


@app.post("/api/config")
def save_config():
    new = request.json or {}
    c = read_cfg()
    for k, v in new.items():
        if k != "answers":
            c[k] = v
    for key in ("profile", "search", "scoring", "limits", "tracker"):
        if key not in c:
            return jsonify({"error": f"missing section {key}"}), 400
    write_cfg(c)
    return jsonify({"ok": True})


@app.post("/api/secret")
def save_secret():
    s, body = read_json(SECRETS), request.json or {}
    for k in ("email_password", "openai_api_key"):
        if k in body and str(body[k]).strip():
            s[k] = str(body[k]).strip()
    SECRETS.write_text(json.dumps(s), encoding="utf-8")
    SECRETS.chmod(0o600)
    return jsonify({"ok": True})


@app.post("/api/test-email")
def test_email():
    c = read_cfg()
    e = c.get("email", {})
    pw = os.environ.get(e.get("password_env", ""), "") or read_json(SECRETS).get("email_password", "")
    try:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = e["username"], e["username"], "Job Agent — test e-mail"
        msg.set_content("If you can read this, your Job Agent can send HR e-mails and follow-ups.")
        with smtplib.SMTP(e["smtp_host"], int(e["smtp_port"]), timeout=20) as s:
            s.starttls()
            s.login(e["username"], pw)
            s.send_message(msg)
        return jsonify({"ok": True})
    except Exception as ex:
        return jsonify({"error": str(ex)}), 400


@app.post("/api/run")
def run():
    b = request.json or {}
    cmd = b.get("command", "run")
    if cmd not in ("run", "search", "pipeline", "apply", "referrals", "email", "followup", "login", "check-login", "report"):
        return jsonify({"error": "unknown command"}), 400
    try:
        runner.start([cmd] + (["--dry-run"] if b.get("dry_run") and cmd not in ("login", "check-login") else []))
        return jsonify({"ok": True})
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 409


@app.get("/api/run")
def run_state():
    st = runner.state(int(request.args.get("offset", 0)))
    st["logins"] = read_login_status()
    return jsonify(st)


@app.post("/api/run/stop")
def run_stop():
    runner.stop()
    return jsonify({"ok": True})



# ------------------------------------------------------------------ referral pipeline
STAGES = [  # (key, label) in pipeline order
    ("found", "Found"), ("shortlisted", "Shortlisted"), ("referral_asked", "Referral asked"),
    ("referral_followed_up", "Followed up"), ("referral_replied", "Replied — your move"),
    ("applied", "Applied"), ("interview", "Interview"), ("offer", "Offer"),
]


def _plus_days(ts, days):
    try:
        return (dt.datetime.fromisoformat(ts) + dt.timedelta(days=days)).isoformat(timespec="seconds")
    except Exception:
        return None


@app.get("/api/pipeline")
def pipeline():
    db, c = get_db(), read_cfg()
    r = c.get("referrals", {})
    fdays, adays = float(r.get("followup_after_days", 1)), float(r.get("apply_after_followup_days", 1))
    rows = []
    jobs = db.jobs("status NOT IN ('skipped')", order="COALESCE(stage_updated_at, updated_at) DESC")
    contacts = {}
    for row in db.conn.execute("SELECT * FROM contacts"):
        contacts.setdefault((row["company"] or "").lower(), []).append(dict(row))
    for j in jobs:
        people = [p for p in contacts.get((j.get("company") or "").lower(), [])
                  if p["degree"] == "1st" or p["job_id"] == j["id"]]
        st, nxt, due = j["status"], "", None
        live = [p for p in people if p["status"] in ("messaged", "followed_up")]
        if st == "shortlisted":
            nxt = ("Referral planned (dry run): " + j["referral_contact"]) if j.get("referral_status") == "planned" \
                else "Next run: check connections → referral or apply"
        elif st == "referral_asked":
            due = min((_plus_days(p["messaged_at"], fdays) for p in live if p.get("messaged_at")), default=None)
            nxt = "Follow up if no reply"
        elif st == "referral_followed_up":
            due = max((_plus_days(p["followed_up_at"], adays) for p in live if p.get("followed_up_at")), default=None)
            nxt = "Apply directly if still no reply"
        elif st == "referral_replied":
            who = next((p for p in people if p["status"] == "replied"), {})
            nxt = f"Reply to {who.get('name', 'them')} on LinkedIn, then mark Applied/Interview"
        elif st == "needs_manual":
            nxt = "Finish the application yourself: " + (j.get("status_detail") or "")[:120]
        elif st == "external":
            nxt = "Apply on the company site"
        elif st == "closed":
            nxt = "Opening closed — dropped"
        elif st == "applied":
            nxt = "Applied — mark Interview/Rejected when you hear back" + (" (HR e-mail follow-ups are automatic)" if j.get("hr_email") else "")
        rows.append({k: j.get(k) for k in ("id", "title", "company", "location", "url", "score", "status", "applied_at",
                                           "referral_status", "status_detail", "created_at", "stage_updated_at")}
                    | {"people": [{k: p.get(k) for k in ("name", "headline", "profile_url", "status", "messaged_at",
                                                         "followed_up_at", "replied_at", "reply_text", "requested_at")}
                                  for p in people],
                       "next": nxt, "due": due})
    counts = {k: 0 for k, _ in STAGES}
    for k, n in db.conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status"):
        if k in counts:
            counts[k] = n
    counts["found"] = db.conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    other = {k: db.conn.execute("SELECT COUNT(*) FROM jobs WHERE status=?", (k,)).fetchone()[0]
             for k in ("needs_manual", "external", "closed", "failed", "rejected")}
    people_stats = {k: db.conn.execute("SELECT COUNT(*) FROM contacts WHERE status=?", (k,)).fetchone()[0]
                    for k in ("messaged", "followed_up", "replied", "connection_pending", "planned")}
    return jsonify({"stages": [{"key": k, "label": l, "n": counts[k]} for k, l in STAGES], "other": other,
                    "people": people_stats, "linkedin": read_login_status().get("linkedin", {}), "rows": rows})


@app.get("/api/export")
def export():
    c, db = read_cfg(), get_db()
    db.export_excel(c["tracker"]["excel_path"])
    return send_file(ROOT / c["tracker"]["excel_path"], as_attachment=True, download_name="Job_Tracker.xlsx")


if __name__ == "__main__":
    read_cfg()
    threading.Thread(target=scheduler, daemon=True).start()
    url = f"http://127.0.0.1:{PORT}"
    print(f"\n  Job Agent dashboard running at {url}\n  Keep this window open. Press Ctrl+C to stop.\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=PORT, debug=False, threaded=True)
