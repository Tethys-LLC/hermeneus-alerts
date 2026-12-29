"""POST /git/fetch, /git/pull and /git/branch."""
import asyncio
import contextlib
import os
import re
import threading
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, Request
from pydantic import BaseModel

from .. import host
from . import common

TIMEOUT = 60
OUTPUT_LIMIT = 4000
DASH = "That value starts with a dash, so git would read it as an option."
NO_REMOTE = "This repository has no remote with that name."
BAD_BRANCH = "That is not a usable branch name."
BUSY = "Another git action is running in this folder."

_busy = set()
_lock = threading.Lock()

# user:password@ or user@ after "://", also a password holding a slash, and git@host:path
_SECRETS = (re.compile(r"(?<=://)[^/\s'\"@:]*:(?!\d+/)[^\s'\"]*@"),
            re.compile(r"(?<=://)[^/\s'\"]*@"),
            re.compile(r"(?<![\w./+-])[\w.+-]+@(?=[\w.-]+:)"))


def scrub(text):
    for pattern in _SECRETS:
        text = pattern.sub("", text)
    return text[:OUTPUT_LIMIT]


class Remote(BaseModel):
    path: str
    remote: Optional[str] = None


class Branch(BaseModel):
    path: str
    name: str
    start: Optional[str] = None


def repository(path):
    """One name per repository: subfolders, links and worktrees all map to it."""
    real = Path(os.path.realpath(path))
    for folder in (real, *real.parents):
        dot = folder / ".git"
        if dot.is_dir():
            return str(dot)
        if dot.is_file():
            with contextlib.suppress(OSError, UnicodeError):
                gitdir = folder / dot.read_text().partition("gitdir:")[2].strip()
                common_file = gitdir / "commondir"
                if common_file.is_file():
                    gitdir = gitdir / common_file.read_text().strip()
                return os.path.realpath(gitdir)
            return str(folder)
    return str(real)


@contextlib.contextmanager
def only_one(path):
    key = repository(path)
    with _lock:
        if key in _busy:
            raise HTTPException(400, BUSY)
        _busy.add(key)
    try:
        yield
    finally:
        with _lock:
            _busy.discard(key)


def _tools(raw_path):
    resolve = host.lookup("hermes_cli.web_server_files", "_fs_path")
    web_git = host.lookup("hermes_cli.web_git")
    runner = getattr(web_git, "_git_write", None) or getattr(web_git, "_git", None)
    if not (resolve and runner):
        raise HTTPException(400, "Git is not available on this server.")
    return str(resolve(raw_path)), runner, getattr(web_git, "_sanitize_branch", None)


def _git(runner, path, args):
    """(stdout, stderr) of a command that worked; otherwise the 400 that says why."""
    try:
        code, out, err = runner(path, args, timeout=TIMEOUT)
    except Exception:
        code, out, err = 1, "", ""
    if code != 0:
        raise HTTPException(400, scrub(err.strip() or out.strip() or f"git {args[0]} did not work."))
    return out, err


def _message(runner, path, args):
    out, err = _git(runner, path, args)
    return common.reply({"ok": True, "message": scrub(out.strip() or err.strip())})


def update(command, body):
    remote = body.remote or None
    path, runner, _ = _tools(body.path)
    if remote and remote.startswith("-"):
        raise HTTPException(400, DASH)
    with only_one(path):
        if remote and remote not in _git(runner, path, ["remote"])[0].splitlines():
            raise HTTPException(400, NO_REMOTE)
        return _message(runner, path, command + ([remote] if remote else []))


def branch(body):
    start = body.start or None
    path, runner, clean = _tools(body.path)
    if start and start.startswith("-"):
        raise HTTPException(400, DASH)
    name = body.name
    if not name or name.startswith("-") or not clean or clean(name) != name:
        raise HTTPException(400, BAD_BRANCH)
    with only_one(path):
        return _message(runner, path, ["switch", "-c", name] + ([start] if start else []))


def add(router):
    @router.post("/git/fetch")
    async def fetch(request: Request):
        body = await common.json_body(request, Remote)
        return await asyncio.to_thread(update, ["fetch", "--prune", "--no-recurse-submodules"], body)

    @router.post("/git/pull")
    async def pull(request: Request):
        body = await common.json_body(request, Remote)
        return await asyncio.to_thread(update, ["pull", "--ff-only", "--no-recurse-submodules"], body)

    @router.post("/git/branch")
    async def new_branch(request: Request):
        return await asyncio.to_thread(branch, await common.json_body(request, Branch))
