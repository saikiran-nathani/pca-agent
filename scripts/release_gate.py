#!/usr/bin/env python3
"""The release gate: prove the built wheel works installed, away from the checkout.

It copies the tracked and untracked-unignored files to a temp dir, builds an sdist and a wheel
offline, checks the wheel's five assets and its Requires-Dist, then for each Python (default 3.12
then 3.14) installs the wheel into a fresh venv and as a uv tool, checks that the installed metadata,
`pca --version` and `pca doctor` all name the checkout's version, and drives that venv's `pca` by
absolute path through `--help`, `doctor --build`, `doctor`, `fix`, `promote` and `revert` on a
fixture repository, answered by an in-process scripted Ollama-compatible server.

Usage: release_gate.py [--python VER]... [--online] [--live-model NAME] [--json] [--keep]

One line per step (or one JSON object at the end with --json); the first failure stops the run.
Exit codes: 0 every step passed, 1 a step failed, 2 a usage or environment error.
Never downloads unless --online. Stdlib only; never imports pca.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import zipfile
from collections.abc import Callable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
PYTHONS = ("3.12", "3.14")
SCRIPTED_MODEL = "pca-scripted"
OLLAMA_URL = "http://127.0.0.1:11434"
ASSETS = ("scripts/run-in-container.sh", "docker/Dockerfile", "docker/entrypoint.sh",
          "docker/node.Dockerfile", "docker/rust.Dockerfile")
ASSETS_IN_WHEEL = "pca/_assets/"
RUNNER = "scripts/run-in-container.sh"
SELECTOR = "tests/test_calc.py::test_add"
EVIDENCE_KEY = "tests.test_calc::test_add"  # how pca names that test in state.json["evidence"]
CALC = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
TEST_CALC = "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n"
FIXED_CODE = "def add(a, b):\n    return a + b"           # the code inside the scripted EDIT block
PCA_STEPS = ("help", "version", "doctor-build", "doctor", "fix", "promote", "revert")  # TMP/venv-VER/bin/pca


class StepFailed(Exception):
    """A step failed; the report already names it."""


class Planned(NamedTuple):
    name: str
    argv: list[str]
    env: dict[str, str]          # added to clean_env(...) for this step only; {} for most


# ---------------------------------------------------------------------------- pure functions


def checkout_stamp(root: Path) -> str:
    h = hashlib.sha256()
    h.update((root / "docker" / "Dockerfile").read_bytes())
    h.update((root / "docker" / "entrypoint.sh").read_bytes())
    return h.hexdigest()[:16]


def files_to_copy(repo: Path, git: str = "git") -> list[str]:
    out = subprocess.run([git, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         cwd=repo, capture_output=True, check=True).stdout.decode()
    return sorted({rel for rel in out.split("\0") if rel and os.path.lexists(repo / rel)})


def copy_tree(repo: Path, dst: Path, rels: list[str]) -> int:
    n = 0
    for rel in rels:
        src = repo / rel
        target = dst / rel
        if src.is_symlink():
            target.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(src), target)
        elif src.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
        else:
            continue
        n += 1
    return n


def project_version(root: Path) -> str:
    """`__version__` from ROOT/src/pca/_version.py, read without importing it (H4: the one source)."""
    for node in ast.parse((root / "src" / "pca" / "_version.py").read_text()).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "__version__" for t in node.targets):
            return str(ast.literal_eval(node.value))
    raise ValueError(f"no __version__ in {root / 'src' / 'pca' / '_version.py'}")


def version_problems(wheel: Path, zf: zipfile.ZipFile, version: str) -> list[str]:
    """H4 (review C1): the wheel's file name, its METADATA and its pca/_version.py all name `version`,
    and it is not the 0.0.0 placeholder."""
    problems: list[str] = []
    if version == "0.0.0":
        problems.append("version 0.0.0 is the placeholder, not a release")
    if not wheel.name.startswith(f"pca-{version}-"):
        problems.append(f"wheel {wheel.name} is not version {version}")
    names = set(zf.namelist())
    metas = [n for n in names if n.endswith(".dist-info/METADATA")]
    if metas and f"Version: {version}" not in zf.read(metas[0]).decode().splitlines():
        problems.append(f"METADATA does not say Version: {version}")
    if "pca/_version.py" not in names:
        problems.append("pca/_version.py missing")
    elif f'__version__ = "{version}"' not in zf.read("pca/_version.py").decode():
        problems.append(f"pca/_version.py does not say {version}")
    return problems


def wheel_problems(wheel: Path, root: Path, dependencies: list[str], version: str | None = None) -> list[str]:
    problems: list[str] = []
    with zipfile.ZipFile(wheel) as zf:
        if version is not None:
            problems += version_problems(wheel, zf, version)
        infos = [i for i in zf.infolist() if not i.is_dir()]
        for info in infos:
            if stat.S_ISLNK(info.external_attr >> 16):
                problems.append(f"{info.filename} is a link entry")
        by_name = {i.filename: i for i in infos}
        for rel in ASSETS:
            if ASSETS_IN_WHEEL + rel not in by_name:
                problems.append(f"pca/_assets/{rel} missing")
        for name in by_name:
            if name.startswith(ASSETS_IN_WHEEL):
                rel = name[len(ASSETS_IN_WHEEL):]
                if rel not in ASSETS:
                    problems.append(f"pca/_assets/{rel} is not one of the five assets")
        for rel in ASSETS:
            info = by_name.get(ASSETS_IN_WHEEL + rel)
            if info is None or stat.S_ISLNK(info.external_attr >> 16):
                continue
            if zf.read(info) != (root / rel).read_bytes():
                problems.append(f"{info.filename} differs from the checkout's {rel}")
        runner = by_name.get(ASSETS_IN_WHEEL + RUNNER)
        if runner is not None:
            mode = runner.external_attr >> 16
            if mode & 0o777 != 0o755:
                problems.append(f"pca/_assets/{RUNNER} mode is {oct(mode & 0o777)}, want 0o755")
        metas = [n for n in by_name if n.endswith(".dist-info/METADATA")]
        if not metas:
            problems.append("no .dist-info/METADATA")
        else:
            text = zf.read(metas[0]).decode()
            requires = [ln[len("Requires-Dist: "):].strip() for ln in text.splitlines()
                        if ln.startswith("Requires-Dist: ")]

            def norm(d: str) -> str:
                return d.replace(" ", "").replace("_", "-").lower()

            if sorted(norm(x) for x in requires) != sorted(norm(x) for x in dependencies):
                problems.append(f"Requires-Dist {sorted(requires)} != pyproject dependencies "
                                f"{sorted(dependencies)}")
    return problems


def dependencies(root: Path) -> list[str]:
    return tomllib.loads((root / "pyproject.toml").read_text())["project"]["dependencies"]


def snapshot(directory: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(directory):
        if ".git" in dirnames:
            dirnames.remove(".git")
        for fn in filenames:
            path = Path(dirpath) / fn
            key = path.relative_to(directory).as_posix()
            data = (b"link:" + os.readlink(path).encode() if path.is_symlink()
                    else path.read_bytes())
            out[key] = hashlib.sha256(data).hexdigest()
    return out


def changed(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def make_fixture(path: Path, git: str) -> None:
    path.mkdir(parents=True)
    (path / "calc.py").write_text(CALC)
    (path / "tests").mkdir()
    (path / "tests" / "test_calc.py").write_text(TEST_CALC)
    for argv in ([git, "init", "-q"], [git, "add", "-A"],
                 [git, "-c", "user.name=gate", "-c", "user.email=gate@localhost",
                  "commit", "-qm", "fixture"]):
        subprocess.run(argv, cwd=path, check=True, capture_output=True)


def clean_env(base: Mapping[str, str], tmp: Path) -> dict[str, str]:
    env = {k: v for k, v in base.items()
           if k not in ("PYTHONPATH", "VIRTUAL_ENV") and not k.startswith("PCA_")}
    env["PCA_RUNS"] = str(tmp / "runs")
    return env


def endpoint(live_model: str | None, port: int | None) -> tuple[str, str]:
    if live_model:
        return OLLAMA_URL, live_model
    return f"http://127.0.0.1:{port}", SCRIPTED_MODEL


def run_id(fix_json: dict) -> str:
    if "final_diff" in fix_json:
        return os.path.dirname(fix_json["final_diff"])
    if fix_json.get("run_dir"):
        return fix_json["run_dir"]
    raise ValueError("pca fix printed neither final_diff nor run_dir")


def build_argv(uv: str, copy: Path, dist: Path, *, online: bool) -> list[str]:
    return [uv, "build", *([] if online else ["--offline"]), "--out-dir", str(dist), str(copy)]


def plan(uv: str, ver: str, tmp: Path, wheel: Path, *, online: bool, url: str, model: str,
         run: str = "RUN") -> list[Planned]:
    off = [] if online else ["--offline"]
    venv = tmp / f"venv-{ver}"
    py = str(venv / "bin" / "python")
    pca = str(venv / "bin" / "pca")
    fixture = tmp / f"fixture-{ver}"
    return [
        Planned("venv", [uv, "venv", *off, "--python", ver, str(venv)], {}),
        Planned("install", [uv, "pip", "install", *off, "--python", py, str(wheel)], {}),
        Planned("tool-install", [uv, "tool", "install", *off, "--python", ver, str(wheel)],
                {"UV_TOOL_DIR": str(tmp / f"tools-{ver}"),
                 "UV_TOOL_BIN_DIR": str(tmp / f"toolbin-{ver}")}),
        Planned("tool-help", [str(tmp / f"toolbin-{ver}" / "pca"), "--help"], {}),
        Planned("help", [pca, "--help"], {}),
        Planned("import", [py, "-c",
                           "import sys, pca; print(sys.version.split()[0]); print(pca.__file__)"], {}),
        # H4 (design review D23): the installed package names the version, not only the wheel. clean_env
        # drops every PCA_* variable, so `pca --version` runs without PCA_COMMIT: "(commit unknown)".
        Planned("dist-version", [py, "-c", "import importlib.metadata as m; print(m.version('pca'))"], {}),
        Planned("version", [pca, "--version"], {}),
        Planned("doctor-build",
                [pca, "doctor", "--build", "--json", "--url", url, "--model", model], {}),
        Planned("doctor", [pca, "doctor", "--json", "--url", url, "--model", model], {}),
        Planned("fix", [pca, "fix", SELECTOR, "--json", "--repo", str(fixture),
                        "--url", url, "--model", model], {}),
        Planned("promote", [pca, "promote", run, "--json"], {}),
        Planned("revert", [pca, "revert", run, "--json"], {}),
    ]


_SPAN_HEAD = re.compile(r"^\[(\d+)\] \S+:\d+-\d+ ", re.M)
_BLOCK = re.compile(r"^[ \t]*(`{3,})[\w+-]*[ \t]*\n(.*?)^[ \t]{0,3}\1[ \t]*$", re.M | re.S)
FENCE = "`" * 3


def scripted_answer(prompt: str) -> str | None:
    heads = list(_SPAN_HEAD.finditer(prompt))
    for i, h in enumerate(heads):
        segment = prompt[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(prompt)]
        block = _BLOCK.search(segment)
        if block and "def add(" in block.group(2):
            return f"EDIT {int(h.group(1))}\n{FENCE}python\n{FIXED_CODE}\n{FENCE}\n"
    return None


# ---------------------------------------------------------------------------- scripted server


def prompt_of(body: object) -> str:
    if isinstance(body, dict) and isinstance(body.get("messages"), list):
        return "\n".join(str(m.get("content", "")) for m in body["messages"] if isinstance(m, dict))
    return ""


class ScriptedHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _reply(self, code: int, obj: dict, body: object = None) -> None:
        data = json.dumps(obj).encode()
        self.server.requests.append(  # logged before the reply, so a client never outruns the log
            {"method": self.command, "path": self.path, "body": body, "status": code})
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        m = self.server.model
        if self.path == "/api/version":
            self._reply(200, {"version": "0.0.0-pca-scripted"})
        elif self.path == "/api/tags":
            self._reply(200, {"models": [{"name": f"{m}:latest", "model": f"{m}:latest"}]})
        else:
            self._reply(404, {"error": f"pca-scripted does not serve GET {self.path}"})

    def do_POST(self):
        m = self.server.model
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if self.path != "/api/chat":
            self._reply(404, {"error": f"pca-scripted does not serve POST {self.path}"}, body)
            return
        if (body.get("model") if isinstance(body, dict) else None) not in (m, f"{m}:latest"):
            self._reply(404, {"error": "model not found"}, body)
            return
        answer = scripted_answer(prompt_of(body))
        if answer is None:
            self._reply(500, {"error": "pca-scripted: no span in the prompt holds def add("}, body)
            return
        self._reply(200, {"model": m, "message": {"role": "assistant", "content": answer},
                          "done": True, "done_reason": "stop", "prompt_eval_count": 0,
                          "eval_count": 0, "prompt_eval_duration": 0, "eval_duration": 0}, body)


def start_server(model: str = SCRIPTED_MODEL) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), ScriptedHandler)
    server.model = model
    server.requests = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------------------- recorder, runner


def new_report() -> dict:
    return {"ok": False, "failed": None,
            "build": {"seconds": 0.0, "sdist": None, "wheel": None, "assets": [], "steps": []},
            "stamp": {"checkout": None, "installed": None}, "pythons": []}


def record(report: dict, python: str, name: str, fn: Callable[[], tuple[bool, str]],
           emit: Callable[[str], None]) -> str:
    t0 = time.monotonic()
    try:
        ok, evidence = fn()
    except Exception as e:
        ok, evidence = False, f"{type(e).__name__}: {e}"
    dt = time.monotonic() - t0
    step = {"name": name, "ok": ok, "seconds": round(dt, 1), "evidence": evidence}
    if python == "build":
        report["build"]["steps"].append(step)
        report["build"]["seconds"] = round(report["build"]["seconds"] + dt, 1)
    else:
        entry = next((p for p in report["pythons"] if p["python"] == python), None)
        if entry is None:
            entry = {"python": python, "version": None, "steps": []}
            report["pythons"].append(entry)
        entry["steps"].append(step)
    one_line = evidence.replace("\n", " | ")[:300]
    emit(f"{'PASS' if ok else 'FAIL'}  {python}  {name}  {round(dt, 1)}s  {one_line}")
    if not ok:
        report["failed"] = {"python": python, "step": name}
        raise StepFailed(name)
    return evidence


def run_cmd(argv: list[str], env: Mapping[str, str], cwd: Path,
            timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, env=dict(env), cwd=cwd, capture_output=True, text=True,
                          timeout=timeout)


def find_tools() -> dict[str, str]:
    home_uv = Path.home() / ".local" / "bin" / "uv"
    found = {"uv": shutil.which("uv") or (str(home_uv) if home_uv.is_file() else None),
             "git": shutil.which("git"), "docker": shutil.which("docker")}
    for name, path in found.items():
        if not path:
            raise RuntimeError(f"{name} not found on PATH")
    return found  # type: ignore[return-value]


def _exit_evidence(cp: subprocess.CompletedProcess[str]) -> str:
    return f"exit {cp.returncode}: " + (cp.stderr or cp.stdout or "")[-1500:]


def _timeout_for(name: str) -> float:
    if name == "doctor-build":
        return 1800
    if name in ("fix", "promote"):
        return 900
    if name in ("venv", "install", "tool-install"):
        return 600
    return 120


def run_gate(args: argparse.Namespace, tools: dict[str, str], tmp: Path, report: dict,
             emit: Callable[[str], None]) -> None:
    uv, git = tools["uv"], tools["git"]
    env0 = clean_env(os.environ, tmp)
    copy, dist = tmp / "copy", tmp / "dist"

    def rec(python: str, name: str, fn: Callable[[], tuple[bool, str]]) -> str:
        return record(report, python, name, fn, emit)

    # ---- build steps
    def do_copy() -> tuple[bool, str]:
        n = copy_tree(ROOT, copy, files_to_copy(ROOT, git))
        return n > 0, f"{n} files"

    def do_build() -> tuple[bool, str]:
        cp = run_cmd(build_argv(uv, copy, dist, online=args.online), env0, tmp, 600)
        if cp.returncode != 0:
            return False, _exit_evidence(cp)
        sdists, wheels = sorted(dist.glob("*.tar.gz")), sorted(dist.glob("*.whl"))
        names = [p.name for p in sdists + wheels]
        return len(sdists) == 1 and len(wheels) == 1, ", ".join(names) or "no artefacts"

    rec("build", "copy", do_copy)
    rec("build", "build", do_build)
    wheel = next(dist.glob("*.whl"))

    def do_wheel() -> tuple[bool, str]:
        version = project_version(ROOT)
        problems = wheel_problems(wheel, ROOT, dependencies(ROOT), version)
        if problems:
            return False, "; ".join(problems)
        return True, f"version {version}, {len(ASSETS)} assets, runner 0755, Requires-Dist matches"

    rec("build", "wheel", do_wheel)
    with zipfile.ZipFile(wheel) as zf:
        infos = zf.infolist()
        report["build"]["wheel"] = {"name": wheel.name, "bytes": wheel.stat().st_size,
                                    "files": len(infos)}
        report["build"]["assets"] = sorted(
            i.filename for i in infos
            if i.filename.startswith(ASSETS_IN_WHEEL) and not i.is_dir())
    report["build"]["sdist"] = next(dist.glob("*.tar.gz")).name
    report["stamp"]["checkout"] = checkout_stamp(ROOT)

    server = None if args.live_model else start_server()
    try:
        port = server.server_address[1] if server else None
        url, model = endpoint(args.live_model, port)
        for ver in args.python or list(PYTHONS):
            _run_python(args, uv, git, ver, tmp, wheel, url, model, env0, server, report, emit)
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


def _run_python(args, uv, git, ver, tmp, wheel, url, model, env0, server, report, emit) -> None:
    steps = {s.name: s for s in plan(uv, ver, tmp, wheel, online=args.online, url=url, model=model)}
    venv = tmp / f"venv-{ver}"
    fixture = tmp / f"fixture-{ver}"
    state: dict = {}
    version = project_version(ROOT)  # H4 (design review D23): what the installed package must report

    def run(name: str, planned: Planned | None = None) -> subprocess.CompletedProcess[str]:
        p = planned or steps[name]
        return run_cmd(p.argv, {**env0, **p.env}, tmp, _timeout_for(name))

    def simple(name: str, extra: Callable[[subprocess.CompletedProcess[str]], tuple[bool, str]]
               | None = None) -> Callable[[], tuple[bool, str]]:
        def fn() -> tuple[bool, str]:
            cp = run(name)
            if cp.returncode != 0:
                return False, _exit_evidence(cp)
            if extra is None:
                return True, "exit 0"
            return extra(cp)
        return fn

    def rec(name: str, fn: Callable[[], tuple[bool, str]]) -> str:
        return record(report, ver, name, fn, emit)

    def after_venv(_cp):
        ok = (venv / "bin" / "python").exists()
        return ok, "exit 0" if ok else "venv has no bin/python"

    def after_install(_cp):
        ok = (venv / "bin" / "pca").exists()
        return ok, "exit 0" if ok else "install left no bin/pca"

    def after_help(cp):
        ok = "usage: pca" in cp.stdout
        return ok, "exit 0" if ok else f"no 'usage: pca' in stdout: {cp.stdout[:200]!r}"

    def after_import(cp):
        lines = cp.stdout.splitlines()
        if len(lines) < 2 or not lines[0].startswith(f"{ver}."):
            return False, f"python version is not {ver}.x: {cp.stdout[:200]!r}"
        entry = next((p for p in report["pythons"] if p["python"] == ver), None)
        if entry is not None:
            entry["version"] = lines[0]
        if not Path(lines[1]).resolve().is_relative_to(venv.resolve()):
            return False, f"pca imported from outside the venv: {lines[1]}"
        return True, f"{lines[0]} {lines[1]}"

    def after_dist_version(cp):
        got = cp.stdout.strip()
        if got != version:
            return False, f"installed metadata says version {got!r}, want {version}"
        return True, f"installed metadata version {got}"

    def after_version(cp):
        got, want = cp.stdout.strip(), f"pca {version} (commit unknown)"
        if got != want:
            return False, f"pca --version printed {got!r}, want {want!r}"
        return True, got

    def doctor_fn(name: str, check_stamp: bool) -> Callable[[], tuple[bool, str]]:
        def fn() -> tuple[bool, str]:
            cp = run(name)
            if cp.returncode != 0:
                return False, _exit_evidence(cp)
            data = json.loads(cp.stdout)
            if data.get("ok") is not True:
                bad = [c.get("name") + ": " + str(c.get("detail"))
                       for c in data.get("checks", []) if not c.get("ok")]
                return False, "doctor not ok: " + "; ".join(bad)
            checks = {c.get("name"): c for c in data.get("checks", [])}
            mode = (checks.get("pca") or {}).get("data", {}).get("mode")
            stamp = (checks.get("assets") or {}).get("data", {}).get("stamp")
            if check_stamp:
                if mode != "installed":
                    return False, f"pca mode is {mode!r}, want 'installed'"
                if stamp != report["stamp"]["checkout"]:
                    return False, (f"installed stamp {stamp!r} != checkout stamp "
                                   f"{report['stamp']['checkout']!r}")
                report["stamp"]["installed"] = stamp
                reported = (checks.get("pca") or {}).get("data", {}).get("version")
                if reported != version:  # H4 (design review D23)
                    return False, f"doctor reports version {reported!r}, want {version}"
            return True, f"ok, mode {mode}, stamp {stamp}"
        return fn

    def do_fix() -> tuple[bool, str]:
        make_fixture(fixture, git)
        state["orig"] = snapshot(fixture)
        n0 = len(server.requests) if server else 0
        cp = run("fix")
        if cp.returncode != 0:
            return False, _exit_evidence(cp)
        data = json.loads(cp.stdout)
        if data.get("status") != "fixed":
            return False, f"status {data.get('status')!r}: {data.get('detail')}"
        state["run"] = rid = run_id(data)
        ev = json.loads((Path(rid) / "state.json").read_text()).get("evidence", {})
        before, after = ev.get("before", {}), ev.get("after", {})
        if before.get(EVIDENCE_KEY) != "fail" or after.get(EVIDENCE_KEY) != "pass":
            return False, f"evidence before {before} after {after}"
        if snapshot(fixture) != state["orig"]:
            return False, "fixture changed: " + ", ".join(changed(state["orig"], snapshot(fixture)))
        if server is not None:
            new = server.requests[n0:]
            if len(new) != 1 or new[0]["path"] != "/api/chat":
                return False, f"expected exactly one /api/chat, got {[r['path'] for r in new]}"
            if "def add(" not in prompt_of(new[0]["body"]):
                return False, "the chat prompt did not hold def add("
            if any(r["status"] == 404 for r in new):
                return False, "the scripted server answered 404"
        return True, f"fixed in {rid}"

    def do_promote() -> tuple[bool, str]:
        planned = next(s for s in plan(uv, ver, tmp, wheel, online=args.online, url=url,
                                       model=model, run=state["run"]) if s.name == "promote")
        cp = run("promote", planned)
        if cp.returncode != 0:
            return False, _exit_evidence(cp)
        data = json.loads(cp.stdout)
        if data.get("status") != "verified" or data.get("files") != ["calc.py"]:
            return False, f"status {data.get('status')!r} files {data.get('files')}: " \
                          f"{data.get('detail')}"
        diff = changed(state["orig"], snapshot(fixture))
        if diff != ["calc.py"]:
            return False, f"changed files {diff}, want ['calc.py']"
        if (fixture / "calc.py").read_text() != FIXED:
            return False, "calc.py is not the fixed text"
        return True, str(data.get("detail", ""))

    def do_revert() -> tuple[bool, str]:
        planned = next(s for s in plan(uv, ver, tmp, wheel, online=args.online, url=url,
                                       model=model, run=state["run"]) if s.name == "revert")
        cp = run("revert", planned)
        if cp.returncode != 0:
            return False, _exit_evidence(cp)
        data = json.loads(cp.stdout)
        if data.get("status") != "reverted":
            return False, f"status {data.get('status')!r}: {data.get('detail')}"
        if snapshot(fixture) != state["orig"]:
            return False, "fixture not restored: " + ", ".join(
                changed(state["orig"], snapshot(fixture)))
        return True, "fixture restored"

    rec("venv", simple("venv", after_venv))
    rec("install", simple("install", after_install))
    rec("tool-install", simple("tool-install"))
    rec("tool-help", simple("tool-help"))
    rec("help", simple("help", after_help))
    rec("import", simple("import", after_import))
    rec("dist-version", simple("dist-version", after_dist_version))
    rec("version", simple("version", after_version))
    rec("doctor-build", doctor_fn("doctor-build", False))
    rec("doctor", doctor_fn("doctor", True))
    rec("fix", do_fix)
    rec("promote", do_promote)
    rec("revert", do_revert)


def main(argv: list[str] | None = None, *, out=None) -> int:
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="release_gate.py", description=__doc__.splitlines()[0])
    p.add_argument("--python", action="append", default=None, metavar="VER")  # default 3.12 then 3.14
    p.add_argument("--online", action="store_true")      # uv may use the network: CI only
    p.add_argument("--live-model", default=None, metavar="NAME")
    p.add_argument("--json", action="store_true")
    p.add_argument("--keep", action="store_true")
    args = p.parse_args(argv)          # a usage error exits 2 through argparse
    for ver in args.python or []:
        if not re.fullmatch(r"3\.\d+", ver):
            p.error(f"--python takes a version like 3.12, not {ver!r}")   # exit 2
    try:
        tools = find_tools()
    except RuntimeError as e:
        print(json.dumps({"ok": False, "error": str(e)}) if args.json else f"ERROR  {e}", file=out)
        return 2

    report, tmp = new_report(), Path(tempfile.mkdtemp(prefix="pca-gate-"))
    emit = (lambda _line: None) if args.json else (lambda line: print(line, file=out, flush=True))
    try:
        run_gate(args, tools, tmp, report, emit)   # starts and stops the scripted server itself
    except StepFailed:
        pass
    finally:
        if args.keep:
            report["tmp"] = str(tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    report["ok"] = report["failed"] is None
    if args.json:
        print(json.dumps(report), file=out)
    elif report["ok"]:
        k = len(report["build"]["steps"]) + sum(len(x["steps"]) for x in report["pythons"])
        print(f"release gate: ok ({k} steps)", file=out)
    else:
        print(f"release gate: FAILED at {report['failed']['python']} {report['failed']['step']}",
              file=out)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
