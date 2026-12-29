"""Stand-ins for the Hermes calls in contracts 10. Nothing here needs Hermes."""
import asyncio
import contextlib
import contextvars
import json
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path

HOME = contextvars.ContextVar("fake_home", default=None)


@dataclass
class Snapshot:
    provider: str = "anthropic"
    source: str = "oauth"
    title: str = "Account limits"
    plan: str = None
    windows: tuple = ()
    details: tuple = ()
    unavailable_reason: str = None
    fetched_at: object = None


@dataclass
class Window:
    label: str
    used_percent: object = None
    reset_at: object = None
    detail: str = None


class Host:
    def __init__(self, root: Path, monkeypatch):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.monkeypatch = monkeypatch
        self.env = {}                 # managed values per profile home
        self.safe = False
        self.redacted = []
        self.snapshot = None
        self.fetches = []
        self.profile_providers = {}
        self.broken_config = None     # exception to raise from config reads
        self.modules = {}
        self._build()

    # profiles
    def home(self):
        return Path(HOME.get() or self.root)

    def profile_dir(self, name):
        return self.root if name in ("", "default") else self.root / "profiles" / name

    def active_name(self):
        home = self.home()
        return "default" if home == self.root else home.name

    @contextlib.contextmanager
    def profile(self, name):
        path = self.profile_dir(name)
        path.mkdir(parents=True, exist_ok=True)
        token = HOME.set(str(path))
        try:
            yield path
        finally:
            HOME.reset(token)

    def write_config(self, profile="default", **doc):
        path = self.profile_dir(profile)
        path.mkdir(parents=True, exist_ok=True)
        (path / "config.yaml").write_text(json.dumps(doc))

    def settings(self, profile="default", **values):
        self.write_config(profile, plugins={"entries": {"hermeneus-alerts": {"settings": values}}})

    def write_meta(self, profile, **meta):
        path = self.profile_dir(profile)
        path.mkdir(parents=True, exist_ok=True)
        (path / "profile.json").write_text(json.dumps(meta))

    def read_config(self, path):
        if self.broken_config:
            raise self.broken_config
        path = Path(path)
        return json.loads(path.read_text()) if path.exists() else {}

    def add(self, name, **attrs):
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        self.modules[name] = module
        self.monkeypatch.setitem(sys.modules, name, module)
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(self.modules[parent], child, module)
        return module

    def _build(self):
        host = self
        for package in ("hermes_cli", "agent", "providers", "tools", "tools.environments",
                        "tui_gateway", "gateway", "gateway.platforms"):
            self.add(package)

        self.add("hermes_constants",
                 get_default_hermes_root=lambda: host.root,
                 get_hermes_home=host.home)
        self.add("hermes_cli.config",
                 get_env_value=lambda key: host.env.get((str(host.home()), key)),
                 load_config_readonly=lambda: host.read_config(host.home() / "config.yaml"))
        self.add("hermes_cli.config_backend", read_config_doc_readonly=host.read_config)

        def read_profile_meta(directory):
            path = Path(directory) / "profile.json"
            return json.loads(path.read_text()) if path.exists() else {}

        self.add("hermes_cli.profiles",
                 get_active_profile_name=host.active_name,
                 get_profile_dir=host.profile_dir,
                 read_profile_meta=read_profile_meta)

        class Dispatch:
            def invoke_hook(self, hook_name, **kwargs):
                if host.safe:
                    return []
                results = [cb(**kwargs) for cb in self._hooks.get(hook_name, [])]
                return [r for r in results if r is not None]

            def has_hook(self, hook_name):
                return not host.safe and bool(self._hooks.get(hook_name))

            def iter_hook_callbacks(self, hook_name):
                return () if host.safe else tuple(self._hooks.get(hook_name, ()))

        class PluginManager(Dispatch):
            def __init__(self):
                self._hooks = {}

        self.Dispatch, self.PluginManager = Dispatch, PluginManager
        self.add("hermes_cli.plugins", PluginManager=PluginManager)

        def redact(text, *, force=False):
            host.redacted.append((text, force))
            return text.replace("sk-secret-123456", "***")

        self.add("agent.safe_worker_policy", safe_worker_enabled=lambda: host.safe)
        self.add("agent.redact", redact_sensitive_text=redact)

        def fetch_account_usage(provider):
            host.fetches.append((provider, host.active_name()))
            return host.snapshot() if callable(host.snapshot) else host.snapshot

        class ProviderProfile:
            def fetch_account_usage(self, **kwargs):
                return None

        self.ProviderProfile = ProviderProfile
        self.add("agent.account_usage", fetch_account_usage=fetch_account_usage)
        self.add("providers.base", ProviderProfile=ProviderProfile)
        self.modules["providers"].get_provider_profile = lambda name: host.profile_providers.get(name)

        def fs_path(raw):
            if not str(raw).strip():
                from fastapi import HTTPException
                raise HTTPException(400, "Path is required")
            return Path(raw).expanduser()

        def sanitize(name):
            import re
            return re.sub(r"^[-./]+|[^A-Za-z0-9._/-]+|[./]+$|\.\.+", "-", name)

        self.add("hermes_cli.web_server_files", _fs_path=fs_path)
        self.add("hermes_cli.web_git", _git=host.git, _sanitize_branch=sanitize)
        self.add("hermes_cli.web_routers")

        async def config_scoped_to_thread(profile, fn):
            def run():
                if profile and not host.profile_dir(profile).exists():
                    from fastapi import HTTPException
                    raise HTTPException(404, "Profile not found")
                with host.profile(profile or host.active_name()):
                    return fn()
            return await asyncio.to_thread(run)

        self.add("hermes_cli.web_routers._common", config_scoped_to_thread=config_scoped_to_thread)
        self.add("tools.environments.base", _exit_fenced=False)
        self.add("tui_gateway.server", _shutdown_sessions=lambda: None)

    @staticmethod
    def git(cwd, args, *, timeout=30):
        import subprocess
        proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout, proc.stderr

    def add_gateway(self):
        """Just enough of the gateway to build the platform adapter."""
        @dataclass
        class SendResult:
            success: bool
            error: str = None

        class Base:
            def __init__(self, config, platform):
                self.config, self.platform = config, platform

        self.add("gateway.config", Platform=lambda value: value)
        self.add("gateway.platforms.base", BasePlatformAdapter=Base, SendResult=SendResult)


@dataclass
class Context:
    """A stand-in for Hermes's PluginContext."""
    manager: object
    profile_name: str = "default"
    platforms: list = field(default_factory=list)
    unloaders: list = field(default_factory=list)

    def register_hook(self, name, callback):
        self.manager._hooks.setdefault(name, []).append(callback)
        self.unloaders.append(lambda: self.manager._hooks[name].remove(callback))

    def register_platform(self, **kwargs):
        self.platforms.append(kwargs)

    def on_unload(self, callback):
        self.unloaders.append(callback)

    def unload(self):
        for callback in reversed(self.unloaders):
            callback()
        self.unloaders.clear()
