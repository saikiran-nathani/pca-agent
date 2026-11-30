import pytest

from pca.pure import module_name, rename_symbol

A = "def old():\n    return 1\n\n\ndef g():\n    return old() + 1\n"


def run(files, new="new", **kw):
    return rename_symbol(files, "old", new, **kw)


def test_same_module():
    r = run({"pkg/a.py": A})
    assert r.ok and r.sites == 2
    assert r.files == {"pkg/a.py": "def new():\n    return 1\n\n\ndef g():\n    return new() + 1\n"}


def test_importer():
    r = run({"pkg/a.py": A, "pkg/b.py": "from pkg.a import old\n\nx = old()\n"})
    assert r.files["pkg/b.py"] == "from pkg.a import new\n\nx = new()\n"
    assert r.sites == 4


def test_aliased_import():
    r = run({"pkg/a.py": A, "pkg/b.py": "from pkg.a import old as o\n\nx = o()\n"})
    assert r.files["pkg/b.py"] == "from pkg.a import new as o\n\nx = o()\n"


def test_module_imports():
    r = run(
        {
            "pkg/a.py": A,
            "pkg/c.py": "import pkg.a\n\nx = pkg.a.old()\n",
            "pkg/d.py": "import pkg.a as pa\n\ny = pa.old()\n",
        }
    )
    assert r.files["pkg/c.py"] == "import pkg.a\n\nx = pkg.a.new()\n"
    assert r.files["pkg/d.py"] == "import pkg.a as pa\n\ny = pa.new()\n"


def test_not_our_symbol():
    src = "def old():\n    return 1\n\n\ndef g(obj):\n    obj.old = 2\n    return f(old=3)\n"
    r = run({"a.py": src})
    assert r.files["a.py"] == src.replace("def old", "def new")
    assert r.sites == 1


def test_strings_and_comments():
    src = 'def old():\n    return 1\n\n# old is here\ns = "an old thing"\n'
    r = run({"a.py": src})
    assert r.files["a.py"] == src.replace("def old", "def new")


def test_dunder_all():
    src = '__all__ = ["old", "g"]\n\n\ndef old():\n    return 1\n\n\ndef g():\n    return 2\n'
    r = run({"a.py": src})
    assert r.files["a.py"] == src.replace('"old"', '"new"').replace("def old", "def new")


def test_reexport():
    r = run({"pkg/a.py": A, "pkg/__init__.py": "from .a import old\n", "app.py": "from pkg import old\n\nold()\n"})
    assert r.files["pkg/__init__.py"] == "from .a import new\n"
    assert r.files["app.py"] == "from pkg import new\n\nnew()\n"


def test_src_layout():
    r = run({"src/pkg/a.py": "def old():\n    return 1\n", "src/pkg/b.py": "from pkg.a import old\n"})
    assert r.files["src/pkg/b.py"] == "from pkg.a import new\n"


def refused(r, text):
    assert r.ok is False and r.files == {} and r.sites == 0
    assert text in r.refused


def test_refusals():
    refused(run({"pkg/a.py": A}, new="1x"), "not a Python identifier")
    refused(run({"pkg/a.py": A}, new="class"), "keyword")
    refused(run({"pkg/a.py": A}, new="old"), "same")
    refused(run({"pkg/a.py": "x = 1\n"}), "no module-level def")
    two = {"a.py": A, "b.py": A}
    refused(run(two), "defined in 2 modules")
    r = run(two, defined_in="a.py")
    assert r.ok and set(r.files) == {"a.py"}
    refused(run({"pkg/a.py": A + "\n\ndef new():\n    pass\n"}), "already exists in pkg/a.py")
    refused(run({"pkg/a.py": A + "\n\ndef h(old):\n    return old\n"}), "local name in pkg/a.py:")
    refused(
        run({"pkg/a.py": A, "pkg/b.py": "from pkg.a import old\n\n\ndef k():\n    old = 1\n"}),
        "local name in pkg/b.py:",
    )


@pytest.mark.parametrize(
    ("path", "mod"), [("src/humanize/number.py", "humanize.number"), ("pkg/__init__.py", "pkg"), ("a.py", "a")]
)
def test_module_name(path, mod):
    assert module_name(path) == mod


def test_two_dot_relative_resolved():
    r = run({"a.py": A, "pkg/b.py": "from ..a import old\n"})
    assert r.ok and r.files["pkg/b.py"] == "from ..a import new\n"


@pytest.mark.parametrize("extra,line", [
    ("class K:\n    def old(self):\n        return 1\n", 6),   # a method of the same name: obj.old() stays
    ("class K:\n    old = 1\n", 6),                             # a class attribute: self.old stays
    ("def f(xs):\n    for old in xs:\n        pass\n", 6),      # a loop variable
    ("def f():\n    def old():\n        return 2\n    return old()\n", 6),  # a nested def
])
def test_old_bound_as_something_else_in_the_module_is_refused(extra, line):
    files = {"pkg/a.py": "def old():\n    return 1\n\n\n" + extra}
    r = rename_symbol(files, "old", "new")
    assert not r.ok and r.files == {} and r.sites == 0
    assert f"local name in pkg/a.py:{line}" in r.refused


CORE = "def old():\n    return 1\n"


def test_from_package_import_module_attr_renamed():
    r = run({"pkg/core.py": CORE, "pkg/use.py": "from pkg import core\n\ncore.old()\n"})
    assert r.ok and r.files["pkg/use.py"] == "from pkg import core\n\ncore.new()\n"
    r = run({"pkg/core.py": CORE, "pkg/use.py": "from . import core as c\n\nc.old()\n"})
    assert r.ok and r.files["pkg/use.py"] == "from . import core as c\n\nc.new()\n"


def test_multi_dot_relative_import():
    r = run({"pkg/core.py": CORE, "pkg/sub/u.py": "from ..core import old\n\nold()\n"})
    assert r.ok and r.files["pkg/sub/u.py"] == "from ..core import new\n\nnew()\n"


def test_unresolvable_relative_import_refused():
    r = run({"pkg/core.py": CORE, "u.py": "from ...core import old\n"})
    assert not r.ok and "u.py" in r.refused and r.files == {} and r.sites == 0


def test_star_import_refused():
    r = run({"pkg/core.py": CORE, "pkg/u.py": "from pkg.core import *\nprint(old())\n"})
    assert not r.ok and "star-imports" in r.refused and "pkg/u.py" in r.refused


def test_reexport_through_plain_module_chain():
    r = run({"pkg/core.py": CORE, "pkg/api.py": "from pkg.core import old\n",
             "app.py": "from pkg.api import old\n\nold()\n"})
    assert r.ok
    assert r.files["pkg/api.py"] == "from pkg.core import new\n"
    assert r.files["app.py"] == "from pkg.api import new\n\nnew()\n"


@pytest.mark.parametrize("src", [
    'import mock\nmock.patch("pkg.core.old")\n',
    'x = getattr(m, "old")\n',
    '__all__ = ["a"] + ["old"]\n',
    '__all__ = ["a"]\n__all__ += ["old"]\n',
    '__all__ = ["a"]\n__all__.extend(["old"])\n',
])
def test_invisible_references_refused(src):
    r = run({"pkg/core.py": CORE, "pkg/u.py": src})
    assert not r.ok and r.files == {} and r.sites == 0 and r.refused


def test_plain_all_still_rewritten():
    r = run({"pkg/core.py": CORE + '__all__ = ["old"]\n'})
    assert r.ok and '__all__ = ["new"]' in r.files["pkg/core.py"]


def test_doctests_in_the_module_and_its_importers_are_renamed_elsewhere_refused():
    # A doctest runs with its module's globals: in the defining module and in a module that imports
    # the name, `old` in a >>> line IS the symbol. humanize's naturaldelta has one (results/13).
    core = 'def old():\n    """Doc.\n\n    >>> old() + 1\n    2\n    >>> x.old()\n    """\n    return 1\n'
    use = 'from pkg.core import old\n\n\ndef g():\n    """\n    >>> old()\n    1\n    """\n    return old()\n'
    r = rename_symbol({"pkg/core.py": core, "pkg/use.py": use}, "old", "new")
    assert r.ok, r.refused
    assert ">>> new() + 1" in r.files["pkg/core.py"] and ">>> x.old()" in r.files["pkg/core.py"]  # attribute kept
    assert ">>> new()" in r.files["pkg/use.py"]
    other = '"""\n>>> from pkg.core import old\n>>> old()\n1\n"""\n'
    r = rename_symbol({"pkg/core.py": core, "pkg/docs.py": other}, "old", "new")
    assert not r.ok and "doctest at pkg/docs.py:1" in r.refused
