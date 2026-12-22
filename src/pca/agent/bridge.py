"""Host side of verify(): the agent loop runs on the Mac, model-written code runs only in here.

`ContainerVerifier(repo)(patch, selector) -> Report` writes the patch to a private temp dir,
then runs `scripts/run-in-container.sh python -m pca.sandbox.verify_cli --lang NAME /target ...` with the
repository and that dir mounted read-only. Every hardening flag comes from that script. Where
PCA_CONTAINER_RUNNER says python (the default on Windows), pca.agent.container_runner runs the same command
without bash, with the flags of pca.agent.container_cmd, the script's byte-for-byte port.

The language is resolved here, on the host (`pca.agent.env.language`), and named to verify_cli,
so the container runs the adapter the environment image was built for. PCA_RW_DIRS (the sized,
run-writable tmpfs directories of `scripts/run-in-container.sh`) comes only from the language's
env module, never from the parent environment.

Failure to reach Docker, a missing marker line, or JSON that does not parse is
`VerifierUnavailable` — raised, never a Report — because a harness failure that comes back as
`status="error"` would be scored by the loop as a bad patch, and the model blamed for it.

`ContainerVerifier(repo).check(patch) -> dict` runs `pca.sandbox.check_cli` the same way: the project's
static checks on the patched copy (tier 3, D11). `tests=` on a call adds the approved test as /in/tests.diff
with its sha256 on the command line; a `tests_rejected` report is raised as `VerifierUnavailable`, never
returned (D1).

In-file tests (a Rust `#[cfg(test)]` module) are protected here, on the host, because the container has no
tree-sitter: `protect(patch)` takes every in-file test edit out (pca.check.infile), and every call to the
verifier protects the patch it sends, so each host caller (the fix loop, the plan step, harvest, rival
scoring) measures a protected patch. The report then names the protected files in `touched_tests` with
`tests_restored`, as verify does for a touched test file, and `last_measured` holds the sha256 of the bytes
that were measured (D8).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from pca import assets
from pca.agent import container_runner
from pca.agent.container_cmd import ContainerCommandError
from pca.agent.digest import raw_sha256
from pca.check.infile import Protected, protect_texts
from pca.lang import for_path
from pca.sandbox.check_cli import MARKER as CHECK_MARKER
from pca.sandbox.verify import DEFAULT_WALL_S, Failure, Report
from pca.sandbox.verify_cli import MARKER

ROOT = assets.ROOT
SCRIPT = assets.RUNNER
# Never inherited by the container run: an inherited PCA_RW_DIRS would hand a run writable
# mounts its language never asked for (D31), and PCA_DRY_RUN would print the argv instead of
# running it.
CHILD_DROP = ("PCA_RW_DIRS", "PCA_DRY_RUN")


class VerifierUnavailable(RuntimeError):
    """The container could not produce a report. Not the patch's fault."""


def _runner_kind() -> str:
    """container_runner.runner_kind() for this process, a bad PCA_CONTAINER_RUNNER raised as VerifierUnavailable."""
    try:
        return container_runner.runner_kind()
    except ContainerCommandError as e:
        raise VerifierUnavailable(str(e)) from e


def report_from_dict(d: dict) -> Report:
    d = dict(d)
    d["failures"] = [Failure(**f) for f in d.get("failures", [])]
    return Report(**d)


def protect_patch(repo: str, patch: str) -> Protected:
    """`patch` with every in-file test edit taken out, the findings, and the rebuilt files' texts."""
    return protect_texts(repo, patch, for_path)


class ContainerVerifier:
    def __init__(self, repo: str, *, timeout_s: int = DEFAULT_WALL_S + 90, image: str | None = None) -> None:
        self.repo = os.path.abspath(repo)
        self.timeout_s = timeout_s
        if shutil.which("docker") is None:
            raise VerifierUnavailable("docker is not on PATH")
        kind = _runner_kind()
        recipe = ROOT / "docker" / "Dockerfile"
        if kind == "python" and not recipe.is_file():
            raise VerifierUnavailable(
                f"the container recipe {recipe} is missing: reinstall PCA from its wheel, or run it from a PCA checkout"
            )
        if kind == "bash" and not SCRIPT.is_file():
            # FX6, phase 10: the package carries the runner in pca/_assets, so a missing one is a broken install.
            raise VerifierUnavailable(
                f"the container runner {SCRIPT} is missing: reinstall PCA from its wheel, "
                "or run it from a PCA checkout"
            )
        from pca.agent.env import image_for, language, rw_dirs
        from pca.lang import UnsupportedLanguage
        try:
            self.lang = language(self.repo)
            if image is None:
                # Phase 2.6: a repo with dependencies runs in its own env image, built by `pca env`.
                # Missing → refuse with the command, never fall back to the bare image: the suite
                # would die at import and the loop would spend its attempts "fixing" an ImportError.
                spec, image = image_for(self.repo)
                if image is None:
                    refusal = getattr(spec, "refusal", "")
                    if refusal:
                        raise VerifierUnavailable(f"{self.repo}: {refusal}")
                    raise VerifierUnavailable(
                        f"{self.repo} needs its dependencies ({', '.join(spec.sources)}) and no environment is built "
                        f"for them yet. Run: pca env --repo {self.repo}  (the one step that uses the network)"
                    )
            self.rw_dirs = rw_dirs(self.repo)
        except UnsupportedLanguage as e:
            raise VerifierUnavailable(f"{self.repo}: {e}") from e
        self.image = image
        self.last_measured: dict = {}

    def protect(self, patch: str) -> tuple[str, list[str]]:
        """(the patch with every in-file test edit taken out, one finding per protected range)."""
        got = protect_patch(self.repo, patch)
        return got.patch, got.findings

    def _guard(self, patch: str | None) -> Protected:
        """The protected patch every measurement sends, recorded on `last_measured` (D8)."""
        guarded = protect_patch(self.repo, patch) if patch else Protected("", [])
        self.last_measured = {
            "patch_sha256": raw_sha256(guarded.patch) if guarded.patch else "",
            "protected": list(guarded.findings),
        }
        return guarded

    def _run(self, module: str, args: list[str], files: dict[str, str], marker: str) -> dict:
        """Run `python -m module --lang LANG *args` in the container with `files` in /in; its marker line."""
        # Under the user's home, not /var/folders: OrbStack and Docker Desktop share /Users by
        # default, and a mount of an unshared path is silently an empty directory.
        base = Path.home() / ".cache" / "pca"
        base.mkdir(parents=True, exist_ok=True)
        inbox = tempfile.mkdtemp(prefix="in-", dir=base)
        # Readable by every uid, under any umask: the container reads /in as its own user (uid 1000,
        # docker/Dockerfile) and the host user can be anyone. mkdtemp's 0700 hid the patch from the container on
        # a GitHub runner (uid 1001), and the run tested the unpatched code (CI 2026-12-14). The cost: another
        # local user can read the patch until the run returns and the folder is removed.
        os.chmod(inbox, 0o755)
        try:
            for name, text in files.items():
                path = os.path.join(inbox, name)
                with open(path, "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
                os.chmod(path, 0o644)
            env = {k: v for k, v in os.environ.items() if k not in CHILD_DROP}
            env.update({"PCA_TARGET": self.repo, "PCA_INPUT": inbox, "PCA_IMAGE": self.image})
            if self.rw_dirs:
                env["PCA_RW_DIRS"] = ",".join(self.rw_dirs)
            command = ["python", "-m", module, "--lang", self.lang, *args]
            try:
                if _runner_kind() == "python":
                    p = container_runner.run(command, env=env, timeout=self.timeout_s)
                else:
                    p = subprocess.run([str(SCRIPT), *command], env=env, capture_output=True, text=True,
                                       timeout=self.timeout_s)
            except subprocess.TimeoutExpired as e:
                raise VerifierUnavailable(f"container did not return within {self.timeout_s}s") from e
            lines = [ln for ln in p.stdout.splitlines() if ln.startswith(marker)]
            if not lines:
                raise VerifierUnavailable(
                    f"no report from the container (exit {p.returncode}): {(p.stderr or p.stdout)[-800:]}"
                )
            try:
                d = json.loads(lines[-1][len(marker):])
            except ValueError as e:
                raise VerifierUnavailable(f"unreadable report: {e}") from e
            if not isinstance(d, dict):
                raise VerifierUnavailable("unreadable report: not a JSON object")
            return d
        finally:
            shutil.rmtree(inbox, ignore_errors=True)

    def __call__(self, patch: str | None, selector: list[str] | None = None, *,
                 tests: str | None = None) -> Report:
        guarded = self._guard(patch)
        patch = guarded.patch
        files = {"patch.diff": patch}
        args: list[str] = []
        if tests is not None:
            files["tests.diff"] = tests
            args += ["--tests-sha256", hashlib.sha256(tests.encode()).hexdigest()]
        d = self._run("pca.sandbox.verify_cli", [*args, "/target", *(selector or [])], files, MARKER)
        try:
            report = report_from_dict(d)
        except (ValueError, TypeError) as e:
            raise VerifierUnavailable(f"unreadable report: {e}") from e
        if report.status == "tests_rejected":
            raise VerifierUnavailable(f"the approved tests patch was refused in the container: {report.detail}")
        if guarded.texts:
            report.touched_tests = [*report.touched_tests,
                                    *(p for p in sorted(guarded.texts) if p not in report.touched_tests)]
            report.tests_restored = True
        return report

    def check(self, patch: str | None) -> dict:
        """The project's static checks on `patch` (check_cli's report: status, checks, detail). The patch is
        protected first, as for verify: a tier-3 result is a measurement too (D8)."""
        patch = self._guard(patch).patch
        d = self._run("pca.sandbox.check_cli", ["/target"], {"patch.diff": patch}, CHECK_MARKER)
        if not isinstance(d.get("status"), str) or not isinstance(d.get("checks"), list):
            raise VerifierUnavailable(f"unreadable check report: {str(d)[:200]}")
        return d
