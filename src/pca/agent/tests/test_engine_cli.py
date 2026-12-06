"""Phase 4's engine commands, handler by handler, and JSON in -- no container, no model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pca import engine_cli as E
from pca.agent.tests.conftest import SELECTOR
from pca.agent.tests.test_loop import FakeVerifier
from pca.model.client import Completion, ModelUnavailable
from pca.sandbox.verify import Failure, Report


def ns(**kw):
    return argparse.Namespace(**kw)


def deps(verifier=None, client=None):
    return SimpleNamespace(make_verifier=lambda repo: verifier, make_client=lambda model, url: client)


def test_index_builds_searches_and_finds_callers(repo, tmp_path):
    base = {"repo": repo, "k": 8, "measure": False, "db": str(tmp_path / "i.sqlite"), "search": "", "symbol": "",
            "callers": ""}
    out, code = E.cmd_index(ns(**{**base, "search": "total"}), None, None)
    assert code == 0 and out["update"]["files_indexed"] == 3 and out["results"][0]["name"] == "total"
    out, _ = E.cmd_index(ns(**{**base, "callers": "total"}), None, None)
    assert {r["name"] for r in out["results"]} == {"describe", "test_total"}
    out, _ = E.cmd_index(ns(**{**base, "symbol": "total"}), None, None)
    assert out["update"]["files_indexed"] == 0  # nothing changed: nothing re-parsed
    assert [(r["path"], r["start"]) for r in out["results"]] == [("pkg/calc.py", 10)]


def test_plan_runs_the_tests_once_and_shows_the_graph(repo, baseline):
    v = FakeVerifier(baseline)
    out, code = E.cmd_plan(ns(selector=SELECTOR, repo=repo, max_nodes=6, traceback_file=None), deps(v), None)
    assert code == 0 and out["status"] == "planned" and v.calls == [None]  # the baseline only, unpatched
    nodes = out["plan"]["nodes"]
    assert any(n["symbol"] == "total" and n["why"].startswith("called by the failing test") for n in nodes)
    assert nodes[-1]["kind"] == "check" and "PLAN for fix" in out["text"]


def test_plan_on_passing_tests_has_nothing_to_do(repo):
    def v(patch, sel):
        return Report(status="pass", applied=True, passed=1, total=1, fraction=1.0)

    out, code = E.cmd_plan(ns(selector=SELECTOR, repo=repo, max_nodes=6, traceback_file=None), deps(v), None)
    assert code == 0 and out["status"] == "passing"


def test_explain_offline_names_anchors_paths_in_and_tests(repo, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))  # the index cache goes under ~/.cache/pca
    out, code = E.cmd_explain(ns(requirement="total price of the items", repo=repo, model="m", offline=True, k=3),
                              deps(), None)
    assert code == 0 and out["frame"] is None and out["model_calls"] == 0
    assert out["anchors"][0]["name"] == "total"
    assert [c["name"] for c in out["paths_in"]["total"]] == ["describe"]
    assert [t["name"] for t in out["tests"]["total"]] == ["test_total"]
    assert Path(tmp_path, ".cache", "pca", "index").is_dir()
    assert out["data"]["total"]["params"] == ["items"] and "i.price" in out["data"]["total"]["attributes_read"]


class FakeFim:
    model = "fake-fim"

    def __init__(self, text="x + 1", exc=None):
        self.text, self.exc = text, exc

    def fim(self, prefix, suffix, **kw):
        if self.exc:
            raise self.exc
        return Completion(text=self.text, stop="stop", prompt_tokens=7, completion_tokens=2, model=self.model)


def test_complete_suggests_and_an_unavailable_model_is_an_error_not_quiet(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    f = tmp_path / "m.py"
    f.write_text("def f(x):\n    return \n")
    a = ns(file=str(f), line=2, col=11, model="fake-fim", max_tokens=64)
    out, code = E.cmd_complete(a, deps(client=FakeFim()), None)
    assert code == 0 and out["text"] == "x + 1" and out["quiet"] == "" and out["cache_hits"] == 0
    out, _ = E.cmd_complete(a, deps(client=FakeFim(text="never asked")), None)
    assert out["text"] == "x + 1" and out["cache_hits"] == 1  # deterministic: answered from the cache
    monkeypatch.setenv("HOME", str(tmp_path / "fresh"))  # an empty cache: the request reaches the model
    out, code = E.cmd_complete(a, deps(client=FakeFim(exc=ModelUnavailable("down"))), None)
    assert code == 2 and "model unavailable" in out["error"]


def test_complete_defaults_to_line_mode_and_block_opts_out(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    f = tmp_path / "m.py"
    f.write_text("def f(x):\n    return \n")
    seen = []

    class Rec(FakeFim):
        def fim(self, prefix, suffix, **kw):
            seen.append(kw.get("stop"))
            return super().fim(prefix, suffix, **kw)

    a = ns(file=str(f), line=2, col=11, model="fake-fim", max_tokens=64)
    out, _ = E.cmd_complete(a, deps(client=Rec()), None)
    assert seen == [["\n"]] and out["mode"] == "line"
    b = ns(file=str(f), line=2, col=11, model="fake-fim", max_tokens=65, block_mode=True)
    out, _ = E.cmd_complete(b, deps(client=Rec()), None)
    assert seen[-1] is None and out["mode"] == "block"


def test_check_reports_each_stage_and_skips_non_python(tmp_path):
    (tmp_path / "good.py").write_text("x = 1\n")
    (tmp_path / "bad.py").write_text("def f(:\n")
    (tmp_path / "notes.txt").write_text("hi\n")
    out, code = E.cmd_check(ns(files=["good.py", "notes.txt"], repo=str(tmp_path)), None, None)
    assert code == 0 and out["checked"] == ["good.py"] and "notes.txt: not a Python file" in out["notes"]
    out, code = E.cmd_check(ns(files=["good.py", "bad.py"], repo=str(tmp_path)), None, None)
    assert code == 1 and [i["code"] for i in out["issues"]] == ["parse"]


def test_rename_prints_a_diff_and_writes_nothing(repo):
    before = Path(repo, "pkg/calc.py").read_text()
    out, code = E.cmd_rename(ns(old="total", new="grand_total", repo=repo, defined_in=None), None, None)
    assert code == 0 and out["files"] == ["pkg/calc.py", "tests/test_calc.py"] and out["sites"] == 4
    assert "+def grand_total(items):" in out["diff"] and "+from pkg.calc import Item, grand_total" in out["diff"]
    assert Path(repo, "pkg/calc.py").read_text() == before
    out, code = E.cmd_rename(ns(old="total", new="describe", repo=repo, defined_in=None), None, None)
    assert code == 1 and "already exists" in out["refused"]


# -- JSON in -----------------------------------------------------------------------------------------

def _parser():
    p = argparse.ArgumentParser(prog="pca")
    sub = p.add_subparsers(dest="command", required=True)
    E.add_parsers(sub, "m")
    ev = sub.add_parser("eval")
    es = ev.add_subparsers(dest="eval_command", required=True)
    r = es.add_parser("recall")
    r.add_argument("--budgets", default="512")
    for sp in [*sub.choices.values(), *es.choices.values()]:
        sp.add_argument("--json", action="store_true")
    return p


def test_a_json_request_becomes_the_namespace_argparse_would_build():
    a = E.namespace_from_json(_parser(), {"command": "check", "files": ["a.py"]})
    assert (a.command, a.files, a.repo, a.json) == ("check", ["a.py"], ".", True)
    a = E.namespace_from_json(_parser(), {"command": "eval", "eval_command": "recall", "budgets": "2048"})
    assert (a.eval_command, a.budgets) == ("recall", "2048")
    assert vars(E.namespace_from_json(_parser(), {"command": "index"}))["search"] == ""


@pytest.mark.parametrize("req,match", [
    ({"command": "nope"}, "must be one of"),
    ({"command": "call", "request": "{}"}, "must be one of"),
    ({"command": "check"}, "needs \\['files'\\]"),
    ({"command": "check", "files": ["a.py"], "fiels": 1}, "unknown option"),
    ({"command": "eval", "eval_command": "zzz"}, "eval_command must be one of"),
])
def test_bad_json_requests_are_refused_not_defaulted(req, match):
    with pytest.raises(ValueError, match=match):
        E.namespace_from_json(_parser(), req)


# -- through the real CLI ------------------------------------------------------------------------------

def test_pca_call_gives_the_same_result_as_the_flags(repo, tmp_path, monkeypatch):
    import io
    import json
    import sys

    from pca import cli
    monkeypatch.setenv("HOME", str(tmp_path))  # the index cache
    (tmp_path / "ok.py").write_text("x = 1\n")

    def run(argv, stdin=None):
        buf = io.StringIO()
        if stdin is not None:
            monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        code = cli.main(argv, out=buf)
        return code, buf.getvalue()

    code, text = run(["check", "ok.py", "--repo", str(tmp_path), "--json"])
    flags = json.loads(text)
    req = json.dumps({"command": "check", "files": ["ok.py"], "repo": str(tmp_path)})
    code2, text2 = run(["call", req])
    called = json.loads(text2)
    assert code == code2 == 0 and {**called, "ms": 0} == {**flags, "ms": 0}
    code, text = run(["call", "-"], stdin=req)  # the request on stdin
    assert code == 0 and json.loads(text)["checked"] == ["ok.py"]
    code, text = run(["call", '{"command": "check"}'])
    assert code == 2 and "needs" in json.loads(text)["error"]
    code, text = run(["call", "not json"])
    assert code == 2 and json.loads(text)["command"] == "call"
    code, text = run(["call", json.dumps({"command": "index", "repo": repo, "search": "total"})])
    assert code == 0 and json.loads(text)["results"][0]["name"] == "total"
    code, text = run(["check", "ok.py", "--repo", str(tmp_path)])  # the person-facing view of the same dict
    assert code == 0 and text.startswith("  ok")


# -- review findings (results/13) -------------------------------------------------------------------

def test_json_values_are_typed_and_checked_like_flags():
    from pca import cli
    p = cli.parser()
    a = E.namespace_from_json(p, {"command": "complete", "file": "a.py", "line": "5", "col": 0})
    assert (a.line, a.col) == (5, 0)  # the flag's type=int applied
    for req, match in [
        ({"command": "plan", "selector": "tests/t.py::x"}, "takes a list"),
        ({"command": "index", "k": "many"}, "k:"),
        ({"command": "index", "measure": "yes"}, "true or false"),
        ({"command": "index", "k": True}, "k:"),
        ({"command": "eval", "eval_command": "recall", "split": "nope"}, "split must be one of"),
        ({"command": "fix", "selector": ["t.py"], "feature": "advertise-create"}, "takes a list"),
    ]:
        with pytest.raises(ValueError, match=match):
            E.namespace_from_json(p, req)


def test_the_glossary_hash_comes_from_the_symbol_named_not_a_method_of_the_same_name(tmp_path):
    import hashlib
    (tmp_path / "m.py").write_text("class A:\n    def parse(self):\n        return 1\n\n\ndef parse(x):\n    return x\n")
    sha = E._code_sha_of(str(tmp_path))
    want = hashlib.sha256(b"def parse(x):\n    return x").hexdigest()[:16]
    assert sha("m.py", "parse") == want and sha("m.py", "A.parse") != want


def test_nothing_to_run_on_is_exit_2_never_a_pass(tmp_path):
    (tmp_path / "README.md").write_text("hi\n")
    out, code = E.cmd_check(ns(files=["README.md"], repo=str(tmp_path)), None, None)
    assert code == 2 and "nothing to check" in out["error"]
    gone = str(tmp_path / "nope")
    out, code = E.cmd_rename(ns(old="a", new="b", repo=gone, defined_in=None), None, None)
    assert code == 2
    out, code = E.cmd_explain(ns(requirement="x", repo=gone, model="m", offline=True, k=3), deps(), None)
    assert code == 2
    out, code = E.cmd_plan(ns(selector=["t.py"], repo=gone, max_nodes=6, traceback_file=None), deps(), None)
    assert code == 2
    out, code = E.cmd_plan(ns(selector=["t.py"], repo=str(tmp_path), max_nodes=6,
                              traceback_file=str(tmp_path / "missing.txt")), deps(), None)
    assert code == 2 and "traceback file" in out["error"]


# -- the approval flow and plain-English requirements (PLAN 4.6, 4.7) ----------------------------------

def test_a_saved_plan_runs_after_approval_and_leaves_a_promotable_run(repo, baseline, tmp_path, monkeypatch):
    from pca import cli
    from pca.agent.env import suite_args
    from pca.agent.tests.test_cli import FIX_ANSWER, FakeClient
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    assert suite_args(repo) == []  # the real value for a project with no addopts: the whole suite, checked
    v = FakeVerifier(baseline)
    out, code = E.cmd_plan(ns(selector=SELECTOR, repo=repo, max_nodes=6, traceback_file=None, save=True), deps(v), None)
    assert code == 0 and Path(out["run_dir"], "plan.txt").exists() and out["next"].startswith("pca run-plan ")
    d = SimpleNamespace(make_verifier=lambda r: v, make_client=lambda m, u: FakeClient([FIX_ANSWER]))
    res, code = E.cmd_run_plan(ns(run_dir=out["run_dir"], model="m", url=None, answer_tokens=2048), d, lambda m: None)
    assert code == 0 and res["status"] == "fixed" and res["next"].startswith("pca promote ")
    assert json.loads(Path(out["run_dir"], "state.json").read_text())["status"] == "fixed"
    assert "+    return sum(i.price for i in items)" in Path(out["run_dir"], "final.diff").read_text()


class RenameModel:
    """Frames "Rename total to grand_total" and picks option 1, through the gateway's chat_json and pick calls."""
    model = "fake"

    def chat(self, messages, **kw):
        from pca.model.client import Completion
        text = messages[0]["content"]
        if "Classify the requirement" in text:
            return Completion(text='{"type": "rename-or-move", "slots": {"what": "total", "new_name": "grand_total", '
                                   '"alias": null}}', stop="stop")
        return Completion(text="1", stop="stop")


def test_do_plans_a_rename_and_runs_it_with_zero_model_tokens(repo, tmp_path, monkeypatch):
    from pca import cli
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setenv("HOME", str(tmp_path))  # the index and answer caches
    d = SimpleNamespace(make_client=lambda m, u: RenameModel(), make_verifier=None)
    out, code = E.cmd_do(ns(requirement="Rename total to grand_total", repo=repo, model="m", run=False), d, None)
    assert code == 0 and out["status"] == "planned" and "rename:total:grand_total:pkg/calc.py" in out["text"]
    monkeypatch.setattr("pca.agent.env.image_for", lambda r: (None, "img"))
    monkeypatch.setattr("pca.eval.pure_bench.docker_suite", lambda r, img: (lambda files: ({"t"}, set())))
    out, code = E.cmd_do(ns(requirement="Rename total to grand_total", repo=repo, model="m", run=True), d, None)
    assert code == 0 and out["status"] == "fixed" and out["tokens"] == 0
    assert "+def grand_total(items):" in Path(out["run_dir"], "final.diff").read_text()


def test_do_without_a_template_says_why_instead_of_guessing(repo, tmp_path, monkeypatch):
    from pca import cli
    from pca.model.client import Completion
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setenv("HOME", str(tmp_path))

    class BugModel:
        model = "fake"

        def chat(self, messages, **kw):
            return Completion(text='{"type": "fix-bug", "slots": {"where": "total"}}', stop="stop")

    out, code = E.cmd_do(ns(requirement="Fix total", repo=repo, model="m", run=False),
                         SimpleNamespace(make_client=lambda m, u: BugModel(), make_verifier=None), None)
    assert code == 1 and out["status"] == "no-plan" and "pca fix" in out["reasons"][0]


def test_do_run_suite_unavailable_is_exit_2(repo, tmp_path, monkeypatch):
    from pca import cli
    from pca.eval.pure_bench import SuiteUnavailable
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setenv("HOME", str(tmp_path))
    d = SimpleNamespace(make_client=lambda m, u: RenameModel(), make_verifier=None)
    monkeypatch.setattr("pca.agent.env.image_for", lambda r: (None, "img"))

    def broken(files):
        raise SuiteUnavailable("the suite did not run (exit 125)")

    monkeypatch.setattr("pca.eval.pure_bench.docker_suite", lambda r, img: broken)
    out, code = E.cmd_do(ns(requirement="Rename total to grand_total", repo=repo, model="m", run=True), d, None)
    assert code == 2 and "the test suite could not run" in out["error"]


class BreaksTheSuite:
    """Selected tests: the baseline, or pass once fixed. The whole suite ([]): passes before; the fix breaks test_other."""

    def __init__(self, base):
        self.base, self.selectors = base, []

    def __call__(self, patch, selector):
        from pca.agent.tests.conftest import FIXED_LINE
        self.selectors.append(list(selector))
        fixed = bool(patch) and "+" + FIXED_LINE in patch
        if list(selector) == []:
            if fixed:
                return Report(status="fail", applied=True, passed=1, failed=1, total=2, failures=[
                    Failure(test="tests/test_other.py::test_other", kind="failure", message="boom", text="boom")])
            return Report(status="pass", applied=True, passed=2, total=2)
        if fixed:
            return Report(status="pass", applied=True, passed=1, total=1)
        return self.base


def test_a_saved_plan_checks_the_whole_suite_when_the_suite_arguments_are_empty(repo, baseline, tmp_path, monkeypatch):
    """1a (review 2026-12-05): suite_args returns [] for the whole suite; run-plan read [] as "no check"."""
    from pca import cli
    from pca.agent.tests.test_cli import FIX_ANSWER, FakeClient
    monkeypatch.setattr(cli, "RUNS_ROOT", tmp_path / "runs")
    v = BreaksTheSuite(baseline)
    out, code = E.cmd_plan(ns(selector=SELECTOR, repo=repo, max_nodes=6, traceback_file=None, save=True), deps(v), None)
    assert code == 0
    d = SimpleNamespace(make_verifier=lambda r: v, make_client=lambda m, u: FakeClient([FIX_ANSWER]))
    res, code = E.cmd_run_plan(ns(run_dir=out["run_dir"], model="m", url=None, answer_tokens=2048), d, lambda m: None)
    assert [] in v.selectors  # the whole-suite baseline and check ran
    assert code == 1 and res["status"] != "fixed" and "next" not in res
    from pca.plan.journal import Journal
    steps = [e for e in Journal(str(Path(out["run_dir"], "plan-journal.jsonl"))).events()
             if e["event"] in ("done", "failed")]
    assert not any("does not regress" in e.get("detail", "") for e in steps)
    assert any("1 newly failing: tests/test_other.py::test_other" in e.get("detail", "") for e in steps)
