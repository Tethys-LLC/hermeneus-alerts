import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from hermeneus_alerts_addon import sender

PLUGIN = str(Path(__file__).resolve().parents[1])


def job(url, kind="reply", body=b'{"n":1}', path="/notify"):
    return sender.Job(kind, lambda: (url + path, {"Content-Type": "application/json"}, body))


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(sender, "ERROR_DELAYS", (0.02, 0.06, 0.15))
    monkeypatch.setattr(sender, "BUSY_DELAYS", (0.05, 0.1, 0.12))


def drained(queue, seconds=60):
    queue.drain(time.monotonic() + seconds)
    assert not queue._pending and not queue._working


def test_the_real_limits_match_the_spec():  # A71 A72 A73 A77
    assert (sender.CAPACITY, sender.TIMEOUT, sender.ERROR_DELAYS, sender.BUSY_DELAYS, sender.DRAIN) == (
        256, 10.0, (2, 6, 15), (10, 25, 30), 10.0)


def test_alerts_go_out_on_one_background_thread_and_never_block_the_caller(relay):  # A71
    relay.release.clear()
    queue = sender.Sender()
    start = time.monotonic()
    for _ in range(3):
        queue.submit(job(relay.url))
    assert time.monotonic() - start < 5       # the relay holds each request for 20 s
    assert queue._thread is not threading.current_thread() and queue._thread.daemon
    relay.release.set()
    relay.wait(3)


def test_a_full_queue_drops_the_new_alert_with_a_warning(relay, caplog):  # A71
    relay.release.clear()
    queue = sender.Sender()
    taken = [queue.submit(job(relay.url)) for _ in range(300)]
    assert taken.count(True) == 256 and taken[:256] == [True] * 256
    assert "queue is full" in caplog.text
    queue.discard()


@pytest.mark.parametrize("answers, requests", [([500, 503, 502, 500, 500], 4), ([500, 200], 2),
                                               ([200], 1), ([201], 1), ([204], 1)])
def test_server_errors_are_retried_three_times_and_any_2xx_is_success(quick, relay, answers, requests):  # A72
    relay.answers = list(answers)
    queue = sender.Sender()
    queue.submit(job(relay.url))
    drained(queue)
    assert len(relay.requests) == requests


def test_retries_wait_the_listed_times(quick, relay):  # A72
    relay.answers = [500, 500, 500, 500]
    queue = sender.Sender()
    queue.submit(job(relay.url))
    seen = relay.wait(4)
    gaps = [b["at"] - a["at"] for a, b in zip(seen, seen[1:])]
    assert all(gap >= delay * 0.9 for gap, delay in zip(gaps, (0.02, 0.06, 0.15)))


def test_a_network_error_is_retried(quick):  # A72
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    tries = []
    queue = sender.Sender()
    item = job(f"http://127.0.0.1:{port}")
    queue.submit(item)
    drained(queue)
    assert item.errors == 3


def test_a_slow_sender_times_out_each_attempt(quick, relay, monkeypatch):  # A72
    monkeypatch.setattr(sender, "TIMEOUT", 0.2)
    relay.delay = 1.0
    queue = sender.Sender()
    item = job(relay.url)
    start = time.monotonic()
    queue.submit(item)
    drained(queue)
    assert item.errors == 3
    assert time.monotonic() - start >= 4 * 0.2


def test_a_dripping_answer_cannot_outlast_the_time_limit(monkeypatch):  # A72
    monkeypatch.setattr(sender, "TIMEOUT", 0.3)
    listener = socket.create_server(("127.0.0.1", 0))
    stop = threading.Event()

    def drip():
        conn, _ = listener.accept()
        conn.recv(4096)
        try:
            for byte in b"HTTP/1.1 200 OK\r\n" * 40:
                if stop.wait(0.1):
                    break
                conn.send(bytes([byte]))
        finally:
            conn.close()

    thread = threading.Thread(target=drip, daemon=True)
    thread.start()
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        sender._attempt(f"http://127.0.0.1:{listener.getsockname()[1]}/notify", {}, b"{}")
    assert time.monotonic() - start < 10     # the drip itself lasts over a minute
    stop.set()
    thread.join(5)
    listener.close()


@pytest.mark.parametrize("kind", ["approval", "clarify"])
def test_too_many_is_retried_for_alerts_that_block_the_run(quick, relay, kind):  # A73
    relay.answers = [429, 429, 429, 429, 429]
    queue = sender.Sender()
    queue.submit(job(relay.url, kind))
    drained(queue)
    assert len(relay.requests) == 4
    assert sum((10, 25, 30)) > 60


@pytest.mark.parametrize("kind", ["reply", "turn_error"])
def test_too_many_is_final_for_other_alerts(quick, relay, kind):  # A73
    relay.answers = [429]
    queue = sender.Sender()
    queue.submit(job(relay.url, kind))
    drained(queue)
    assert len(relay.requests) == 1


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308, 400, 401, 403, 404, 413])
def test_other_answers_are_final_and_redirects_are_not_followed(quick, relay, status):  # A74
    other = type(relay)()
    try:
        relay.answers, relay.location = [status], other.url + "/elsewhere"
        queue = sender.Sender()
        queue.submit(job(relay.url))
        drained(queue)
        assert len(relay.requests) == 1 and other.requests == []
    finally:
        other.close()


def test_waiting_retries_never_hold_back_an_approval(relay, monkeypatch):  # A75
    monkeypatch.setattr(sender, "ERROR_DELAYS", (120, 120, 120))
    relay.answers = [500, 500, 500]
    queue = sender.Sender()
    for _ in range(3):
        queue.submit(job(relay.url, "reply"))
    relay.wait(3)
    queue.submit(job(relay.url, "approval", b'{"n":2}'))
    relay.wait(4)                  # long before any retry is due
    assert relay.requests[3]["json"] == {"n": 2}
    queue.discard()


def test_urgent_alerts_jump_the_queue(relay):  # A75
    relay.release.clear()
    queue = sender.Sender()
    queue.submit(job(relay.url, "reply", b'{"n":0}'))
    relay.wait(1)
    for n, kind in enumerate(["reply", "turn_error", "approval", "clarify"], 1):
        queue.submit(job(relay.url, kind, b'{"n":%d}' % n))
    relay.release.set()
    assert [r["json"]["n"] for r in relay.wait(5)] == [0, 3, 4, 1, 2]


def test_closing_lets_the_queue_drain_and_can_be_repeated(relay):  # A77
    relay.delay = 0.02
    queue = sender.Sender()
    for _ in range(5):
        queue.submit(job(relay.url))
    sender.close_all([queue])
    sender.close_all([queue])
    assert len(relay.requests) == 5 and not queue.submit(job(relay.url))
    queue._thread.join(2)
    assert not queue._thread.is_alive()


def test_closing_a_full_queue_against_a_stuck_sender_returns_in_time(relay, monkeypatch):  # A78 A77
    relay.release.clear()
    one, two = sender.Sender(), sender.Sender()
    for queue in (one, two):
        for _ in range(256):
            queue.submit(job(relay.url))
    start = time.monotonic()
    sender.close_all([one, two], timeout=4)
    assert 3.9 < time.monotonic() - start < 7.5, "the limit is shared, not per sender"
    assert not one._pending and not two._pending


def test_a_failing_preparation_drops_only_that_alert(relay, caplog):  # A34 A82
    def broken():
        raise ValueError("secret words")
    queue = sender.Sender()
    queue.submit(sender.Job("reply", broken))
    queue.submit(job(relay.url))
    relay.wait(1)
    assert "ValueError" in caplog.text and "secret words" not in caplog.text


EXIT = """
import sys, time
sys.path.insert(0, sys.argv[1])
from hermeneus_alerts_addon import sender
sender.ERROR_DELAYS = (0.1, 0.1, 0.1)
queue = sender.Sender()
for _ in range(int(sys.argv[3])):
    queue.submit(sender.Job("reply", lambda: (sys.argv[2], {}, b'{}')))
"""


def run_exit(url, count):
    start = time.monotonic()
    done = subprocess.run([sys.executable, "-B", "-c", EXIT, PLUGIN, url, str(count)],
                          timeout=40, capture_output=True, text=True, env=dict(os.environ))
    assert done.returncode == 0, done.stderr
    return time.monotonic() - start


def test_a_normal_exit_first_sends_what_is_queued(relay):  # A127
    relay.delay, relay.answers = 0.05, [500]
    run_exit(relay.url + "/notify", 5)
    assert len(relay.requests) == 6


def test_a_normal_exit_waits_no_longer_than_ten_seconds(relay):  # A127
    relay.release.clear()
    assert 9 < run_exit(relay.url + "/notify", 3) < 19


def test_queued_alerts_are_not_written_to_disk(relay, tmp_path):  # A76
    relay.release.clear()
    before = sorted(tmp_path.rglob("*"))
    queue = sender.Sender()
    queue.submit(job(relay.url, body=b'{"n":"do-not-store"}'))
    relay.wait(1)
    assert sorted(tmp_path.rglob("*")) == before
    queue.discard()
