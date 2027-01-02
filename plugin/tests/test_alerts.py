import inspect
import logging
import re
import time

import pytest

from conftest import open_sealed
from fakehost import Context
from hermeneus_alerts_addon import chats, entry, keys, sender, silence

NAME = "HERMENEUS_ALERTS_URL"


class World:
    def __init__(self, host, relay, profile="default"):
        self.host, self.relay = host, relay
        host.env[(str(host.root), NAME)] = relay.url
        (host.root / ".env").write_text(f"{NAME}={relay.url}\n")
        self.manager = host.PluginManager()
        self.ctx = Context(self.manager, profile)
        self.plugin_dir = host.root / "plugins" / "hermeneus-alerts"
        entry.register(self.ctx, self.plugin_dir)

    def fire(self, hook, manager=None, **kwargs):
        return (manager or self.manager).invoke_hook(hook, **kwargs)

    def turn(self, chat="c1", platform="ios", user="hello", reply="Done.", manager=None, **end):
        self.fire("pre_llm_call", manager, session_id=chat, platform=platform)
        if reply is not None:
            self.fire("post_llm_call", manager, session_id=chat, platform=platform,
                      user_message=user, assistant_response=reply)
        outcome = dict(completed=True, failed=False, interrupted=False, turn_id="t1",
                       turn_exit_reason="text_response")
        outcome.update(end)
        self.fire("on_session_end", manager, session_id=chat, platform=platform, **outcome)

    def see(self, chat="c1", platform="ios", manager=None):
        self.fire("pre_llm_call", manager, session_id=chat, platform=platform)

    def approve(self, chat="c1", manager=None, **extra):
        kwargs = dict(command="rm -r x", description="Delete", session_id=chat,
                      session_key="telegram:+15550100", surface="gateway", request_id="r1")
        kwargs.update(extra)
        self.fire("pre_approval_request", manager, **kwargs)

    def ask(self, chat="c1", tool="clarify", args=None, manager=None):
        self.fire("pre_tool_call", manager, tool_name=tool, args=args or {"question": "Which one?"},
                  session_id=chat, tool_call_id="call-1")

    def sent(self):
        for queue in list(sender._senders):
            if not queue._closed:
                queue.drain(time.monotonic() + 30)
        install, preview = keys.load() if self.relay.requests else (None, None)
        return [(r["json"], open_sealed(r["json"]["sealed"], install, preview)
                 if r["json"]["sealed"] else None) for r in self.relay.requests if r["path"] != "/cards"]

    def kinds(self):
        return [outer["kind"] for outer, _ in self.sent()]


@pytest.fixture
def world(host, relay):
    return World(host, relay)


def test_registration_has_one_platform_and_one_callback_per_hook(world):  # A3
    assert sorted(world.manager._hooks) == sorted([
        "pre_llm_call", "post_llm_call", "on_session_end", "pre_tool_call",
        "pre_approval_request", "subagent_start", "post_tool_call", "post_approval_response",
         "api_request_error", "pre_api_request", "pre_auxiliary_call"])
    assert all(len(v) == 1 for v in world.manager._hooks.values())
    assert [p["name"] for p in world.ctx.platforms] == ["hermeneus"]


def test_a_completed_turn_sends_one_sealed_finished_alert(world):  # A19 A35 A39
    world.turn(user="Plant *what*?", reply="**Beans**, then `peas`.")
    [(outer, content)] = world.sent()
    assert outer["kind"] == "reply" and outer["source"] == "bot" and outer["is_subagent"] is False
    assert content["title"] == "Hermes" and content["bot_name"] == "Hermes" and content["profile"] == ""
    assert content["subtitle"] == "" and content["body"] == "Beans, then peas."
    assert content["request_id"] == ""
    assert [content[k] for k in ("kind", "session_id", "event_id")] == [
        outer[k] for k in ("kind", "session_id", "event_id")]
    request = world.relay.requests[0]
    install, _ = keys.load()
    assert request["path"] == "/notify" and request["headers"]["Authorization"] == "Bearer " + install
    assert request["headers"]["User-Agent"] == "hermeneus-alerts-plugin/1.2.1"
    assert request["headers"]["Content-Type"] == "application/json" and install not in request["path"]  # A79


def test_nothing_readable_carries_text_or_the_bot_name(world):  # A50
    world.turn(user="secretuser", reply="secretreply")
    raw = world.relay.wait(1)[0]["body"]
    assert not any(word in raw for word in (b"secretuser", b"secretreply", b"Hermes"))


def test_an_unseen_chat_gets_no_alert_of_any_kind(world):  # A7
    world.approve()
    world.ask()
    assert world.sent() == []


@pytest.mark.parametrize("platform", ["telegram", "slack", " Discord ", "a2a", "email"])
def test_platforms_that_notify_on_their_own_get_no_alert(world, platform):  # A8
    world.turn(platform=platform)
    world.approve()
    assert world.sent() == []


@pytest.mark.parametrize("platform", ["cli", "subagent", "some_new_thing"])
def test_other_and_unknown_platforms_alert(world, platform):  # A9
    world.turn(platform=platform)
    assert world.kinds() == ["reply"]


@pytest.mark.parametrize("platform, source", [("gui", "bot"), ("IOS ", "bot"), ("desktop", "bot"),
                                              ("tui", "bot"), ("WebUI", "webui"), ("cli", "other")])
def test_each_alert_carries_a_coarse_source(world, platform, source):  # A10
    world.turn(platform=platform)
    assert world.sent()[0][0]["source"] == source


@pytest.mark.parametrize("chat", ["cron_1", "kanban_9"])
def test_automation_ids_on_other_platforms_get_nothing(world, chat):  # A11
    world.host.settings(notify_cron="all", notify_kanban="all")
    world.turn(chat=chat, platform="cli")
    world.turn(chat=chat, platform="cli", failed=True)
    world.approve(chat)
    assert world.sent() == []


@pytest.mark.parametrize("platform", ["cron", "kanban"])
@pytest.mark.parametrize("mode, kinds", [(None, ["turn_error"]), ("off", []), ("errors", ["turn_error"]),
                                         ("all", ["reply", "approval", "clarify", "turn_error"])])
def test_automation_platforms_follow_their_setting(world, platform, mode, kinds):  # A12
    if mode:
        world.host.settings(**{f"notify_{platform}": mode})
    world.turn(platform=platform)
    world.approve()
    world.ask()
    world.turn(platform=platform, failed=True)
    assert sorted(world.kinds()) == sorted(kinds)


def test_the_two_settings_are_independent_and_reread_each_turn(world):  # A13
    world.host.settings(notify_cron="all", notify_kanban="off")
    world.turn("a", "cron")
    world.turn("b", "kanban", failed=True)
    assert world.kinds() == ["reply"]
    world.host.settings(notify_cron="off", notify_kanban="all")
    world.turn("a", "cron")
    world.turn("b", "kanban", turn_id="t2")
    assert world.kinds() == ["reply", "reply"]


def test_a_delegated_chat_is_marked_as_a_subagent(world):  # A16 A31
    world.see("parent")
    world.fire("subagent_start", parent_session_id="parent", child_session_id="kid")
    world.turn("kid", "cli", failed=True)
    world.see("kid", "cli")
    world.approve("kid")
    world.ask("kid")
    assert sorted(world.kinds()) == ["approval", "clarify", "turn_error"]
    assert all(outer["is_subagent"] for outer, _ in world.sent())


def test_a_subagent_platform_is_flagged_even_without_the_start_hook(world):  # A31
    world.turn(platform="subagent")
    assert world.sent()[0][0]["is_subagent"] is True


@pytest.mark.parametrize("parent_platform", ["cron", "kanban"])
def test_a_tasks_child_and_grandchild_follow_the_tasks_setting(world, parent_platform):  # A16
    world.see("task", parent_platform)
    world.fire("subagent_start", parent_session_id="task", child_session_id="kid")
    world.see("kid", "subagent")
    world.fire("subagent_start", parent_session_id="kid", child_session_id="grandkid")
    for chat in ("kid", "grandkid"):
        world.turn(chat, "subagent")
    assert world.sent() == []
    world.turn("grandkid", "subagent", failed=True)
    assert world.kinds() == ["turn_error"]


def test_each_kind_of_chat_memory_holds_4096_and_drops_the_oldest(world):  # A17
    own = world.manager._hooks["pre_llm_call"][0]
    world.see("first")
    for n in range(chats.LIMIT):
        own(session_id=f"n{n}", platform="ios")
        chats.children[f"k{n}"] = ""
    chats.children["extra"] = ""
    assert chats.children.get("k0") is None and len(chats.children._items) == 4096
    world.approve("first")
    world.approve("n0")
    assert [outer["session_id"] for outer, _ in world.sent()] == ["n0"]


def test_an_open_app_does_not_silence_and_phone_choices_are_not_applied(world):  # A18
    world.host.write_config(plugins={"entries": {"hermeneus-alerts": {"settings": {
        "notify_reply": "off", "mute_subagents": True}}}})
    world.turn(platform="ios")
    world.turn("kid", "subagent")
    assert world.kinds() == ["reply", "reply"]


def test_an_interrupted_turn_sends_nothing_even_if_it_failed(world):  # A20
    world.turn(interrupted=True)
    world.turn(interrupted=True, failed=True, turn_exit_reason="max_iterations_reached")
    assert world.sent() == []


@pytest.mark.parametrize("reason, body", [("all_retries_exhausted_no_response",
                                           "The model did not answer, even after several tries."),
                                          ("local_processing_error(secret /a/path)",
                                           "Something went wrong on your server. Open the chat to see why."),
                                          (None, "Something went wrong on your server. Open the chat to see why.")])
def test_a_failed_turn_sends_one_failure_and_no_finished_alert(world, reason, body):  # A21 A39
    world.turn(failed=True, turn_exit_reason=reason)
    [(outer, content)] = world.sent()
    assert outer["kind"] == "turn_error" and content["body"] == body and content["subtitle"] == ""


def test_a_turn_that_did_not_end_or_captured_no_reply_sends_nothing(world):  # A22
    world.turn(completed=False)
    world.turn(reply=None)
    world.turn(reply="   ")
    assert world.sent() == []


def test_silent_replies_send_nothing(world):  # A23
    world.turn(reply="[SILENT]")
    world.host.settings(notify_cron="all")
    world.turn("task", "cron", reply="[SILENT] nothing new")
    world.see("task", "cron")
    world.fire("subagent_start", parent_session_id="task", child_session_id="kid")
    world.turn("kid", "subagent", reply="quiet\n[SILENT]")
    assert world.sent() == []
    world.turn(reply="[SILENT] but I have news")
    assert world.kinds() == ["reply"]


def test_a_closing_marker_line_is_not_sent(world):  # A24
    world.turn(reply="All good.\n\nNO_REPLY")
    assert world.sent()[0][1]["body"] == "All good."


def test_a_reply_is_never_used_for_another_turn(world):  # A25
    world.fire("post_llm_call", session_id="c1", platform="ios", user_message="u", assistant_response="old")
    world.turn(reply=None)
    assert world.sent() == []
    world.turn(reply="new")
    world.fire("on_session_end", session_id="c1", platform="ios", completed=True, turn_id="t2")
    assert world.kinds() == ["reply"]


def test_only_the_question_tool_sends_and_before_it_is_answered(world):  # A26 A30
    world.see()
    world.ask(tool="terminal")
    world.fire("post_tool_call", tool_name="clarify", session_id="c1")
    world.fire("post_approval_response", session_id="c1", choice="once")
    assert world.sent() == []
    world.ask()
    [(outer, content)] = world.sent()
    assert outer["kind"] == "clarify" and content["request_id"] == "call-1"
    assert content["title"] == "Hermes has a question" and content["body"] == "Which one?"


@pytest.mark.parametrize("args, body", [
    ({"questions": [{"question": "A?"}, {"question": "B?"}, {"question": "C?"}]}, "A? (+2 more)"),
    ({"questions": ["Plain?"]}, "Plain?"),
    ({"questions": [], "question": "Single?"}, "Single?"),
    ({"question": "**Bold**?"}, "Bold?"),
    ({"other": 1}, "Your bot has a question."),
    ({"questions": [{}]}, "Your bot has a question."),
])
def test_the_question_text(world, args, body):  # A27
    world.see()
    world.ask(args=args)
    assert world.sent()[0][1]["body"] == body


@pytest.mark.parametrize("surface", ["cli", "gateway", "somewhere_new"])
def test_an_approval_alerts_on_every_surface_a_person_answers(world, surface):  # A28 A39
    world.see()
    world.approve(surface=surface)
    [(outer, content)] = world.sent()
    assert (content["title"], content["subtitle"], content["body"], content["request_id"]) == (
        "Hermes needs your OK", "Delete", "rm -r x", "r1")


def test_model_decided_approvals_send_nothing(world):  # A28
    world.see()
    world.approve(surface="smart")
    assert world.sent() == []


def test_the_session_key_is_never_sent_and_no_chat_id_means_nothing(world, caplog):  # A29
    caplog.set_level(logging.DEBUG)
    world.see()
    world.approve(None)
    world.approve("")
    assert world.sent() == []
    world.approve()
    world.sent()
    assert b"+15550100" not in world.relay.requests[0]["body"] and "+15550100" not in caplog.text
    assert "+15550100" not in str(world.sent()[0][1])


def test_callbacks_take_any_keywords_and_return_nothing(world):  # A32
    for name, [hook] in world.manager._hooks.items():
        assert [p.kind for p in inspect.signature(hook).parameters.values()] == [
            inspect.Parameter.VAR_KEYWORD]
        assert hook(brand_new_field=1) is None
    assert world.fire("pre_tool_call", tool_name="clarify", args=None, session_id="c1") == []


@pytest.mark.parametrize("error", [ValueError("secret words"), SystemExit(2)])
def test_a_callback_never_raises_and_warns_once(world, monkeypatch, caplog, error):  # A33 A34 A82
    world.see()
    def broken(*args):
        raise error
    monkeypatch.setattr("hermeneus_alerts_addon.host.bot_name", broken)
    caplog.clear()
    world.approve()
    assert [r.getMessage() for r in caplog.records] == [f"alert dropped: {type(error).__name__}"]
    assert not any(r.exc_info for r in caplog.records) and world.sent() == []


def test_callbacks_only_queue_so_a_stuck_sender_or_lock_never_delays_them(world, monkeypatch):  # A33
    world.see()
    world.relay.release.clear()
    def slow():
        time.sleep(1.5)
        raise keys.LockBusy()
    monkeypatch.setattr(keys, "load", slow)
    start = time.monotonic()
    world.ask()
    world.approve()
    assert time.monotonic() - start < 1.2       # the lock alone takes 1.5 s


def test_a_dropped_key_lock_is_a_warning_and_bad_keys_are_quiet(world, monkeypatch, caplog):  # A64 A70
    world.see()
    def busy():
        raise keys.LockBusy("x")
    monkeypatch.setattr(keys, "load", busy)
    world.approve()
    world.sent()
    assert "LockBusy" in caplog.text
    monkeypatch.undo()


@pytest.mark.parametrize("broken", ["no address", "bad key"])
def test_without_address_or_keys_alerts_are_dropped_silently(world, caplog, broken):  # A70
    if broken == "no address":
        world.host.env.clear()
        (world.host.root / ".env").unlink()
    else:
        keys.load()
        (keys.folder() / "install_key").write_text("bad")
    world.turn()
    for queue in list(sender._senders):
        queue.drain(time.monotonic() + 2)
    assert world.relay.requests == [] and not [r for r in caplog.records if r.levelno >= logging.WARNING]
    if broken == "no address":
        assert not keys.folder().exists()      # A65


def test_registering_and_seeing_chats_creates_no_keys(world):  # A65
    world.see()
    assert not keys.folder().exists()


def test_the_bot_name_is_looked_up_for_each_alert(world):  # A37 A38
    world.see()
    for n, (meta, name) in enumerate([
            ({"bot_title": "Planner", "display_name": "Disp"}, "Planner"),
            ({"display_name": "Disp"}, "Disp"), ({}, "Hermes")]):
        world.host.write_meta("default", **meta)
        world.approve(request_id=f"r{n}")
        content = world.sent()[n][1]
        assert content["bot_name"] == name and content["title"] == name + " needs your OK"


def test_a_named_profile_falls_back_to_its_own_name(host, relay):  # A37
    with host.profile("garden"):
        world = World(host, relay, "garden")
        host.env[(str(host.home()), NAME)] = relay.url
        world.turn()
        host.modules["hermes_cli.profiles"].read_profile_meta = None
        world.turn(turn_id="t2")
    assert [(c["bot_name"], c["profile"]) for _, c in world.sent()] == [("garden", "garden")] * 2


def test_every_kind_is_titled_with_the_bot(world):  # A38
    world.see()
    world.turn()
    world.turn(failed=True)
    assert [c["title"] for _, c in world.sent()] == ["Hermes", "Hermes stopped"]


def test_an_approval_without_a_request_id_has_an_empty_one(world):  # A39
    world.see()
    world.approve(request_id=None)
    assert world.sent()[0][1]["request_id"] == ""


def test_parts_of_a_message_are_alerted_as_text(world):  # A40
    world.turn(reply=[{"type": "text", "text": "look\nat"}, {"type": "image_url"}, {"text": "this"}])
    assert world.sent()[0][1]["body"] == "look at this"


def test_every_field_is_one_line_and_within_its_limit(world):  # A41 A42
    world.host.write_meta("default", bot_title="B\n" + "n" * 100)
    world.see()
    world.approve(description="u " * 200, command="r\n\n" * 500)
    content = world.sent()[0][1]
    assert [len(content[k]) <= n for k, n in (("title", 80), ("subtitle", 120), ("body", 400),
                                              ("bot_name", 80))] == [True] * 4
    assert all(content[k].endswith("…") for k in ("title", "subtitle", "body", "bot_name"))
    assert "\n" not in "".join(content[k] for k in ("title", "subtitle", "body", "bot_name"))


def test_titles_are_never_markdown_and_markup_is_removed_before_cutting(world):  # A43
    world.host.write_meta("default", bot_title="**Star** _bot_")
    world.turn(reply="[go](http://example.org/" + "a" * 2000 + ") **now**")
    content = world.sent()[0][1]
    assert content["title"] == "**Star** _bot_" and content["body"] == "go now"


def test_an_approval_command_arrives_as_typed(world):  # A44
    world.see()
    world.approve(command="ls **/*.log && cat __main__.py `x`", description="**why** [a](b)")
    content = world.sent()[0][1]
    assert content["body"] == "ls **/*.log && cat __main__.py `x`"
    assert content["subtitle"] == "**why** [a](b)"


def test_commands_and_descriptions_are_redacted_before_cutting(world):  # A125
    world.see()
    world.approve(command="x" * 390 + " sk-secret-123456", description="key sk-secret-123456")
    content = world.sent()[0][1]
    assert "sk-" not in str(content) and content["subtitle"] == "key ***"
    assert all(force for _, force in world.host.redacted)


@pytest.mark.parametrize("fault", ["missing", "raises"])
def test_without_redaction_the_command_is_withheld(world, fault):  # A125
    def broken(*args, **kwargs):
        raise RuntimeError()
    world.host.modules["agent.redact"].redact_sensitive_text = None if fault == "missing" else broken
    world.see()
    world.approve(command="secret-command", description="secret-why")
    content = world.sent()[0][1]
    assert content["body"] == "" and content["subtitle"] == ""


def test_if_sealing_fails_the_alert_goes_without_content(world, monkeypatch):  # A51
    from hermeneus_alerts_addon import wire
    def broken(*args, **kwargs):
        raise RuntimeError("x")
    monkeypatch.setattr(wire, "seal", broken)
    world.turn(reply="quiet-words")
    [(outer, content)] = world.sent()
    assert outer["sealed"] is None and b"quiet-words" not in world.relay.requests[0]["body"]


def test_the_same_event_has_the_same_ids_and_a_chat_one_thread(world):  # A52 A53 A55
    world.turn()
    world.turn()
    world.turn(turn_id="t2")
    world.turn(failed=True)
    ids = [outer for outer, _ in world.sent()]
    assert len(ids) == 4, "repeats are sent; the sender drops them"
    assert ids[0]["event_id"] == ids[1]["event_id"]
    assert len({i["event_id"] for i in ids}) == 3
    assert len({(i["thread_id"], i["collapse_id"]) for i in ids}) == 1


def test_each_prompt_without_an_id_is_its_own_event(world):  # A54
    world.see()
    for _ in range(2):
        world.fire("pre_approval_request", command="c", session_id="c1", surface="cli", tool_call_id="same")
        world.fire("pre_tool_call", tool_name="clarify", args={}, session_id="c1")
        world.turn(turn_id=None)
    assert len({outer["event_id"] for outer, _ in world.sent()}) == 6


@pytest.mark.parametrize("reason", ["max_iterations_reached", "max_iterations_reached(30/30)"])
def test_the_step_limit_sends_the_reply(world, reason):  # A119
    world.turn(completed=False, turn_exit_reason=reason, reply="Partly done.")
    assert world.sent()[0][1]["body"] == "Partly done."
    world.turn(completed=False, turn_exit_reason=reason, reply="[SILENT]", turn_id="t2")
    world.turn(completed=False, turn_exit_reason=reason, failed=True, turn_id="t3")
    assert world.kinds() == ["reply", "turn_error"]


def test_a_joined_approval_sends_nothing(world):  # A122
    world.see()
    world.approve()
    world.approve(coalesced=True)
    assert world.kinds() == ["approval"]


def test_an_over_long_chat_id_sends_nothing_and_warns_once(world, caplog):  # A124
    chat = "x" * 257
    world.turn(chat)
    world.approve(chat)
    assert world.sent() == []
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert chat not in caplog.text
    world.turn("y" * 256)
    assert world.kinds() == ["reply"]


def test_a_first_seen_chat_writes_one_line_with_id_platform_and_source(world, caplog):  # A81
    caplog.set_level(logging.INFO)
    world.see("chat-9", "WebUI")
    world.see("chat-9", "webui")
    assert [r.getMessage() for r in caplog.records] == ["chat chat-9: platform webui, source webui"]


def test_logs_never_hold_keys_text_names_or_bodies(world, caplog):  # A80 A82
    caplog.set_level(logging.DEBUG)
    world.host.write_meta("default", bot_title="NAMEWORD")
    world.relay.answers = [200, 401]
    world.turn(user="USERWORD", reply="REPLYWORD")
    world.approve(command="CMDWORD", description="DESCWORD")
    world.ask(args={"question": "QWORD"})
    world.turn(failed=True, turn_exit_reason="REASONWORD")
    world.sent()
    install, preview = keys.load()
    for secret in (install, preview.hex(), "NAMEWORD", "USERWORD", "REPLYWORD", "CMDWORD", "DESCWORD",
                   "QWORD", "REASONWORD", "+15550100", '"sealed"'):
        assert secret not in caplog.text
    assert "401" in caplog.text and not any(r.exc_info for r in caplog.records)


def test_unloading_stops_the_sending_thread(world):  # A4 A77
    world.turn()
    world.sent()
    queues = [q for q in sender._senders if q._thread]
    start = time.monotonic()
    world.ctx.unload()
    for queue in queues:
        queue._thread.join(2)
        assert not queue._thread.is_alive()
    assert time.monotonic() - start < 8        # well inside the 10 s drain limit


def test_a_context_without_on_unload_still_registers(host, relay):  # A4
    class Old:
        profile_name = "default"
        def register_hook(self, name, hook):
            pass
        def register_platform(self, **kwargs):
            pass
    entry.register(Old(), host.root / "plugins" / "hermeneus-alerts")
