"""Called by macOS launchd every 30 minutes. Starts the daily run once per day, at/after the time set on the dashboard.
If the dashboard is open, the run starts there (so you can watch it live); otherwise it runs in the background."""
import datetime as dt
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / ".ui_state.json"
PORT = 8765


def main():
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    sch = cfg.get("schedule", {})
    st = json.loads(STATE.read_text()) if STATE.exists() else {}
    today = dt.date.today().isoformat()
    if not sch.get("enabled") or st.get("last_scheduled_run") == today \
            or dt.datetime.now().strftime("%H:%M") < str(sch.get("time", "10:00")):
        return
    st["last_scheduled_run"] = today
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st))
    dry = bool(sch.get("dry_run"))
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M} scheduled run (dry_run={dry})", flush=True)
    try:   # dashboard open -> run there
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/run", data=json.dumps({"command": "run", "dry_run": dry}).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5)
        print("started in the dashboard", flush=True)
        return
    except Exception:
        pass
    subprocess.run([sys.executable, "-u", "main.py", "run", "--scheduled"] + (["--dry-run"] if dry else []), cwd=ROOT)


if __name__ == "__main__":
    main()
