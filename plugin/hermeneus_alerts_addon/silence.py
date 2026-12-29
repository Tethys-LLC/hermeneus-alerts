"""Replies that mean "nothing to say". The host's helpers win; these mirror them."""
import unicodedata

from . import host

MARKERS = frozenset({"[SILENT]", "SILENT", "NO_REPLY", "NO REPLY", "[静默]", "静默", "[沉默]", "沉默"})


def _helper(name):
    return host.lookup("gateway.response_filters", name)


def _edge(ch):
    """Punctuation that may wrap a marker. The square brackets belong to it."""
    if ch == "[" or ch == "]":
        return False
    return unicodedata.category(ch)[0] == "P"


def _live(text):
    text = str(text or "").strip()
    if not 0 < len(text) <= 64:
        return False
    start, end = 0, len(text)
    while start < end and _edge(text[start]):
        start += 1
    while end > start and _edge(text[end - 1]):
        end -= 1
    return any(" ".join(form.upper().split()) in MARKERS for form in (text, text[start:end]))


def _automation(text):
    text = str(text or "").strip()
    if not text:
        return False
    lines = [line for line in text.splitlines() if line.strip()]
    bracketed = tuple(m for m in MARKERS if m.startswith("["))
    return text.upper().startswith(bracketed) or any(map(_live, (text, lines[0], lines[-1])))


def is_silent(reply, automation):
    name = "is_autonomous_silence_response" if automation else "is_intentional_silence_response"
    helper = _helper(name)
    if helper:
        return bool(helper(reply))
    return _automation(reply) if automation else _live(reply)


def strip_marker(reply):
    helper = _helper("strip_trailing_silence_marker")
    if helper:
        return helper(reply)
    head, _, tail = reply.rstrip().rpartition("\n")
    return head.rstrip() if head.strip() and _live(tail) else reply
