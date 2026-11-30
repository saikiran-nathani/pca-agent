from types import SimpleNamespace

from pca.eval import fim, store
from pca.eval import labelled as L
from pca.model.client import Completion, ModelUnavailable

SRC = {
    "pkg/a.py": 'def f(x):\n    return x + 1\n\ndef g():\n    return\n\ndef h():\n    return (1 +\n            2)\n'
                'def d():\n    """return x"""\n',
    "tests/test_a.py": "def test():\n    return 1\n",
}


class Fake:
    model = "fake"

    def __init__(self, answers):
        self.answers = list(answers)

    def fim(self, prefix, suffix, **kw):
        t = self.answers.pop(0) if self.answers else ""
        return Completion(text=t, stop="stop", wall_ms=5, model="fake")


def _many():
    return {"m.py": "".join(f"def f{i}():\n    return {i}\n" for i in range(40))}


def test_holes_basic():
    assert fim.holes(SRC) == [fim.Hole("pkg/a.py", 2, 11, "x + 1")]


def test_holes_deterministic_limit():
    a = fim.holes(_many(), limit=30, seed=1)
    assert len(a) == 30 and a == fim.holes(_many(), limit=30, seed=1)
    assert a == sorted(a, key=lambda h: (h.path, h.line))


def test_blank():
    h = fim.holes(SRC)[0]
    out = fim.blank(SRC["pkg/a.py"], h).splitlines(keepends=True)
    orig = SRC["pkg/a.py"].splitlines(keepends=True)
    assert out[1] == "    return \n"
    assert out[0] == orig[0] and out[2:] == orig[2:]


def test_judge():
    assert fim.judge("", "x") == "quiet"
    assert fim.judge("x  +  1\n", "x + 1") == "exact"
    assert fim.judge("x - 1", "x + 1") == "wrong"


def test_score():
    files = {"a.py": "def f():\n    return 1\ndef g():\n    return 2\ndef h():\n    return 3\n"}
    hs = fim.holes(files)
    r = fim.score(Fake(["1", "9", ""]), files, hs)
    assert (r["exact"], r["wrong"], r["quiet"]) == (1, 1, 1)
    assert r["precision"] == 0.5
    assert r["quiet_reasons"] == {"empty": 1}


def test_cmd_fim(tmp_path, monkeypatch):
    items = [SimpleNamespace(id="i1", repo="r1"), SimpleNamespace(id="i2", repo="r1"),
             SimpleNamespace(id="i3", repo="r2")]
    for n in ("r1", "r2"):
        (tmp_path / n).mkdir()
        (tmp_path / n / "m.py").write_text("def f():\n    return 1\n")
    monkeypatch.setattr(L, "load_all", lambda split=None: items)
    monkeypatch.setattr(L, "default_root", lambda: tmp_path)
    monkeypatch.setattr(L, "checkout_path", lambda item, root: tmp_path / item.repo)
    monkeypatch.setattr(store, "STORE", tmp_path / "store.jsonl")
    a = SimpleNamespace(split="dev", limit=5, model="fake")
    out, code = fim.cmd_fim(a, print, make_client=lambda m: Fake(["1", "1"]))
    assert code == 0 and len(out["repos"]) == 2
    assert (tmp_path / "store.jsonl").read_text().count('"fim"') == 2

    class Bad:
        model = "fake"

        def fim(self, *a, **k):
            raise ModelUnavailable("down")

    out, code = fim.cmd_fim(a, print, make_client=lambda m: Bad())
    assert code == 2 and "model unavailable" in out["error"]
