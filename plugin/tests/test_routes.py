import ast
import base64
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fakehost import Snapshot, Window
from hermeneus_alerts_addon import keys, settings
from hermeneus_alerts_addon.web import build_router, gitops, restart, usage

PLUGIN = Path(__file__).resolve().parents[1]
BASE = "/api/plugins/hermeneus-alerts"
ROUTES = ["GET /capabilities", "GET /pairing", "GET /provider-quota", "POST /cards", "POST /git/branch",
          "POST /git/fetch", "POST /git/pull", "POST /restart"]
JSON = {"Content-Type": "application/json"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(usage, "_entries", type(usage._entries)())
    monkeypatch.setattr(restart, "_scheduled", False)


@pytest.fixture
def client(host):
    app = FastAPI()
    app.include_router(build_router(), prefix=BASE)
    with TestClient(app) as test:
        yield test


def address(host, value="https://alerts.example.org/", profile="default"):
    host.env[(str(host.profile_dir(profile)), "HERMENEUS_ALERTS_URL")] = value
    settings.reset()


def test_capabilities_lists_the_mounted_routes_and_changes_nothing(host, client):  # A98 A65
    response = client.get(BASE + "/capabilities")
    assert response.json() == {"plugin_version": "1.2.1", "routes": ROUTES}
    assert response.headers["cache-control"] == "no-store" and not keys.folder().exists()


def test_every_route_sits_under_the_router_the_dashboard_protects(client):  # A95
    routes = build_router().routes
    assert sorted(f"{m} {r.path}" for r in routes for m in r.methods) == ROUTES
    source = (PLUGIN / "dashboard" / "plugin_api.py").read_text()
    assert "add_middleware" not in source and "FastAPI" not in source


def test_pairing_returns_the_same_keys_every_time(host, client):  # A99 A97
    address(host)
    first, second = client.get(BASE + "/pairing"), client.get(BASE + "/pairing")
    assert first.status_code == 200 and first.json() == second.json()
    install, preview = keys.load()
    assert first.json() == {"relay_url": "https://alerts.example.org", "install_key": install,
                            "preview_key": base64.b64encode(preview).decode(), "platform": "hermeneus",
                            "payload_version": 1, "plugin_version": "1.2.1"}
    assert first.headers["cache-control"] == "no-store"


def test_pairing_without_an_address_is_409_and_creates_nothing(host, client):  # A100
    response = client.get(BASE + "/pairing")
    assert response.status_code == 409
    assert response.json() == {"detail": "Set HERMENEUS_ALERTS_URL on this server first."}
    assert not keys.folder().exists()


def test_pairing_with_a_bad_key_says_what_removing_it_does(host, client):  # A61
    address(host)
    keys.load()
    (keys.folder() / "preview_key").write_bytes(b"x")
    response = client.get(BASE + "/pairing")
    assert response.status_code == 500 and "unpairs every phone" in response.json()["detail"]


def test_routes_answer_for_whichever_profile_the_host_scoped(host):  # A96
    address(host, "https://garden.example.org", "garden")
    app = FastAPI()
    app.include_router(build_router(), prefix=BASE)

    @app.middleware("http")
    async def scope(request, call_next):        # what Hermes does for ?profile=
        with host.profile(request.query_params.get("profile", "default")):
            return await call_next(request)

    with TestClient(app) as client:
        assert client.get(BASE + "/pairing").status_code == 409
        answer = client.get(BASE + "/pairing?profile=garden")
    assert answer.json()["relay_url"] == "https://garden.example.org"


def test_the_version_is_the_loaded_codes(client, monkeypatch):  # A101
    from hermeneus_alerts_addon import web
    assert web.VERSION == "1.2.1"
    monkeypatch.setattr(web, "VERSION", "9.9.9")
    assert client.get(BASE + "/capabilities").json()["plugin_version"] == "9.9.9"


@pytest.mark.parametrize("route", ["/git/fetch", "/git/pull", "/git/branch", "/restart"])
@pytest.mark.parametrize("kind", [None, "text/plain", "application/x-www-form-urlencoded",
                                  "multipart/form-data", "application/jsonx"])
def test_post_routes_require_a_json_content_type(client, monkeypatch, route, kind):  # A126
    monkeypatch.setattr(restart, "command", lambda: pytest.fail("must not restart"))
    headers = {"Content-Type": kind} if kind else {}
    response = client.post(BASE + route, content=b'{"path":"/tmp","name":"a"}', headers=headers)
    assert response.status_code == 415
    assert response.json() == {"detail": "Send this request as JSON."}


def test_a_json_type_with_a_charset_is_accepted_and_bad_bodies_are_422(client):  # A126
    headers = {"Content-Type": "application/json; charset=utf-8"}
    for body in (b"{", b"{}", b"[]", b'{"path": 1}'):
        assert client.post(BASE + "/git/fetch", content=body, headers=headers).status_code == 422


# restart

class Timer:
    started = []

    def __init__(self, delay, function, args):
        self.delay, self.function, self.args = delay, function, args
        self.daemon = False

    def start(self):
        Timer.started.append(self)


@pytest.fixture
def timers(monkeypatch):
    Timer.started = []
    monkeypatch.setattr(restart.threading, "Timer", Timer)
    monkeypatch.setattr(restart.sys, "orig_argv", [sys.executable, "-m", "hermes_cli.main", "dashboard"],
                        raising=False)
    return Timer.started


def post_restart(client):
    return client.post(BASE + "/restart", content=b"{}", headers=JSON)


def test_restart_answers_first_and_schedules_one_replacement(client, timers):  # A102 A104
    for _ in range(3):
        response = post_restart(client)
        assert response.status_code == 202 and response.json() == {"ok": True}
    assert len(timers) == 1 and timers[0].delay == 1.0 and timers[0].daemon
    assert timers[0].args[0] == [sys.executable, "-m", "hermes_cli.main", "dashboard"]


def test_sessions_are_shut_down_and_output_flushed_before_replacing(host, monkeypatch):  # A103
    order = []

    def shutdown():
        order.append("sessions")
        raise SystemExit(1)

    class Out:
        def flush(self):
            order.append("flush")

    host.modules["tui_gateway.server"]._shutdown_sessions = shutdown
    monkeypatch.setattr(restart.sys, "stdout", Out())
    monkeypatch.setattr(restart.os, "execv", lambda *a: order.append("exec"))
    restart._replace(["python", "x"])
    assert order == ["sessions", "flush", "exec"]


@pytest.mark.parametrize("executable, argv", [
    ("", ["python", "-m", "x"]), ("/nonexistent/python", ["python", "-m", "x"]),
    (sys.executable, []), (sys.executable, ["python"]), (sys.executable, ["python", "/gone/script.py"])])
def test_restart_is_refused_when_the_command_cannot_be_run(client, monkeypatch, executable, argv):  # A105
    stopped = []
    monkeypatch.setattr(restart.sys, "executable", executable)
    monkeypatch.setattr(restart.sys, "orig_argv", argv, raising=False)
    monkeypatch.setattr(restart, "_replace", lambda *a: stopped.append(1))
    response = post_restart(client)
    assert response.status_code == 409 and not stopped
    assert response.json() == {"detail": "Hermes cannot restart itself here. Restart it on the server."}


def test_a_failed_replacement_lowers_the_fence_and_allows_another_try(
        host, client, timers, monkeypatch, caplog):  # A106
    def refuse(*args):
        raise OSError("secret path")

    monkeypatch.setattr(restart.os, "execv", refuse)
    post_restart(client)
    host.modules["tools.environments.base"]._exit_fenced = True
    timers[0].function(*timers[0].args)
    assert host.modules["tools.environments.base"]._exit_fenced is False
    assert "OSError" in caplog.text and "secret path" not in caplog.text
    post_restart(client)
    assert len(timers) == 2


def test_windows_has_no_restart_route_and_no_platform_has_a_get_form(client, monkeypatch):  # A107
    assert client.get(BASE + "/restart").status_code == 405
    from hermeneus_alerts_addon import web

    class Windows:
        name = "nt"

    monkeypatch.setattr(web, "os", Windows)
    assert "POST /restart" not in [f"{m} {r.path}" for r in web.build_router().routes for m in r.methods]


AGAIN = """
import json, os, sys, threading
marker = sys.argv[2]
record = {"pid": os.getpid(), "argv": sys.orig_argv, "exe": sys.executable}
if os.path.exists(marker):
    with open(marker + ".second", "w") as out:
        json.dump(record, out)
    sys.exit(0)
with open(marker, "w") as out:
    json.dump(record, out)
sys.path.insert(0, sys.argv[1])
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hermeneus_alerts_addon.web import build_router
app = FastAPI()
app.include_router(build_router())
client = TestClient(app)
for _ in range(2):
    assert client.post("/restart", content=b"{}", headers={"Content-Type": "application/json"}).status_code == 202
threading.Event().wait(20)
sys.exit("never replaced")
"""


def test_a_real_restart_keeps_the_process_id_and_command_line(tmp_path):  # A102
    script, marker = tmp_path / "again.py", tmp_path / "marker"
    script.write_text(AGAIN)
    start = time.monotonic()
    done = subprocess.run([sys.executable, "-B", str(script), str(PLUGIN), str(marker), "a b"],
                          timeout=40, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    first = json.loads(marker.read_text())
    second = json.loads(Path(str(marker) + ".second").read_text())
    assert first == second and time.monotonic() - start >= 1


# git

def git(cwd, *args):
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=30,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"})
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def commit(cwd, name):
    (cwd / name).write_text(name)
    git(cwd, "add", name)
    git(cwd, "commit", "-qm", name)


@pytest.fixture
def repos(tmp_path):
    origin, work = tmp_path / "origin", tmp_path / "work"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    commit(origin, "one")
    git(tmp_path, "clone", "-q", str(origin), str(work))
    return origin, work


def call(client, route, **body):
    return client.post(BASE + "/git/" + route, json=body)


def test_fetch_moves_the_remote_pointer_and_leaves_the_commit(client, repos):  # A108
    origin, work = repos
    head = git(work, "rev-parse", "HEAD")
    commit(origin, "two")
    response = call(client, "fetch", path=str(work), remote="origin")
    assert response.status_code == 200 and response.json()["ok"] is True
    assert response.headers["cache-control"] == "no-store"
    assert git(work, "rev-parse", "HEAD") == head
    assert git(work, "rev-parse", "origin/main") == git(origin, "rev-parse", "HEAD")


def test_pull_moves_forward_and_never_merges(client, repos):  # A108 A114
    origin, work = repos
    commit(origin, "two")
    response = call(client, "pull", path=str(work))
    assert response.status_code == 200 and response.json()["message"]
    assert git(work, "rev-parse", "HEAD") == git(origin, "rev-parse", "HEAD")
    commit(origin, "three")
    commit(work, "mine")
    refused = call(client, "pull", path=str(work), remote="")
    assert refused.status_code == 400 and "fast-forward" in refused.json()["detail"].lower()
    assert git(work, "log", "--merges", "--oneline") == ""


def test_a_branch_is_made_with_unsaved_edits_and_not_twice(client, repos):  # A108
    _, work = repos
    (work / "one").write_text("edited")
    assert call(client, "branch", path=str(work), name="feat/x", start=None).status_code == 200
    assert git(work, "branch", "--show-current") == "feat/x" and (work / "one").read_text() == "edited"
    again = call(client, "branch", path=str(work), name="feat/x")
    assert again.status_code == 400 and "already exists" in again.json()["detail"]


def test_git_runs_the_hosts_write_runner_when_it_has_one(host, client, tmp_path):  # A109 A113
    used = []

    def write(cwd, args, timeout=None):
        used.append((args, timeout))
        return 0, "  done \n", ""

    host.modules["hermes_cli.web_git"]._git_write = write
    assert call(client, "fetch", path=str(tmp_path)).json() == {"ok": True, "message": "done"}
    assert used == [(["fetch", "--prune", "--no-recurse-submodules"], 60)]


def test_each_command_uses_the_listed_arguments(host, client, tmp_path):  # A108
    used = []

    def run(cwd, args, timeout=None):
        used.append(args)
        return 0, "origin\n", ""

    host.modules["hermes_cli.web_git"]._git = run
    call(client, "pull", path=str(tmp_path), remote="origin", extra="ignored")
    call(client, "branch", path=str(tmp_path), name="b", start="main")
    assert used == [["remote"], ["pull", "--ff-only", "--no-recurse-submodules", "origin"],
                    ["switch", "-c", "b", "main"]]


def test_the_path_goes_through_the_hosts_check(client):  # A109
    response = call(client, "fetch", path="")
    assert response.status_code == 400 and response.json() == {"detail": "Path is required"}


@pytest.mark.parametrize("route, body", [("fetch", {"remote": "--upload-pack=x"}),
                                         ("pull", {"remote": "-q"}),
                                         ("branch", {"name": "ok", "start": "-f"})])
def test_values_starting_with_a_dash_are_refused_before_git(host, client, tmp_path, route, body):  # A110
    host.modules["hermes_cli.web_git"]._git = lambda *a, **k: pytest.fail("git ran")
    response = call(client, route, path=str(tmp_path), **body)
    assert response.status_code == 400 and "dash" in response.json()["detail"]


@pytest.mark.parametrize("remote", ["ORIGIN", "../origin", "https://example.org/x.git", "origin ", "o"])
def test_only_a_listed_remote_name_is_contacted(client, repos, remote):  # A111
    origin, work = repos
    commit(origin, "two")
    response = call(client, "fetch", path=str(work), remote=remote)
    assert response.json() == {"detail": "This repository has no remote with that name."}
    assert git(work, "rev-parse", "origin/main") != git(origin, "rev-parse", "HEAD")


@pytest.mark.parametrize("name", ["", "-x", "a b", "x..y", "end.", "@{"])
def test_branch_names_the_host_would_change_are_refused(client, repos, name):  # A112
    _, work = repos
    response = call(client, "branch", path=str(work), name=name)
    assert response.json() == {"detail": "That is not a usable branch name."}
    assert git(work, "branch", "--show-current") == "main"


@pytest.mark.parametrize("command, route", [("fetch", "fetch"), ("pull", "pull"), ("switch", "branch")])
def test_silent_git_failures_name_the_command(host, client, tmp_path, command, route):  # A114
    host.modules["hermes_cli.web_git"]._git = lambda *a, **k: (1, "", "")
    response = call(client, route, path=str(tmp_path), name="b")
    assert response.json() == {"detail": f"git {command} did not work."}


@pytest.mark.parametrize("text", [
    "fatal: https://bob:hunter2@example.org/r.git", "https://hunter2@example.org/r",
    "https://bob:hun/ter2@example.org/r", "ssh://bob:hunter2@example.org:22/r",
    "hunter2@example.org:org/repo.git: denied"])
def test_credentials_are_removed_from_git_output(host, client, tmp_path, text):  # A115
    for code in (0, 1):
        out, err = (text, "") if code == 0 else ("", text)
        host.modules["hermes_cli.web_git"]._git = lambda *a, **k: (code, out, err)
        reply = call(client, "fetch", path=str(tmp_path)).text
        assert "hunter2" not in reply and "ter2" not in reply and "bob" not in reply
        assert "example.org" in reply


def test_ordinary_addresses_survive_scrubbing():  # A115
    for text in ("https://example.org:8080/a@v1", "https://example.org/r.git", "v@1 done"):
        assert gitops.scrub(text) == text


def test_git_output_is_cut_to_4000_characters(host, client, tmp_path):  # A115
    host.modules["hermes_cli.web_git"]._git = lambda *a, **k: (0, "x" * 9000, "")
    assert len(call(client, "fetch", path=str(tmp_path)).json()["message"]) == 4000


def test_one_git_command_per_repository_at_a_time(host, client, repos, tmp_path):  # A116 A113
    _, work = repos
    (work / "sub").mkdir()
    (tmp_path / "link").symlink_to(work)
    git(work, "worktree", "add", "-q", str(tmp_path / "tree"), "-b", "side")
    entered, release = threading.Event(), threading.Event()
    real = host.git

    def slow(cwd, args, timeout=None):
        if cwd == str(work) and not entered.is_set():
            entered.set()
            release.wait(10)
        return real(cwd, args, timeout=timeout)

    host.modules["hermes_cli.web_git"]._git = slow
    first = []
    thread = threading.Thread(target=lambda: first.append(call(client, "fetch", path=str(work))))
    thread.start()
    try:
        assert entered.wait(10)
        start = time.monotonic()
        assert client.get(BASE + "/capabilities").status_code == 200, "git is off the request loop"
        assert time.monotonic() - start < 2
        for path in (work, work / "sub", tmp_path / "link", tmp_path / "tree"):
            response = call(client, "fetch", path=str(path))
            assert response.json() == {"detail": "Another git action is running in this folder."}
    finally:
        release.set()
        thread.join(20)
    assert first[0].status_code == 200
    assert call(client, "fetch", path=str(work)).status_code == 200


# provider usage

def snapshot(**changes):
    base = dict(plan="Pro", fetched_at=datetime(2026, 12, 28, 10, tzinfo=timezone.utc),
                windows=(Window("Current week", 30, datetime(2027, 1, 3, 9)),))
    return Snapshot(**{**base, **changes})


def quota(client, **params):
    response = client.get(BASE + "/provider-quota", params=params)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()


def test_the_available_envelope_matches_the_example(host, client):  # A117 A118
    host.snapshot = snapshot()
    assert quota(client, provider="Anthropic") == {
        "ok": True, "provider": "anthropic", "display_name": "Anthropic", "supported": True,
        "status": "available", "quota": None, "message": "Limits for Anthropic are loaded.",
        "label": "Account limits",
        "account_limits": {"provider": "anthropic", "source": "oauth", "title": "Account limits",
                           "plan": "Pro",
                           "windows": [{"label": "Current week", "used_percent": 30.0,
                                        "remaining_percent": 70.0, "reset_at": "2027-01-03T09:00:00Z",
                                        "detail": None}],
                           "details": [], "available": True, "unavailable_reason": None,
                           "fetched_at": "2026-12-28T10:00:00Z"}}


def test_odd_snapshot_values_follow_the_rules(host, client):  # A118
    host.snapshot = snapshot(title="", plan="", details=("", "kept"), fetched_at="as-is",
                             windows=(Window("", 1), Window("b", True), Window("n", float("nan")),
                                      Window("o", 140, detail="")))
    found = quota(client, provider="openrouter")["account_limits"]
    assert found["title"] == "Account limits" and found["plan"] is None
    assert found["details"] == ["kept"] and found["fetched_at"] == "as-is"
    assert [(w["label"], w["used_percent"], w["remaining_percent"], w["detail"])
            for w in found["windows"]] == [("b", None, None, None), ("n", None, None, None),
                                           ("o", 140.0, 0.0, None)]


def test_a_refused_and_a_missing_snapshot_are_unavailable(host, client):  # A118
    host.snapshot = snapshot(unavailable_reason="Token expired.", windows=())
    refused = quota(client, provider="openai-codex")
    assert refused["status"] == "unavailable" and refused["supported"] is True and "label" not in refused
    assert refused["message"] == "Could not read limits for OpenAI Codex. Token expired."
    assert refused["account_limits"]["available"] is False
    host.snapshot = None
    missing = quota(client, provider="anthropic")
    assert "account_limits" not in missing and missing["message"].endswith(
        "Check that the provider is signed in, then try again.")


def test_a_provider_with_no_way_to_report_is_never_asked(host, client):  # A118
    class Silent(host.ProviderProfile):
        pass

    class Speaks(host.ProviderProfile):
        def fetch_account_usage(self, **kwargs):
            return None

    host.profile_providers = {"quiet-one": Silent(), "loud-one": Speaks()}
    for name in ("unknown-thing", "quiet-one"):
        answer = quota(client, provider=name)
        assert answer["status"] == "unsupported" and answer["supported"] is False
    assert answer["message"] == "Quiet One does not report its limits." and host.fetches == []
    assert quota(client, provider="loud-one")["supported"] is True and len(host.fetches) == 1


def test_no_provider_means_the_profiles_own(host, client):  # A117 A118
    host.snapshot = snapshot()
    host.write_config("default", model={"provider": "auto"})
    for params in ({}, {"provider": "auto"}):
        assert quota(client, **params) == {
            "ok": False, "provider": None, "display_name": None, "supported": False,
            "status": "unavailable", "quota": None, "message": "No provider is set for this profile."}
    host.write_config("garden", model={"provider": "anthropic"})
    assert quota(client, profile="garden")["provider"] == "anthropic"
    assert host.fetches == [("anthropic", "garden")]
    assert quota(client, profile="nobody")["status"] == "unavailable"


def test_a_good_read_is_reused_for_45_seconds_per_profile(host, client, monkeypatch):  # A120
    now = [1000.0]
    monkeypatch.setattr(usage, "clock", lambda: now[0])
    host.snapshot = snapshot()
    host.profile_dir("garden").mkdir(parents=True)
    quota(client, provider="anthropic")
    quota(client, provider="anthropic")
    quota(client, provider="anthropic", profile="garden")
    assert len(host.fetches) == 2
    now[0] += 46
    quota(client, provider="anthropic")
    assert len(host.fetches) == 3


def test_refresh_skips_the_cache_at_most_once_in_ten_seconds(host, client, monkeypatch):  # A120 A121
    now = [1000.0]
    monkeypatch.setattr(usage, "clock", lambda: now[0])
    host.snapshot = snapshot()
    quota(client, provider="anthropic")
    quota(client, provider="anthropic", refresh="true")
    now[0] += 9
    assert quota(client, provider="anthropic", refresh="1")["status"] == "available"
    assert len(host.fetches) == 2
    now[0] += 2
    quota(client, provider="anthropic", refresh="true")
    assert len(host.fetches) == 3


def test_forced_refreshes_after_a_failure_are_limited_too(host, client):  # A121
    host.snapshot = None
    for _ in range(3):
        assert quota(client, provider="anthropic", refresh="true")["status"] == "unavailable"
    assert len(host.fetches) == 1


def test_a_read_that_returns_nothing_keeps_the_good_answer(host, client, monkeypatch):  # A120
    now = [1000.0]
    monkeypatch.setattr(usage, "clock", lambda: now[0])
    host.snapshot = snapshot()
    quota(client, provider="anthropic")
    host.snapshot = None
    assert quota(client, provider="anthropic", refresh="true")["status"] == "available"
    assert quota(client, provider="anthropic")["status"] == "available"


def test_the_cache_holds_64_entries(host):  # A120
    host.snapshot = snapshot()
    for n in range(70):
        usage.snapshot_for(f"p{n}", False)
    assert len(usage._entries) == 64 and (str(host.root), "p0") not in usage._entries


def test_built_in_provider_names_match_the_hosts():  # contracts 1.5
    source = os.environ.get("HERMES_SRC")
    if not source:
        pytest.skip("set HERMES_SRC to compare against Hermes")
    tree = ast.parse((Path(source) / "agent" / "account_usage.py").read_text())
    [table] = [node.value for node in tree.body if isinstance(node, ast.AnnAssign)
               and getattr(node.target, "id", "") == "_USAGE_FETCHERS"]
    assert {key.value for key in table.keys} == set(usage.BUILT_IN)


def test_pairing_answers_when_the_host_gives_the_address_to_no_route(host, client, monkeypatch):
    """Many bots, and the address only in what Hermes was started with."""
    monkeypatch.setenv("HERMENEUS_ALERTS_URL", "https://own.example.org")
    def refuse(key):
        raise RuntimeError("unscoped")
    host.modules["hermes_cli.config"].get_env_value = refuse
    settings.reset()
    answer = client.get(BASE + "/pairing")
    assert answer.status_code == 200 and answer.json()["relay_url"] == "https://own.example.org"
