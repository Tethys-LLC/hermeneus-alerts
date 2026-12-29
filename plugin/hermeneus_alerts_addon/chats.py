"""Bounded per-chat memory. The subagent lineage is shared by all profiles."""
import collections
import threading

LIMIT = 4096


class Memory:
    def __init__(self):
        self._items = collections.OrderedDict()
        self._lock = threading.Lock()

    def get(self, key, default=None):
        with self._lock:
            return self._items.get(key, default)

    def pop(self, key):
        with self._lock:
            return self._items.pop(key, None)

    def __setitem__(self, key, value):
        with self._lock:
            self._items.pop(key, None)
            self._items[key] = value
            while len(self._items) > LIMIT:
                self._items.popitem(last=False)

    def clear(self):
        with self._lock:
            self._items.clear()


# child chat id -> the automation setting it follows: "cron", "kanban", "never" or "" (none)
children = Memory()


def reset():
    children.clear()
