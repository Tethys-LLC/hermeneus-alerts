"""One queue and one thread per profile. Retries are rescheduled, never slept on."""
import atexit
import http.client
import itertools
import logging
import threading
import time
import urllib.error
import urllib.request
import weakref

log = logging.getLogger("hermeneus_alerts")

CAPACITY = 256
TIMEOUT = 10.0
ERROR_DELAYS = (2, 6, 15)
BUSY_DELAYS = (10, 25, 30)
DRAIN = 10.0

_senders = weakref.WeakSet()
_order = itertools.count()


class StayPut(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _post(url, headers, body):
    """The HTTP status. Raises OSError or HTTPException when there is no answer."""
    handlers = [StayPut]
    if url.lower().startswith("http:"):
        handlers.append(urllib.request.ProxyHandler({}))     # loopback: the key stays here
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(*handlers).open(request, timeout=TIMEOUT) as response:
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code


def _attempt(url, headers, body):
    """_post with a limit on the whole attempt: a socket timeout only limits each read."""
    result = []

    def run():
        try:
            result.append((_post(url, headers, body), None))
        except BaseException as error:
            result.append((None, error))

    thread = threading.Thread(target=run, daemon=True, name="hermeneus-alerts-post")
    try:
        thread.start()
    except RuntimeError:          # the interpreter is exiting
        run()
    else:
        thread.join(TIMEOUT)
    if not result:
        raise TimeoutError
    status, error = result[0]
    if error:
        raise error
    return status


class Job:
    """`prepare` returns (url, headers, body), or None to drop the alert."""

    def __init__(self, kind, prepare):
        self.kind, self.prepare = kind, prepare
        self.urgent = kind in ("approval", "clarify")
        self.request = None
        self.due = 0.0
        self.errors = self.busy = 0
        self.order = next(_order)


class Sender:
    def __init__(self):
        self._ready = threading.Condition()
        self._pending = []
        self._working = False
        self._closed = self._gave_up = False
        self._thread = None
        _senders.add(self)

    def submit(self, job):
        with self._ready:
            if self._closed:
                return False
            if len(self._pending) + self._working >= CAPACITY:
                log.warning("alert queue is full; dropped a %s alert", job.kind)
                return False
            self._pending.append(job)
            if not (self._thread and self._thread.is_alive()):
                self._thread = threading.Thread(target=self._run, daemon=True, name="hermeneus-alerts")
                self._thread.start()
            self._ready.notify_all()
        return True

    def _next(self):
        """The due job to do now, urgent first; None once closed and empty."""
        with self._ready:
            while True:
                now = time.monotonic()
                due = [job for job in self._pending if job.due <= now]
                if due:
                    job = min(due, key=lambda j: (not j.urgent, j.order))
                    self._pending.remove(job)
                    self._working = True
                    return job
                if self._closed and not self._pending:
                    return None
                soonest = min((job.due for job in self._pending), default=None)
                self._ready.wait(None if soonest is None else max(soonest - now, 0))

    def _run(self):
        while (job := self._next()) is not None:
            again = False
            try:
                again = self._deliver(job)
            except BaseException as error:
                log.warning("alert dropped: %s", type(error).__name__)
            with self._ready:
                self._working = False
                if again and not self._gave_up:
                    self._pending.append(job)
                self._ready.notify_all()

    def _deliver(self, job):
        """One attempt. True when the job is to be tried again."""
        job.request = job.request or job.prepare()
        if job.request is None:
            return False
        try:
            status = _attempt(*job.request)
        except (OSError, http.client.HTTPException) as error:
            status, problem = None, type(error).__name__
        if status is not None and 200 <= status < 300:
            log.debug("%s alert accepted: %s", job.kind, status)
            return False
        if (status is None or status >= 500) and job.errors < len(ERROR_DELAYS):
            delay = ERROR_DELAYS[job.errors]
            job.errors += 1
        elif status == 429 and job.urgent and job.busy < len(BUSY_DELAYS):
            delay = BUSY_DELAYS[job.busy]
            job.busy += 1
        else:
            log.warning("%s alert not sent: %s", job.kind, status or problem)
            return False
        job.due = time.monotonic() + delay
        return True

    def drain(self, deadline):
        """Wait until nothing is queued or the monotonic deadline passes."""
        with self._ready:
            while (self._pending or self._working) and (left := deadline - time.monotonic()) > 0:
                self._ready.wait(left)

    def stop_accepting(self):
        with self._ready:
            self._closed = True
            self._ready.notify_all()

    def discard(self):
        with self._ready:
            self._gave_up = True
            self._pending.clear()
            self._ready.notify_all()


def close_all(senders=None, timeout=DRAIN):
    """Close senders under one shared time limit. Safe to call again."""
    senders = list(_senders) if senders is None else senders
    deadline = time.monotonic() + timeout
    for sender in senders:
        sender.stop_accepting()
    for sender in senders:
        sender.drain(deadline)
        sender.discard()


def _at_exit():
    deadline = time.monotonic() + DRAIN
    for sender in list(_senders):
        sender.drain(deadline)


atexit.register(_at_exit)
