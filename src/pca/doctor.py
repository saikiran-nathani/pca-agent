"""`pca doctor`: what this machine can run, as one dict (phase 10, T3).

Seven checks in a fixed order, each {name, ok, required, detail, data}; the report is ok when every required check
is. Absence is never ok: a missing tool, an unreachable server or an absent image is a failed check carrying the
error text. Nothing is built unless build=True. Subprocesses, HTTP and imports are injected (run, get, load), so the
tests need neither Docker, a network nor a model server. Cost: one `docker version`, three `docker image inspect`,
one `docker image ls`, two HTTP GETs, one container start (about 1 s) and five small parses.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import platform
import subprocess
from collections.abc import Callable
from typing import Any

import httpx

from pca import assets
from pca.agent import env
from pca.agent.container_runner import runner_argv

NAMES = ("pca", "assets", "docker", "sandbox", "model", "languages", "images")
STAMP_FORMAT = '{{index .Config.Labels "pca.stamp"}}'
MARKER = "PCA-DOCTOR "
PROBE = ("import json, pca; from pca.sandbox.verify import containment; c = containment(); "
         "print('PCA-DOCTOR ' + json.dumps({'file': pca.__file__, 'ok': c.ok, 'detail': c.detail}))")
GRAMMARS = (  # name, module, function, a one-line sample that parses with no error node
    ("python", "tree_sitter_python", "language", "def f(x):\n    return x\n"),
    ("typescript", "tree_sitter_typescript", "language_typescript", "let x: number = 1;\n"),
    ("tsx", "tree_sitter_typescript", "language_tsx", "const a = <div>hi</div>;\n"),
    ("javascript", "tree_sitter_javascript", "language", "const x = [1, 2].map((n) => n + 1);\n"),
    ("rust", "tree_sitter_rust", "language", "fn main() { let x: i32 = 1; }\n"),
)
DISTS = ("tree-sitter", "tree-sitter-python", "tree-sitter-javascript", "tree-sitter-typescript",
         "tree-sitter-rust")
OTHER_IMAGES = ("pca-node:dev", "pca-rust:dev")


def http_get(url: str, timeout: float) -> Any:
    """GET url and return its JSON body; raises on a refused connection, a timeout or a non-2xx status."""
    r = httpx.get(url, timeout=timeout)
    r.raise_for_status()
    return r.json()


def runner_env(*, no_build: bool) -> dict[str, str]:
    """This process's environment without any PCA_* variable (D11), plus PCA_NO_BUILD=1 when no_build (D10)."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PCA_")}
    if no_build:
        clean["PCA_NO_BUILD"] = "1"
    return clean


def _check(name: str, ok: bool, required: bool, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "ok": ok, "required": required, "detail": detail, "data": data or {}}


def _tail(r: Any) -> str:
    return ((r.stderr or "") + (r.stdout or "")).strip()[-500:]


def _call(run: Callable[..., Any], argv: list[str], timeout: float,
          env_vars: dict[str, str] | None = None) -> tuple[Any, str]:
    """(the CompletedProcess, "") or (None, why): a missing binary or a timeout is a reason, never a raise."""
    kw: dict[str, Any] = {"capture_output": True, "text": True, "timeout": timeout}
    if env_vars is not None:
        kw["env"] = env_vars
    try:
        return run(argv, **kw), ""
    except FileNotFoundError as e:
        return None, f"{argv[0]} not found: {e}"
    except subprocess.TimeoutExpired:
        return None, f"{' '.join(argv[:3])} did not finish in {timeout:g} s"
    except OSError as e:  # the runner exists but cannot be executed
        return None, f"{argv[0]}: {e}"


def image_stamp(run: Callable[..., Any], tag: str) -> tuple[bool, str, str]:
    """(present, its pca.stamp label or '', why it is absent) from one `docker image inspect`."""
    r, err = _call(run, ["docker", "image", "inspect", "-f", STAMP_FORMAT, tag], 10)
    if r is None:
        return False, "", err
    if r.returncode != 0:
        return False, "", _tail(r) or f"docker image inspect exited {r.returncode}"
    label = r.stdout.strip()
    return True, ("" if label == "<no value>" else label), ""


def check_pca() -> dict:
    from pca._version import __version__, build_commit
    mode = assets.mode()
    commit = build_commit()
    try:  # what the installer recorded; None in a checkout run without an install, or a copied package
        dist = importlib.metadata.version("pca")
    except importlib.metadata.PackageNotFoundError:
        dist = None
    py = platform.python_version()
    data = {"version": __version__, "commit": commit, "dist_version": dist, "python": py,
            "package": str(assets.PACKAGE), "mode": mode}
    # H4: installed metadata that names another version means the package was copied over or half
    # upgraded: report it, required, rather than print a version that is not the code running.
    ok = mode == "checkout" or dist is None or dist == __version__
    detail = (f"pca {__version__} (commit {commit or 'unknown'}) · Python {py} · {mode} · {assets.PACKAGE}"
              + ("" if ok else f" · installed metadata says {dist}"))
    return _check("pca", ok, True, detail, data)


def check_assets() -> tuple[dict, str | None]:
    """The check, and the recipe stamp (None when a recipe could not be read: D9)."""
    missing = assets.missing()
    problem = ""
    try:
        stamp: str | None = env.base_stamp(assets.ROOT)
    except OSError as e:
        stamp, problem = None, f"cannot read {e.filename or assets.ROOT}: {e.strerror or e}"
    data = {"root": str(assets.ROOT), "runner": str(assets.RUNNER), "missing": missing, "stamp": stamp}
    if missing or stamp is None:
        parts = [f"missing under {assets.ROOT}: {', '.join(missing)}"] if missing else []
        parts += [problem] if problem else []
        return _check("assets", False, True, "; ".join(parts), data), stamp
    detail = f"runner and {len(assets.RECIPES)} recipes under {assets.ROOT} · recipe stamp {stamp}"
    return _check("assets", True, True, detail, data), stamp


def check_docker(run: Callable[..., Any]) -> dict:
    r, err = _call(run, ["docker", "version", "--format", "{{.Server.Version}}"], 10)
    if r is None:
        return _check("docker", False, True, err)
    if r.returncode != 0:
        return _check("docker", False, True, _tail(r) or f"docker version exited {r.returncode}")
    server = r.stdout.strip()
    return _check("docker", True, True, f"server {server}", {"server": server})


def check_sandbox(run: Callable[..., Any], stamp: str | None, docker_ok: bool, build: bool) -> dict:
    if stamp is None:
        return _check("sandbox", False, True,
                      "no recipe stamp: the assets check could not read the recipes, so nothing was probed")
    if not docker_ok:
        return _check("sandbox", False, True, "not probed: docker is not available")
    present, label, why = image_stamp(run, env.BASE_IMAGE)
    data: dict[str, Any] = {"image": env.BASE_IMAGE, "present": present, "image_stamp": label,
                            "recipe_stamp": stamp}
    if build:
        r, err = _call(run, runner_argv(["python", "-c", "pass"], script=assets.RUNNER), 900,
                       runner_env(no_build=False))
        if r is None or r.returncode != 0:
            return _check("sandbox", False, True, f"building {env.BASE_IMAGE} failed: {err or _tail(r)}", data)
    elif not present or label != stamp:
        state = f"absent ({why})" if not present else f"stale (image stamp {label or 'none'}, recipe stamp {stamp})"
        return _check("sandbox", False, True, f"{env.BASE_IMAGE} is {state}: run `pca doctor --build`", data)
    r, err = _call(run, runner_argv(["python", "-c", PROBE], script=assets.RUNNER), 120, runner_env(no_build=True))
    if r is None:
        return _check("sandbox", False, True, f"the probe did not run: {err}", data)
    if r.returncode == 2 and "PCA_NO_BUILD" in (r.stderr or ""):
        return _check("sandbox", False, True, f"{env.BASE_IMAGE} changed after the check and was not rebuilt "
                      "(PCA_NO_BUILD=1): run `pca doctor --build`", data)
    if r.returncode != 0:
        return _check("sandbox", False, True, f"the probe exited {r.returncode}: {_tail(r)}", data)
    line = next((x for x in r.stdout.splitlines() if x.startswith(MARKER)), None)
    if line is None:
        return _check("sandbox", False, True, f"the probe printed no {MARKER.strip()} line: {_tail(r)}", data)
    info = json.loads(line[len(MARKER):])
    data.update(file=info["file"], containment=info["detail"])
    if not info["ok"]:
        return _check("sandbox", False, True, f"not contained: {info['detail']}", data)
    if not info["file"].startswith("/repo/src/pca/"):
        return _check("sandbox", False, True,
                      f"the container imported pca from {info['file']}, not /repo/src/pca", data)
    return _check("sandbox", True, True,
                  f"contained · {env.BASE_IMAGE} stamp {stamp} · pca from {info['file']}", data)


def check_model(get: Callable[[str, float], Any], model: str, url: str) -> dict:
    base = url.rstrip("/")
    try:
        version = get(f"{base}/api/version", 3.0).get("version", "?")
        tags = get(f"{base}/api/tags", 3.0)
        names = sorted({n for m in tags.get("models", []) for n in (m.get("name"), m.get("model")) if n})
    except Exception as e:  # refused, timed out, an HTTP error, not JSON: each is a failed check
        return _check("model", False, True, f"{base} did not answer: {type(e).__name__}: {e}",
                      {"url": base, "model": model})
    data = {"url": base, "model": model, "server": version, "models": len(names)}
    if model not in names and f"{model}:latest" not in names:
        return _check("model", False, True,
                      f"{model} is not on {base} ({len(names)} model(s) there): run `ollama pull {model}`", data)
    return _check("model", True, True, f"{model} on {base} · server {version}", data)


def _pins() -> dict[str, str] | None:
    """pca's own name==version requirements when installed; None in a checkout, whose metadata may be stale,
    and None when pca has no distribution metadata (a copied package; check_pca then reports version unknown)."""
    if assets.mode() != "installed":
        return None
    try:
        requires = importlib.metadata.requires("pca") or []
    except importlib.metadata.PackageNotFoundError:
        return None
    pins: dict[str, str] = {}
    for req in requires:
        name, sep, version = req.partition("==")
        if sep:
            pins[name.strip().lower().replace("_", "-")] = version.split(";")[0].strip()
    return pins


def check_languages(load: Callable[[str], Any]) -> dict:
    try:
        ts = load("tree_sitter")
    except Exception as e:
        return _check("languages", False, True, f"tree_sitter: {type(e).__name__}: {e}")
    errors: list[str] = []
    parsed: list[str] = []
    for name, module, fn, sample in GRAMMARS:
        try:
            tree = ts.Parser(ts.Language(getattr(load(module), fn)())).parse(sample.encode())
        except Exception as e:
            errors.append(f"{name} ({module}): {type(e).__name__}: {e}")
            continue
        if tree.root_node.has_error:
            errors.append(f"{name} ({module}): the sample parsed with an error node")
        else:
            parsed.append(name)
    versions: dict[str, str | None] = {}
    for dist in DISTS:
        try:
            versions[dist] = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            versions[dist] = None
    pins = _pins()
    for dist in DISTS if pins is not None else ():
        if pins.get(dist) and versions[dist] != pins[dist]:
            errors.append(f"{dist} {versions[dist]} is installed, pca pins {pins[dist]}")
    data = {"parsed": parsed, "versions": versions, "pins": pins}
    if errors:
        return _check("languages", False, True, "; ".join(errors), data)
    return _check("languages", True, True,
                  f"{', '.join(parsed)} parse · tree-sitter {versions['tree-sitter']}", data)


def check_images(run: Callable[..., Any], docker_ok: bool) -> dict:
    if not docker_ok:
        return _check("images", False, False, "not probed: docker is not available")
    found: dict[str, str] = {}
    absent: list[str] = []
    for tag in OTHER_IMAGES:
        present, label, _ = image_stamp(run, tag)
        if present:
            found[tag] = label
        else:
            absent.append(tag)
    r, err = _call(run, ["docker", "image", "ls", "--format", "{{.Tag}}", "pca-env"], 10)
    envs = len(r.stdout.split()) if r is not None and r.returncode == 0 else None
    parts = [f"{t} (stamp {s or 'none'})" for t, s in found.items()] + [f"{t} absent" for t in absent]
    parts.append(f"{envs} pca-env image(s)" if envs is not None
                 else f"pca-env images not listed: {err or _tail(r)}")
    data = {"present": found, "absent": absent, "pca_env": envs}
    return _check("images", not absent, False, " · ".join(parts), data)


def diagnose(*, model: str, url: str, build: bool = False,
             run: Callable[..., Any] = subprocess.run,
             get: Callable[[str, float], Any] = http_get,
             load: Callable[[str], Any] = importlib.import_module) -> dict:
    """Every check in NAMES order, as one dict {ok, mode, checks}; ok when every required check is."""
    pca_check = check_pca()
    assets_check, stamp = check_assets()
    docker_check = check_docker(run)
    checks = [pca_check, assets_check, docker_check,
              check_sandbox(run, stamp, docker_check["ok"], build),
              check_model(get, model, url),
              check_languages(load),
              check_images(run, docker_check["ok"])]
    return {"ok": all(c["ok"] for c in checks if c["required"]), "mode": assets.mode(), "checks": checks}


def _mark(check: dict) -> str:
    if check["ok"]:
        return "ok"
    return "FAIL" if check["required"] else "warn"


def render(report: dict) -> str:
    """One line per check: ok, FAIL (a required check failed) or warn (an informational one did)."""
    return "\n".join(f"  {_mark(c):5} {c['name']:10}{c['detail']}" for c in report["checks"])
