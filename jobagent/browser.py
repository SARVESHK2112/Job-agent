"""Browser session. Uses a persistent profile so you log in once by hand
(handles OTP / captcha) and the agent reuses the session — no passwords stored."""
import datetime as dt
import json
import os
import random
import time
from pathlib import Path

from playwright.sync_api import sync_playwright


class Browser:
    def __init__(self, cfg: dict, headless=None):
        self.cfg = cfg
        b = cfg.get("browser", {})
        self.profile_dir = os.environ.get("JOB_AGENT_PROFILE_DIR") or b.get("profile_dir", ".browser-profile")
        self.headless = b.get("headless", False) if headless is None else headless
        self.slow_mo = b.get("slow_mo_ms", 60)

    def __enter__(self):
        self.pw = sync_playwright().start()
        self.ctx = self.pw.chromium.launch_persistent_context(
            self.profile_dir,
            headless=self.headless,
            slow_mo=self.slow_mo,
            viewport={"width": 1366, "height": 860},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            args=["--disable-blink-features=AutomationControlled"],
        )
        self.ctx.set_default_timeout(15000)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        return self

    def __exit__(self, *exc):
        try:
            self.ctx.close()
        finally:
            self.pw.stop()


LOGIN_STATUS = Path(os.environ.get("JOB_AGENT_LOGIN_STATUS")
                    or Path(__file__).resolve().parent.parent / "data" / "login_status.json")
# Session cookies that only exist once you are actually signed in.
AUTH_COOKIES = {"linkedin": ("linkedin.com", "li_at")}


def read_login_status() -> dict:
    try:
        return json.loads(LOGIN_STATUS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_login_status(site: str, ok: bool):
    """Remember whether a site is logged in, so the dashboard can show it."""
    data = read_login_status()
    data[site] = {"ok": ok, "checked": dt.datetime.now().isoformat(timespec="seconds")}
    LOGIN_STATUS.parent.mkdir(parents=True, exist_ok=True)
    LOGIN_STATUS.write_text(json.dumps(data, indent=2), encoding="utf-8")


def cookie_logins(ctx) -> dict:
    """{'linkedin': True/False, 'naukri': True/False} from the browser's session cookies."""
    try:
        cookies = ctx.cookies()
    except Exception:
        return {}
    return {site: any(c["name"] == name and dom in c.get("domain", "") and c.get("value") for c in cookies)
            for site, (dom, name) in AUTH_COOKIES.items()}


def pause(cfg: dict, factor: float = 1.0):
    lim = cfg.get("limits", {})
    time.sleep(random.uniform(lim.get("min_delay_seconds", 4), lim.get("max_delay_seconds", 11)) * factor)


def first_text(page, selectors: list[str], timeout: int = 2500) -> str:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="attached", timeout=timeout)
            t = loc.inner_text().strip()
            if t:
                return t
        except Exception:
            continue
    return ""


def first_attr(page, selectors: list[str], attr: str) -> str:
    for sel in selectors:
        try:
            v = page.locator(sel).first.get_attribute(attr, timeout=1500)
            if v:
                return v
        except Exception:
            continue
    return ""


def visible(locator, timeout: int = 1500) -> bool:
    try:
        locator.first.wait_for(state="visible", timeout=timeout)
        return True
    except Exception:
        return False
