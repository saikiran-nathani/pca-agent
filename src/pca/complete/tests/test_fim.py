import pytest

from pca.complete import split_at, suggest, suggest_file
from pca.model.client import Completion, ModelUnavailable


class FakeFim:
    model = "fake-fim"

    def __init__(self, completion=None, exc=None):
        self.completion, self.exc, self.calls = completion, exc, []

    def fim(self, prefix, suffix, **kw):
        self.calls.append((prefix, suffix, kw))
        if self.exc:
            raise self.exc
        return self.completion


SRC = "def f(x):\n    return \n"


def comp(text, stop="stop"):
    return Completion(text=text, stop=stop, prompt_tokens=9, completion_tokens=3,
                      wall_ms=12, model="fake-fim")


def test_split_at():
    t = "a\nb\nc\nd\ne\n"
    assert split_at(t, 3, 1) == ("a\nb\nc", "\nd\ne\n")
    assert split_at(t, 3, 1, before=1)[0] == "b\nc"
    assert split_at(t, 3, 1, after=1)[1] == "\nd\n"
    with pytest.raises(ValueError):
        split_at("ab\n", 1, 5)
    with pytest.raises(ValueError):
        split_at("ab\n", 4, 0)


def test_good():
    f = FakeFim(comp("x + 1"))
    s = suggest(f, SRC, 2, 11)
    assert (s.text, s.quiet, s.ms, s.prompt_tokens, s.completion_tokens) == ("x + 1", "", 12, 9, 3)
    prefix, suffix, kw = f.calls[0]
    assert prefix == "def f(x):\n    return " and suffix == "\n"
    assert kw["temperature"] == 0.0 and kw["seed"] == 0 and kw["max_tokens"] == 64


def test_length():
    s = suggest(FakeFim(comp("x", "length")), SRC, 2, 11)
    assert s.text == "" and s.quiet.startswith("ran out of tokens")


def test_empty():
    assert suggest(FakeFim(comp("  \n")), SRC, 2, 11).quiet == "empty"


def test_ran_on():
    assert suggest(FakeFim(comp("", "ran_on")), SRC, 2, 11).quiet == "echoed the code below the cursor"
    assert suggest(FakeFim(comp("x", "ran_on")), SRC, 2, 11).text == "x"


def test_too_long():
    s = suggest(FakeFim(comp("a = 1\n" * 9)), SRC, 2, 11, max_lines=8)
    assert s.quiet == "too long: more than 8 lines"


def test_parse_regression():
    assert suggest(FakeFim(comp("x +")), SRC, 2, 11).quiet == "does not parse where the code did"
    assert suggest(FakeFim(comp("x + 1")), SRC, 2, 11).text == "x + 1"


def test_mid_typing():
    assert suggest(FakeFim(comp("1")), "x = \n", 1, 4).text == "1"


def test_unavailable_propagates():
    with pytest.raises(ModelUnavailable):
        suggest(FakeFim(exc=ModelUnavailable("down")), SRC, 2, 11)


def test_suggest_file(tmp_path):
    p = tmp_path / "m.py"
    p.write_text(SRC, encoding="utf-8")
    a = suggest_file(FakeFim(comp("x + 1")), str(p), 2, 11)
    assert a == suggest(FakeFim(comp("x + 1")), SRC, 2, 11)


def test_line_numbers_count_newlines_only_not_form_feeds():
    # PEP 8 allows a form feed in source; str.splitlines() would treat it as a line break.
    text = "a = 1\n\x0c\ndef f():\n    return \n"
    prefix, suffix = split_at(text, 4, 11)
    assert prefix == "a = 1\n\x0c\ndef f():\n    return " and suffix == "\n"


def test_line_mode_passes_a_newline_stop_to_the_model():
    fake = FakeFim(Completion(text="x + 1", stop="stop", model="fake-fim"))
    s = suggest(fake, "def f(x):\n    return \n", 2, 11, stop=["\n"])
    assert s.text == "x + 1" and fake.calls[0][2]["stop"] == ["\n"]
    suggest(fake, "def f(x):\n    return \n", 2, 11)
    assert fake.calls[1][2]["stop"] is None  # block mode by default
