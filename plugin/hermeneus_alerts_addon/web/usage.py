"""GET /provider-quota: how much of the provider's allowance is left."""
import asyncio
import collections
import dataclasses
import functools
import math
import threading
import time
from datetime import datetime, timezone

from .. import host
from . import common

FRESH = 45
REFRESH_GAP = 10
ENTRIES = 64
BUILT_IN = {"openai-codex": "OpenAI Codex", "anthropic": "Anthropic", "openrouter": "OpenRouter"}
RETRY_HINT = "Check that the provider is signed in, then try again."
clock = time.monotonic


@dataclasses.dataclass
class Entry:
    lock: object = dataclasses.field(default_factory=threading.Lock)
    good: object = None
    good_at: float = 0.0
    forced_at: float = -math.inf
    last: object = None


_entries = collections.OrderedDict()
_lock = threading.Lock()


def _entry(key):
    with _lock:
        entry = _entries.pop(key, None) or Entry()
        _entries[key] = entry
        while len(_entries) > ENTRIES:
            _entries.popitem(last=False)
        return entry


def _good(snapshot):
    return bool(snapshot is not None and not getattr(snapshot, "unavailable_reason", None)
                and (getattr(snapshot, "windows", None) or getattr(snapshot, "details", None)))


def snapshot_for(provider, refresh):
    """The host's snapshot or None, through the cache."""
    entry = _entry((str(host.home_dir()), provider))
    with entry.lock:       # concurrent refreshes wait for one read
        now = clock()
        fresh = entry.good is not None and now - entry.good_at < FRESH
        if fresh and not refresh:
            return entry.good
        if refresh:
            if now - entry.forced_at < REFRESH_GAP:
                return entry.good if fresh else entry.last
            entry.forced_at = now
        fetch = host.lookup("agent.account_usage", "fetch_account_usage")
        try:
            found = fetch(provider) if fetch else None
        except (Exception, SystemExit):
            found = None
        if _good(found):
            entry.good, entry.good_at = found, now
        elif found is None and fresh:
            found = entry.good
        entry.last = found
        return found


def supported(provider):
    if provider in BUILT_IN:
        return True
    find = host.lookup("providers", "get_provider_profile")
    base = host.lookup("providers.base", "ProviderProfile")
    try:
        profile = find(provider)
        return (profile is not None
                and type(profile).fetch_account_usage is not base.fetch_account_usage)
    except (Exception, SystemExit):
        return False


def configured():
    load = host.lookup("hermes_cli.config", "load_config_readonly")
    try:
        model = load().get("model")
        return str(model.get("provider") or "") if isinstance(model, dict) else ""
    except (Exception, SystemExit):
        return ""


def display_name(provider):
    return BUILT_IN.get(provider) or " ".join(w.capitalize() for w in provider.replace("-", " ").split())


def _text(value):
    return str(value).strip() or None if value is not None else None


def _stamp(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return value if isinstance(value, str) and value else None


def _window(window):
    used = getattr(window, "used_percent", None)
    number = (isinstance(used, (int, float)) and not isinstance(used, bool) and math.isfinite(used))
    return {"label": _text(window.label), "used_percent": float(used) if number else None,
            "remaining_percent": min(100.0, max(0.0, 100.0 - used)) if number else None,
            "reset_at": _stamp(getattr(window, "reset_at", None)),
            "detail": _text(getattr(window, "detail", None))}


def limits(snapshot):
    text = {key: _text(getattr(snapshot, key, None)) for key in ("provider", "source", "title", "plan", "unavailable_reason")}
    windows = [_window(w) for w in getattr(snapshot, "windows", None) or ()
               if _text(getattr(w, "label", None))]
    details = [t for t in map(_text, getattr(snapshot, "details", None) or ()) if t]
    reason = text["unavailable_reason"]
    flag = getattr(snapshot, "available", None)
    return {**text, "title": text["title"] or "Account limits",
            "windows": windows, "details": details,
            "available": bool(windows or details if flag is None else flag) and not reason,
            "fetched_at": _stamp(getattr(snapshot, "fetched_at", None))}


def envelope(provider, status, message, known=True, account_limits=None):
    result = {"ok": status == "available", "provider": provider,
              "display_name": display_name(provider) if provider else None,
              "supported": bool(provider) and known, "status": status, "quota": None, "message": message}
    if account_limits:
        result["account_limits"] = account_limits
        if status == "available":
            result["label"] = account_limits["title"]
    return result


def _failed(provider, reason=None):
    return envelope(provider, "unavailable", f"Could not read limits for {display_name(provider)}. "
                    f"{reason or RETRY_HINT}" if provider else RETRY_HINT)


def read(provider, refresh):
    """Runs inside the asked profile's config and secrets."""
    name = (provider or "").strip().lower() or configured().strip().lower()
    if not name or name == "auto":
        return envelope(None, "unavailable", "No provider is set for this profile.")
    try:
        if not supported(name):
            return envelope(name, "unsupported", f"{display_name(name)} does not report its limits.",
                            known=False)
        snapshot = snapshot_for(name, refresh)
        if snapshot is None:
            return _failed(name)
        found = limits(snapshot)
        if (found["windows"] or found["details"]) and not found["unavailable_reason"]:
            return envelope(name, "available", f"Limits for {display_name(name)} are loaded.",
                            account_limits=found)
        result = _failed(name, found["unavailable_reason"])
        result["account_limits"] = found
        return result
    except (Exception, SystemExit):
        return _failed(name)


def add(router):
    @router.get("/provider-quota")
    async def provider_quota(provider: str = "", profile: str = "", refresh: str = ""):
        work = functools.partial(read, provider, refresh.strip().lower() in ("1", "true", "yes", "on"))
        scoped = host.lookup("hermes_cli.web_routers._common", "config_scoped_to_thread")
        try:
            if scoped:
                return common.reply(await scoped(profile.strip() or None, work))
            if not profile.strip():
                return common.reply(await asyncio.to_thread(work))
        except Exception:
            pass
        return common.reply(_failed(provider.strip().lower() or None))
