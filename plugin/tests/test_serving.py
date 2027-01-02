import importlib
import importlib.util
import logging
import sys
import threading
import time
from pathlib import Path

import pytest

from fakehost import Context
from hermeneus_alerts_addon import entry, sender, serving
from test_alerts import World

PACKAGE = Path(__file__).resolve().parents[1] / "hermeneus_alerts_addon"


def separate_copy(name):
    """The shared package imported a second time, under another name."""
    spec = importlib.util.spec_from_file_location(name, PACKAGE / "__init__.py",
                                                  submodule_search_locations=[str(PACKAGE)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return importlib.import_module(name + ".entry")


@pytest.fixture
def world(host, relay, monkeypatch):
    monkeypatch.setattr(serving, "_warned", [])
    return World(host, relay)


def turn_as(world, name, manager, **kwargs):
    with world.host.profile(name):
        world.turn(manager=manager, **kwargs)


def test_a_profile_without_a_copy_is_served_under_its_own_name(world):  # A83 A85
    world.host.write_meta("garden", bot_title="Gardener")
    turn_as(world, "garden", world.host.PluginManager())
    [(_, content)] = world.sent()
    assert content["bot_name"] == "Gardener" and content["profile"] == "garden"


def test_a_profile_with_its_own_copy_alerts_once(world):  # A84
    other = world.host.PluginManager()
    with world.host.profile("garden"):
        entry.register(Context(other, "garden"), world.host.root / "plugins" / "hermeneus-alerts")
    turn_as(world, "garden", other)
    world.turn()
    assert world.kinds() == ["reply", "reply"]


def test_separately_imported_copies_neither_wrap_twice_nor_alert_twice(world):  # A84 A94
    first = world.host.PluginManager.__dict__["invoke_hook"]
    second = separate_copy("hermeneus_copy_two")
    own, bare = world.host.PluginManager(), world.host.PluginManager()
    with world.host.profile("garden"):
        second.register(Context(own, "garden"), world.plugin_dir)
    assert world.host.PluginManager.__dict__["invoke_hook"] is first, "the first copy keeps serving"
    turn_as(world, "garden", own)
    turn_as(world, "shed", bare)
    assert world.kinds() == ["reply", "reply"]


def test_each_served_profile_keeps_its_own_state(world):  # A85
    manager = world.host.PluginManager()
    with world.host.profile("garden"):
        world.see("c1", manager=manager)
    with world.host.profile("shed"):
        world.approve("c1", manager=manager)
    assert world.sent() == []
    with world.host.profile("garden"):
        world.approve("c1", manager=manager)
    assert world.kinds() == ["approval"]


def test_serving_leaves_results_and_errors_of_the_host_alone(world, monkeypatch, caplog):  # A86
    manager = world.host.PluginManager()
    manager._hooks["pre_llm_call"] = [lambda **_: {"context": "kept"}]
    def broken(self):
        raise SystemExit(3)
    monkeypatch.setattr(serving.Serving, "profile", broken)
    with world.host.profile("garden"):
        assert manager.invoke_hook("pre_llm_call", session_id="c", platform="ios") == [{"context": "kept"}]
    assert "SystemExit" in caplog.text


def test_a_config_outage_never_breaks_a_served_hook(world):  # A15 A86
    world.host.broken_config = SystemExit(1)
    turn_as(world, "garden", world.host.PluginManager(), failed=True)
    assert world.kinds() == ["turn_error"]


def test_someone_is_listening_for_the_eight_hooks_only(world):  # A87
    bare = world.host.PluginManager()
    with world.host.profile("garden"):
        assert all(bare.has_hook(name) for name in serving.HOOKS)
        assert not bare.has_hook("post_llm_switch")
        bare._hooks["post_llm_switch"] = [print]
        assert bare.has_hook("post_llm_switch")


@pytest.mark.parametrize("missing", ["invoke_hook", "has_hook", "iter_hook_callbacks"])
def test_a_host_without_the_dispatch_methods_is_left_alone_with_one_warning(
        host, monkeypatch, caplog, missing):  # A88
    monkeypatch.setattr(serving, "_warned", [])
    setattr(host.Dispatch, missing, None)
    before = dict(host.PluginManager.__dict__)
    for _ in range(2):
        entry.register(Context(host.PluginManager()), host.root / "plugins" / "x")
    assert dict(host.PluginManager.__dict__) == before
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_a_disabled_profile_is_not_served(world):  # A89
    bare = world.host.PluginManager()
    world.host.write_config("garden", plugins={"enabled": ["hermeneus-alerts"],
                                               "disabled": ["hermeneus-alerts"]})
    turn_as(world, "garden", bare)
    with world.host.profile("garden"):
        assert not bare.has_hook("pre_llm_call")
    assert world.sent() == []
    world.host.broken_config = OSError("away")
    turn_as(world, "garden", bare)
    assert world.sent() == [], "an outage keeps the last answer"
    world.host.broken_config = None
    world.host.write_config("garden")
    turn_as(world, "garden", bare)
    assert world.kinds() == ["reply"]


def test_safe_worker_mode_gets_nothing_from_the_serving_copy(world):  # A90
    bare = world.host.PluginManager()
    world.host.safe = True
    with world.host.profile("garden"):
        assert not bare.has_hook("pre_llm_call")
    turn_as(world, "garden", bare)
    assert world.sent() == []


def test_unloading_restores_the_host_exactly_and_stops_served_profiles(host, relay):  # A91
    before = dict(host.PluginManager.__dict__)
    world = World(host, relay)
    bare = host.PluginManager()
    turn_as(world, "garden", bare)
    world.sent()
    served = [q for q in sender._senders if q._thread]
    world.ctx.unload()
    assert dict(host.PluginManager.__dict__) == before
    assert host.PluginManager.invoke_hook is host.Dispatch.invoke_hook
    for queue in served:
        queue._thread.join(2)
        assert not queue._thread.is_alive()


def test_a_method_the_class_defined_itself_is_put_back(host, relay):  # A91
    def own_has_hook(self, hook_name):
        return False
    host.PluginManager.has_hook = own_has_hook
    World(host, relay).ctx.unload()
    assert host.PluginManager.__dict__["has_hook"] is own_has_hook


def neighbour(cls, log):
    """Another add-on wrapping the same dispatch method; returns its own unload."""
    had = cls.__dict__.get("invoke_hook")
    inner = cls.invoke_hook

    def invoke_hook(self, hook_name, **kwargs):
        log.append(hook_name)
        return inner(self, hook_name, **kwargs)

    cls.invoke_hook = invoke_hook

    def unload():
        if cls.__dict__.get("invoke_hook") is invoke_hook:
            if had:
                cls.invoke_hook = had
            else:
                del cls.invoke_hook
        else:
            unload.buried = True

    return unload


def check(world, expected):
    """One turn in a profile with no copy makes `expected` alerts."""
    before = len(world.relay.requests)
    turn_as(world, "garden", world.host.PluginManager())
    world.sent()
    assert len(world.relay.requests) - before == expected


@pytest.mark.parametrize("theirs_first", [True, False])
@pytest.mark.parametrize("we_leave_first", [True, False])
def test_neighbours_keep_working_in_every_order(host, relay, theirs_first, we_leave_first):  # A92 A93
    seen = []
    cls = host.PluginManager
    if theirs_first:
        leave = neighbour(cls, seen)
    world = World(host, relay)
    if not theirs_first:
        leave = neighbour(cls, seen)
    check(world, 1)
    assert seen.count("on_session_end") == 1
    if we_leave_first:
        world.ctx.unload()
        seen.clear()
        check(world, 0)
        assert seen.count("on_session_end") == 1, "theirs still runs"
        world.ctx.unload()                              # twice is harmless
        entry.register(Context(world.manager), world.plugin_dir)
        check(world, 1)
        leave()
    else:
        leave()
        seen.clear()
        check(world, 1)
        # Theirs below ours cannot be taken out, so it keeps being called; theirs above is gone.
        assert ("on_session_end" in seen) is theirs_first


def test_reloading_many_times_while_buried_still_alerts_once(host, relay):  # A92
    world = World(host, relay)
    neighbour(host.PluginManager, [])
    for _ in range(3):
        world.ctx.unload()
        world.ctx = Context(world.manager)
        world.manager._hooks.clear()
        entry.register(world.ctx, world.plugin_dir)
        neighbour(host.PluginManager, [])
    check(world, 1)


def test_two_profiles_working_at_once_in_one_process_do_not_mix(world):  # A85
    managers = {name: world.host.PluginManager() for name in ("garden", "shed")}
    def work(name):
        for n in range(10):
            turn_as(world, name, managers[name], chat=f"{name}-{n}", turn_id=f"t{n}",
                    reply=f"from {name}")
    threads = [threading.Thread(target=work, args=(name,)) for name in managers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    alerts = world.sent()
    assert len(alerts) == 20
    assert all(outer["session_id"].startswith(c["profile"]) and c["body"] == "from " + c["profile"]
               for outer, c in alerts)


def test_dispatch_arguments_pass_through_however_they_are_spelled(world):  # A86
    bare = world.host.PluginManager()
    seen = []
    bare._hooks["pre_llm_call"] = [lambda **kwargs: seen.append(kwargs) or "kept"]
    with world.host.profile("garden"):
        assert bare.invoke_hook(hook_name="pre_llm_call", session_id="c", manager="m") == ["kept"]
        assert bare.has_hook(hook_name="pre_llm_call") is True
    assert seen == [{"session_id": "c", "manager": "m"}]


def test_a_disabled_profile_is_respected_on_a_host_without_the_raw_config_reader(world):  # A89
    del world.host.modules["hermes_cli.config_backend"].read_config_doc_readonly
    world.host.write_config("garden", plugins={"disabled": ["hermeneus-alerts"]})
    turn_as(world, "garden", world.host.PluginManager())
    assert world.sent() == []


@pytest.mark.parametrize("platform", ["cron", "kanban"])
def test_a_task_delegating_to_another_profile_keeps_its_setting(world, platform):  # A16
    bare = world.host.PluginManager()
    world.see("task", platform)
    world.fire("subagent_start", parent_session_id="task", child_session_id="kid")
    turn_as(world, "garden", bare, chat="kid", platform="subagent")
    assert world.sent() == []
    turn_as(world, "garden", bare, chat="kid", platform="subagent", failed=True)
    assert world.kinds() == ["turn_error"]


def test_served_profiles_follow_the_installing_profiles_setting(world):  # A14
    bare = world.host.PluginManager()
    world.host.settings("default", notify_cron="all")
    world.host.settings("garden", notify_cron="off")
    turn_as(world, "garden", bare, platform="cron")
    assert world.kinds() == ["reply"]
