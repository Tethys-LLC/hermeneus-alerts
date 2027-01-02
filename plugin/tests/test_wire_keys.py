import base64
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from conftest import open_sealed
from hermeneus_alerts_addon import keys, settings, wire

# contracts 11
INSTALL = "a0cfec4674233bf5817cf48376a933d75c3559a27147171e534c2d6d45867f97"
PREVIEW = base64.b64decode("wR9qwY5m0mVLQgKMwehJ3zCE+uVfnbIcTP3yCAETMds=")
CHAT, REF = "20261228_101500_a1b2c3", "appr-0f9e8d7c"
CONTENT = ('{"title":"Garden Planner · Approval needed","subtitle":"Delete the old seed list",'
           '"body":"rm -r ./seeds-2025","profile":"garden","request_id":"appr-0f9e8d7c",'
           '"bot_name":"Garden Planner","kind":"approval","session_id":"20261228_101500_a1b2c3",'
           '"event_id":"92af40e0a1a7fea90b393d3a191efbed"}').encode()
SEALED = ("598LmwwN/wTzEyvx3MTWlYGe6YwsJ5TStSZdbevppnsJCYb10OlLobkhgEpTHQZBKt/lkJlI27nJZoQK4Ulr4g404TBSDKJ0B+"
          "fyij+IaQnXnNlgAOKrS9Mbk1o8ViL4GhE0wjYDH10W3CjzAA5rgiNbpcQ4FL7g5PfjJVE1Z6zP+l30fo8gYIFckvNVjBLWrPm/"
          "A+b4SoyPR4Fj7SQD/kUZWwjDY+Nbbj51nn6KFT40sqMWLhgXvrUJ+TBMrAu4UaIyujb+ByYx2QGMj8A/IWGUlSPkANnBug22kvk"
          "PP3aurB8FpoP3RejwREG/TmX7fsV7O5ObXN7k1rI5W3s0fsaNJGVNeCk8xiRZrseWJ7unJ8pPmq6D6alCtGHELR7YIEgPbaRwg"
          "IeCiP8G22CxmNqvFX2B8jIVmctPnIo=")


def event(**changes):
    base = dict(kind="approval", session_id=CHAT, reference=REF, source="bot", is_subagent=False,
                sent_at=1798452900, title="Garden Planner · Approval needed",
                subtitle="Delete the old seed list", body="rm -r ./seeds-2025", profile="garden",
                request_id=REF, bot_name="Garden Planner")
    return wire.Event(**{**base, **changes})


def test_the_worked_example_seals_to_the_same_bytes():  # A50
    nonce = bytes.fromhex("e7df0b9b0c0dff04f3132bf1")
    assert wire.seal(PREVIEW, INSTALL, CONTENT, nonce=nonce) == SEALED


def test_the_worked_example_builds_the_same_alert():  # A35 A36 A52
    body = json.loads(wire.request_body(event(), INSTALL, PREVIEW))
    assert list(body) == ["v", "kind", "event_id", "thread_id", "collapse_id", "session_id",
                          "source", "is_subagent", "sent_at", "sealed"]
    assert body["event_id"] == "92af40e0a1a7fea90b393d3a191efbed"
    assert body["thread_id"] == "375f32f473b7ad5d89a99c1c7ca16a1a"
    assert body["collapse_id"] == "be38611cc78b681a263816a0158842b1"
    assert open_sealed(body["sealed"], INSTALL, PREVIEW) == json.loads(CONTENT)


def test_another_install_key_cannot_open_the_content():  # A50
    with pytest.raises(Exception):
        open_sealed(SEALED, "0" * 64, PREVIEW)


def test_each_sealing_uses_a_fresh_nonce_and_shows_no_clear_text():  # A50
    one, two = (wire.request_body(event(), INSTALL, PREVIEW) for _ in range(2))
    assert json.loads(one)["sealed"] != json.loads(two)["sealed"]
    for clear in (b"Garden", b"seeds", b"garden"):
        assert clear not in one


def test_a_sealing_failure_sends_null_and_never_clear_text(monkeypatch):  # A51
    def broken(*args, **kwargs):
        raise RuntimeError("no")
    monkeypatch.setattr(wire, "seal", broken)
    raw = wire.request_body(event(), INSTALL, PREVIEW)
    assert json.loads(raw)["sealed"] is None and b"seeds" not in raw


def test_ids_are_stable_keyed_and_hide_the_chat_id():  # A52
    ids = wire.identifiers(INSTALL, "reply", CHAT, "t1")
    assert ids == wire.identifiers(INSTALL, "reply", CHAT, "t1")
    assert len(set(ids.values())) == 3 and all(len(v) == 32 and CHAT not in v for v in ids.values())
    assert wire.identifiers("0" * 64, "reply", CHAT, "t1")["thread_id"] != ids["thread_id"]


@pytest.mark.parametrize("other", [("turn_error", CHAT, "t1"), ("reply", CHAT, "t2"), ("reply", "x", "t1")])
def test_event_id_covers_kind_chat_and_occurrence(other):  # A53
    first = wire.identifiers(INSTALL, "reply", CHAT, "t1")["event_id"]
    assert wire.identifiers(INSTALL, *other)["event_id"] != first


@pytest.mark.parametrize("changes", [
    {"body": "\U0001F600" * 400, "subtitle": "\U0001F600" * 120},
    {"body": '"\\' * 200, "subtitle": "\x01" * 120, "title": "\U0001F600" * 80,
     "bot_name": "\U0001F600" * 80},
])
def test_sealed_text_is_shortened_body_first_to_fit(changes):  # A123
    body = json.loads(wire.request_body(event(**changes), INSTALL, PREVIEW))
    assert len(body["sealed"]) <= 3000
    content = open_sealed(body["sealed"], INSTALL, PREVIEW)
    if len(content["subtitle"]) < len(changes["subtitle"]):
        assert content["body"] == ""
    assert content["event_id"] == body["event_id"]


def test_content_that_can_never_fit_is_left_out():  # A123
    body = json.loads(wire.request_body(event(profile="p" * 3000), INSTALL, PREVIEW))
    assert body["sealed"] is None


def test_request_id_is_cut_to_128_characters():  # A123
    body = json.loads(wire.request_body(event(request_id="r" * 500, reference="r" * 500), INSTALL, PREVIEW))
    assert open_sealed(body["sealed"], INSTALL, PREVIEW)["request_id"] == "r" * 128


def test_empty_bot_name_is_left_out():  # A42
    body = json.loads(wire.request_body(event(bot_name=""), INSTALL, PREVIEW))
    assert "bot_name" not in open_sealed(body["sealed"], INSTALL, PREVIEW)


# keys

def folder(host):
    return host.root / "plugin-data" / "hermeneus-alerts"


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_keys_are_created_once_with_the_right_shape(host):  # A56 A58
    install, preview = keys.load()
    assert len(install) == 64 and set(install) <= set("0123456789abcdef") and len(preview) == 32
    assert keys.load() == (install, preview)
    assert (folder(host) / "install_key").read_text() == install
    assert (folder(host) / "preview_key").read_bytes() == preview


def test_one_existing_key_is_kept_and_the_other_made(host):  # A58
    install, _ = keys.load()
    (folder(host) / "preview_key").unlink()
    assert keys.load()[0] == install


def test_keys_live_under_the_root_home_for_every_profile(host):  # A57
    with host.profile("garden"):
        pair = keys.load()
    assert keys.load() == pair and (folder(host) / "install_key").exists()
    assert not (host.profile_dir("garden") / "plugin-data").exists()


def test_key_files_are_kept_owner_only(host):  # A59 A60
    keys.load()
    for name in ("install_key", "preview_key", ".keys.lock"):
        assert mode(folder(host) / name) == 0o600
    assert mode(folder(host)) == 0o700
    os.chmod(folder(host) / "install_key", 0o644)
    os.chmod(folder(host), 0o755)
    keys.load()
    assert mode(folder(host) / "install_key") == 0o600 and mode(folder(host)) == 0o700


def test_temporary_files_are_new_and_never_follow_a_link(host, tmp_path):  # A59 A60
    folder(host).mkdir(parents=True)
    bait = tmp_path / "bait"
    bait.write_text("untouched")
    for name in ("install_key.tmp", ".install_key.tmp", "preview_key.tmp"):
        (folder(host) / name).symlink_to(bait)
    keys.load()
    assert bait.read_text() == "untouched"
    assert sorted(p.name for p in folder(host).iterdir() if not p.is_symlink()) == [
        ".keys.lock", "install_key", "preview_key"]


def test_surrounding_space_in_the_install_key_is_ignored(host):  # A56
    install, _ = keys.load()
    (folder(host) / "install_key").write_text(f"  {install}\n")
    assert keys.load()[0] == install


@pytest.mark.parametrize("name, data", [
    ("install_key", b"A" * 64), ("install_key", b"abc"), ("install_key", b""), ("install_key", b"\xff" * 64),
    ("preview_key", b"x" * 31), ("preview_key", b"x" * 33), ("preview_key", b""),
])
def test_a_badly_shaped_key_is_reported_and_never_overwritten(host, name, data):  # A61
    keys.load()
    (folder(host) / name).write_bytes(data)
    with pytest.raises(keys.KeyProblem, match="unpairs every phone"):
        keys.load()
    assert (folder(host) / name).read_bytes() == data


def test_a_bad_key_stops_the_missing_one_being_made(host):  # A61
    keys.load()
    (folder(host) / "install_key").write_text("bad")
    (folder(host) / "preview_key").unlink()
    with pytest.raises(keys.KeyProblem):
        keys.load()
    assert not (folder(host) / "preview_key").exists()


def test_replaced_keys_take_effect_at_once_and_old_ones_are_forgotten(host):  # A62 A63
    first = keys.load()
    (folder(host) / "install_key").write_text("1" * 64)
    assert keys.load()[0] == "1" * 64
    (folder(host) / "install_key").unlink()
    (folder(host) / "preview_key").unlink()
    assert keys.load() != first
    (folder(host) / "preview_key").write_bytes(b"short")
    with pytest.raises(keys.KeyProblem):
        keys.load()


@pytest.mark.parametrize("damage", ["directory", "unreadable", "fifo"])
def test_an_unreadable_key_file_is_a_key_problem_not_a_hang(host, damage):  # A61 A63
    keys.load()
    path = folder(host) / "preview_key"
    path.unlink()
    if damage == "directory":
        path.mkdir()
    elif damage == "fifo":
        os.mkfifo(path)
    else:
        if os.geteuid() == 0:
            pytest.skip("root reads everything")
        # A read sets the mode back, so deny through the folder instead.
        path.write_bytes(b"x" * 32)
        real = os.open
        def refuse(target, *args, **kwargs):
            if Path(target).name == "preview_key":
                raise PermissionError(13, "denied")
            return real(target, *args, **kwargs)
        keys.os.open = refuse
    try:
        with pytest.raises(keys.KeyProblem):
            keys.load()
    finally:
        if damage == "unreadable":
            keys.os.open = real


HOLD = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("held", flush=True)
sys.stdin.readline()
"""


def test_waiting_for_a_lock_held_by_another_process_gives_up_after_two_seconds(host):  # A64
    folder(host).mkdir(parents=True)
    holder = subprocess.Popen([sys.executable, "-c", HOLD, str(folder(host) / ".keys.lock")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        start = time.monotonic()
        with pytest.raises(keys.LockBusy):
            keys.load()
        assert 1.9 <= time.monotonic() - start < 4
        assert not (folder(host) / "install_key").exists()
    finally:
        holder.communicate("go\n", timeout=10)
    assert keys.load()


MAKE = """
import sys
sys.path.insert(0, sys.argv[1])
from hermeneus_alerts_addon import keys
sys.stdin.readline()
install, preview = keys.load()
print(install, preview.hex())
"""


def test_processes_starting_together_end_with_one_pair(host):  # A58
    plugin = str(Path(__file__).resolve().parents[1])
    env = {**os.environ, "HERMES_HOME": str(host.root)}
    workers = [subprocess.Popen([sys.executable, "-B", "-c", MAKE, plugin], env=env, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(6)]
    for worker in workers:
        worker.stdin.write("go\n")
        worker.stdin.flush()
    answers = {worker.communicate(timeout=30)[0] for worker in workers}
    assert len(answers) == 1 and len(answers.pop().split()) == 2


def test_threads_starting_together_end_with_one_pair(host):  # A58
    found = []
    threads = [threading.Thread(target=lambda: found.append(keys.load())) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(found) == 12 and len(set(found)) == 1


# address and settings

NAME = "HERMENEUS_ALERTS_URL"


def put(host, value, profile="default"):
    host.env[(str(host.profile_dir(profile)), NAME)] = value
    settings.reset()


def test_address_is_the_profiles_own_value_else_the_root_env_file(host):  # A66
    (host.root / ".env").write_text(f"# c\nOTHER=1\n {NAME} = 'https://root.example.org/' \n")
    with host.profile("garden"):
        assert settings.address() == "https://root.example.org/"
    put(host, '  "https://own.example.org"  ', "garden")
    with host.profile("garden"):
        assert settings.address() == "https://own.example.org"
    assert settings.address() == "https://root.example.org/"


def test_without_the_host_the_process_environment_is_used(monkeypatch):  # A66
    monkeypatch.setenv(NAME, "https://env.example.org")
    assert settings.address() == "https://env.example.org"


def unscoped(host):
    """A Hermes with many profiles, on a route or a thread that belongs to none of them."""
    def refuse(key):
        raise RuntimeError("unscoped")
    host.modules["hermes_cli.config"].get_env_value = refuse


def test_what_the_main_process_was_started_with_is_the_whole_servers(host, monkeypatch):  # A66
    monkeypatch.setenv(NAME, " 'https://own.example.org' ")
    with host.profile("garden"):
        assert settings.address() == "https://own.example.org", "for a bot that has none of its own"
    settings.reset()
    unscoped(host)
    assert settings.address() == "https://own.example.org"


def test_the_address_another_profiles_process_was_started_with_is_not_borrowed(host, monkeypatch):  # A66
    monkeypatch.setenv(NAME, "https://someone-else.example.org")
    monkeypatch.setenv("HERMES_HOME", str(host.profile_dir("garden")))
    unscoped(host)
    assert settings.address() == ""


@pytest.mark.parametrize("value", ["https://a.example.org", "HTTPS://a.example.org:8443/path",
                                   "http://127.0.0.1:9000", "http://localhost", "http://[::1]:5"])
def test_https_or_loopback_http_is_accepted(host, value):  # A67
    put(host, value)
    assert settings.address() == value


@pytest.mark.parametrize("value", ["http://a.example.org", "ftp://a.example.org", "https://", "example.org",
                                   "http://127.0.0.2", "http://localhost.example.org", "https://a.example.org:99999",
                                   "https://a b", "https://a.example.org\\@x"])
def test_other_addresses_count_as_not_set_with_a_warning(host, value, caplog):  # A67
    put(host, value)
    assert settings.address() == "" and "not usable" in caplog.text


@pytest.mark.parametrize("value", ["https://user:hunter2@a.example.org", "https://user@a.example.org",
                                   "https://a.example.org/?token=hunter2", "https://a.example.org/#hunter2",
                                   "https://a.example.org?", "http://hunter2@127.0.0.1"])
def test_addresses_with_secrets_are_refused_and_never_printed(host, value, caplog):  # A68
    put(host, value)
    assert settings.address() == ""
    assert "hunter2" not in caplog.text and "example.org" not in caplog.text and caplog.records


def test_address_is_reused_for_five_seconds(host, monkeypatch):  # A69
    now = [100.0]
    monkeypatch.setattr(settings, "clock", lambda: now[0])
    put(host, "https://one.example.org")
    assert settings.address() == "https://one.example.org"
    host.env[(str(host.root), NAME)] = "https://two.example.org"
    now[0] += 4.9
    assert settings.address() == "https://one.example.org"
    now[0] += 0.2
    assert settings.address() == "https://two.example.org"


@pytest.mark.parametrize("stored, want", [("off", "off"), (False, "off"), ("errors", "errors"),
                                          ("all", "all"), (True, "errors"), ("ALL", "errors"),
                                          (None, "errors"), (7, "errors")])
def test_stored_setting_values(host, stored, want):  # A15
    host.settings(notify_cron=stored)
    assert settings.automation_modes(host.root / "plugins" / "hermeneus-alerts")["cron"] == want


@pytest.mark.parametrize("error", [RuntimeError("x"), SystemExit(1)])
def test_an_unreadable_config_means_errors_only(host, error):  # A15
    host.broken_config = error
    assert settings.automation_modes(host.root / "plugins" / "x") == {"cron": "errors", "kanban": "errors"}


def test_settings_come_from_where_the_addon_is_installed(host):  # A14
    host.settings("garden", notify_cron="all")
    host.settings("default", notify_cron="off")
    installed = host.profile_dir("garden") / "plugins" / "hermeneus-alerts"
    assert settings.automation_modes(installed)["cron"] == "all"
    with host.profile("other"):
        assert settings.automation_modes(installed)["cron"] == "all"


def test_outside_a_plugins_folder_the_hosts_loaded_config_is_used(host, tmp_path):  # A14
    host.settings(notify_kanban="all")
    assert settings.automation_modes(tmp_path / "checkout" / "plugin")["kanban"] == "all"


def test_a_kind_outside_the_four_cannot_be_built():  # A52
    with pytest.raises(ValueError):
        event(kind="progress")
