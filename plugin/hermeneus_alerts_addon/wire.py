"""Ids, sealing and the request body (contracts 3 to 5)."""
import base64
import dataclasses
import hashlib
import hmac
import json
import logging
import os

from .plaintext import cut

log = logging.getLogger("hermeneus_alerts")

KINDS = ("reply", "approval", "clarify", "turn_error")
SEALED_LIMIT = 3000
REQUEST_ID_LIMIT = 128


@dataclasses.dataclass
class Event:
    kind: str
    session_id: str
    reference: str
    source: str
    is_subagent: bool
    sent_at: int
    title: str = ""
    subtitle: str = ""
    body: str = ""
    profile: str = ""
    request_id: str = ""
    bot_name: str = ""

    def __post_init__(self):
        if self.kind not in KINDS:          # the sender refuses any other
            raise ValueError("unknown alert kind")


def _bytes(text):
    return text.encode("utf-8", "replace")


def _compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")


def identifiers(install_key, kind, session_id, reference):
    key = hashlib.sha256(_bytes("hermeneus-ids-v1:" + install_key)).digest()

    def one(label, value):
        return hmac.new(key, _bytes(f"{label}:{value}"), hashlib.sha256).hexdigest()[:32]

    return {"event_id": one("event", f"{kind}:{session_id}:{reference}"),
            "thread_id": one("thread", session_id),
            "collapse_id": one("collapse", session_id)}


def seal(preview_key, install_key, plaintext, nonce=None):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = nonce or os.urandom(12)
    bound = "hermeneus-preview-v1:" + hashlib.sha256(_bytes(install_key)).hexdigest()
    return base64.b64encode(nonce + AESGCM(preview_key).encrypt(nonce, plaintext, bound.encode())).decode()


def _content(event, event_id):
    """The sealed JSON, shortened (body, then subtitle) until its base64 form fits."""
    fields = {"title": event.title, "subtitle": event.subtitle, "body": event.body,
              "profile": event.profile, "request_id": event.request_id[:REQUEST_ID_LIMIT],
              "bot_name": event.bot_name, "kind": event.kind, "session_id": event.session_id,
              "event_id": event_id}
    if not fields["bot_name"]:
        del fields["bot_name"]
    room = SEALED_LIMIT // 4 * 3 - 12 - 16          # nonce and tag
    for name in ("body", "subtitle"):
        while fields[name] and (excess := len(_compact(fields)) - room) > 0:
            fields[name] = cut(fields[name], max(len(fields[name]) - max(1, excess // 6), 0))
    raw = _compact(fields)
    return raw if len(raw) <= room else None


def request_body(event, install_key, preview_key):
    ids = identifiers(install_key, event.kind, event.session_id, event.reference)
    sealed = None
    try:
        content = _content(event, ids["event_id"])
        if content is not None:
            sealed = seal(preview_key, install_key, content)
    except Exception as error:
        log.warning("alert content could not be sealed: %s", type(error).__name__)
    body = {"v": 1, "kind": event.kind, **ids, "session_id": event.session_id, "source": event.source,
            "is_subagent": bool(event.is_subagent), "sent_at": int(event.sent_at), "sealed": sealed}
    return json.dumps(body, separators=(",", ":")).encode("ascii")
