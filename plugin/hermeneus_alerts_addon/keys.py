"""The two keys under the root home. Read from disk on every use, never cached."""
import contextlib
import os
import secrets
import stat
import tempfile
import time

from . import host

LOCK_WAIT = 2.0
_REMEDY = ("Removing the files in {} makes new keys and unpairs every phone.")


class KeyProblem(Exception):
    pass


class LockBusy(KeyProblem):
    pass


def folder():
    return host.root_dir() / "plugin-data" / "hermeneus-alerts"


def _bad(what):
    return KeyProblem(f"The {what} cannot be used. " + _REMEDY.format(folder()))


def _read(path):
    """The file's bytes, or None when there is none. Mode goes back to 0600."""
    try:
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError:
        raise _bad(path.name) from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _bad(path.name)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        return os.read(fd, 200)
    except OSError:
        raise _bad(path.name) from None
    finally:
        os.close(fd)


def _read_pair(directory):
    """(install, preview), each None when absent; a wrong shape raises."""
    install, preview = _read(directory / "install_key"), _read(directory / "preview_key")
    if install is not None:
        install = install.strip().decode("ascii", "replace")
        if len(install) != 64 or set(install) - set("0123456789abcdef"):
            raise _bad("install key")
    if preview is not None and len(preview) != 32:
        raise _bad("preview key")
    return install, preview


def _write(path, data):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".new-")   # exclusive, 0600, no links
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


@contextlib.contextmanager
def _locked(directory):
    fd = os.open(directory / ".keys.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockBusy("Another process is holding the key lock.") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def load():
    """(install key as hex text, preview key bytes), creating whatever is missing."""
    directory = folder()
    try:
        if directory.is_dir():
            os.chmod(directory, 0o700)
        install, preview = _read_pair(directory)
        if install is None or preview is None:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(directory, 0o700)
            with _locked(directory):
                install, preview = _read_pair(directory)
                if install is None:
                    install = secrets.token_hex(32)
                    _write(directory / "install_key", install.encode("ascii"))
                if preview is None:
                    preview = secrets.token_bytes(32)
                    _write(directory / "preview_key", preview)
    except OSError:
        raise _bad("key folder") from None
    return install, preview
