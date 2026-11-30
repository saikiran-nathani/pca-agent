from __future__ import annotations

from pca.explain import summary

TOTAL = """def total(items, tax=0):
    count = 0
    for i in items:
        count += i.price
    self_check(count)
    return count * (1 + tax) + OFFSET
"""


def test_total_flow():
    s = summary(TOTAL)
    assert s["params"] == ["items", "tax"]
    assert s["reads"] == ["OFFSET"]  # called names are in "calls" only; locals, params, builtins are excluded
    assert s["attributes_read"] == ["i.price"] and s["attributes_written"] == []
    assert s["calls"] == ["self_check"] and s["returns"] == 1 and s["raises"] == []


def test_method_writes_and_raises():
    s = summary('def lock(self):\n    self.locked = True\n    global COUNT\n    COUNT = 1\n    raise PermissionError("no")\n')
    assert s["params"] == [] and s["attributes_written"] == ["self.locked"]
    assert s["writes"] == ["COUNT"] and s["raises"] == ["PermissionError"] and s["reads"] == []


def test_decorated_comprehension_and_builtins():
    s = summary("@cache\ndef f(xs):\n    return sum(i.v for i in xs) + len(xs) + K\n")
    assert s["params"] == ["xs"] and s["reads"] == ["K"] and s["attributes_read"] == ["i.v"]
    assert s["calls"] == ["len", "sum"]


def test_class_body_and_nothing_is_empty():
    assert summary("class A:\n    x = 1\n") == {}
    assert summary("x = 1\n") == {}
