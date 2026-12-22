"""The sandbox module imports without `resource` (Windows host) and refuses to run model code without limits."""

import builtins
import importlib
import sys

import pytest


def test_executor_imports_without_resource_and_fails_closed(monkeypatch):
    real_import = builtins.__import__

    def no_resource(name, *args, **kwargs):
        if name == "resource":
            raise ImportError("no resource on this platform")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "pca.sandbox.executor", raising=False)
    monkeypatch.delitem(sys.modules, "resource", raising=False)
    monkeypatch.setattr(builtins, "__import__", no_resource)
    mod = importlib.import_module("pca.sandbox.executor")
    assert mod.resource is None
    with pytest.raises(RuntimeError, match="POSIX resource limits"):
        mod._limits(256, 5, 64, 10)
    monkeypatch.setattr(builtins, "__import__", real_import)
    monkeypatch.delitem(sys.modules, "pca.sandbox.executor", raising=False)
    importlib.import_module("pca.sandbox.executor")
