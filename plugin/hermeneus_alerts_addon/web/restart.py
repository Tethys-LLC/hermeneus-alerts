"""POST /restart: replace this process with a fresh copy of itself."""
import logging
import os
import sys
import threading

from fastapi import Request

from . import common

log = logging.getLogger("hermeneus_alerts")

DELAY = 1.0
_lock = threading.Lock()
_scheduled = False


def command():
    """The interpreter and the original arguments, or None when they cannot be run again."""
    python, original = sys.executable, list(getattr(sys, "orig_argv", ()))
    if not (python and os.path.isfile(python) and os.access(python, os.X_OK)) or len(original) < 2:
        return None
    if not original[1].startswith("-") and not os.path.exists(original[1]):
        return None
    return [python, *original[1:]]


def _replace(argv):
    global _scheduled
    server = sys.modules.get("tui_gateway.server")
    if server:
        try:
            server._shutdown_sessions()
        except (Exception, SystemExit):
            pass
    try:
        sys.stdout.flush()
    except (Exception, SystemExit):
        pass
    try:
        os.execv(argv[0], argv)
    except (OSError, ValueError) as error:
        environments = sys.modules.get("tools.environments.base")
        if environments:
            environments._exit_fenced = False      # commands may run again
        log.error("restart failed: %s", type(error).__name__)
        with _lock:
            _scheduled = False


def add(router):
    @router.post("/restart")
    async def restart(request: Request):
        global _scheduled
        common.require_json(request)
        with _lock:
            if not _scheduled:
                argv = command()
                if not argv:
                    return common.reply({"detail": "Hermes cannot restart itself here. "
                                                   "Restart it on the server."}, 409)
                timer = threading.Timer(DELAY, _replace, [argv])
                timer.daemon = True
                timer.start()
                _scheduled = True
        return common.reply({"ok": True}, 202)
