from pca.pure.fields import add_field, add_setting

CLS = '@dataclass\nclass C:\n    a: int = 0\n    b: str = ""\n\n    def m(self): ...\n'


def test_add_field_after_last_annotated():
    r = add_field({"c.py": CLS}, "c.py", "C", "c", "float", "1.0")
    assert r.ok and r.sites == 1
    assert r.files["c.py"] == CLS.replace('b: str = ""\n', 'b: str = ""\n    c: float = 1.0\n')


def test_add_field_refusals():
    assert not add_field({"c.py": CLS}, "c.py", "C", "a", "int", "1").ok
    assert not add_field({"c.py": "class D:\n    x = 1\n"}, "c.py", "D", "y", "int", "1").ok
    assert not add_field({"c.py": CLS}, "c.py", "C", "class", "int", "1").ok
    assert not add_field({"c.py": CLS}, "c.py", "Missing", "z", "int", "1").ok


def test_add_setting_after_last_upper():
    src = "import os\n\nA = 1\nb = 2\nB_C = 3\n\n\ndef f(): ...\n"
    r = add_setting({"s.py": src}, "s.py", "NEW", "5")
    assert r.ok and "B_C = 3\nNEW = 5\n" in r.files["s.py"]


def test_add_setting_after_imports():
    r = add_setting({"s.py": "import os\n\n\ndef f(): ...\n"}, "s.py", "NEW", "'x'")
    assert r.ok and r.files["s.py"].startswith("import os\n\nNEW = 'x'\n")


def test_add_setting_refusals():
    assert not add_setting({"s.py": "A = 1\n"}, "s.py", "lower", "1").ok
    r = add_setting({"s.py": "A = 1\n"}, "s.py", "A", "2")
    assert not r.ok and r.files == {}


def test_injection_refused():
    r = add_setting({"s.py": "A = 1\n"}, "s.py", "TIMEOUT", "30\nos.system('x')")
    assert not r.ok and r.files == {}
    assert not add_setting({"s.py": "A = 1\n"}, "s.py", "T", "1; os.system('x')").ok
    assert not add_setting({"s.py": "A = 1\n"}, "s.py", "T", "os.system('x')").ok
    assert not add_field({"c.py": CLS}, "c.py", "C", "c", "int", "1\n    d: int = 2").ok
    assert not add_field({"c.py": CLS}, "c.py", "C", "c", "int; import os", "1").ok
    assert not add_field({"c.py": CLS}, "c.py", "C", "c", "int", "boom()").ok


def test_literals_and_dotted_names_accepted():
    assert add_setting({"s.py": "A = 1\n"}, "s.py", "T", "None").ok
    assert add_setting({"s.py": "A = 1\n"}, "s.py", "T", "[1, 2]").ok
    assert add_setting({"s.py": "A = 1\n"}, "s.py", "T", "os.sep").ok
    assert add_field({"c.py": CLS}, "c.py", "C", "c", "int | None", "None").ok
