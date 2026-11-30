from dataclasses import dataclass

from pca.intent.resolve import Frame, Pick, Resolution
from pca.intent.templates import plan_requirement, pure_step, zero_token_share
from pca.plan.run import run_plan


@dataclass
class Sym:
    path: str
    kind: str
    name: str
    short: str
    start: int
    end: int
    doc: str = ""


FILES = {"pkg/a.py": "def old():\n    return 1\n", "pkg/b.py": "from pkg.a import old\nx = old()\n"}


def res(typ, slots, slot="what", ask=False, name="old"):
    sym = Sym("pkg/a.py", "function", name, name, 1, 2)
    pick = Pick(slot, name, sym, False, [1], 1.0, ask)
    return Resolution(Frame(typ, slots, []), [pick], [], [], 0)


def rename_plan(new="new"):
    plan, why = plan_requirement(res("rename-or-move", {"what": "old", "new_name": new}), FILES)
    assert plan is not None, why
    return plan


def test_rename_plan():
    plan = rename_plan()
    assert [n.id for n in plan.nodes] == ["p01", "check"]
    assert plan.nodes[0].pure == "rename:old:new:pkg/a.py"
    assert plan.nodes[1].deps == ("p01",)


def test_refusals():
    for r in (
        res("rename-or-move", {"what": "old", "new_name": "new"}, ask=True),
        res("rename-or-move", {"what": "old", "new_name": None}),
        res("rename-or-move", {"what": "old", "new_name": "1x"}),
    ):
        plan, why = plan_requirement(r, FILES)
        assert plan is None and len(why) == 1


def test_config_flag():
    r = res("config-flag", {"name": "lockout minutes", "default": "15", "where": "x"}, slot="where")
    plan, _ = plan_requirement(r, FILES)
    assert plan.nodes[0].pure == "add_setting:pkg/a.py:LOCKOUT_MINUTES:15"


def test_no_template():
    plan, why = plan_requirement(res("fix-bug", {}), FILES)
    assert plan is None and why[0].startswith("no template for fix-bug:")


def run(plan, suite, tmp_path):
    return run_plan(plan, pure_step(suite, FILES), tmp_path / "j.jsonl")


def test_run_finishes(tmp_path):
    s = run(rename_plan(), lambda f: ({"t1"}, set()), tmp_path)
    assert s.status == "finished"
    assert "def new" in s.files["pkg/a.py"]
    assert "from pkg.a import new" in s.files["pkg/b.py"]
    assert s.tokens == 0


def test_check_fails(tmp_path):
    def suite(f):
        return ({"t1"}, set()) if "def old" in f["pkg/a.py"] else ({"t1"}, {"tests/test_x.py::t2"})

    s = run(rename_plan(), suite, tmp_path)
    assert s.status == "blocked"
    assert "tests/test_x.py::t2" in str(s.detail) + str(s.blocked)


def test_pure_refuses(tmp_path):
    files = {**FILES, "pkg/a.py": "def old():\n    return 1\n\n\ndef new():\n    return 2\n"}
    plan = rename_plan()
    s = run_plan(plan, pure_step(lambda f: (set(), set()), files), tmp_path / "j.jsonl")
    assert s.status == "blocked"
    assert "new" in str(s.detail) + str(s.blocked)


def test_zero_share():
    assert zero_token_share([("pure", 0), ("check", 0), ("edit", 812)]) == 2 / 3
    assert zero_token_share([]) is None
