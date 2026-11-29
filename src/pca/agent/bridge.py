"""Host side of verify(): the agent loop runs on the Mac, model-written code runs only in here.

`ContainerVerifier(repo)(patch, selector) -> Report` writes the patch to a private temp dir,
then runs `scripts/run-in-container.sh python -m pca.sandbox.verify_cli /target ...` with the
repository and that dir mounted read-only. Every hardening flag comes from that script.

Failure to reach Docker, a missing marker line, or JSON that does not parse is
`VerifierUnavailable` — raised, never a Report — because a harness failure that comes back as
`status="error"` would be scored by the loop as a bad patch, and the model blamed for it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from pca.sandbox.verify import DEFAULT_WALL_S, Failure, Report
from pca.sandbox.verify_cli import MARKER

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "run-in-container.sh"


class VerifierUnavailable(RuntimeError):
    """The container could not produce a report. Not the patch's fault."""


def report_from_dict(d: dict) -> Report:
    d = dict(d)
    d["failures"] = [Failure(**f) for f in d.get("failures", [])]
    return Report(**d)


class ContainerVerifier:
    def __init__(self, repo: str, *, timeout_s: int = DEFAULT_WALL_S + 90, image: str | None = None) -> None:
        self.repo = os.path.abspath(repo)
        self.timeout_s = timeout_s
        if shutil.which("docker") is None:
            raise VerifierUnavailable("docker is not on PATH")
        if image is None:
            # Phase 2.6: a repo with dependencies runs in its own env image, built by `pca env`.
            # Missing → refuse with the command, never fall back to the bare image: the suite
            # would die at import and the loop would spend its attempts "fixing" an ImportError.
            from pca.agent.env import image_for
            spec, image = image_for(self.repo)
            if image is None:
                raise VerifierUnavailable(
                    f"{self.repo} needs its dependencies ({', '.join(spec.sources)}) and no environment is built "
                    f"for them yet. Run: pca env --repo {self.repo}  (the one step that uses the network)"
                )
        self.image = image

    def __call__(self, patch: str | None, selector: list[str] | None = None) -> Report:
        # Under the user's home, not /var/folders: OrbStack and Docker Desktop share /Users by
        # default, and a mount of an unshared path is silently an empty directory.
        base = Path.home() / ".cache" / "pca"
        base.mkdir(parents=True, exist_ok=True)
        inbox = tempfile.mkdtemp(prefix="in-", dir=base)
        try:
            Path(inbox, "patch.diff").write_text(patch or "")
            env = {**os.environ, "PCA_TARGET": self.repo, "PCA_INPUT": inbox, "PCA_IMAGE": self.image}
            argv = [str(SCRIPT), "python", "-m", "pca.sandbox.verify_cli", "/target", *(selector or [])]
            try:
                p = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=self.timeout_s)
            except subprocess.TimeoutExpired as e:
                raise VerifierUnavailable(f"container did not return within {self.timeout_s}s") from e
            lines = [ln for ln in p.stdout.splitlines() if ln.startswith(MARKER)]
            if not lines:
                raise VerifierUnavailable(
                    f"no report from the container (exit {p.returncode}): {(p.stderr or p.stdout)[-800:]}"
                )
            try:
                return report_from_dict(json.loads(lines[-1][len(MARKER):]))
            except (ValueError, TypeError) as e:
                raise VerifierUnavailable(f"unreadable report: {e}") from e
        finally:
            shutil.rmtree(inbox, ignore_errors=True)
