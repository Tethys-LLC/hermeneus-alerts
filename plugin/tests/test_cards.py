"""The phone's Live Activity: what is told about a run, when, and that nothing readable goes with it."""
import json
import logging
import os
import re
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermeneus_alerts_addon import cards, keys, settings
from hermeneus_alerts_addon.web import build_router
from test_alerts import World

TOKEN, OTHER = "ab" * 80, "cd" * 80
JSON = {"Content-Type": "application/json"}


@pytest.fixture
def world(host, relay):
    return World(host, relay)


@pytest.fixture
def app(host):
    made = FastAPI()
    made.include_router(build_router())
    with TestClient(made) as test:
        yield test


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(cards, "GAP", 0.0)
    monkeypatch.setattr(cards, "NEXT", 0.05)
    monkeypatch.setattr(cards, "END_DELAYS", (0.01, 0.01))


def card(**changes):
    return {"card_token": TOKEN, "environment": "sandbox", "session_id": "c1", "state": "going", "steps": 2,
            "started_at": 1_800_000_000, **changes}


def put(app, **changes):
    return app.post("/cards", json=card(**changes))


def told(relay, token=TOKEN):
    return [r["json"] for r in list(relay.requests) if r["path"] == "/cards" and r["json"]["card_token"] == token]


def states(relay, token=TOKEN):
    """The states in order, repeats left out."""
    found = [t["state"] for t in told(relay, token)]
    return [s for n, s in enumerate(found) if n == 0 or found[n - 1] != s]


def until(relay, state, token=TOKEN, timeout=10.0):
    tick = threading.Event()
    for _ in range(int(timeout / 0.01)):
        if told(relay, token) and told(relay, token)[-1]["state"] == state:
            return told(relay, token)
        tick.wait(0.01)
    raise AssertionError(f"never {state}: {states(relay, token)}")


def settle(seconds=0.3):
    threading.Event().wait(seconds)


def test_a_run_is_told_from_start_to_end_and_then_forgotten(world, app, relay):
    world.see()
    assert put(app).json() == {"ok": True, "life": cards.LIFE}
    for _ in range(3):
        world.fire("pre_tool_call", tool_name="terminal", session_id="c1", turn_id="t1")
    world.approve()
    assert until(relay, "approval")[-1]["steps"] == 3
    world.fire("post_approval_response", session_id="c1", choice="once")
    until(relay, "going")
    world.ask()
    until(relay, "question")
    world.fire("post_tool_call", tool_name="clarify", session_id="c1")
    until(relay, "going")
    world.turn()
    until(relay, "ended")
    settle()
    assert states(relay) == ["going", "approval", "going", "question", "going", "ended"]
    assert cards._read() == {}


@pytest.mark.parametrize("how", [dict(interrupted=True, completed=False), dict(failed=True, completed=False), dict()])
def test_every_way_a_run_ends_ends_the_card(world, app, relay, how):
    world.see()
    put(app)
    world.fire("on_session_end", session_id="c1", platform="ios", turn_id="t1", **{"completed": True, **how})
    until(relay, "ended")


def test_the_wire_holds_a_state_two_times_and_a_number_only(world, app, relay):
    world.host.write_meta("default", bot_title="Scout")
    world.see()
    put(app)
    world.approve(command="secret-command", description="secret-why")
    until(relay, "approval")
    world.turn(user="secret-words", reply="secret-reply")
    for sent in until(relay, "ended"):
        assert set(sent) == {"v", "card_token", "environment", "state", "steps", "started_at"}
        assert sent["state"] in cards.STATES
    raw = b"".join(r["body"] for r in relay.requests if r["path"] == "/cards")
    assert not any(word in raw for word in (b"secret", b"Scout", b"c1", relay.url.encode()))
    install, _ = keys.load()
    assert all(r["headers"]["Authorization"] == "Bearer " + install for r in relay.requests)


def test_a_chat_without_a_card_tells_nothing(world, relay):
    world.turn()
    settle()
    assert [r["path"] for r in relay.requests] == ["/notify"]


def test_the_chats_id_may_move_while_the_turn_runs(world, app, relay):
    world.fire("pre_llm_call", session_id="c1", platform="ios", turn_id="t9")
    put(app)
    world.fire("pre_tool_call", tool_name="terminal", session_id="c2", turn_id="t9")
    put(app, session_id="c2", card_token=OTHER)
    world.fire("on_session_end", session_id="c2", platform="ios", turn_id="t9", completed=True)
    until(relay, "ended")
    until(relay, "ended", OTHER)


def test_hooks_may_come_from_threads_that_are_gone(world, app, relay):  # as the real host calls them
    turn = threading.Thread(target=world.see)
    turn.start()
    turn.join()
    put(app)
    world.ask()
    until(relay, "question")
    settle(5.5)
    assert states(relay) == ["going", "question"]


def test_a_run_that_says_nothing_for_very_long_is_ended(world, app, relay, monkeypatch):
    monkeypatch.setattr(cards, "QUIET", {"going": 0.2})
    world.see()
    put(app)
    until(relay, "ended")


def test_a_quiet_run_is_told_again_before_its_update_runs_out(world, app, relay, monkeypatch):
    assert cards.BEAT * 2 < cards.LIFE
    monkeypatch.setattr(cards, "BEAT", 0.05)
    world.see()
    put(app)
    end = time.monotonic() + 10
    while len(told(relay)) < 4 and time.monotonic() < end:
        settle(0.05)
    assert len(told(relay)) > 3 and states(relay) == ["going"]


def test_steps_wait_for_the_beat_but_a_question_does_not(world, app, relay):
    world.see()
    put(app)
    settle()
    before = len(told(relay))
    for _ in range(20):
        world.fire("pre_tool_call", tool_name="terminal", session_id="c1")
    settle()
    assert len(told(relay)) == before
    world.ask()
    assert until(relay, "question")[-1]["steps"] == 20


def test_a_card_that_is_gone_is_told_nothing_more(world, app, relay):
    world.see()
    put(app)
    relay.answers[:] = [410]
    cards.feeder.stands("c1", "approval")
    settle()
    assert cards._read() == {}
    count = len(told(relay))
    world.turn()
    settle()
    assert len(told(relay)) == count


def test_an_end_is_tried_again_and_given_up_in_the_end(world, app, relay):
    world.see()
    put(app)
    settle()
    relay.answers[:] = [503, 503]
    world.fire("on_session_end", session_id="c1", turn_id="t1", interrupted=True)
    until(relay, "ended")
    settle()
    assert [t["state"] for t in told(relay)].count("ended") == 3 and cards._read() == {}


def test_hermes_stopping_mid_run_ends_its_cards(world, app, relay):
    world.see()
    put(app)
    settle()
    cards.feeder.close()
    assert told(relay)[-1]["state"] == "ended" and cards._read() == {}


def test_a_card_registered_as_its_run_ends_is_still_ended(world, app, relay):
    world.turn()
    put(app)
    until(relay, "ended")


def test_an_old_sender_means_cannot_and_keeps_nothing(host, relay, app):
    host.env[(str(host.root), settings.NAME)] = relay.url
    for status, answer in ((404, 501), (403, 501), (409, 501), (410, 410), (429, 503), (503, 503)):
        relay.answers[:] = [status]
        assert put(app).status_code == answer
    assert cards._read() == {}
    relay.close()
    assert put(app).status_code == 503


def test_without_a_sender_address_there_are_no_cards(host, app):
    assert put(app).status_code == 409


@pytest.mark.parametrize("bad", [dict(card_token="zz"), dict(environment="x"), dict(session_id=""), dict(state="ended"),
                                 dict(steps="2"), dict(steps=-1), dict(title="x")])
def test_only_a_well_formed_card_is_taken(world, app, bad):
    assert put(app, **bad).status_code == 422
    assert app.post("/cards", content=json.dumps(card()), headers={"Content-Type": "text/plain"}).status_code == 415


def test_the_file_is_private_bounded_and_forgets(host, monkeypatch):
    for n in range(cards.MOST + 3):
        cards.remember(f"{n:040x}", {**card(), "at": cards.wall() + n})
    assert len(cards._read()) == cards.MOST and f"{0:040x}" not in cards._read()
    assert os.stat(cards._path()).st_mode & 0o777 == 0o600
    later = cards.wall() + cards.FORGET + 60
    monkeypatch.setattr(cards, "wall", lambda: later)
    assert cards._read() == {}
    cards._path().write_text("not json")
    assert cards._read() == {}


def test_two_phones_on_one_chat_are_both_told(world, app, relay):
    world.see()
    put(app)
    put(app, card_token=OTHER)
    world.turn()
    until(relay, "ended")
    until(relay, "ended", OTHER)


def test_no_token_reaches_the_log(world, app, relay, caplog):
    caplog.set_level(logging.DEBUG)
    world.see()
    put(app)
    world.turn()
    until(relay, "ended")
    assert not re.search(r"(ab){8}", caplog.text)


def refused(world, **changes):
    world.fire("api_request_error", **{**dict(session_id="c1", turn_id="t1", platform="desktop", retryable=False, reason="format_error",
                                              retry_count=0, max_retries=3, error={"type": "X", "message": "raw words"}), **changes})


def test_a_run_the_host_breaks_off_without_a_word_is_over(world, app, relay, monkeypatch):
    """Hermes calls no on_session_end when the model refuses a request for good."""
    monkeypatch.setattr(cards, "REFUSED", 0.1)
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t1")
    put(app)
    refused(world)
    until(relay, "ended")
    settle()
    assert world.kinds() == ["turn_error"]
    assert "raw words" not in json.dumps([r["json"] for r in relay.requests])


@pytest.mark.parametrize("sign", ["pre_api_request", "post_llm_call", "pre_tool_call"])
def test_a_run_that_goes_on_after_a_refusal_is_not_over(world, app, relay, monkeypatch, sign):
    monkeypatch.setattr(cards, "REFUSED", 0.3)
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t1")
    put(app)
    refused(world)
    world.fire(sign, session_id="c1", platform="desktop", turn_id="t1", tool_name="terminal", assistant_response="x")
    settle(0.8)
    assert "ended" not in states(relay) and world.kinds() == []


def test_a_refusal_that_ends_the_usual_way_is_told_once(world, app, relay, monkeypatch):
    monkeypatch.setattr(cards, "REFUSED", 0.2)
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t1")
    put(app)
    refused(world)
    world.fire("on_session_end", session_id="c1", platform="desktop", turn_id="t1", failed=True, turn_exit_reason="all_retries_exhausted")
    settle(0.8)
    assert world.kinds() == ["turn_error"] and states(relay)[-1] == "ended"


@pytest.mark.parametrize("changes, waits", [(dict(), "REFUSED"), (dict(retryable=True), "RETRIES"), (dict(retryable=True, retry_count=2), "REFUSED"),
                                            (dict(reason="context_overflow"), "RETRIES"),
                                            (dict(reason="overloaded", retryable=True, retry_count=2), "PARKED")])
def test_a_host_that_tries_again_gets_its_time(world, app, relay, monkeypatch, changes, waits):
    monkeypatch.setattr(cards, "REFUSED", 0.1)
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t1")
    put(app)
    refused(world, **changes)
    settle(0.8)
    assert (states(relay)[-1] == "ended") == (waits == "REFUSED")


def test_a_refusal_is_said_in_words_for_a_person():
    from hermeneus_alerts_addon import failures
    assert failures.refused("billing") == "The account at the model's provider has run out of credit."
    for reason in [*failures.REFUSALS, "format_error", "unknown", None, "Error code: 400 - {}"]:
        words = failures.refused(reason)
        assert words.endswith(".") and not re.search(r"[_{}\u2013\u2014]", words) and (not reason or reason not in words)


def ends(relay, token=TOKEN):
    return [t["state"] for t in told(relay, token)].count("ended")


def test_an_end_is_told_once_even_if_the_file_cannot_be_written(world, app, relay, monkeypatch):
    world.see()
    put(app)
    settle()
    monkeypatch.setattr(cards, "_change", lambda edit: (_ for _ in ()).throw(OSError("full")))
    late, real = [0.0], cards.clock
    monkeypatch.setattr(cards, "clock", lambda: real() + late[0])
    world.turn()
    until(relay, "ended")
    for _ in range(3):
        late[0] += 16
        cards.feeder.look()
        settle()
    assert ends(relay) == 1


def test_each_of_two_phones_hears_of_a_request(world, app, relay):
    world.see()
    put(app)
    put(app, card_token=OTHER)
    settle()
    world.ask()
    until(relay, "question")
    until(relay, "question", OTHER)


def test_a_phone_that_cannot_be_told_does_not_cost_the_other_its_end(world, app, relay, monkeypatch):
    world.see()
    put(app)
    put(app, card_token=OTHER)
    settle()
    real = cards.post
    monkeypatch.setattr(cards, "post", lambda token, *rest: 503 if token == TOKEN else real(token, *rest))
    world.turn()
    until(relay, "ended", OTHER)
    settle()
    assert ends(relay, OTHER) == 1


def test_a_server_that_has_used_up_its_day_stops_updating_and_still_ends_its_card(world, app, relay, monkeypatch):
    monkeypatch.setattr(cards, "BEAT", 0.05)
    world.see()
    put(app)
    relay.answers[:] = [409]
    settle()
    count = len(told(relay))
    for _ in range(5):
        world.fire("pre_tool_call", tool_name="terminal", session_id="c1")
    world.ask()
    settle()
    assert len(told(relay)) == count
    world.turn()
    until(relay, "ended")
    assert ends(relay) == 1


def kept():
    """What is really in the file."""
    return cards._path().read_text() if cards._path().exists() else ""


def test_no_row_outlives_twelve_hours_in_the_file(world, app, relay, monkeypatch):
    """With a pretend clock: nothing new comes, and nobody asks for the file."""
    now = [1_800_000_000.0]
    monkeypatch.setattr(cards, "wall", lambda: now[0])
    monkeypatch.setattr(cards, "SWEEP", 0.02)
    monkeypatch.setattr(cards, "UNCLAIMED", 10**9)         # as if somebody fed it all the time
    put(app)
    now[0] += 11 * 3600
    settle()
    assert TOKEN in kept()
    now[0] += 3600 - cards.EARLY / 2
    settle()
    assert TOKEN not in kept() and "c1" not in kept()
    put(app, card_token=OTHER)                      # and the watch starts anew for the next one
    now[0] += 12 * 3600
    settle()
    assert OTHER not in kept()


def test_old_rows_go_when_hermes_starts_again(host, relay, monkeypatch):
    now = [1_800_000_000.0]
    monkeypatch.setattr(cards, "wall", lambda: now[0])
    cards.remember(TOKEN, {**card(), "at": now[0]})
    cards.reset()                                   # killed: nothing of this process is left
    now[0] += 13 * 3600
    assert TOKEN in kept()
    World(host, relay)
    settle()
    assert TOKEN not in kept()
    cards._path().unlink()
    World(host, relay)
    settle()
    assert not cards._path().exists()


def test_a_chat_that_is_shortened_first_gets_its_time(world, app, relay, monkeypatch):
    monkeypatch.setattr(cards, "REFUSED", 0.2)
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t1")
    put(app)
    refused(world)
    world.fire("pre_auxiliary_call", session_id="c1", turn_id="t1", aux_task="compression")
    settle(0.8)
    assert "ended" not in states(relay) and world.kinds() == []


def test_a_helper_call_of_another_kind_is_no_sign_of_life(world, app, relay, monkeypatch):
    monkeypatch.setattr(cards, "REFUSED", 0.2)
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t1")
    put(app)
    refused(world)
    world.fire("pre_auxiliary_call", session_id="c1", turn_id="t1", aux_task="title_generation")
    until(relay, "ended")


def test_a_large_body_is_refused(app):
    assert app.post("/cards", content=(b" " * 1024 for _ in range(100)), headers=JSON).status_code == 413
    assert app.post("/cards", content=b" " * 20_000, headers=JSON).status_code == 413


def over(world, chat, turn):
    world.fire("on_session_end", session_id=chat, platform="desktop", turn_id=turn, completed=True, failed=False,
               interrupted=False, turn_exit_reason="text_response")


def test_a_card_for_the_next_run_is_not_ended_by_the_one_before(world, app, relay, monkeypatch):
    """The person writes again at once: the card is there before the host has said that the run began."""
    monkeypatch.setattr(cards, "NEXT", 0.6)
    world.see()
    put(app)
    world.turn()
    until(relay, "ended")
    put(app, card_token=OTHER)
    settle(0.3)
    assert ends(relay, OTHER) == 0
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t9")
    settle(1)
    assert ends(relay, OTHER) == 0
    over(world, "c1", "t9")
    until(relay, "ended", OTHER)


def test_nor_if_the_id_of_the_chat_moved_during_the_run_before(world, app, relay, monkeypatch):
    monkeypatch.setattr(cards, "NEXT", 0.3)
    monkeypatch.setattr(cards, "LINGER", 5)
    world.fire("pre_llm_call", session_id="c1", platform="desktop", turn_id="t1")
    put(app)
    settle()
    over(world, "c2", "t1")
    until(relay, "ended")
    put(app, card_token=OTHER, session_id="c2")
    world.fire("pre_llm_call", session_id="c2", platform="desktop", turn_id="t2")
    settle(0.8)
    assert ends(relay, OTHER) == 0


def test_a_card_that_comes_after_the_end_is_still_taken_off(world, app, relay, monkeypatch):
    monkeypatch.setattr(cards, "NEXT", 0.3)
    world.see()
    world.turn()
    settle(0.1)
    put(app)
    until(relay, "ended")


@pytest.fixture
def paced(monkeypatch):
    """The real waits on a pretend clock. `calls` is what the sender was asked, `answer[0]` what it says."""
    monkeypatch.setattr(cards, "GAP", 1.1)
    monkeypatch.setattr(cards, "END_DELAYS", (2, 6, 15, 60))
    now, calls, answer = [1000.0], [], [200]

    def post(token, card, state, steps):
        calls.append((state, now[0]))
        return answer[0]

    def let(seconds):
        for _ in range(seconds):
            now[0] += 1
            cards.feeder.look()
            time.sleep(0.005)

    monkeypatch.setattr(cards, "clock", lambda: now[0])
    monkeypatch.setattr(cards, "post", post)
    return calls, answer, let


@pytest.mark.parametrize("waiting", ["approval", "question"])
def test_a_brake_after_an_answer_is_not_asked_again_and_again(world, app, paced, waiting):
    calls, answer, let = paced
    world.see()
    put(app)
    cards.feeder.stands("c1", waiting)
    let(5)
    assert calls[-1][0] == waiting
    asked = len(calls)
    answer[0] = 429
    cards.feeder.stepped("c1")
    let(600)
    assert {state for state, _ in calls[asked:]} == {"going"}
    assert 5 <= len(calls) - asked <= 8             # at once, after 2, 6, 15 and 60 seconds, then every 200


def test_the_card_says_running_soon_after_the_brake_is_gone(world, app, paced):
    calls, answer, let = paced
    world.see()
    put(app)
    cards.feeder.stands("c1", "approval")
    let(5)
    answer[0] = 429
    cards.feeder.stepped("c1")
    let(5)
    answer[0], asked = 200, len(calls)
    let(10)
    assert [state for state, _ in calls[asked:]] == ["going"]


def test_a_used_up_card_lets_the_thread_rest(world, app, relay, monkeypatch):
    world.see()
    put(app)
    relay.answers[:] = [409]
    cards.feeder.stands("c1", "approval")
    settle()
    assert relay.answers == []
    reads, real = [], cards.of_chat
    monkeypatch.setattr(cards, "of_chat", lambda names: reads.append(1) or real(names))
    settle(1)
    assert len(reads) <= 2


def test_the_beat_outlives_one_lost_update_and_is_seldom():
    """Apple names no number for its hourly budget, so as few as the card can live with."""
    assert 3600 / cards.BEAT <= 15
    assert 2 * cards.BEAT + 60 <= cards.LIFE


def test_new_steps_wait_for_the_next_beat(world, app, paced):
    calls, answer, let = paced
    world.see()
    put(app)
    let(3)
    asked = len(calls)
    for _ in range(20):
        cards.feeder.stepped("c1")
        let(10)
    assert len(calls) == asked
    let(60)
    assert len(calls) == asked + 1


def test_an_answer_is_told_at_once_even_just_after_a_beat(world, app, paced):
    calls, answer, let = paced
    world.see()
    put(app)
    let(242)
    cards.feeder.stands("c1", "approval")
    let(3)
    asked = len(calls)
    cards.feeder.stepped("c1")
    let(3)
    assert [state for state, _ in calls[asked:]] == ["going"]


def test_a_sender_that_asks_to_slow_down_is_left_alone_until_the_next_beat(world, app, paced):
    calls, answer, let = paced
    world.see()
    put(app)
    let(3)
    asked = len(calls)
    answer[0] = 429
    let(cards.BEAT + 200)
    assert len(calls) == asked + 1
    cards.feeder.stands("c1", "approval")           # what waits for the person does not wait
    let(3)
    assert calls[-1][0] == "approval"


class Life:
    """Hours in seconds: both clocks are pretend, and `sent` holds what the sender was asked and when."""

    def __init__(self, monkeypatch):
        self.now, self.awake = 1_800_000_000.0, 1000.0       # the second stands still while the machine sleeps
        self.sent, self.answer, self.takes = [], 200, 0
        monkeypatch.setattr(cards, "GAP", 1.1)
        monkeypatch.setattr(cards, "END_DELAYS", (2, 6, 15, 60))
        monkeypatch.setattr(cards, "wall", lambda: self.now)
        monkeypatch.setattr(cards, "clock", lambda: self.awake)
        monkeypatch.setattr(cards, "post", self.post)
        monkeypatch.setattr(cards, "SWEEP", 0.01)

    def post(self, token, card, state, steps):
        self.sent.append((token, state, self.now))
        time.sleep(self.takes)
        return self.answer

    def go(self, seconds, step=10):
        for _ in range(int(seconds / step)):
            self.now += step
            self.awake += step
            cards.feeder.look()
            time.sleep(0.03)

    def ends(self, token=TOKEN):
        return [at for t, state, at in self.sent if t == token and state == "ended"]


@pytest.fixture
def life(monkeypatch):
    return Life(monkeypatch)


def row(token=TOKEN):
    return json.loads(kept() or "{}").get(token)


def killed():
    """kill -9: no end is sent and the file stays."""
    left = kept()
    cards.reset()
    if left:
        cards._path().write_text(left)


def test_the_card_of_a_killed_process_is_ended_by_the_next_one(host, relay, app, life):
    World(host, relay).see()
    put(app)
    life.go(500)
    last = max(at for _, state, at in life.sent if state == "going")
    killed()
    life.sent.clear()
    World(host, relay)
    life.go(590 - (life.now - last))
    assert len(life.ends()) == 1
    assert row() is None


def test_a_card_nobody_ever_fed_is_ended_too_but_gets_time_for_its_run_to_begin(world, app, life):
    put(app)
    began = life.now
    life.go(280)
    assert life.ends() == [] and row()
    life.go(120)
    assert len(life.ends()) == 1 and life.ends()[0] - began < 400
    assert row() is None


@pytest.mark.parametrize("case", ["going", "approval", "question", "used up", "brake", "away"])
def test_a_run_that_lives_is_never_swept(world, app, life, case):
    world.see()
    put(app)
    life.go(20)
    life.answer = {"used up": 409, "brake": 429, "away": None}.get(case, 200)
    if case in ("approval", "question"):
        cards.feeder.stands("c1", case)
    for _ in range(6 if case in ("approval", "question") else 2):
        life.go(600, 20)
        if case not in ("approval", "question"):
            cards.feeder.stepped("c1")
    assert life.ends() == []
    assert row() and life.now - row()["fed"] <= 100


def test_a_laptop_that_slept_does_not_end_its_living_run(world, app, life):
    world.see()
    put(app)
    life.go(100)
    for _ in range(8):
        life.now += 3600                            # nothing of this process ran in between
        time.sleep(0.05)
        life.go(120)
    assert life.ends() == [] and row()


def test_two_processes_end_a_card_once(world, app, life):
    others = [cards.Sweeper() for _ in range(3)]
    put(app)
    for other in others:
        other.watch()
    life.go(290)
    life.takes = 0.1                                # long enough for the others to look meanwhile
    life.go(10)
    settle(1)
    for other in others:
        other.stop()
    assert len(life.ends()) == 1


def test_a_row_of_the_version_before_is_ended_or_fed_like_any_other(host, relay, life):
    old = {"environment": "sandbox", "session_id": "c1", "steps": 2, "state": "going", "started_at": 1, "at": life.now}
    cards._change(lambda held: held.update({TOKEN: dict(old), OTHER: {**old, "session_id": "c2"}}))
    World(host, relay).see()
    life.go(400)
    assert life.ends() == [] and row()["fed"]
    assert len(life.ends(OTHER)) == 1 and row(OTHER) is None


def test_an_end_that_does_not_get_through_is_tried_again_but_not_for_ever(world, app, life):
    put(app)
    life.answer = None
    life.go(350)
    tries = len(life.ends())
    assert tries >= 2
    life.answer = 200
    life.go(60)
    assert row() is None and len(life.ends()) == tries + 1
    put(app, card_token=OTHER)
    life.answer = None
    life.go(1500)
    assert row(OTHER) is None


def test_a_full_disk_ends_no_card(world, app, life, monkeypatch):
    world.see()
    put(app)
    life.go(20)
    monkeypatch.setattr(cards.tempfile, "mkstemp", lambda **_: (_ for _ in ()).throw(OSError("full")))
    before = len(life.sent)
    life.go(900)
    assert life.ends() == [] and len(life.sent) - before <= 5


def no_address_on_our_own_threads(monkeypatch):
    """A Hermes with many profiles answers only on a thread that belongs to one of them. Ours do not."""
    real = settings.address
    monkeypatch.setattr(settings, "address", lambda: "" if threading.current_thread().name.startswith("hermeneus-alerts") else real())


def test_a_card_ends_though_our_thread_cannot_read_the_address(world, app, relay, monkeypatch):
    no_address_on_our_own_threads(monkeypatch)
    world.see()
    assert put(app).status_code == 200
    world.approve()
    until(relay, "approval")
    world.turn()
    until(relay, "ended")


def test_a_dead_runs_card_ends_though_our_thread_cannot_read_the_address(host, relay, monkeypatch):
    World(host, relay)
    no_address_on_our_own_threads(monkeypatch)
    monkeypatch.setattr(cards, "SETTLE", 0)
    monkeypatch.setattr(cards, "SWEEP", 0.02)
    cards.remember(TOKEN, {"session_id": "c1", "environment": "sandbox", "state": "going", "started_at": 1, "at": time.time() - 1000})
    until(relay, "ended")


def test_an_address_taken_away_is_not_remembered_after_a_reload(world, app, relay):
    world.see()
    put(app)
    cards.reset()
    assert cards._known == ""
