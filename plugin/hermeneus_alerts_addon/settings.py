"""The sender address, the two automation settings and the disabled list."""
import logging
import os
import time
from urllib.parse import urlsplit

from . import host

log = logging.getLogger("hermeneus_alerts")

NAME = "HERMENEUS_ALERTS_URL"
PLUGIN = "hermeneus-alerts"
clock = time.monotonic
_addresses = {}      # profile home -> (looked up at, address)
_disabled = {}       # profile home -> last verdict that could be read


def reset():
    _addresses.clear()
    _disabled.clear()


def _clean(value):
    return str(value or "").strip().strip("\"'").strip()


def _managed():
    get = host.lookup("hermes_cli.config", "get_env_value")
    if not get:
        return os.environ.get(NAME)
    try:
        return get(NAME)
    except (Exception, SystemExit):
        return None          # never borrow the process environment of another profile


def _from_the_main_process():
    """With many profiles the host gives a setting of its environment to nobody but the profile at work, and to no route at
    all. What a process was started with for the main home is the whole server's, like the main home's .env; what it was
    started with for another profile stays that one's."""
    try:
        is_main = host.process_home().resolve() == host.root_dir().resolve()
    except OSError:
        return None
    return os.environ.get(NAME) if is_main else None


def _from_env_file():
    try:
        text = (host.root_dir() / ".env").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    found = ""
    for line in text.splitlines():
        name, sign, value = line.partition("=")
        if sign and name.strip() == NAME:
            found = _clean(value)
    return found


def _usable(address):
    if any(c.isspace() or not c.isprintable() for c in address) or set("\\?#") & set(address):
        return False
    try:
        parts = urlsplit(address)
        parts.port
        if "@" in parts.netloc or not parts.hostname:
            return False
    except ValueError:
        return False
    return parts.scheme == "https" or (parts.scheme == "http"
                                       and parts.hostname in ("127.0.0.1", "localhost", "::1"))


def address():
    """The active profile's sender address, or "" when there is no usable one."""
    key, now = str(host.home_dir()), clock()
    cached = _addresses.get(key)
    if cached and now - cached[0] < 5:
        return cached[1]
    value = _clean(_managed()) or _from_env_file() or _clean(_from_the_main_process())
    if value and not _usable(value):
        log.warning("%s is not usable: it must be https (or http on this machine) "
                    "with no user, password, query or fragment", NAME)
        value = ""
    _addresses[key] = (now, value)
    return value


def _config_of(home):
    """The config document of a profile home, or None when it cannot be read."""
    read = host.lookup("hermes_cli.config_backend", "read_config_doc_readonly")
    if not read:
        return None
    try:
        return read(home / "config.yaml") or {}
    except FileNotFoundError:
        return {}
    except (Exception, SystemExit):
        return None


def _loaded_config():
    load = host.lookup("hermes_cli.config", "load_config_readonly")
    try:
        return load() if load else None
    except (Exception, SystemExit):
        return None


def _dig(doc, *path):
    for key in path:
        doc = doc.get(key) if isinstance(doc, dict) else None
    return doc


def automation_modes(plugin_dir):
    if plugin_dir.parent.name == "plugins":
        doc = _config_of(plugin_dir.parent.parent)
    else:
        doc = _loaded_config()
    stored = _dig(doc, "plugins", "entries", PLUGIN, "settings")
    modes = {}
    for name in ("cron", "kanban"):
        value = _dig(stored, f"notify_{name}")
        if value is False:
            value = "off"
        modes[name] = value if value in ("off", "errors", "all") else "errors"
    return modes


def disabled(home):
    """Whether that profile's config lists the add-on as disabled. An outage keeps the last answer."""
    doc = _config_of(home)
    if doc is None and not host.lookup("hermes_cli.config_backend", "read_config_doc_readonly"):
        doc = _loaded_config()       # an older host: the active profile is the one asked about
    if doc is not None:
        listed = _dig(doc, "plugins", "disabled")
        _disabled[str(home)] = isinstance(listed, list) and PLUGIN in listed
    return _disabled.get(str(home), False)
