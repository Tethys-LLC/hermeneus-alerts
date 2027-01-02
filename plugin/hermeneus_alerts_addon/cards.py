"""The phone's Live Activity for a run: which phone shows which chat, and what it is told.

The app registers the card it just put up (web/cards.py) in a file that every Hermes process of this home reads. The
process that runs the turn tells the sender how it stands. What leaves this machine is a state, two times and a number:
never a word of the chat, its title, its id, the bot's name or this server's address.

Nothing here may keep a card alive that nobody feeds: each update is good for LIFE seconds only, after which the phone
draws nothing. And a process that dies takes its cards with it: the one that runs a turn marks its rows in the file while
it lives, and any other process of this home ends a card whose row nobody marks any more.
"""
import atexit
import contextlib
import json
import logging
import os
import tempfile
import threading
import time

from . import VERSION, keys, sender, settings

log = logging.getLogger("hermeneus_alerts")

LIFE = 600                 # seconds one update is good for; the sender tells Apple the same
# A card is told again this often, with the steps so far. Only an urgent update shows on a locked phone, and Apple allows
# a number of those an hour that it does not name. So: as seldom as a card can live with if one of them gets lost.
BEAT = 240
LINGER = 60                # a card may be registered just as its run ends
GAP = 1.1                  # Apple orders updates by whole seconds
NEXT = 10                  # a card that comes after the end may be for the next run, which the host has not yet begun
POLL = 2                   # another process may have taken a card's registration
# A run that reports nothing at all for this long is taken for over: one long step, or the hour a question may stand open.
# The thread a hook runs on says nothing about the turn: Hermes calls hooks on short-lived threads of their own.
QUIET = {"going": 45 * 60, "approval": 75 * 60, "question": 75 * 60}
# A model that refuses a request for good ends the turn with no further hook. So the turn is over if nothing follows a
# refusal: soon after the last try, or after the longest wait the host allows itself before another one.
REFUSED = 20
PARKED = 150               # a model that is only away for now: the host waits up to two minutes before it starts over
RETRIES = 630
FORGET = 12 * 3600         # iOS ends any card after twelve hours at most
EARLY = 600                # a row goes this much before that, so that none is ever older
SWEEP = 30                 # how often the file is looked at while it holds a row
FEED = 60                  # a living run marks its rows this often, whatever the sender says
UNFED = 180                # a row not marked for this long is of a process that died: three marks are missing
UNCLAIMED = 300            # but each has this long from its registration: a run may take a while to begin
GAP_ASLEEP = 60            # longer between two looks means that this machine slept
SETTLE = 45                # after that, and after a start, the living have this long to mark their rows first
SWEEP_TRIES, SWEEP_AGAIN = 5, 30
MOST = 8
END_DELAYS = (2, 6, 15, 60)
STATES = ("going", "approval", "question", "ended")
wall = time.time
clock = time.monotonic


# the file

def _path():
    return keys.folder() / "cards.json"


def _raw():
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _read():
    """token -> card. A file that cannot be read counts as none."""
    found = _raw()
    found = found if isinstance(found, dict) else {}
    return {token: card for token, card in found.items()
            if isinstance(card, dict) and isinstance(card.get("at"), (int, float)) and -60 <= wall() - card["at"] < FORGET - EARLY}


def _change(edit):
    """Edits the file under the key folder's lock, so that two processes never lose each other's change."""
    folder = keys.folder()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with keys._locked(folder):
        held = _read()
        edit(held)
        if _raw() == held:          # old rows count as a change, or they would stay
            return
        fd, temporary = tempfile.mkstemp(dir=folder, prefix=".new-")      # 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(held, handle)
            os.replace(temporary, _path())
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)


def remember(token, card):
    def edit(held):
        held[token] = card
        for old in sorted(held, key=lambda t: held[t]["at"])[:max(len(held) - MOST, 0)]:
            del held[old]
    _change(edit)
    sweeper.watch()


def forget(token):
    if token in _read():
        _change(lambda held: held.pop(token, None))


def of_chat(names):
    return {token: card for token, card in _read().items() if card.get("session_id") in names}


def _number(card, name):
    return card[name] if isinstance(card.get(name), (int, float)) else 0


def feed(tokens):
    """The run of these cards lives. A time and no process id: two containers may share one home."""
    def edit(held):
        for token in tokens & held.keys():
            held[token]["fed"] = wall()
            held[token].pop("tries", None)
            held[token].pop("next", None)
    _change(edit)
    sweeper.watch()


class Sweeper:
    """One thread for as long as there is a row. Ends the cards of processes that died, and takes old rows out."""

    def __init__(self):
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self._looked = self._awake_since = None

    def watch(self):
        with self._lock:
            if self._stop.is_set() or self._thread or not _path().exists():
                return
            _address()
            self._thread = threading.Thread(target=self._work, daemon=True, name="hermeneus-alerts-sweep")
            self._thread.start()

    def _work(self):
        while not self._stop.is_set():
            with contextlib.suppress(Exception):       # a full disk or a busy lock: next time
                for token, card in self._claim().items():
                    self._end(token, card)
                with self._lock:
                    if not _raw():
                        self._thread = None
                        return
            self._stop.wait(SWEEP)

    def _claim(self):
        """The cards to end now. Each is marked first, so that no other process ends it too, and none if the file cannot be written."""
        now, claimed = wall(), {}
        if self._looked is None or not 0 <= now - self._looked <= GAP_ASLEEP:
            self._awake_since = clock()         # stands still while the machine sleeps
        self._looked = now
        settled = clock() - self._awake_since >= SETTLE

        def edit(held):
            for token, card in list(held.items()) if settled else ():
                if now < max(card["at"] + UNCLAIMED, _number(card, "fed") + UNFED, _number(card, "next")):
                    continue
                tries = _number(card, "tries")
                if tries >= SWEEP_TRIES:
                    del held[token]
                    continue
                card.update(tries=tries + 1, next=now + SWEEP_AGAIN)
                claimed[token] = dict(card)
        _change(edit)           # old rows go with it
        return claimed

    @staticmethod
    def _end(token, card):
        status = post(token, card, "ended", int(card.get("steps") or 0))
        if status is not None and (200 <= status < 300 or status in (400, 401, 403, 404, 409, 410)):
            # Not if the app has registered it anew meanwhile.
            _change(lambda held: held.pop(token) if token in held and held[token]["at"] == card["at"] else None)

    def stop(self):
        self._stop.set()


sweeper = Sweeper()


# the wire

def body(token, card, state, steps):
    return {"v": 1, "card_token": token, "environment": card["environment"], "state": state,
            "steps": min(int(steps), 9999), "started_at": int(card["started_at"])}


_known = ""          # the sender's address as last read where it could be read


def _address():
    """A Hermes with many profiles gives a setting of its environment only to a thread that works for one of them. The
    two threads here work for all, so what a hook, a route or the start could read counts for them too."""
    global _known
    _known = settings.address() or _known
    return _known


def post(token, card, state, steps):
    """One attempt. The sender's status, or None when there was no answer."""
    address = _address()
    if not address:
        return None
    install_key, _ = keys.load()
    headers = {"Authorization": "Bearer " + install_key, "Content-Type": "application/json",
               "User-Agent": "hermeneus-alerts-plugin/" + VERSION}
    raw = json.dumps(body(token, card, state, steps), separators=(",", ":")).encode("ascii")
    try:
        return sender._attempt(address.rstrip("/") + "/cards", headers, raw)
    except Exception as error:
        log.debug("card not told: %s", type(error).__name__)
        return None


class _Run:
    def __init__(self, chat, turn=""):
        self.turn = turn             # the chat's id may change while a turn runs; this does not
        self.names = {chat}          # the ids it has had
        self.heard = clock()
        self.state, self.steps = "going", 0
        self.told = {}               # token -> when it was last told
        self.said = {}               # token -> (state, steps) it last took, or was given up on
        self.tries, self.due = {}, {}            # token -> tries since the last answer, and when the next may come
        self.done = {}               # token -> when it was registered: not told again unless registered anew, even if the file cannot be written
        self.muted = {}              # token -> when it was registered: only its end is told, the sender's day is used up
        self.over = self.over_wall = None        # when it ended, on both clocks
        self.doubt = None            # (when to take it for over, what to call then)


class Feeder:
    """The runs of this process and one thread that tells their cards. The thread ends with the last run."""

    def __init__(self):
        self._ready = threading.Condition()
        self._runs = {}
        self._thread = None
        self._closed = False
        self._feed_at = 0.0

    # what the hooks say; each returns at once

    def _find(self, chat, turn):
        """(chat as registered, its run). Ready lock held."""
        for known, run in self._runs.items():
            if turn and run.turn == turn:
                break
        else:
            known, run = chat, self._runs.get(chat)
        if run:
            run.heard = clock()
            run.doubt = None
            run.names.add(chat)
        return known, run

    def began(self, chat, turn=""):
        _address()
        with self._ready:
            run = _Run(chat, turn)
            for known, old in list(self._runs.items()):      # what came before in this chat has no more say over its cards
                if known == chat or old.state == "ended" and chat in old.names:
                    run.names |= old.names
                    run.done.update(old.done)
                    del self._runs[known]
            self._runs[chat] = run
            self._wake()

    def look(self):
        """A card was registered or taken back."""
        with self._ready:
            self._ready.notify_all()

    def stepped(self, chat, turn=""):
        with self._ready:
            _, run = self._find(chat, turn)
            if run and run.state != "ended":
                run.steps += 1
                run.state = "going"
                self._wake()

    def stands(self, chat, state, turn=""):
        with self._ready:
            _, run = self._find(chat, turn)
            if run and run.state not in (state, "ended"):
                run.state = state
                self._wake()

    def goes_on(self, chat, turn=""):
        with self._ready:
            self._find(chat, turn)

    def shortens(self, chat, turn=""):
        """The host shortens the chat, perhaps for the model it turns to after a refusal. That takes as long as it takes."""
        with self._ready:
            doubted = [run.doubt for run in self._runs.values() if run.doubt and (turn and run.turn == turn or chat in run.names)]
            _, run = self._find(chat, turn)
            if doubted and run:
                run.doubt = clock() + RETRIES, doubted[0][1]

    def refused(self, chat, turn, wait, lost):
        """`lost` is called if nothing more is heard of this turn for `wait` seconds."""
        with self._ready:
            _, run = self._find(chat, turn)
            if run and run.state != "ended":
                run.doubt = clock() + wait, lost
                self._wake()

    def ended(self, chat, turn=""):
        with self._ready:
            chat, run = self._find(chat, turn)
            run = run or (_Run(chat) if chat and of_chat({chat}) else None)
            if run:
                self._runs[chat] = run
                self._over(run)
                self._wake()

    @staticmethod
    def _over(run):
        run.over, run.over_wall, run.doubt = clock(), wall(), None
        run.state, run.tries, run.due = "ended", {}, {}

    def _wake(self):
        if self._closed:
            return
        if not (self._thread and self._thread.is_alive()):
            self._thread = threading.Thread(target=self._work, daemon=True, name="hermeneus-alerts-cards")
            self._thread.start()
        self._ready.notify_all()

    # the thread

    def _unfed(self, now):
        """The cards of living runs whose mark is old, looked up every few seconds. By the wall clock, which goes on while a laptop sleeps."""
        if now < self._feed_at:
            return None
        self._feed_at = now + 5
        names = set().union(*(run.names for run in self._runs.values() if run.state != "ended"))
        return {token for token, card in of_chat(names).items() if not 0 <= wall() - _number(card, "fed") < FEED} if names else None

    def _next(self):
        """A set of cards to mark, or (chat, run, state, steps, token, card) to tell now, or None when no run is left."""
        with self._ready:
            while self._runs and not self._closed:
                now, soonest = clock(), None
                if (unfed := self._unfed(now)):
                    return unfed
                for chat, run in list(self._runs.items()):
                    if run.state != "ended" and now - run.heard >= QUIET[run.state]:
                        self._over(run)        # it broke off without a word
                    if run.doubt and run.state != "ended" and now >= run.doubt[0]:
                        lost = run.doubt[1]
                        self._over(run)
                        with contextlib.suppress(Exception):
                            lost()
                    held = {t: c for t, c in of_chat(run.names).items() if run.done.get(t) != c["at"]}
                    if run.state == "ended" and not held and now - run.over >= LINGER:
                        del self._runs[chat]
                        continue
                    if run.doubt:
                        soonest = min(soonest or run.doubt[0], run.doubt[0])
                    for token, card in held.items():
                        if run.state != "ended" and run.muted.get(token) == card["at"]:
                            continue
                        if token not in run.told and card.get("state") == run.state:
                            run.told[token], run.said[token] = now, (run.state, run.steps)      # told as it was registered
                        last, said, due = run.told.get(token), run.said.get(token), run.due.get(token, 0.0)
                        if last is None or run.state == "ended" or not said or said[0] != run.state:
                            at = max(due, (last or -GAP) + GAP)
                            if run.state == "ended" and card["at"] > run.over_wall:
                                at = max(at, now + card["at"] + NEXT - wall())
                        else:
                            at = max(due, last + BEAT)
                        if at <= now:
                            run.told[token] = now
                            return chat, run, run.state, run.steps, token, card
                        soonest = at if soonest is None else min(soonest, at)
                    if not held:       # the phone may register at any moment
                        soonest = min(soonest or now + POLL, now + POLL)
                if self._runs:
                    # Nothing wakes this when a turn breaks off, so it looks for itself.
                    self._ready.wait(5 if soonest is None else min(max(soonest - clock(), 0.01), 5))
            self._thread = None
            return None

    def _work(self):
        while (job := self._next()) is not None:
            if isinstance(job, set):
                with contextlib.suppress(Exception):       # a full disk: nobody can end them then either
                    feed(job)
                continue
            chat, run, state, steps, token, card = job
            try:
                status = post(token, card, state, max(steps, int(card.get("steps") or 0)))
                self._answered(run, token, card, state, steps, status)
            except BaseException as error:
                log.warning("card dropped: %s", type(error).__name__)
                with self._ready:
                    self._again(run, token, card, state, steps)

    @staticmethod
    def _again(run, token, card, state, steps):
        """Ready lock held. Nobody can be told for ever: the card draws nothing once its last update is LIFE seconds old."""
        tries = run.tries.get(token, 0)
        if tries < len(END_DELAYS):
            run.tries[token], run.due[token] = tries + 1, clock() + END_DELAYS[tries]
            return
        run.tries[token], run.said[token] = 0, (state, steps)
        if state == "ended":
            run.done[token] = card["at"]

    def _answered(self, run, token, card, state, steps, status):
        good = status is not None and 200 <= status < 300
        over = status in (400, 401, 403, 404, 410)          # the card is gone, or this sender cannot
        used_up = status == 409
        with self._ready:
            if over or (good or used_up) and state == "ended":
                run.done[token] = card["at"]
            elif good:
                run.tries[token], run.due[token], run.said[token] = 0, 0.0, (state, steps)
            elif used_up:
                run.muted[token] = card["at"]
            elif status == 429 and state == run.said.get(token, ("",))[0] == "going":
                pass                    # the card says so already: the next beat is soon enough
            else:
                self._again(run, token, card, state, steps)
            finished = run.done.get(token) == card["at"]
        if finished:
            forget(token)

    def close(self, timeout=5.0):
        """Hermes stops, or the add-on is taken out: what ran here is over for the phone."""
        with self._ready:
            runs, self._runs, self._closed = self._runs, {}, True
            self._ready.notify_all()
        deadline = clock() + timeout
        for run in runs.values():
            for token, card in of_chat(run.names).items():
                if clock() >= deadline:
                    return
                post(token, card, "ended", 0)
                forget(token)


feeder = Feeder()
atexit.register(lambda: feeder.close())


def reset(timeout=0):
    global feeder, sweeper, _known
    feeder.close(timeout)
    sweeper.stop()
    _known = ""
    feeder, sweeper = Feeder(), Sweeper()
