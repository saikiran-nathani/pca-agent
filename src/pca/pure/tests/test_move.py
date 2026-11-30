from pca.pure.move import move_symbol


def test_move_copies_import_and_leaves_reexport():
    files = {"pkg/a.py": "import math\n\n\ndef helper(x):\n    return math.sqrt(x)\n\n\nZ = 1\n"}
    r = move_symbol(files, "helper", "pkg/a.py", "pkg/b.py")
    assert r.ok and r.sites == 1
    b, a = r.files["pkg/b.py"], r.files["pkg/a.py"]
    assert "import math" in b and "def helper(x):" in b
    assert "from pkg.b import helper" in a and "def helper" not in a
    assert "\n\n\n\n" not in a
    compile(a, "a", "exec")
    compile(b, "b", "exec")


def test_uses_other_module_level_name_refused():
    files = {"a.py": "def g():\n    return 1\n\n\ndef f():\n    return g()\n"}
    r = move_symbol(files, "f", "a.py", "b.py")
    assert not r.ok and "uses" in r.refused and r.files == {}


def test_dst_defines_name_refused():
    files = {"a.py": "def f():\n    return 1\n", "b.py": "def f():\n    return 2\n"}
    r = move_symbol(files, "f", "a.py", "b.py")
    assert not r.ok and r.files == {}


def test_decorated_with_comment_moves_together():
    files = {"a.py": "import functools\n\n\n# note\n@functools.cache\ndef f():\n    return 1\n"}
    r = move_symbol(files, "f", "a.py", "b.py")
    assert r.ok
    assert "# note\n@functools.cache\ndef f():" in r.files["b.py"]
    assert "import functools" in r.files["b.py"]
    assert "note" not in r.files["a.py"]


def test_absent_name_refused():
    r = move_symbol({"a.py": "x = 1\n"}, "nope", "a.py", "b.py")
    assert not r.ok and r.files == {}


def test_conditionally_bound_name_refused():
    src = (
        "try:\n    import ujson as json\nexcept ImportError:\n    import json\n\n\n"
        "def dump(x):\n    return json.dumps(x)\n"
    )
    r = move_symbol({"a.py": src}, "dump", "a.py", "b.py")
    assert not r.ok and "json" in r.refused and "conditionally" in r.refused and r.files == {}


def test_conditional_assignment_refused():
    src = "import sys\nif sys.platform == 'win32':\n    SEP = '\\\\'\nelse:\n    SEP = '/'\n\n\ndef f():\n    return SEP\n"
    r = move_symbol({"a.py": src}, "f", "a.py", "b.py")
    assert not r.ok and "SEP" in r.refused


def test_dst_imports_src_refused_as_cycle():
    files = {"pkg/a.py": "def dump():\n    return 1\n\n\ndef helper():\n    return 2\n",
             "pkg/b.py": "from pkg.a import helper\n"}
    r = move_symbol(files, "dump", "pkg/a.py", "pkg/b.py")
    assert not r.ok and "circular" in r.refused and r.files == {}
    for imp in ("import pkg.a\n", "from pkg import a\n"):
        r = move_symbol({**files, "pkg/b.py": imp}, "dump", "pkg/a.py", "pkg/b.py")
        assert not r.ok and "circular" in r.refused


def test_dst_binds_used_name_differently_refused():
    files = {"a.py": "import math\n\n\ndef f():\n    return math.pi\n", "b.py": "math = None\n"}
    r = move_symbol(files, "f", "a.py", "b.py")
    assert not r.ok and "math" in r.refused
    files["b.py"] = "import math\n"
    assert move_symbol(files, "f", "a.py", "b.py").ok
