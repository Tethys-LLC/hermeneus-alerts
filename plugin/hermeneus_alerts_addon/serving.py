"""Cover profiles that have no copy of their own by wrapping the host's hook dispatch.

Another add-on may wrap the same methods. A wrapper that is no longer on top is never
removed; it goes inert, and a later load wraps again above it.
"""
import logging
import threading

from . import host, settings
from .profile import HOOKS, MARK

log = logging.getLogger("hermeneus_alerts")

STATE = "_hermeneus_alerts_serving"      # on the host class: seen by every imported copy
NEEDED = ("invoke_hook", "has_hook", "iter_hook_callbacks")
_lock = threading.Lock()
_warned = []


class Serving:
    def __init__(self, cls, make):
        self.cls, self.make = cls, make
        self.active = True
        self.profiles = {}           # profile home -> ProfileAlerts
        self.wrappers = {}
        self.own = {}                # methods the class itself defined before we wrapped
        self._lock = threading.Lock()

    def install(self):
        inner_invoke, inner_has = self.cls.invoke_hook, self.cls.has_hook

        # Arguments pass through untouched, however the host spells them.
        def invoke_hook(*args, **kwargs):
            result = inner_invoke(*args, **kwargs)
            payload = dict(kwargs)
            manager = args[0]
            hook_name = args[1] if len(args) > 1 else payload.pop("hook_name", None)
            if self.active and hook_name in HOOKS:
                try:
                    if self.wants(manager, hook_name):
                        self.profile().hooks[hook_name](**payload)
                except (Exception, SystemExit) as error:
                    log.warning("alert dropped: %s", type(error).__name__)
            return result

        def has_hook(*args, **kwargs):
            result = inner_has(*args, **kwargs)
            hook_name = args[1] if len(args) > 1 else kwargs.get("hook_name")
            if not result and self.active and hook_name in HOOKS:
                try:
                    return self.wants(args[0], hook_name)
                except (Exception, SystemExit) as error:
                    log.warning("alert dropped: %s", type(error).__name__)
            return result

        for name, wrapper in (("invoke_hook", invoke_hook), ("has_hook", has_hook)):
            if name in self.cls.__dict__:
                self.own[name] = self.cls.__dict__[name]
            self.wrappers[name] = wrapper
            setattr(self.cls, name, wrapper)

    def wants(self, manager, hook_name):
        if host.safe_worker():
            return False
        if any(getattr(cb, MARK, False) for cb in manager.iter_hook_callbacks(hook_name)):
            return False
        return not settings.disabled(host.home_dir())

    def profile(self):
        key = str(host.home_dir())
        with self._lock:
            if key not in self.profiles:
                self.profiles[key] = self.make(host.active_profile())
            return self.profiles[key]

    def stop(self):
        """Stop serving; returns the senders to close."""
        with _lock:
            self.active = False
            for name, wrapper in self.wrappers.items():
                if self.cls.__dict__.get(name) is wrapper:
                    if name in self.own:
                        setattr(self.cls, name, self.own[name])
                    else:
                        delattr(self.cls, name)
            if self.cls.__dict__.get(STATE) is self:
                delattr(self.cls, STATE)
        with self._lock:
            return [profile.sender for profile in self.profiles.values()]


def start(make):
    """Begin serving, or None when some copy already does or the host cannot be wrapped."""
    cls = host.lookup("hermes_cli.plugins", "PluginManager")
    with _lock:
        if cls is None or not all(callable(getattr(cls, name, None)) for name in NEEDED):
            if not _warned:
                _warned.append(True)
                log.warning("this Hermes cannot serve other profiles; install the add-on in each one")
            return None
        current = cls.__dict__.get(STATE)
        if current is not None and current.active:
            return None
        serving = Serving(cls, make)
        serving.install()
        setattr(cls, STATE, serving)
        return serving
