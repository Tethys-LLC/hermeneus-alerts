import base64
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import fakehost

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_connect = socket.socket.connect


def _loopback_only(self, address):
    if isinstance(address, tuple) and address[0] not in _LOOPBACK:
        raise RuntimeError("tests may only connect to this machine")
    return _connect(self, address)


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """No test may see the real home, a real sender address or the network."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home" / ".hermes"))
    for name in ("HERMENEUS_ALERTS_URL", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                 "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(socket.socket, "connect", _loopback_only)
    yield
    from hermeneus_alerts_addon import reset_for_tests
    reset_for_tests()


@pytest.fixture
def host(tmp_path, monkeypatch):
    return fakehost.Host(tmp_path / "home" / ".hermes", monkeypatch)


class Sender:
    """A fake alert sender on 127.0.0.1. `answers` is consumed one status per request."""

    def __init__(self):
        self.requests, self.answers, self.delay = [], [], 0.0
        self.location = None
        self.release = threading.Event()
        self.release.set()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append({"path": self.path, "headers": dict(self.headers),
                                       "body": body, "json": json.loads(body), "at": time.monotonic()})
                outer.release.wait(20)
                if outer.delay:
                    time.sleep(outer.delay)
                status = outer.answers.pop(0) if outer.answers else 200
                try:
                    self.send_response(status)
                    if outer.location:
                        self.send_header("Location", outer.location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except OSError:
                    pass

            do_GET = do_POST

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, count=1, timeout=30.0):
        end = time.monotonic() + timeout
        tick = threading.Event()
        while len(self.requests) < count and time.monotonic() < end:
            tick.wait(0.01)
        assert len(self.requests) >= count, f"expected {count} requests, got {len(self.requests)}"
        return self.requests

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def relay():
    server = Sender()
    yield server
    server.close()


def open_sealed(sealed, install_key, preview_key):
    """Open sealed content exactly as contracts 4 describes, without the add-on's code."""
    import hashlib
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    blob = base64.b64decode(sealed, validate=True)
    aad = ("hermeneus-preview-v1:" + hashlib.sha256(install_key.encode()).hexdigest()).encode()
    return json.loads(AESGCM(preview_key).decrypt(blob[:12], blob[12:], aad))
