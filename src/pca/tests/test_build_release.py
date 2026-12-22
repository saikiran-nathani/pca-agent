"""D6: scripts/build_release.py, the release wheel set and its SHA-256 manifest. Host only: pip and uv are
never run (every subprocess goes through a fake `run`), nothing is downloaded, pca is never imported."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "build_release.py"
_spec = importlib.util.spec_from_file_location("build_release", SCRIPT)
br = importlib.util.module_from_spec(_spec)
sys.modules["build_release"] = br
_spec.loader.exec_module(br)

VERSION = br.project_version(br.ROOT)
DEPS = ["httpx>=0.27", "tree-sitter==0.26.1", "tree-sitter-python==0.25.0", "tree-sitter-javascript==0.25.0",
        "tree-sitter-typescript==0.23.2", "tree-sitter-rust==0.24.2"]
PINS = {"httpx": "0.29.0", "tree-sitter": "0.26.1", "tree-sitter-python": "0.25.0",
        "tree-sitter-javascript": "0.25.0", "tree-sitter-typescript": "0.23.2", "tree-sitter-rust": "0.24.2"}
GOOD_CAPS = {"protocol": 1, "pca_version": "0.10.0", "python": "3.12.13", "languages": ["python", "typescript"],
             "docker": {"reachable": False, "detail": "x", "server": None}, "features": ["verify-patch"]}


def fake_dist(dist: Path, version: str = "0.10.0") -> Path:
    """A dist/ as build() leaves it before the manifest: the pca wheel and two wheels per target."""
    dist.mkdir(parents=True, exist_ok=True)
    (dist / f"pca-{version}-py3-none-any.whl").write_bytes(b"pca wheel " + version.encode())
    for target in br.TARGETS:
        d = dist / "deps" / target
        d.mkdir(parents=True)
        (d / "idna-3.22-py3-none-any.whl").write_bytes(b"idna")
        (d / f"tree_sitter-0.26.1-{target}.whl").write_bytes(f"tree-sitter for {target}".encode())
    return dist


def with_manifest(dist: Path, version: str = "0.10.0") -> Path:
    br.write_manifest(dist, version, br.collect(dist))
    return dist


def ok(argv: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(argv, 0, "", "")


class FakeRun:
    """Stands in for subprocess.run: `uv build` writes the pca wheel into --out-dir, `pip download` writes two
    wheels into --dest. `fail` names a label fragment ("windows-x64") whose download exits 1."""

    def __init__(self, version: str = VERSION, fail: str | None = None):
        self.calls: list[list[str]] = []
        self.version, self.fail = version, fail

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if argv[1:3] == ["-m", "pip"] and argv[3] == "--version":
            return ok(argv)
        if argv[1] == "build":
            out = Path(argv[argv.index("--out-dir") + 1])
            (out / f"pca-{self.version}-py3-none-any.whl").write_bytes(b"pca")
            return ok(argv)
        dest = Path(argv[argv.index("--dest") + 1])
        if self.fail and dest.name == self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "ERROR: no matching distribution")
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "idna-3.22-py3-none-any.whl").write_bytes(b"idna")
        (dest / f"tree_sitter-0.26.1-{dest.name}.whl").write_bytes(dest.name.encode())
        return ok(argv)


def boom(argv, **kwargs):
    raise AssertionError(f"nothing may run here, ran {argv}")


# ---------------------------------------------------------------------------- targets and pins


def test_targets_are_exactly_macos_arm64_windows_x64_linux_x64():
    assert list(br.TARGETS) == ["macos-arm64", "windows-x64", "linux-x64"]
    assert br.TARGETS["macos-arm64"] == ("macosx_11_0_arm64",)
    assert br.TARGETS["windows-x64"] == ("win_amd64",)
    assert br.TARGETS["linux-x64"][0] == "manylinux_2_28_x86_64"
    assert all(t.startswith("manylinux") and t.endswith("_x86_64") for t in br.TARGETS["linux-x64"])
    assert br.TARGET_PYTHON == "3.12"


def test_read_pins_takes_exact_pins_and_skips_comments():
    text = "# head\n\nhttpx==0.29.0   # trailing\nTree_Sitter==0.26.1\n"
    assert br.read_pins(text) == {"httpx": "0.29.0", "tree-sitter": "0.26.1"}


@pytest.mark.parametrize("line", ["httpx>=0.27", "httpx", "httpx==", "-e .", "httpx==0.29.0 --hash=sha256:ab"])
def test_read_pins_refuses_anything_but_name_equals_version(line):
    with pytest.raises(ValueError, match="not an exact pin"):
        br.read_pins(line + "\n")


def test_read_pins_refuses_a_name_pinned_twice():
    with pytest.raises(ValueError, match="pinned twice"):
        br.read_pins("idna==3.22\nIDNA==3.21\n")


def test_pin_problems_accepts_pins_pyproject_allows():
    assert br.pin_problems(PINS, DEPS) == []


def test_pin_problems_names_a_missing_a_moved_and_a_too_old_pin():
    pins = dict(PINS, **{"tree-sitter": "0.27.0", "httpx": "0.26.9"})
    del pins["tree-sitter-rust"]
    problems = br.pin_problems(pins, DEPS)
    assert problems == ["httpx==0.26.9 does not satisfy pyproject.toml's httpx>=0.27",
                        "tree-sitter is 0.26.1 in pyproject.toml but 0.27.0 in requirements/release.txt",
                        "tree-sitter-rust is not pinned in requirements/release.txt"]


def test_pin_problems_refuses_a_specifier_it_cannot_check():
    assert br.pin_problems(PINS, ["httpx~=0.27"]) == [
        "dependency 'httpx~=0.27' uses a specifier this script does not check (== or >= only)"]


def test_the_repository_release_pins_cover_pyproject_dependencies():
    pins = br.read_pins((br.ROOT / "requirements" / "release.txt").read_text())
    assert br.pin_problems(pins, br.dependencies(br.ROOT)) == []
    assert {"anyio", "certifi", "h11", "httpcore", "idna", "typing-extensions"} <= set(pins)


# ---------------------------------------------------------------------------- commands and plan


def test_download_cmd_is_binary_only_no_deps_cp312_for_every_tag():
    argv = br.download_cmd("/py", Path("/r/requirements/release.txt"), Path("/d/linux-x64"),
                           br.TARGETS["linux-x64"])
    assert argv[:4] == ["/py", "-m", "pip", "download"]
    assert "--no-deps" in argv and "--only-binary=:all:" in argv
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--platform"] == list(br.TARGETS["linux-x64"])
    assert argv[argv.index("--python-version") + 1] == "3.12"
    assert argv[argv.index("--implementation") + 1] == "cp"
    assert [argv[i + 1] for i, a in enumerate(argv) if a == "--abi"] == ["cp312", "abi3", "none"]
    assert argv[-4:] == ["--dest", "/d/linux-x64", "-r", "/r/requirements/release.txt"]


def test_build_cmd_offline_flag():
    assert br.build_cmd("uv", Path("/r"), Path("/o"), offline=False) == [
        "uv", "build", "--wheel", "--out-dir", "/o", "/r"]
    assert br.build_cmd("uv", Path("/r"), Path("/o"), offline=True) == [
        "uv", "build", "--wheel", "--offline", "--out-dir", "/o", "/r"]


def test_plan_builds_then_downloads_once_per_target():
    steps = br.plan("uv", "/py", Path("/r"), Path("/o"), offline=False)
    assert [label for label, _ in steps] == ["build pca wheel", "download macos-arm64", "download windows-x64",
                                             "download linux-x64"]
    assert steps[2][1][steps[2][1].index("--dest") + 1] == str(Path("/o") / "deps" / "windows-x64")


# ---------------------------------------------------------------------------- manifest writer and verifier


def test_manifest_lists_every_wheel_with_platform_sha256_and_size(tmp_path):
    dist = with_manifest(fake_dist(tmp_path / "dist"))
    body = json.loads((dist / "manifest.json").read_text())
    assert body["version"] == "0.10.0" and body["python"] == "3.12"
    names = [e["name"] for e in body["files"]]
    assert names == sorted(names) and len(names) == 7
    first = {e["name"]: e for e in body["files"]}["pca-0.10.0-py3-none-any.whl"]
    assert first == {"name": "pca-0.10.0-py3-none-any.whl", "platform": "any", "size": 16,
                     "sha256": hashlib.sha256(b"pca wheel 0.10.0").hexdigest()}
    win = {e["name"]: e for e in body["files"]}["deps/windows-x64/tree_sitter-0.26.1-windows-x64.whl"]
    assert win["platform"] == "windows-x64" and len(win["sha256"]) == 64


def test_verify_passes_an_untouched_dist(tmp_path):
    assert br.verify(with_manifest(fake_dist(tmp_path / "dist"))) == []


def test_verify_fails_a_tampered_file_of_the_same_size(tmp_path):
    dist = with_manifest(fake_dist(tmp_path / "dist"))
    victim = dist / "deps" / "linux-x64" / "tree_sitter-0.26.1-linux-x64.whl"
    data = bytearray(victim.read_bytes())
    data[0] ^= 0xFF
    victim.write_bytes(bytes(data))
    assert br.verify(dist) == ["deps/linux-x64/tree_sitter-0.26.1-linux-x64.whl: sha256 does not match the manifest"]


def test_verify_fails_a_resized_and_a_missing_file(tmp_path):
    dist = with_manifest(fake_dist(tmp_path / "dist"))
    (dist / "deps" / "macos-arm64" / "idna-3.22-py3-none-any.whl").write_bytes(b"idna!")
    (dist / "deps" / "windows-x64" / "idna-3.22-py3-none-any.whl").unlink()
    problems = br.verify(dist)
    assert "deps/macos-arm64/idna-3.22-py3-none-any.whl: size 5, manifest says 4" in problems
    assert "deps/macos-arm64/idna-3.22-py3-none-any.whl: sha256 does not match the manifest" in problems
    assert "deps/windows-x64/idna-3.22-py3-none-any.whl: missing" in problems


def test_verify_fails_a_wheel_the_manifest_does_not_list(tmp_path):
    dist = with_manifest(fake_dist(tmp_path / "dist"))
    (dist / "deps" / "linux-x64" / "evil-1.0-py3-none-any.whl").write_bytes(b"x")
    assert br.verify(dist) == ["deps/linux-x64/evil-1.0-py3-none-any.whl: on disk but not in the manifest"]


def test_verify_refuses_a_path_outside_dist(tmp_path):
    dist = with_manifest(fake_dist(tmp_path / "dist"))
    body = json.loads((dist / "manifest.json").read_text())
    body["files"].append({"name": "../outside.whl", "platform": "linux-x64", "sha256": "0" * 64, "size": 1})
    (dist / "manifest.json").write_text(json.dumps(body))
    assert br.verify(dist) == ["../outside.whl: not a plain relative path"]


def test_verify_wants_every_target_and_one_pca_wheel_of_the_manifest_version(tmp_path):
    dist = fake_dist(tmp_path / "dist")
    for wheel in (dist / "deps" / "windows-x64").iterdir():
        wheel.unlink()
    with_manifest(dist, version="0.11.0")
    problems = br.verify(dist)
    assert "want exactly one pca wheel of version '0.11.0', found ['0.10.0']" in problems
    assert "platforms ['any', 'linux-x64', 'macos-arm64'] != ['any', 'linux-x64', 'macos-arm64', 'windows-x64']" \
        in problems


def test_verify_reports_a_missing_or_broken_manifest(tmp_path):
    dist = fake_dist(tmp_path / "dist")
    assert br.verify(dist) == [f"manifest.json missing in {dist}"]
    (dist / "manifest.json").write_text("{not json")
    assert br.verify(dist)[0].startswith("manifest.json is not JSON")


# ---------------------------------------------------------------------------- capabilities


def test_capabilities_problems_accepts_an_installed_release():
    assert br.capabilities_problems(GOOD_CAPS, "0.10.0") == []


def test_capabilities_problems_names_each_wrong_field():
    caps = dict(GOOD_CAPS, protocol=2, pca_version="0.9.0", python="3.14.0", languages=[], features=[])
    assert br.capabilities_problems(caps, "0.10.0") == [
        "protocol is 2, want 1", "pca_version is '0.9.0', want '0.10.0'", "python is '3.14.0', want 3.12.x",
        "languages [] lacks python (the grammar wheels did not load)", "features [] lacks verify-patch"]
    assert br.capabilities_problems(["not", "a", "dict"], "0.10.0") == ["capabilities output is not a JSON object"]


# ---------------------------------------------------------------------------- build() and main(), pip mocked


def test_build_with_mocked_pip_writes_a_manifest_that_verifies(tmp_path):
    run, dist = FakeRun(), tmp_path / "dist"
    lines: list[str] = []
    assert br.build(br.ROOT, dist, uv="uv", python="/py", offline=True, run=run, emit=lines.append) == []
    assert [c[1] for c in run.calls] == ["build", "-m", "-m", "-m"]
    assert all("--no-deps" in c for c in run.calls[1:])
    body = json.loads((dist / "manifest.json").read_text())
    assert body["version"] == VERSION and len(body["files"]) == 7
    assert sum(line.startswith("RUN   ") for line in lines) == 4


def test_build_stops_at_a_failed_download_and_writes_no_manifest(tmp_path):
    run, dist = FakeRun(fail="windows-x64"), tmp_path / "dist"
    problems = br.build(br.ROOT, dist, uv="uv", python="/py", offline=True, run=run, emit=lambda _: None)
    assert problems == ["download windows-x64 exited 1: ERROR: no matching distribution"]
    assert len(run.calls) == 3 and not (dist / "manifest.json").exists()


def test_build_refuses_a_pca_wheel_of_another_version(tmp_path):
    run, dist = FakeRun(version="9.9.9"), tmp_path / "dist"
    problems = br.build(br.ROOT, dist, uv="uv", python="/py", offline=True, run=run, emit=lambda _: None)
    assert problems == [f"want pca-{VERSION}-py3-none-any.whl in {dist}, found ['pca-9.9.9-py3-none-any.whl']"]


def test_main_dry_run_prints_the_plan_and_runs_nothing(tmp_path):
    out, dist = io.StringIO(), tmp_path / "never"
    assert br.main(["--dry-run", "--out", str(dist)], out=out, run=boom) == 0
    text = out.getvalue()
    for label in ("build pca wheel", "download macos-arm64", "download windows-x64", "download linux-x64"):
        assert f"PLAN  {label}: " in text
    assert "--only-binary=:all:" in text and "write" in text
    assert not dist.exists()


def test_main_tag_must_be_v_version():
    out = io.StringIO()
    assert br.main(["--dry-run", "--tag", "v0.0.1"], out=out, run=boom) == 2
    assert f"is not v{VERSION}" in out.getvalue()
    assert br.main(["--dry-run", "--tag", f"v{VERSION}"], out=io.StringIO(), run=boom) == 0


def test_main_verify_exit_codes(tmp_path):
    dist = with_manifest(fake_dist(tmp_path / "dist"))
    assert br.main(["--verify", str(dist)], out=io.StringIO(), run=boom) == 0
    (dist / "pca-0.10.0-py3-none-any.whl").write_bytes(b"pca wheel 0.10.1")
    out = io.StringIO()
    assert br.main(["--verify", str(dist)], out=out, run=boom) == 1
    assert "FAIL  pca-0.10.0-py3-none-any.whl: sha256 does not match the manifest" in out.getvalue()


def test_main_check_capabilities_exit_codes(tmp_path):
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(GOOD_CAPS))
    bad.write_text("not json")
    args = ["--version", "0.10.0", "--check-capabilities"]
    assert br.main([*args, str(good)], out=io.StringIO(), run=boom) == 0
    assert br.main([*args, str(bad)], out=io.StringIO(), run=boom) == 1


def test_main_refuses_a_non_empty_out_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(br.shutil, "which", lambda name: f"/fake/{name}")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "stale.whl").write_bytes(b"x")
    out = io.StringIO()
    assert br.main(["--out", str(dist)], out=out, run=ok) == 2
    assert "is not empty" in out.getvalue()
