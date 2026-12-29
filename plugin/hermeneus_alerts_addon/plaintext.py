"""Message text for a lock screen. Every pass is linear in the input: no backtracking."""
import re
import unicodedata

LIMIT = 8000
ELLIPSIS = "…"


def message_text(message):
    if message is None:
        return ""
    if isinstance(message, list):
        parts = []
        for part in message:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in (None, "text"):
                parts.append(message_text(part.get("text")))
        return " ".join(p for p in parts if p)
    if isinstance(message, dict):
        return message_text(message.get("text") or message.get("content"))
    return str(message)


def one_line(text):
    # A lone surrogate cannot be encoded, and would cost the whole sealed content.
    return " ".join(str(text or "").encode("utf-8", "replace").decode("utf-8").split())


def cut(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + ELLIPSIS if limit > 0 else ""


_QUOTE = re.compile(r"(?:[ \t]*>)+[ \t]?")
_FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)$")
_HEADING = re.compile(r"[ \t]*#{1,6}(?:[ \t]+|$)")
_BULLET = re.compile(r"[ \t]*[-*+](?:[ \t]+|$)")


def markdown_to_plain(text):
    text = str(text or "")
    truncated = len(text) > LIMIT
    lines = text[:LIMIT].splitlines()
    out, prose = [], []

    def flush():
        if prose:
            out.append(_inline("\n".join(prose), truncated))
            prose.clear()

    index = 0
    while index < len(lines):
        quote = _QUOTE.match(lines[index])
        depth = quote.group().count(">") if quote else 0
        body = lines[index][quote.end():] if quote else lines[index]
        index += 1
        fence = _FENCE.match(body)
        if fence and not (fence.group(1)[0] == "`" and "`" in fence.group(2)):
            flush()
            index = _fenced(lines, index, fence.group(1), depth, out)
            continue
        bare = body.replace(" ", "").replace("\t", "")
        if not bare or (len(bare) >= 3 and bare[0] in "-*_" and bare == bare[0] * len(bare)):
            flush()
            continue
        heading = _HEADING.match(body)
        if heading:
            flush()
            title = body[heading.end():].rstrip()
            unclosed = title.rstrip("#")
            if unclosed != title and unclosed.endswith((" ", "\t")):
                title = unclosed.rstrip()
            prose.append(title)
            flush()
            continue
        bullet = _BULLET.match(body)
        if bullet:
            flush()
            body = body[bullet.end():]
        prose.append(body)
    flush()
    return "\n".join(out)


def _fenced(lines, index, fence, depth, out):
    """Copy a code block unchanged; returns the line after it."""
    while index < len(lines):
        line = lines[index]
        quote = _QUOTE.match(line)
        if depth and quote:
            marks = 0
            end = 0
            while marks < depth and end < quote.end():
                marks += line[end] == ">"
                end += 1
            line = line[end:].removeprefix(" ")
        index += 1
        end_mark = line.strip()
        if end_mark.startswith(fence) and end_mark == end_mark[0] * len(end_mark):
            break
        out.append(line)
    return index


def _punct(ch):
    return unicodedata.category(ch)[0] in "PS"


def _flanks(text, start, end):
    """(can open, can close) for a run of * _ or ~."""
    char, length = text[start], end - start
    before = text[start - 1] if start else " "
    after = text[end] if end < len(text) else " "
    left = not after.isspace() and (not _punct(after) or before.isspace() or _punct(before))
    right = not before.isspace() and (not _punct(before) or after.isspace() or _punct(after))
    if char == "~":
        return (left, right) if length == 2 else (False, False)
    if char == "_":
        opens = left and (not right or _punct(before))
        closes = right and (not left or _punct(after))
        # __main__.py and __init__( are names, not bold.
        if length > 1 and (after == "(" or (after == "." and text[end + 1:end + 2].isalnum())):
            closes = False
        return opens, closes
    if before == "/" or after == "/" or (after == "." and text[end + 1:end + 2].isalnum()):
        return False, False              # a file pattern: *.py, src/*
    if left and right:
        if before.isascii() and before.isalnum() and after.isascii() and after.isalnum():
            return False, False          # n**2 and a*b*c
        if _punct(before) and _punct(after):
            return False, True           # src/*.py
    return left, right


def _runs(text, char):
    found, index = [], text.find(char)
    while index >= 0:
        end = index + 1
        while end < len(text) and text[end] == char:
            end += 1
        found.append((index, end))
        index = text.find(char, end)
    return found


def _parens(text):
    stack, pairs = [], {}
    for index, char in enumerate(text):
        if char == "(":
            stack.append(index)
        elif char == ")" and stack:
            pairs[stack.pop()] = index
    return pairs


def _inline(text, truncated):
    """Drop emphasis, code ticks and link addresses from one block."""
    pairs = _parens(text)
    ticks = {}
    for start, end in _runs(text, "`"):
        ticks.setdefault(end - start, []).append(start)
    used = dict.fromkeys(ticks, 0)
    pieces, brackets = [], []
    openers = {"*": [], "_": [], "~": []}
    index, size = 0, len(text)
    while index < size:
        char = text[index]
        if char == "\\" and index + 1 < size and text[index + 1] in "\\`*_~[]":
            pieces.append(text[index:index + 2])
            index += 2
        elif char == "`":
            end = index
            while end < size and text[end] == "`":
                end += 1
            length = end - index
            starts = ticks.get(length, [])
            at = used.get(length, 0)
            while at < len(starts) and starts[at] <= index:
                at += 1
            used[length] = at
            if at < len(starts):
                pieces.append(text[end:starts[at]])
                index = starts[at] + length
            else:
                pieces.append(text[index:end])
                index = end
        elif char in openers:
            end = index
            while end < size and text[end] == char:
                end += 1
            opens, closes = _flanks(text, index, end)
            whole = left = end - index
            stack = openers[char]
            while closes and left and stack:
                piece, other, other_left = stack[-1]
                if not (other == whole or (char != "~" and max(other, whole) >= 3)):
                    break
                take = 2 if min(other_left, left) >= 2 else 1
                pieces[piece] = pieces[piece][take:]
                left -= take
                if other_left == take:
                    stack.pop()
                else:
                    stack[-1] = (piece, other, other_left - take)
            if opens and left:
                stack.append((len(pieces), whole, left))
            pieces.append(char * left)
            index = end
        elif char == "[" or text.startswith("![", index):
            mark = "[" if char == "[" else "!["
            brackets.append(len(pieces))
            pieces.append(mark)
            index += len(mark)
        elif char == "]" and brackets:
            opened = brackets.pop()
            if text.startswith("(", index + 1):
                if index + 1 in pairs:
                    pieces[opened] = ""
                    index = pairs[index + 1] + 1
                    continue
                if truncated:            # the address ran past the limit: show none of it
                    pieces[opened] = ""
                    break
            pieces.append(char)
            index += 1
        else:
            pieces.append(char)
            index += 1
    return "".join(pieces)
