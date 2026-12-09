"""Phase 8 T28: the board per labelled set (D6). Two fixture sets in tmp_path, fake verifiers and fake
runs only: no model, no Docker, no network."""

from __future__ import annotations

import hashlib
import json
from argparse import Namespace

import pytest

from pca.agent.loop import FixResult
from pca.board import leaderboard as lb
from pca.board import rivals as R
from pca.eval import commands as C
from pca.eval import labelled as L
from pca.eval import oracle as O
from pca.eval import store
from pca.lang import tiers
from pca.plan import loopstep as _loopstep  # noqa: F401  # bind the real fix before any test patches pca.agent.loop.fix
from pca.sandbox.verify import Failure, Report

M7 = "qwen2.5-coder:7b"
SRC_PATCH = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-x\n+y\n"
SEL = ["tests/test_a.py::test_a"]
TEST_ID = "tests.test_a::test_a"
TIER1 = {"status": "fixed", "target": [TEST_ID], "target_origin": "existing",
         "before": {TEST_ID: "fail"}, "after": {TEST_ID: "pass"}, "static": None, "patch_sha256": "ab"}
NOT_FAILING_BEFORE = {**TIER1, "before": {TEST_ID: "absent"}}
NODE_IMAGE = "pca-node-env:0123456789abcdef"


def _item(item_id: str, set_name: str, *, lang: str = "python", split: str = "dev") -> L.Item:
    return L.Item(id=item_id, repo="o/r", url="", licence="MIT", commit="c1", parent="c0", title="t",
                  src_patch=SRC_PATCH, test_patch="", src_files=["src/a.py"],
                  test_files=["tests/test_a.py"], selector=SEL, fail_to_pass=[TEST_ID],
                  baseline_failures=[], split=split, dataset=set_name, lang=lang)


@pytest.fixture(autouse=True)
def _restore_features_env(monkeypatch):
    # cmd_run writes os.environ["PCA_FEATURES"] directly; setting it through monkeypatch makes teardown
    # put back the value (or absence) it had, so later files in the same process do not inherit it.
    monkeypatch.setenv("PCA_FEATURES", "")
    monkeypatch.delenv("PCA_FEATURES")


@pytest.fixture
def sets(monkeypatch, tmp_path):
    """v1 holds py-1 (dev); v2-ts holds ts-1 and ts-2 (dev) and ts-3 (held-out)."""
    root = tmp_path / "labelled"
    monkeypatch.setattr(L, "DATA_ROOT", root)
    monkeypatch.setattr(L, "DATA_DIR", root / "v1")
    L.save(_item("py-1", "v1"))
    for item_id, split in (("ts-1", "dev"), ("ts-2", "dev"), ("ts-3", "held-out")):
        L.save(_item(item_id, "v2-ts", lang="typescript", split=split))
    monkeypatch.setattr(store, "STORE", tmp_path / "store" / "records.jsonl")
    monkeypatch.setattr("pca.cli.RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setattr(L, "default_root", lambda: tmp_path / "co")
    monkeypatch.setattr("pca.agent.env.suite_args", lambda repo: ["tests"])
    monkeypatch.setattr("pca.cli.model_propose", lambda client, answer_tokens, tokens: lambda p, n: "")
    return tmp_path


class NodeVerifier:
    """Stands in for ContainerVerifier. The loop is faked, so it is never called; its image is read."""

    image = NODE_IMAGE

    def __init__(self, repo: str) -> None:
        self.repo = repo


class NoImageVerifier:
    def __init__(self, repo: str) -> None:
        self.repo = repo


def _fake_fix(evidence: dict, seen: list | None = None):
    def fix(repo, selector, propose, verifier, run_dir, **kw):
        if seen is not None:
            seen.append(verifier)
        return FixResult(status="fixed", run_dir=run_dir, attempts=[], evidence=dict(evidence))
    return fix


def _run_args(**kw) -> Namespace:
    a = {"model": "m", "split": "dev", "items": "", "attempts": 1, "budget": 2048, "answer_tokens": 64,
         "plan_nodes": 0, "held_out_once": False, "ladder": None, "feature": []}
    a.update(kw)
    return Namespace(**a)


def _run(a: Namespace, verifier=NodeVerifier) -> tuple[dict, int]:
    return C.cmd_run(a, log=lambda m: None, make_client=lambda m: object(), make_verifier=verifier)


def test_a_run_on_a_set_records_set_split_item_lang_image_and_evidence(sets, monkeypatch):
    seen: list = []
    monkeypatch.setattr("pca.agent.loop.fix", _fake_fix(TIER1, seen))
    out, code = _run(_run_args(set="v2-ts"))
    assert code == 0 and out["set"] == "v2-ts" and out["items"] == 2
    assert len(seen) == 2 and all(isinstance(v, NodeVerifier) for v in seen)  # one verifier per item
    recs = store.load()
    assert sorted(r["item"] for r in recs) == ["ts-1", "ts-2"]
    for r in recs:
        assert (r["kind"], r["set"], r["dataset"], r["split"], r["lang"], r["image_key"]) == (
            "model", "v2-ts", "v2-ts", "dev", "typescript", NODE_IMAGE)
        assert r["evidence"] == TIER1 and r["tier"] == 1
        assert r["checked_by"] != tiers.LEGACY_CHECKED_BY
        assert r["checked_by"].startswith("1 existing test(s)")
    assert "evidence" not in out["rows"][0]  # the printed rows are what they were


def test_the_tier_is_computed_from_the_evidence_not_stamped_as_legacy(sets, monkeypatch):
    monkeypatch.setattr("pca.agent.loop.fix", _fake_fix(NOT_FAILING_BEFORE))
    _run(_run_args(set="v2-ts", items="ts-1"))
    (rec,) = store.load()
    # The legacy rule (D12) would make a fixed model record tier 1; its evidence says the target never failed.
    assert rec["status"] == "fixed" and rec["tier"] == 4 and not tiers.is_counted(rec)
    assert rec["checked_by"] == "no check passed"


def test_no_set_runs_v1_as_before(sets, monkeypatch):
    monkeypatch.setattr("pca.agent.loop.fix", _fake_fix(TIER1))
    out, code = _run(_run_args(), verifier=NoImageVerifier)
    assert code == 0 and out["set"] == "v1" and [r["item"] for r in out["rows"]] == ["py-1"]
    (rec,) = store.load()
    assert (rec["set"], rec["dataset"], rec["split"], rec["lang"], rec["image_key"]) == (
        "v1", "v1", "dev", "python", None)
    assert store.load(dataset="v2-ts") == []


def test_a_name_that_is_not_a_set_is_refused_by_every_command(sets):
    out, code = _run(_run_args(set="../v1"))
    assert code == C.EXIT_ERROR and "not a labelled set name" in out["error"]
    out, code = O.cmd_oracle(Namespace(split="dev", budget=2048, items="", set="../v1"), log=lambda m: None)
    assert code == 2 and "not a labelled set name" in out["error"]
    out, code = R.cmd_rivals(Namespace(agents="pca", model=M7, split="dev", items="", timeout=60,
                                       set="../v1"), log=lambda m: None)
    assert code == 2 and "not a labelled set name" in out["error"]
    out, code = lb.cmd_leaderboard(Namespace(set="../v1"), lambda m: None, store_path=sets / "none.jsonl")
    assert code == 2 and "not a labelled set name" in out["error"]


def test_the_held_out_run_of_a_set_has_its_own_manifest(sets, monkeypatch):
    monkeypatch.setattr("pca.agent.loop.fix", _fake_fix(TIER1))
    out, code = _run(_run_args(set="v2-ts", split="held-out", held_out_once=True))
    assert code == 0 and [r["item"] for r in out["rows"]] == ["ts-3"]
    folder = store.STORE.parent
    m = json.loads((folder / "held-out-run-v2-ts.json").read_text())
    assert m["items"] == ["ts-3"] and m["complete"] is True
    assert not (folder / "held-out-run.json").exists()
    (rec,) = store.load()
    assert rec["split"] == "held-out" and rec["held_out_run"] == m["run_id"]


def test_the_oracle_on_a_set_records_set_lang_image_and_evidence(sets, monkeypatch):
    monkeypatch.setattr("pca.agent.bridge.ContainerVerifier", NodeVerifier)
    monkeypatch.setattr("pca.agent.loop.fix", _fake_fix(TIER1))
    monkeypatch.setattr(O, "Oracle", lambda item, checkout: object())
    monkeypatch.setattr(O, "layer", lambda oracle, result: ("delivered", ""))
    (sets / "co" / "ts-1").mkdir(parents=True)
    out, code = O.cmd_oracle(Namespace(split="dev", budget=2048, items="ts-1", set="v2-ts"),
                             log=lambda m: None)
    assert code == 0 and out["set"] == "v2-ts" and out["delivered"] == 1
    (rec,) = store.load()
    assert (rec["kind"], rec["item"], rec["set"], rec["split"], rec["lang"], rec["image_key"]) == (
        "oracle", "ts-1", "v2-ts", "dev", "typescript", NODE_IMAGE)
    assert rec["evidence"] == TIER1 and rec["tier"] == 1


def test_the_board_on_a_set_records_set_lang_image_and_evidence(sets, monkeypatch):
    def fake_run_pca(item, checkout, model, out, timeout_s):
        return {"agent": "pca", "model": model, "item": item.id, "fixed": True, "seconds": 5.0,
                "timed_out": False, "touched_tests": [], "evidence": dict(TIER1), "image_key": NODE_IMAGE,
                "proxy": {"prompt_tokens": 9, "completion_tokens": 1, "model_calls": 2, "temperatures": [0]}}

    monkeypatch.setattr(R, "run_pca", fake_run_pca)
    monkeypatch.setattr(R, "on_battery", lambda: False)
    out, code = R.cmd_rivals(Namespace(agents="pca", model=M7, split="dev", items="", timeout=60,
                                       set="v2-ts"), log=lambda m: None)
    assert code == 0 and out["set"] == "v2-ts" and [r["item"] for r in out["rows"]] == ["ts-1", "ts-2"]
    recs = store.load()
    assert [(r["kind"], r["set"], r["split"], r["lang"], r["image_key"], r["tier"]) for r in recs] == [
        ("rival", "v2-ts", "dev", "typescript", NODE_IMAGE, 1)] * 2


def _report(status: str, failing: tuple[str, ...] = ()) -> Report:
    return Report(status=status, applied=True,
                  failures=[Failure(test=t, kind="failure", message="", text="") for t in failing])


class ScriptedVerifier:
    """The item's tests and the whole suite, each without the patch (None) and with it."""

    def __init__(self, before: Report, after: Report, base: Report, suite_after: Report) -> None:
        self.answers = {(False, True): before, (True, True): after, (False, False): base,
                        (True, False): suite_after}
        self.calls: list[tuple[bool, bool]] = []

    def __call__(self, patch, selector):
        key = (patch is not None, selector == SEL)
        self.calls.append(key)
        return self.answers[key]


def test_a_board_score_carries_the_evidence_it_rests_on(monkeypatch, tmp_path):
    monkeypatch.setattr("pca.agent.env.suite_args", lambda repo: ["tests"])
    v = ScriptedVerifier(_report("fail", (TEST_ID,)), _report("pass"), _report("fail", ("old",)),
                         _report("fail", ("old",)))
    score, ev = R._score(tmp_path, SEL, SRC_PATCH, verifier=v)
    assert score == {"fixed": True, "selected": "pass", "suite": "fail", "newly_failing": []}
    assert (ev["status"], ev["target"], ev["target_origin"]) == ("fixed", [TEST_ID], "existing")
    assert ev["before"] == {TEST_ID: "fail"} and ev["after"] == {TEST_ID: "pass"}
    assert ev["patch_sha256"] == hashlib.sha256(SRC_PATCH.encode()).hexdigest()
    assert tiers.tier_of(ev) == 1
    assert R.score_patch(tmp_path, SEL, SRC_PATCH, verifier=v) == score  # the score is unchanged


def test_a_board_fix_whose_tests_never_failed_is_not_counted(monkeypatch, tmp_path):
    monkeypatch.setattr("pca.agent.env.suite_args", lambda repo: ["tests"])
    v = ScriptedVerifier(_report("pass"), _report("pass"), _report("pass"), _report("pass"))
    score, ev = R._score(tmp_path, SEL, SRC_PATCH, verifier=v)
    assert score["fixed"] is True and ev["before"] == {SEL[0]: "absent"} and tiers.tier_of(ev) == 4
    v = ScriptedVerifier(_report("fail", (TEST_ID,)), _report("pass"), _report("fail", ("old",)),
                         _report("fail", ("old", "new")))
    score, ev = R._score(tmp_path, SEL, SRC_PATCH, verifier=v)
    assert score["newly_failing"] == ["new"] and ev["status"] == "not_fixed" and tiers.tier_of(ev) == 4
    v = ScriptedVerifier(_report("fail", (TEST_ID,)), _report("fail", (TEST_ID,)), _report("pass"),
                         _report("pass"))
    assert R._score(tmp_path, SEL, SRC_PATCH, verifier=v) == ({"fixed": False, "selected": "fail"}, {})
    assert v.calls == [(True, True)]  # no run is spent on evidence that cannot count
    assert R._score(tmp_path, SEL, " \n", verifier=v) == ({"fixed": False, "selected": "empty patch"}, {})


def _board_row(item: str, agent: str = "pca", **kw) -> dict:
    r = {"kind": "rival", "ts": "2026-12-02T10:00:00", "model": M7, "agent": agent, "item": item,
         "fixed": True, "seconds": 50.0, "timed_out": False, "touched_tests": [], "sites": 1,
         "proxy": {"prompt_tokens": 90, "completion_tokens": 10, "model_calls": 3, "tokens_missing": 0,
                   "temperatures": [0.0]}}
    r.update(kw)
    return r


def _two_set_store(path) -> None:
    """v1: py-1 by pca and by goose (no `set` key, as every record before phase 8). v2-ts: pca on
    ts-1 (fixed) and ts-2 (not fixed)."""
    v2 = {"set": "v2-ts", "dataset": "v2-ts"}
    recs = [_board_row("py-1"), _board_row("py-1", agent="goose"), _board_row("ts-1", **v2),
            _board_row("ts-2", fixed=False, **v2)]
    path.write_text("".join(json.dumps(r) + "\n" for r in recs))


def test_the_default_board_is_v1_with_a_row_per_set(sets):
    src = sets / "s.jsonl"
    _two_set_store(src)
    out = sets / "board.md"
    res, _code = lb.cmd_leaderboard(None, lambda m: None, out_path=out, store_path=src)
    assert res["set"] == "v1" and res["cells"] == 2
    text = out.read_text()
    assert "## Per labelled set (D6)" in text
    assert "| v1 | board: goose | `qwen2.5-coder:7b` | 1/1 |" in text
    assert "| v1 | board: pca | `qwen2.5-coder:7b` | 1/1 |" in text
    assert "| v2-ts | board: pca | `qwen2.5-coder:7b` | 1/2 |" in text
    v1 = store.load(src, dataset="v1")
    assert lb.cells(v1, 1)[(M7, "pca")]["items"] == 1  # v2-ts never joins a v1 cell


def test_loading_one_sets_board_excludes_every_other_set(sets):
    src = sets / "s.jsonl"
    _two_set_store(src)
    out = sets / "board.md"
    res, code = lb.cmd_leaderboard(Namespace(set="v2-ts"), lambda m: None, out_path=out, store_path=src)
    assert res["set"] == "v2-ts" and res["cells"] == 1  # goose ran on v1 only
    assert code == 1 and "pca at qwen2.5-coder:7b" not in res["missing"]  # v2-ts has 2 dev items, both run
    text = out.read_text()
    assert "*Labelled set `v2-ts` only (D6).*" in text and "## Per labelled set" not in text
    assert {r["item"] for r in store.load(src, dataset="v2-ts")} == {"ts-1", "ts-2"}
    assert {r["item"] for r in store.load(src, dataset="v1")} == {"py-1"}
    res, code = lb.cmd_leaderboard(Namespace(set="v3-rs"), lambda m: None, out_path=out, store_path=src)
    assert code == 2 and res["error"] == "no board runs in the store for set v3-rs: run `pca eval rivals` first"


def test_board_paths_and_a_one_set_board_reads_as_before():
    assert lb.board_path("v1") == store.ROOT / "results" / "leaderboard.md"
    assert lb.board_path("v2-ts") == store.ROOT / "results" / "leaderboard-v2-ts.md"
    one = [_board_row("py-1")]
    text = lb.render(one, generated="T", expected_items=1)
    assert text == lb.render(one, generated="T", expected_items=1, all_records=one)
    assert "## Per labelled set" not in text and lb.per_set(one) == []


def test_the_store_keeps_each_set_apart(tmp_path):
    path = tmp_path / "s.jsonl"
    a = store.record("probe", "x", {"set": "v2-ts"}, store=path)
    b = store.record("probe", "x", {}, store=path)
    assert (a["dataset"], a["set"], b["dataset"]) == ("v2-ts", "v2-ts", "v1") and "set" not in b
    assert [store.set_of(r) for r in store.load(path)] == ["v2-ts", "v1"]
    assert store.set_of({}) == "v1" and store.set_of({"dataset": "v1"}) == "v1"
    assert len(store.latest(store.load(path))) == 2  # the same item in two sets is two measurements
    assert [r["set"] for r in store.load(path, dataset="v2-ts")] == ["v2-ts"]


def test_run_tags_for_a_real_item_and_a_stand_in():
    bare = type("Item", (), {"id": "it-1"})()
    assert store.run_tags(bare, None, "dev", None) == {
        "set": "v1", "split": "dev", "lang": "python", "image_key": None}
    item = _item("ts-3", "v2-ts", lang="typescript", split="held-out")
    assert store.run_tags(item, "v2-ts", "dev", NODE_IMAGE) == {
        "set": "v2-ts", "split": "held-out", "lang": "typescript", "image_key": NODE_IMAGE}
    assert store.run_tags(item, "v2-ts", "dev", object())["image_key"] is None


def test_the_phase_3_report_reads_v1_records_only(tmp_path, monkeypatch):
    path = tmp_path / "s.jsonl"
    monkeypatch.setattr(store, "STORE", path)
    monkeypatch.setattr(store, "REPORT", tmp_path / "report.md")
    monkeypatch.setattr(store, "render", lambda records: f"{len(records)} records\n")
    store.record("probe", "x", {"set": "v2-ts"}, store=path)
    out, code = store.cmd_report(None, lambda m: None)
    assert code == 2 and out["error"].startswith("the store holds no v1 records")
    store.record("probe", "y", {}, store=path)
    out, code = store.cmd_report(None, lambda m: None)
    assert code == 0 and out["records"] == 1 and (tmp_path / "report.md").read_text() == "1 records\n"


def test_a_new_language_board_is_complete_with_the_30b_row_alone(sets):
    """5a: the v2-ts board ran every agent at 30B on both dev items (PLAN 8.6); it used to report the
    eight 1.5B and 7B cells as missing and exit 1."""
    v2 = {"set": "v2-ts", "dataset": "v2-ts", "model": "qwen3-coder:30b"}
    recs = [_board_row(i, agent=a, **v2) for a in lb.AGENTS for i in ("ts-1", "ts-2")]
    src = sets / "s.jsonl"
    src.write_text("".join(json.dumps(r) + "\n" for r in recs))
    out = sets / "board.md"
    res, code = lb.cmd_leaderboard(Namespace(set="v2-ts"), lambda m: None, out_path=out, store_path=src)
    assert (res["missing"], code) == ([], 0)
    assert "Cells not run" not in out.read_text()


def test_a_set_row_never_mixes_the_halves_or_the_experiments():
    """P37: the held-out half is a row of its own, and an eval run counts only at the default procedure
    with no opt-in features. Before, one row per (set, source, model) took the newest record of every
    item whatever its half or procedure: v1 at 30B read k/114."""
    def rec(item, **kw):
        return {"kind": "model", "item": item, "model": "qwen3-coder:30b", "set": "v1", "dataset": "v1",
                "status": "fixed", "procedure": "loop+plan-3", **kw}
    recs = [rec("humanize-1"), rec("humanize-2", status="exhausted"),
            rec("marshmallow-1", held_out_run="2026-12-01T14:09:42"),
            rec("humanize-3", procedure="ladder[qwen2.5-coder:7b,qwen3-coder:30b] loop+plan-3"),
            rec("humanize-4", features=["plan-first"]),
            {"kind": "model", "item": "humanize-5", "model": "qwen3-coder:30b", "set": "v1", "dataset": "v1",
             "status": "fixed"}]
    rows = {(r["source"], r["model"]): r["items"] for r in lb.set_rows(recs) if r["set"] == "v1"}
    assert rows == {("eval run", "qwen3-coder:30b"): 2, ("eval run, held-out", "qwen3-coder:30b"): 1}


def test_running_a_set_leaves_the_loop_steps_binding_of_fix_real():
    from pca.agent import loop
    from pca.plan import loopstep
    assert loopstep.fix is loop.fix
