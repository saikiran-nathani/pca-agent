"""Phase 5.2: one rival agent on one labelled item, in a Linux container, through the logging proxy.

The rival gets what PCA's loop gets -- the failing test and its output -- and a fresh copy of the
item's checkout at /work. Its container runs the project's own environment image, so it can run the
tests, and has no network except an internal Docker network whose only other host is the logging
proxy (`pca.board.proxy`), which forwards to Ollama on the Mac and writes one record per call. The
container drops every capability, runs as an unprivileged user on a read-only root, and is killed
when its time is up: these agents run shell commands a small model wrote, with auto-approve on.

Its diff, test files left out, is then scored by the verifier `pca eval run` uses: the item's
failing tests must pass, and the whole suite must fail nothing it did not fail before.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

try:
    import resource
except ImportError:  # Windows has no getrusage: PCA's own CPU is not measured there, and cpu_s is None
    resource = None

RIVALS_DIR = Path(os.environ.get("PCA_RIVALS_DIR", str(Path.home() / ".cache/pca/rivals")))
NETWORK = "pca-board"
PROXY_IMAGE = "pca-sandbox:dev"  # stdlib Python is all the proxy needs
PROXY_PORT = 8080
UPSTREAM = "http://host.docker.internal:11434"  # Ollama on the Mac, as a container sees it
SRC = Path(__file__).resolve().parents[2]  # .../src, mounted read-only into the proxy container
HOME = "/home/runner"
DIFF_FILE = re.compile(r"^diff --git a/(.+?) b/", re.M)


@dataclass
class Launch:
    """How to start one rival: environment, files for its home directory, setup commands, argv."""

    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)  # path relative to $HOME -> content
    pre: list[list[str]] = field(default_factory=list)
    # (host, port) of the proxy, for an agent that only talks to Ollama at its default address: a
    # forwarder inside the container makes 127.0.0.1:11434 the proxy.
    forward: tuple[str, int] | None = None


# A TCP forwarder, standard library only, run inside a rival's container: listen on one address, pass
# every connection to another, and say when it is listening.
FORWARDER = '''import socket, sys, threading
lhost, lport, rhost, rport = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
ready = sys.argv[5] if len(sys.argv) > 5 else "/tmp/pca-fwd.ready"
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind((lhost, lport))
srv.listen(64)
open(ready, "w").close()
def pipe(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
def serve(c):
    try:
        u = socket.create_connection((rhost, rport))
    except OSError:
        c.close()
        return
    threading.Thread(target=pipe, args=(c, u), daemon=True).start()
    threading.Thread(target=pipe, args=(u, c), daemon=True).start()
while True:
    c, _ = srv.accept()
    threading.Thread(target=serve, args=(c,), daemon=True).start()
'''


@dataclass(frozen=True)
class Rival:
    name: str
    version: str
    binary: str  # relative to RIVALS_DIR
    launch: Callable[[str, str, str, int], Launch]  # (model, proxy url, prompt, timeout s)
    # For a rival with no temperature setting of its own: the proxy sends its calls at this
    # temperature (DECISIONS B2, after calibration), and records the one it asked for.
    pin_temperature: float | None = None

    @property
    def mount(self) -> str:
        return f"/opt/rivals/{self.name}"


def _goose(model: str, proxy: str, prompt: str, timeout_s: int) -> Launch:
    return Launch(
        argv=["/opt/rivals/goose", "run", "--no-session", "--no-profile", "--with-builtin",
              "developer", "--max-turns", "60", "-t", prompt],
        env={"GOOSE_PROVIDER": "ollama", "GOOSE_MODEL": model, "OLLAMA_HOST": proxy,
             "GOOSE_MODE": "auto", "GOOSE_DISABLE_KEYRING": "1", "GOOSE_TELEMETRY_ENABLED": "false",
             "GOOSE_TEMPERATURE": "0"})  # one seed is enough only at 0; the proxy records what is sent


def _opencode(model: str, proxy: str, prompt: str, timeout_s: int) -> Launch:
    # The model's own options carry the temperature: probed 2026-11-30 through the proxy, `agent.build`
    # and `mode.build` temperatures are not sent; this one is.
    cfg = {"provider": {"ollama": {"npm": "@ai-sdk/openai-compatible", "name": "Ollama",
                                   "options": {"baseURL": f"{proxy}/v1"},
                                   "models": {model: {"name": model, "options": {"temperature": 0}}}}},
           "autoupdate": False, "share": "disabled"}
    return Launch(
        argv=["/opt/rivals/opencode", "run", "--pure", "--auto", "-m", f"ollama/{model}",
              "--format", "json", "--dir", "/work", prompt],
        files={".config/opencode/opencode.json": json.dumps(cfg, indent=2)})


def _cline(model: str, proxy: str, prompt: str, timeout_s: int) -> Launch:
    # Cline's Ollama provider takes no base URL from its CLI (`-b` is for OpenAI-style providers only)
    # and ignores one written into its settings (probed 2026-11-30): it calls 127.0.0.1:11434, so the
    # container forwards that address to the proxy. `cline auth` insists on --apikey even for Ollama,
    # which checks none: a placeholder, not a credential.
    host, _, port = proxy.removeprefix("http://").partition(":")
    return Launch(
        pre=[["/opt/rivals/cline", "auth", "-p", "ollama", "-k", "ollama", "-m", model]],
        argv=["/opt/rivals/cline", "-y", "-P", "ollama", "-m", model, "-c", "/work", "--json",
              "-t", str(timeout_s), prompt],
        forward=(host, int(port or 80)))


RIVALS = {r.name: r for r in (
    Rival("goose", "1.61.1", "goose-1.61.1/goose", _goose),
    Rival("opencode", "1.19.6", "opencode-1.19.6/package/bin/opencode", _opencode),
    Rival("cline", "3.0.76", "cline-3.0.76/package/bin/cline", _cline, pin_temperature=0.0),
)}
SLEEP_RERUN_S = 30  # a run whose wall clock ran this much longer than its monotonic clock spanned a sleep


def task_prompt(nodeid: str, failure: str) -> str:
    """The same words for every rival: what PCA's loop starts from, and the rule PCA follows."""
    return (f"The test {nodeid} fails. Its output:\n\n{failure}\n\n"
            "Change the code so that this test passes. Do not change any test file. "
            "The repository is the current directory.")


def container_script(launch: Launch) -> str:
    """The shell line the rival's container runs: seed $HOME, run any setup, then the agent."""
    steps = ["cp -R /seed/. \"$HOME\"/"]
    if launch.forward:
        host, port = launch.forward
        steps.append(f"{{ python3 \"$HOME/.pca-fwd.py\" 127.0.0.1 11434 {shlex.quote(host)} {int(port)} & }}")
        steps.append("i=0; while [ ! -f /tmp/pca-fwd.ready ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done; "
                     "[ -f /tmp/pca-fwd.ready ]")
    steps += [shlex.join(p) for p in launch.pre]
    steps.append(shlex.join(launch.argv) + "; rc=$?; echo \"PCA-CPU-USEC $(awk '/^usage_usec/{print $2}' "
                 "/sys/fs/cgroup/cpu.stat 2>/dev/null)\"; exit $rc")
    return " && ".join(steps)


def parse_cpu_usec(text: str) -> float | None:
    """CPU seconds from container output (`PCA-CPU-USEC n`, the last one) or a cgroup cpu.stat
    (`usage_usec n`); None when neither is there."""
    found = re.findall(r"PCA-CPU-USEC (\d+)", text) or re.findall(r"(?m)^usage_usec (\d+)", text)
    return round(int(found[-1]) / 1e6, 1) if found else None


def rival_args(rival: Rival, launch: Launch, *, name: str, image: str, work: Path, seed: Path,
               memory: str = "4g", home: Path | None = None) -> list[str]:
    """`docker run` arguments for one rival container. Pure, so a test can read them."""
    args = ["run", "--rm", "--name", name, "--network", NETWORK, "--read-only",
            "--tmpfs", "/tmp:rw,size=512m,mode=1777",
            *(["-v", f"{home}:{HOME}"] if home is not None
              else ["--tmpfs", f"{HOME}:rw,size=512m,uid=1000,gid=1000"]),
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", memory, "--pids-limit", "512", "--cpus", "4",
            # /work is on the Mac's disk: no file a looping shell writes may outgrow 1 GiB.
            "--ulimit", "fsize=1073741824", "--init",  # --init reaps the orphans model-run shells leave
            "-e", f"HOME={HOME}"]
    for k, v in launch.env.items():
        args += ["-e", f"{k}={v}"]
    args += ["-v", f"{work}:/work", "-v", f"{RIVALS_DIR / rival.binary}:{rival.mount}:ro",
             "-v", f"{seed}:/seed:ro", "-w", "/work", "--entrypoint", "sh", image,
             "-c", container_script(launch)]
    return args


def proxy_args(name: str, log_dir: Path, tag: dict[str, str],
               force_temperature: float | None = None) -> list[str]:
    args = ["run", "-d", "--rm", "--name", name, "--network", "bridge", "--read-only",
            "--tmpfs", "/tmp:rw,size=16m", "--cap-drop", "ALL", "--security-opt",
            "no-new-privileges", "--memory", "256m", "-v", f"{SRC}:/pca/src:ro",
            "-v", f"{log_dir}:/logs", "-e", "PYTHONPATH=/pca/src", "--entrypoint", "python",
            PROXY_IMAGE, "-m", "pca.board.proxy", "--host", "0.0.0.0", "--port", str(PROXY_PORT),
            "--upstream", UPSTREAM, "--log", "/logs/proxy.jsonl"]
    if force_temperature is not None:
        args += ["--force-temperature", str(force_temperature)]
    for k, v in tag.items():
        args += ["--tag", f"{k}={v}"]
    return args


def _docker(*args: str, check: bool = True, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check,
                          timeout=timeout)


def ensure_network() -> None:
    """The internal network: containers on it reach each other and nothing else."""
    if _docker("network", "inspect", NETWORK, check=False).returncode != 0:
        _docker("network", "create", "--internal", NETWORK)


@contextlib.contextmanager
def proxy_container(log_dir: Path, tag: dict[str, str],
                    force_temperature: float | None = None) -> Iterator[str]:
    """A logging proxy on both the internal network (for the rival) and the bridge (for Ollama)."""
    name = f"pca-board-proxy-{uuid.uuid4().hex[:8]}"
    _docker(*proxy_args(name, log_dir, tag, force_temperature))
    try:
        _docker("network", "connect", NETWORK, name)
        deadline = time.monotonic() + 15
        while "listening on" not in _docker("logs", name, check=False).stdout:
            if time.monotonic() > deadline:
                raise RuntimeError(f"the proxy did not start: {_docker('logs', name, check=False).stderr[-300:]}")
            time.sleep(0.2)
        yield f"http://{name}:{PROXY_PORT}"
    finally:
        _docker("stop", "-t", "35", name, check=False, timeout=60)  # SIGTERM: it drains, then exits


# Git on the host reads no system or global config and runs no hook, fsmonitor, external diff or
# textconv: a rival controls its working tree, so nothing git reads there may name a command.
_GIT_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
_GIT_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "-c", "core.attributesFile=/dev/null"]
_IDENTITY = ["-c", "user.name=pca-board", "-c", "user.email=board@pca.invalid"]


def _git(*args: str, git_dir: Path | None = None, work_tree: Path | None = None,
         cwd: Path | None = None, index: Path | None = None) -> str:
    cmd = ["git", *_GIT_SAFE]
    if git_dir is not None:
        cmd += ["--git-dir", str(git_dir)]
    if work_tree is not None:
        cmd += ["--work-tree", str(work_tree)]
    env = {**os.environ, **_GIT_ENV, **({"GIT_INDEX_FILE": str(index)} if index else {})}
    return subprocess.run([*cmd, *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout


def _tree(host_git: Path, work: Path, index: Path) -> str:
    """The working tree as a tree object in the HOST's repository, through a private index. The
    working tree's own .git -- the agent's, which it may have rewritten -- is never read."""
    _git("add", "-A", git_dir=host_git, work_tree=work, index=index)
    return _git("write-tree", git_dir=host_git, work_tree=work, index=index).strip()


def prepare_workspace(checkout: Path, out_dir: Path) -> tuple[Path, Path, str]:
    """(the agent's copy of the repository, the host's git directory, the base tree).

    The copy holds the files at the item's parent commit and a git repository of one commit: no
    history, so no later commit -- the human fix among them -- can be read from it (`git log --all`
    on a full clone shows it). Every agent, PCA included, gets this same copy. The base tree goes to a
    separate bare repository on the host, which is all the host's git reads after the run."""
    work, host = out_dir / "work", out_dir / "host.git"
    shutil.copytree(checkout, work, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    _git("init", "-q", "--bare", str(host))
    base = _tree(host, work, out_dir / "base.idx")
    # The agent's own repository, made before it runs, so that it can use git as anyone would.
    _git("init", "-q", cwd=work)
    _git("add", "-A", cwd=work)
    _git(*_IDENTITY, "commit", "-q", "--no-verify", "-m", "the repository at the item's parent commit",
         cwd=work)
    return work, host, base


def diff_trees(host_git: Path, base: str, after: str) -> str:
    return _git("diff", "--no-ext-diff", "--no-textconv", "--binary", base, after, git_dir=host_git)


# Files that decide how the tests run rather than what the code does. A patch's changes to them are
# dropped before scoring, with the tests themselves: otherwise a root pytest.ini, or a line taken out
# of pyproject's [tool.pytest], can turn a failing test green with no code fixed.
TEST_CONFIG = frozenset({"conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml",
                         "setup.py", "noxfile.py", "sitecustomize.py", "usercustomize.py",
                         ".coveragerc"})


def is_test_or_config(path: str, lang: str = "python") -> bool:
    """A test file by Python's rule OR by the repository language's own rule (pca.lang.is_test_path), or
    test configuration. Python's rule stays for every language, so a Python repository is unchanged."""
    from pca.lang import is_test_path
    return (is_test_path(path, "python") or is_test_path(path, lang)
            or os.path.basename(path) in TEST_CONFIG or path.endswith(".pth"))


def patch_filter(checkout: Path) -> Callable[[str], bool]:
    """split_patch's filter for this checkout's language."""
    from pca.lang import detect
    lang = detect(str(checkout))
    return lambda path: is_test_or_config(path, lang)


def split_patch(patch: str, is_test: Callable[[str], bool] = is_test_or_config) -> tuple[str, list[str]]:
    """(the patch without test files and test configuration, the paths it dropped)."""
    keep, touched = [], []
    for section in re.split(r"(?m)^(?=diff --git )", patch):
        m = DIFF_FILE.match(section)
        if m and is_test(m.group(1)):
            touched.append(m.group(1))
        elif section:
            keep.append(section)
    return "".join(keep), touched


def protected_patch(checkout: Path, patch: str) -> str:
    """`patch` as the verifier measures it: the bridge takes every in-file test edit out, so the saved
    patch and the evidence's hash name what was measured, not what the agent wrote."""
    from pca.agent.bridge import protect_patch
    return protect_patch(str(checkout), patch).patch if patch.strip() else patch


def _score(checkout: Path, selector: list[str], patch: str, verifier=None) -> tuple[dict, dict]:
    """score_patch's score, and the evidence it rests on (D2, D3). Where the item's tests pass with
    the patch, they run once more without it, so `before` and `after` are this check's own outcomes,
    read by pca.agent.loop._evidence exactly as the loop reads its own. The evidence is {} where the
    item's tests did not pass with the patch: nothing there can count, so no run is spent on it.

    The loop's rules decide, through the loop's own functions: a target that was skipped or never ran
    is not a pass (`unverified_targets`), and a regression is any suite test that passed before and does
    not pass now (`regressions`), carried in the evidence as `regression`."""
    from pca.agent.env import suite_args
    from pca.agent.loop import (
        _evidence,
        recheck_flaky,
        regressed,
        regressions,
        targets_of,
        unverified_targets,
    )
    from pca.lang import for_repo
    if verifier is None:
        from pca.agent.bridge import ContainerVerifier
        verifier = ContainerVerifier(str(checkout))
    patch = protected_patch(checkout, patch)
    if not patch.strip():
        return {"fixed": False, "selected": "empty patch"}, {}
    sel = verifier(patch, selector)
    if sel.status != "pass":
        return {"fixed": False, "selected": sel.status}, {}
    before = verifier(None, selector)
    lang = for_repo(str(checkout))

    def nodeid(name: str) -> str:
        return lang.nodeid(name, str(checkout))

    if unverified_targets(targets_of(before, list(selector)), sel, nodeid):  # a skipped target is not a pass (2a)
        return ({"fixed": False, "selected": "targets not passed"},
                _evidence("not_fixed", list(selector), before, sel, patch, nodeid))
    suite = suite_args(str(checkout))
    base, after = verifier(None, suite), verifier(patch, suite)
    # The loop's own rule (pca.agent.loop, the whole-suite check): a suite that ended "error" still
    # lists what failed, and a test that passed without the patch and does not pass with it -- failing,
    # skipped or gone -- counts against it (2c). A newly failing test is rerun once first, and one that
    # passes is flaky, not a regression (SK 2026-12-05).
    reg = None
    if after.status not in ("pass", "fail", "error"):
        score = {"fixed": False, "selected": "pass", "suite": after.status}
    else:
        reg = recheck_flaky(verifier, patch, base, after, regressions(base, after), nodeid)
        score = {"fixed": not regressed(reg), "selected": "pass", "suite": after.status,
                 "newly_failing": reg["failing"]}
        if reg["flaky"]:
            score["flaky"] = reg["flaky"]
    status = "fixed" if score["fixed"] else "not_fixed"
    evidence = _evidence(status, list(selector), before, sel, patch, nodeid)
    if reg is not None:
        evidence["regression"] = reg
    return score, evidence


def score_patch(checkout: Path, selector: list[str], patch: str, verifier=None) -> dict:
    """Fixed means what it means for PCA: the item's tests pass and the whole suite fails nothing
    new. A suite that ended "error" is read as the loop reads it; one that did not finish (timeout,
    crash, ...) is not a clean check."""
    return _score(checkout, selector, patch, verifier)[0]


def run_rival(rival: Rival, item, checkout: Path, model: str, out_dir: Path, *,
              timeout_s: int = 600) -> dict:
    """Run `rival` on one item and score what it leaves behind. Everything lands in `out_dir`."""
    from pca.agent.env import image_for
    from pca.eval.aider_map import failure_text

    from .proxy import summarize
    _, image = image_for(str(checkout))
    if not image:
        raise RuntimeError(f"no environment image for {checkout}: build it with `pca eval run --build-env`")
    out_dir.mkdir(parents=True, exist_ok=True)
    seed, logs = out_dir / "home", out_dir / "logs"
    work, host_git, base = prepare_workspace(checkout, out_dir)
    seed.mkdir()
    logs.mkdir()
    text = failure_text(item, checkout)
    nodeid, failure = [*text.split("\n", 1), ""][:2]
    prompt = task_prompt(nodeid, failure)
    ensure_network()
    tag = {"agent": rival.name, "item": item.id, "model": model}
    t0, w0 = time.monotonic(), time.time()
    timed_out, exit_code, tail, cpu_s = False, None, "", None
    with proxy_container(logs, tag, rival.pin_temperature) as proxy:
        launch = rival.launch(model, proxy, prompt, timeout_s)
        # The import path PCA's verifier gives the tests (verify._env): the environment image installs a
        # project's dependencies, never the project, so without it a rival cannot run the tests at all.
        launch.env["PYTHONPATH"] = "/work:/work/src" if (work / "src").is_dir() else "/work"
        if launch.forward:
            launch.files[".pca-fwd.py"] = FORWARDER
        for rel, content in launch.files.items():
            (seed / rel).parent.mkdir(parents=True, exist_ok=True)
            (seed / rel).write_text(content)
        name = f"pca-board-{rival.name}-{uuid.uuid4().hex[:8]}"
        try:
            p = subprocess.run(["docker", *rival_args(rival, launch, name=name, image=image,
                                                     work=work, seed=seed)],
                               capture_output=True, text=True, timeout=timeout_s)
            exit_code, tail = p.returncode, (p.stdout + p.stderr)[-4000:]
            cpu_s = parse_cpu_usec(p.stdout)
        except subprocess.TimeoutExpired as e:
            timed_out = True
            try:  # the cgroup is still there until the container is killed
                cpu_s = parse_cpu_usec(_docker("exec", name, "cat", "/sys/fs/cgroup/cpu.stat",
                                               check=False, timeout=10).stdout)
            except (OSError, subprocess.SubprocessError):
                cpu_s = None
            _docker("kill", name, check=False)
            out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            tail = out[-4000:]
    elapsed = time.monotonic() - t0
    seconds = round(elapsed, 1)  # recorded; the cap is compared on the unrounded clock (H4, design review D13)
    slept = round(time.time() - w0 - elapsed, 1)  # the monotonic clock stops while the Mac sleeps
    # A run that reached the cap timed out whoever ended it (Cline stops itself at its own `-t`), and a
    # run that timed out is not fixed: the same rule as PCA's, a fix has to come within the time.
    timed_out = timed_out or elapsed >= timeout_s
    after = _tree(host_git, work, out_dir / "after.idx")
    patch, touched = split_patch(diff_trees(host_git, base, after), patch_filter(checkout))
    patch = protected_patch(checkout, patch)
    (out_dir / "patch.diff").write_text(patch)
    (out_dir / "agent-output.txt").write_text(tail)
    score, evidence = (({"fixed": False, "selected": "timed out"}, {}) if timed_out
                       else _score(checkout, item.selector, patch))
    row = {"agent": rival.name, "version": rival.version, "model": model, "item": item.id,
           **clock_fields(seconds, timeout_s, timed_out), "solved": bool(score.get("fixed")),
           "cpu_s": cpu_s, "slept_s": slept,
           "exit_code": exit_code, "temperature_pinned": rival.pin_temperature,
           "touched_tests": touched, "patch_lines": patch.count("\n"), **score,
           "evidence": evidence, "image_key": image,
           "proxy": summarize(logs / "proxy.jsonl")}
    (out_dir / "row.json").write_text(json.dumps(row, indent=2))
    return row


def clock_fields(seconds: float, timeout_s: int, timed_out: bool) -> dict:
    """H4: the clock every board row carries, from one place for every agent (invariant 7): the wall time,
    the deadline it ran under, and whether it ended within it."""
    return {"seconds": seconds, "wall_s": seconds, "deadline_s": timeout_s, "timeout_s": timeout_s,
            "timed_out": timed_out, "within_deadline": not timed_out}


class _TimedVerifier:
    """The verifier, with the wall seconds spent inside it summed (its containers' time, from the host)."""

    def __init__(self, inner):
        self.inner, self.seconds = inner, 0.0

    def __call__(self, *a, **k):
        t = time.monotonic()
        try:
            return self.inner(*a, **k)
        finally:
            self.seconds += time.monotonic() - t

    def __getattr__(self, name):
        return getattr(self.inner, name)


def _cpu_now() -> float | None:
    """User + system CPU seconds of this process and its finished children; None without `resource` (Windows)."""
    if resource is None:
        return None
    a, b = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    return a.ru_utime + a.ru_stime + b.ru_utime + b.ru_stime


def run_pca(item, checkout: Path, model: str, out_dir: Path, *, timeout_s: int = 600) -> dict:
    """PCA as a board column: its default procedure (the loop, then a 3-node plan where the loop gives
    up), its model calls through a logging proxy on the host, its final patch scored by the same check
    as the rivals'. It runs on the host: its own sandbox runs the tests, so no container is needed. It
    works on the same copy the rivals get (`prepare_workspace`: one commit, no history), and a fix
    that comes after `timeout_s` does not count, as a rival is killed at that point."""
    from pca.agent.bridge import ContainerVerifier
    from pca.agent.env import suite_args
    from pca.cli import model_propose
    from pca.eval.store import code_hash
    from pca.model.client import OLLAMA_URL, OllamaClient
    from pca.plan.loopstep import FALLBACK_NODES, fix_then_plan

    from .proxy import LoggingProxy, summarize
    out_dir.mkdir(parents=True, exist_ok=True)
    work, _, _ = prepare_workspace(checkout, out_dir)
    log = out_dir / "logs" / "proxy.jsonl"
    tokens = {"prompt": 0, "completion": 0, "calls": 0}
    t0, w0, c0 = time.monotonic(), time.time(), _cpu_now()
    verifier = _TimedVerifier(ContainerVerifier(str(work)))
    with LoggingProxy(OLLAMA_URL, log, tag={"agent": "pca", "item": item.id, "model": model}) as url:
        # H4 (review C3): the cap is handed to the run, so no attempt starts after it, as a rival is
        # killed at it. An attempt already running finishes and is scored timed out below.
        r = fix_then_plan(str(work), item.selector,
                          model_propose(OllamaClient(model, base_url=url), 2048, tokens),
                          verifier, str(out_dir / "run"), max_attempts=4,
                          budget=2048, suite=suite_args(str(work)), max_nodes=FALLBACK_NODES,
                          deadline=t0 + timeout_s)
    elapsed = time.monotonic() - t0
    seconds = round(elapsed, 1)  # recorded; the cap is compared on the unrounded clock (H4, design review D13)
    c1 = _cpu_now()
    cpu_s = None if c0 is None or c1 is None else round(c1 - c0, 1)
    slept = round(time.time() - w0 - elapsed, 1)
    timed_out = elapsed >= timeout_s  # the rivals' rule, exactly
    raw = r.final_patch if r.status == "fixed" and not timed_out else ""
    patch, touched = split_patch(raw, patch_filter(checkout))
    patch = protected_patch(checkout, patch)
    (out_dir / "patch.diff").write_text(patch)
    score, evidence = _score(checkout, item.selector, patch)
    row = {"agent": "pca", "version": code_hash(), "model": model, "item": item.id,
           **clock_fields(seconds, timeout_s, timed_out), "solved": r.status == "fixed",
           "cpu_s": cpu_s, "verifier_s": round(verifier.seconds, 1), "verifier_cpu_s": None,
           "cpu_note": ("PCA's host process; its verifier containers' CPU is not measured "
                        "(verifier_s is their wall time)"),
           "slept_s": slept, "exit_code": None, "touched_tests": touched,
           "patch_lines": patch.count("\n"), **score, "evidence": evidence, "image_key": verifier.image,
           "pca_status": r.status, "proxy": summarize(log)}
    (out_dir / "row.json").write_text(json.dumps(row, indent=2))
    return row


AGENTS = ("pca", *RIVALS)


def on_battery(run=subprocess.run) -> bool:
    """True when this Mac runs on battery. The board runs a large model flat out for hours, which is
    the hardest use a laptop battery gets: on 2026-11-30 a calibration drained it to 3%. Elsewhere
    (no `pmset`), False."""
    try:
        out = run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    # "discharging" on AC too: a charger too weak for the load still drains the battery.
    return "'Battery Power'" in out or "; discharging;" in out


def _items(split: str, which: str, dataset: str | None = None) -> list:
    from pca.eval import labelled as L
    items = L.load_all(split=split, set=dataset)
    if which.isdigit():
        return items[: int(which)]
    if which:
        wanted = set(which.split(","))
        return [i for i in items if i.id in wanted]
    return items


def summarize_rows(rows: list[dict]) -> list[dict]:
    out = []
    for name in dict.fromkeys(r["agent"] for r in rows):
        mine = [r for r in rows if r["agent"] == name]
        ran = [r for r in mine if "seconds" in r]
        tokens = [r["proxy"]["prompt_tokens"] + r["proxy"]["completion_tokens"] for r in ran]
        fixed_sites = [r["sites"] for r in mine if r.get("fixed") and "sites" in r]
        out.append({
            "agent": name, "items": len(mine), "fixed": sum(bool(r.get("fixed")) for r in mine),
            "largest_fixed": max(fixed_sites) if fixed_sites else None,  # edit sites in the human fix
            "errors": [r["item"] for r in mine if "error" in r],
            "timed_out": sum(bool(r.get("timed_out")) for r in ran),
            "no_model_call": [r["item"] for r in ran if r["proxy"]["model_calls"] == 0],
            "touched_tests": sum(bool(r.get("touched_tests")) for r in ran),
            "mean_seconds": round(sum(r["seconds"] for r in ran) / len(ran), 1) if ran else None,
            "mean_tokens": round(sum(tokens) / len(tokens)) if tokens else None,
            "mean_calls": round(sum(r["proxy"]["model_calls"] for r in ran) / len(ran), 1) if ran else None,
            # Calls the proxy saw no token counts for (a stream cut off mid-answer): the tokens above
            # undercount by that much, and saying so is the point.
            "tokens_missing": sum(r["proxy"].get("tokens_missing", 0) for r in ran),
            "temperatures": sorted({t for r in ran for t in r["proxy"]["temperatures"]}, key=str),
        })
    return out


def cmd_rivals(a, log) -> tuple[dict, int]:
    """`pca eval rivals`: each named rival on each chosen item, one at a time, rows to the store. The
    items come from v1, or from `--set NAME` (D6); every record carries the set, split, language and
    image key, and the evidence of the verify that scored it (D3)."""
    from pca.cli import RUNS_ROOT
    from pca.eval import labelled as L
    from pca.eval import store
    set_name = getattr(a, "set", None)
    if set_name is not None:
        try:
            L.set_dir(set_name)
        except ValueError as e:
            return {"error": str(e)}, 2
    names = [n.strip() for n in a.agents.split(",") if n.strip()]
    unknown = [n for n in names if n not in AGENTS]
    if unknown:
        return {"error": f"unknown agent(s) {unknown}; known: {list(AGENTS)}"}, 2
    missing = [n for n in names if n in RIVALS and not (RIVALS_DIR / RIVALS[n].binary).is_file()]
    if missing:
        return {"error": f"not installed under {RIVALS_DIR}: {missing}"}, 2
    # Two arguments when no --set is given, exactly the call this function made before.
    items = _items(a.split, a.items) if set_name is None else _items(a.split, a.items, set_name)
    if not items:
        return {"error": f"no matching {a.split} items" + (f" in set {set_name}" if set_name else "")}, 2
    allow_battery = getattr(a, "allow_battery", False)
    if not allow_battery and on_battery():
        return {"error": "on battery power: plug the Mac in first (the board runs the model flat out for "
                         "hours), or pass --allow-battery"}, 2
    from pca import rundir
    out_root = Path(rundir.reserve(RUNS_ROOT, f"rivals-{a.model.replace(':', '_')}-{time.strftime('%Y%m%d-%H%M%S')}"))
    rows: list[dict] = []
    stopped = None
    for name in names:
        for item in items:
            if not allow_battery and on_battery():  # unplugged mid-run: stop between runs, keep every row
                stopped = f"stopped before {name} on {item.id}: on battery power"
                log(stopped)
                break
            checkout = L.checkout_path(item, L.default_root())
            for attempt in (1, 2):  # a second run only when the first spanned a sleep
                out = out_root / name / (item.id if attempt == 1 else f"{item.id}-after-sleep")
                try:
                    if name == "pca":
                        row = run_pca(item, checkout, a.model, out, timeout_s=a.timeout)
                    else:
                        row = run_rival(RIVALS[name], item, checkout, a.model, out, timeout_s=a.timeout)
                except Exception as e:  # one run's failure is a row, never the end of the batch
                    row = {"agent": name, "model": a.model, "item": item.id, "fixed": False,
                           "error": f"{type(e).__name__}: {e}"[:300]}
                row["sites"] = len(L.parse_patch(item.src_patch))  # the human fix's hunks: its size
                store.record("rival", item.id, {**{k: v for k, v in row.items() if k != "item"},
                                                "run_dir": str(out),
                                                **store.run_tags(item, set_name, a.split,
                                                                 row.get("image_key"))})
                if row.get("slept_s", 0) <= SLEEP_RERUN_S:
                    break
                log(f"[{name}] {item.id}: the Mac slept {row['slept_s']} s during the run; running it again")
            rows.append(row)  # the clean run, or the second one
            log(f"[{name}] {item.id}: {'fixed' if row.get('fixed') else 'not fixed'}"
                f" in {row.get('seconds', '-')} s")
        if stopped:
            break
    result = {"model": a.model, "split": a.split, "set": set_name or L.DATASET,
              "summary": summarize_rows(rows), "rows": rows, "run_dir": str(out_root)}
    if stopped:
        return {**result, "stopped": stopped}, 1
    return result, 0
