import os
from pathlib import Path

import yaml


class SafeDict(dict):
    """Leaves unknown {placeholders} untouched instead of raising KeyError."""
    def __missing__(self, key):
        return "{" + key + "}"


SECRETS = Path(".secrets.json")   # written by the dashboard; stays on your computer


def _secret(key: str) -> str:
    try:
        import json
        return json.loads(SECRETS.read_text(encoding="utf-8")).get(key, "")
    except Exception:
        return ""


def load_config(path: str = "config.yaml") -> dict:
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"Config not found: {path}. Copy config.example.yaml to config.yaml and edit it.")
    cfg = yaml.safe_load(p.read_text(encoding="utf-8"))
    email = cfg.get("email", {})
    email["password"] = os.environ.get(email.get("password_env", "JOB_AGENT_EMAIL_PASSWORD"), "") or _secret("email_password")
    cfg["email"] = email
    Path(cfg["tracker"]["db_path"]).parent.mkdir(parents=True, exist_ok=True)
    return cfg


def fill(template: str, cfg: dict, **extra) -> str:
    """Fill a template with profile values plus job/contact values."""
    prof = cfg.get("profile", {})
    values = {k: str(v) for k, v in prof.items()}
    values.update({
        "my_name": prof.get("name", ""),
        "years": str(prof.get("total_experience_years", "")),
    })
    values.update({k: ("" if v is None else str(v)) for k, v in extra.items()})
    return (template or "").format_map(SafeDict(values)).strip()
