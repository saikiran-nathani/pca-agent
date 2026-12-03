"""Every model-facing text of the repair loop names the repository's language; Python's is today's."""

from __future__ import annotations

from types import SimpleNamespace

from pca.agent.edits import build_patch
from pca.agent.loop import build_prompt, fix
from pca.agent.tests.conftest import SELECTOR
from pca.agent.tests.test_loop import FIX_ANSWER, FakeVerifier, scripted, span_of_total
from pca.lang.python import PYTHON, PythonAdapter
from pca.lang.rust import RUST
from pca.lang.typescript import TYPESCRIPT

# Today's texts, captured from the code before phase 8's T23-prompt. A Python run must keep them byte for byte.
TODAY_INSTRUCTIONS = (
    "You are fixing a failing test in a Python repository. The numbered code spans below were chosen\n"
    "from the repository because they appear in the failure.\n"
    "\n"
    "Reply with one or more edits. Each edit is the word EDIT and a span number on its own line,\n"
    "followed by the COMPLETE new code for that span in a ```python block. Rewrite only the spans you\n"
    'need to change. Spans marked "windowed" are partial and cannot be edited. Do not edit tests.\n'
    'A long docstring is shown as """[docstring unchanged; PCA keeps it]""" to save space: keep that\n'
    "line exactly as it is in your rewrite, and PCA puts the docstring back.\n"
    "\n"
    "Example:\n"
    "EDIT 2\n"
    "```python\n"
    "def area(w, h):\n"
    "    return w * h\n"
    "```\n"
)
TODAY_CREATE = (
    "If the fix needs a module that does not exist yet, add a block: the word CREATE and the new file's\n"
    "path on its own line, then the complete file in a ```python block.\n"
)
TODAY_REFUSAL = "no EDIT blocks found. Answer with EDIT <n> and a ```python block."

CTX, FAIL, NOTE = "[01] m.py:1-2 f\n", "FAILING: 1 of 1 selected tests", "NOTE\n"


def _today(create: bool) -> str:
    """build_prompt(CTX, FAIL, [], NOTE) as today's code returns it."""
    return f"{TODAY_INSTRUCTIONS}{TODAY_CREATE if create else ''}\nCODE:\n\n{CTX}{NOTE}{FAIL}\n\nYour edits:\n"


class _AsTypeScript(PythonAdapter):
    """Python's behaviour under TypeScript's name: the loop runs on the Python fixture, only the words change."""
    name = "typescript"


class _AsRust(PythonAdapter):
    name = "rust"


def test_python_prompt_is_byte_identical_to_today(monkeypatch):
    for create in (False, True):
        monkeypatch.setenv("PCA_FEATURES", "advertise-create" if create else "")
        assert build_prompt(CTX, FAIL, [], NOTE) == _today(create)
        assert build_prompt(CTX, FAIL, [], NOTE, lang=PYTHON) == _today(create)


def test_typescript_prompt_names_typescript_and_the_ts_fence(monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "advertise-create")
    p = build_prompt(CTX, FAIL, [], NOTE, lang=TYPESCRIPT)
    assert "You are fixing a failing test in a TypeScript or JavaScript repository." in p
    assert "new code for that span in a ```ts block." in p
    assert "then the complete file in a ```ts block." in p
    assert "EDIT 2\n```ts\nfunction area(w, h) {\n  return w * h\n}\n```\n" in p
    assert "Do not edit tests.\nKeep each file's language: no type annotations in a .js file.\n" in p
    assert 'A long doc comment is shown as """[docstring unchanged; PCA keeps it]"""' in p
    assert "and PCA puts the doc comment back." in p
    assert "Python" not in p and "```python" not in p and "def area" not in p


def test_rust_prompt_names_rust_and_the_rust_fence(monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "advertise-create")
    p = build_prompt(CTX, FAIL, [], NOTE, lang=RUST)
    assert "You are fixing a failing test in a Rust repository." in p
    assert "new code for that span in a ```rust block." in p
    assert "then the complete file in a ```rust block." in p
    assert "EDIT 2\n```rust\nfn area(w: u32, h: u32) -> u32 {\n    w * h\n}\n```\n" in p
    assert 'A long doc comment is shown as """[docstring unchanged; PCA keeps it]"""' in p
    assert "Keep each file's language" not in p
    assert "Python" not in p and "```python" not in p and "def area" not in p


def test_the_no_edit_refusal_names_the_repository_fence(tmp_path):
    ts, rs, py = tmp_path / "ts", tmp_path / "rs", tmp_path / "py"
    for d in (ts, rs, py):
        d.mkdir()
    (ts / "package.json").write_text("{}\n")
    (rs / "Cargo.toml").write_text('[package]\nname = "demo"\nversion = "0.1.0"\n')
    (py / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
    assert build_patch(str(ts), [], []).detail == "no EDIT blocks found. Answer with EDIT <n> and a ```ts block."
    assert build_patch(str(rs), [], []).detail == "no EDIT blocks found. Answer with EDIT <n> and a ```rust block."
    assert build_patch(str(py), [], []).detail == TODAY_REFUSAL


def test_an_adapter_without_wording_gets_pythons_text(monkeypatch):
    from pca.agent.edits import fence_for
    monkeypatch.setenv("PCA_FEATURES", "advertise-create")
    go = SimpleNamespace(name="go")
    assert build_prompt(CTX, FAIL, [], NOTE, lang=go) == _today(True)
    assert fence_for(go) == "python"


def test_the_loop_passes_the_repository_adapter_to_the_prompt(repo, baseline, tmp_path, monkeypatch):
    monkeypatch.setattr("pca.agent.loop.for_repo", lambda repo, override=None: _AsTypeScript())
    run = tmp_path / "run"
    r = fix(repo, SELECTOR, scripted(FIX_ANSWER), FakeVerifier(baseline), str(run))
    assert r.status == "fixed"
    prompt = (run / "attempt-01" / "prompt.txt").read_text()
    assert "You are fixing a failing test in a TypeScript or JavaScript repository." in prompt
    assert "Python repository" not in prompt


def test_the_plan_step_passes_the_repository_adapter_to_the_prompt(repo, baseline, monkeypatch):
    from pca.plan.graph import Node
    from pca.plan.loopstep import make_step
    from pca.plan.run import StepInput
    monkeypatch.setattr("pca.plan.loopstep.for_repo", lambda repo, override=None: _AsRust())
    prompts: list[str] = []

    def propose(p, n):
        prompts.append(p)
        return FIX_ANSWER.format(n=span_of_total(p))

    step = make_step(repo, SELECTOR, propose, FakeVerifier(baseline))
    step(StepInput([Node(id="n01", kind="edit", path="pkg/calc.py", start=1, symbol="total")], {}, 2048, 0))
    assert prompts and "You are fixing a failing test in a Rust repository." in prompts[0]
    assert "Python repository" not in prompts[0]
