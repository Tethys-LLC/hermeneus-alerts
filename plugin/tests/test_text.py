import importlib.util
import os
import time
from pathlib import Path

import pytest

from hermeneus_alerts_addon import plaintext, silence

md = plaintext.markdown_to_plain


def flat(text):
    return plaintext.one_line(md(text))


def test_message_parts_contribute_only_their_text():  # A40
    parts = [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "x"}},
             {"text": "here"}, "too"]
    assert plaintext.message_text(parts) == "look here too"
    assert plaintext.message_text({"text": "a"}) == "a"
    assert plaintext.message_text({"content": "b"}) == "b"
    assert plaintext.message_text(None) == ""
    assert plaintext.message_text(42) == "42"


def test_white_space_runs_become_one_space():  # A41
    assert plaintext.one_line("  a\n\n b\t\tc  ") == "a b c"


def test_long_text_is_cut_with_an_ellipsis_counted_in_the_limit():  # A42
    assert plaintext.cut("x" * 10, 10) == "x" * 10
    out = plaintext.cut("x" * 11, 10)
    assert len(out) == 10 and out.endswith("…")


@pytest.mark.parametrize("source, want", [  # A45
    ("> quoted\n> > nested", "quoted nested"),
    ("above\n\n---\n\n***\n___\n- - -\nbelow", "above below"),
    ("# Title\n## Sub ##\ntext", "Title Sub text"),
    ("- one\n* two\n+ three\n  - four", "one two three four"),
    ("see [the docs](https://example.com/a) now", "see the docs now"),
    ("![a cat](cat.png) and [w](https://en.wikipedia.org/wiki/Foo_(bar))", "a cat and w"),
    ("[idx](http://x/a[1]?b=(2))", "idx"),
    ("[![logo](a.png)](http://x)", "logo"),
    ("**bold** __also__ *it* _em_ ~~gone~~ ***both***", "bold also it em gone both"),
    ('say **"hi"**, then (*go*).', 'say "hi", then (go).'),
    ("**bold *and italic***", "bold and italic"),
    ("> - **[x](u)**", "x"),
])
def test_markdown_is_removed_keeping_the_words(source, want):  # A45
    assert flat(source) == want


@pytest.mark.parametrize("source, want", [
    ("run `ls **/*.log` now", "run ls **/*.log now"),
    ("``a ` b``", "a ` b"),
    ("```bash\n# not a heading\n- **keep**\n```\nafter", "# not a heading - **keep** after"),
    ("~~~\n__main__\n~~~", "__main__"),
    ("```\nunclosed **x**", "unclosed **x**"),
    ("> ```\n> [a](b)\n> ```", "[a](b)"),
])
def test_code_keeps_its_content_exactly(source, want):  # A46
    assert flat(source) == want


@pytest.mark.parametrize("text", [  # A47
    "4 * 5 * 6", "a*(b+1)*c", "max(*values)", "my_file_name.txt", "F# and #release",
    "n**2 + m**3", "ls *.py tests/*.py", "cat __main__.py", "f(*args, **kwargs)",
    "src/*.py and lib/*.py", "about ~5 to ~10", "[1] and [2]", "snake_case_ and x_y",
    "all_retries_exhausted_no_response", "`unpaired",
])
def test_look_alikes_stay(text):  # A47
    assert flat(text) == text


def test_only_the_first_8000_characters_are_converted_and_none_shown_raw():  # A48
    out = md("**a**" + " b" * 4000 + " **TAIL**")
    assert out.startswith("a b") and "TAIL" not in out and len(out) <= 8000
    assert flat("see [here](http://x/" + "q" * 3000 + ") done") == "see here done"
    cut = flat("see [here](http://x/" + "q" * 9000 + ") done")
    assert "http" not in cut and "q" not in cut


@pytest.mark.parametrize("unit", ["*", "_", "~", "`", "*a ", "a* ", "_a ", "** ", "`` ` ",
                                  "[", "![", "](", "[a](", ">", "> ", "# ", "- ", " ", "(*"])
def test_conversion_time_is_proportional_to_length(unit):  # A49
    text = (unit * 8000)[:8000]
    for sample in (text, "x " + text, text + " x"):
        start = time.perf_counter()
        md(sample)
        assert time.perf_counter() - start < 0.2


@pytest.mark.parametrize("reply", ["[SILENT]", "silent", " NO_REPLY ", "no  reply", "静默", "[沉默]",
                                   ".NO_REPLY.", "*NO_REPLY*"])
def test_marker_only_replies_are_silent(reply):  # A23
    assert silence.is_silent(reply, automation=False)


@pytest.mark.parametrize("reply", ["[SILENT", "Silent retry worked", "say NO_REPLY to skip",
                                   "NO_REPLY" + " x" * 40, ""])
def test_prose_mentioning_a_marker_is_not_silent(reply):  # A23
    assert not silence.is_silent(reply, automation=False)


def test_automation_uses_the_looser_rule():  # A23
    for reply in ("[SILENT] nothing new", "All quiet.\n[SILENT]", "NO_REPLY\nnotes"):
        assert silence.is_silent(reply, automation=True)
    assert not silence.is_silent("[SILENT] nothing new", automation=False)
    assert not silence.is_silent("Silent retry worked", automation=True)


def test_closing_marker_line_is_removed():  # A24
    assert silence.strip_marker("Done.\n\nNO_REPLY") == "Done."
    assert silence.strip_marker("NO_REPLY") == "NO_REPLY"
    assert silence.strip_marker("use NO_REPLY here") == "use NO_REPLY here"


def test_host_helpers_are_used_when_present(host):  # A23
    host.add("gateway.response_filters",
             is_intentional_silence_response=lambda r: r == "hush",
             is_autonomous_silence_response=lambda r: r == "robot",
             strip_trailing_silence_marker=lambda r: "stripped")
    assert silence.is_silent("hush", automation=False) and silence.is_silent("robot", automation=True)
    assert silence.strip_marker("x") == "stripped"


def test_fallback_agrees_with_the_real_host_helpers():  # A23
    source = os.environ.get("HERMES_SRC")
    if not source:
        pytest.skip("set HERMES_SRC to compare against Hermes")
    spec = importlib.util.spec_from_file_location("rf", Path(source) / "gateway/response_filters.py")
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)
    markers = ["[SILENT]", "SILENT", "no_reply", "NO  REPLY", "静默", "【静默】", "静默。", "[SILENT",
               ".NO_REPLY", "NO_REPLY!", "hello", "", "a\nNO_REPLY", "NO_REPLY\nb", "[SILENT] x",
               "x [SILENT]", "a\n\n静默\n\n", "quiet\n*SILENT*", "x" * 70]
    for text in markers:
        assert silence.is_silent(text, False) == real.is_intentional_silence_response(text), text
        assert silence.is_silent(text, True) == real.is_autonomous_silence_response(text), text
        assert silence.strip_marker(text) == real.strip_trailing_silence_marker(text), text
