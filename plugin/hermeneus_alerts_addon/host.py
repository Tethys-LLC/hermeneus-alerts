"""Every call into Hermes. All are internals, so each is imported late and may be missing."""
import importlib
import logging
import os
from pathlib import Path

log = logging.getLogger("hermeneus_alerts")


def lookup(module, name=None):
    """A host module or attribute, or None. SystemExit too: a host import may exit."""
    try:
        found = importlib.import_module(module)
        return found if name is None else getattr(found, name, None)
    except (Exception, SystemExit):
        return None


def process_home():
    return Path(os.environ.get("HERMES_HOME", "").strip() or Path.home() / ".hermes").expanduser()


def home_dir():
    get = lookup("hermes_constants", "get_hermes_home")
    try:
        return Path(get()) if get else process_home()
    except (Exception, SystemExit):
        return process_home()


def root_dir():
    get = lookup("hermes_constants", "get_default_hermes_root")
    if get:
        try:
            return Path(get())
        except (Exception, SystemExit):
            pass
    home = process_home()
    return home.parent.parent if home.parent.name == "profiles" else home


def active_profile():
    """The profile name, with the default profile as the empty string."""
    get = lookup("hermes_cli.profiles", "get_active_profile_name")
    try:
        name = str(get() or "") if get else ""
    except (Exception, SystemExit):
        name = ""
    return "" if name == "default" else name


def bot_name(profile):
    fallback = profile or "Hermes"
    directory = lookup("hermes_cli.profiles", "get_profile_dir")
    read = lookup("hermes_cli.profiles", "read_profile_meta")
    if not (directory and read):
        return fallback
    try:
        meta = read(directory(profile or "default"))
        for key in ("bot_title", "display_name"):
            value = str(meta.get(key) or "").strip()
            if value:
                return value
    except (Exception, SystemExit):
        pass
    return fallback


def safe_worker():
    check = lookup("agent.safe_worker_policy", "safe_worker_enabled")
    try:
        return bool(check()) if check else False
    except (Exception, SystemExit):
        return True


def redact(text):
    """The host's secret redaction. Without it the text is withheld, never sent raw."""
    if not text:
        return ""
    hide = lookup("agent.redact", "redact_sensitive_text")
    try:
        return str(hide(text, force=True)) if hide else ""
    except (Exception, SystemExit):
        return ""
