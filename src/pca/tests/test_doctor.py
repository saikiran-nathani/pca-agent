"""Phase 10 T3: pca doctor, with a fake subprocess runner and a fake model server. No Docker, no network."""

from __future__ import annotations

import importlib
import io
import json
import subprocess

from pca import assets, cli, doctor
from pca.agent import env

STAMP = env.base_stamp()
RUNNER = str(assets.RUNNER)
MODEL, URL = "qwen3-coder:30b", "http://127.0.0.1:11434"
CONTAINED = 'PCA-DOCTOR {"file": "/repo/src/pca/__init__.py", "ok": true, "detail": "contained"}\n'
REFUSAL = ("run-in-container.sh: pca-sandbox:dev is absent or stale (recipe stamp a, image stamp 'b'); "
           "PCA_NO_BUILD=1, so nothing is built: run `pca doctor --build`\n")


class FakeRun:
    """subprocess.run for the doctor: answers by argv and records (argv, env) for every call.

    Each answer is (returncode, stdout, stderr), or an exception instance to raise."""

    def __init__(self, **answers):
        self.answers = {"version": (0, "29.8.2\n", ""), "pca-sandbox:dev": (0, STAMP + "\n", ""),
                        "pass": (0, "", ""), "probe": (0, CONTAINED, ""),
                        "pca-node:dev": (0, "n1\n", ""), "pca-rust:dev": (0, "r1\n", ""),
                        "ls": (0, "k1\nk2\n", "")} | answers
        self.calls: list[tuple[list[str], dict | None]] = []

    @staticmethod
    def key(argv):
        if argv[0] == RUNNER:
            return "probe" if argv[-1] == doctor.PROBE else "pass"
        if argv[1] == "version":
            return "version"
        if argv[1:3] == ["image", "ls"]:
            return "ls"
        return argv[-1]  # docker image inspect -f FORMAT TAG

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw.get("env")))
        answer = self.answers[self.key(argv)]
        if isinstance(answer, BaseException):
            raise answer
        rc, out, err = answer
        return subprocess.CompletedProcess(argv, rc, out, err)

    def runner_calls(self):
        return [(argv, e) for argv, e in self.calls if argv[0] == RUNNER]

    def touched(self, tag):
        return any(tag in argv for argv, _ in self.calls)


def fake_get(models=(MODEL,), refuse=False):
    def get(url, timeout):
        if refuse:
            raise ConnectionRefusedError(61, "Connection refused")
        if url.endswith("/api/version"):
            return {"version": "0.40.13"}
        return {"models": [{"name": m, "model": m} for m in models]}
    return get


def diagnose(run=None, get=None, model=MODEL, **kw):
    return doctor.diagnose(model=model, url=URL, run=run or FakeRun(), get=get or fake_get(), **kw)


def by_name(report):
    return {c["name"]: c for c in report["checks"]}


def main(argv, run=None, get=None):
    buf = io.StringIO()
    deps = cli.Deps(run=run or FakeRun(), http_get=get or fake_get())
    code = cli.main([*argv, "--model", MODEL, "--url", URL], deps=deps, out=buf)
    return code, buf.getvalue()


def probe_says(file="/repo/src/pca/__init__.py", ok=True, detail="contained"):
    return (0, "PCA-DOCTOR " + json.dumps({"file": file, "ok": ok, "detail": detail}) + "\n", "")


def test_healthy_machine_passes_every_check():
    fake = FakeRun()
    r = diagnose(run=fake)
    assert r["ok"] is True
    assert [c["name"] for c in r["checks"]] == list(doctor.NAMES)
    assert all(c["ok"] for c in r["checks"])
    assert by_name(r)["sandbox"]["data"]["file"] == "/repo/src/pca/__init__.py"
    assert [argv for argv, _ in fake.runner_calls()] == [[RUNNER, "python", "-c", doctor.PROBE]]


def test_docker_down_fails_docker_and_skips_sandbox():
    fake = FakeRun(version=(1, "", "Cannot connect to the Docker daemon"))
    r = diagnose(run=fake)
    c = by_name(r)
    assert c["docker"]["ok"] is False and "Cannot connect" in c["docker"]["detail"]
    assert c["sandbox"]["ok"] is False and "docker" in c["sandbox"]["detail"]
    assert c["images"]["ok"] is False and c["images"]["required"] is False
    assert fake.runner_calls() == []
    assert not fake.touched("pca-sandbox:dev")
    assert r["ok"] is False


def test_docker_binary_missing_is_a_failed_check():
    r = diagnose(run=FakeRun(version=FileNotFoundError(2, "No such file or directory", "docker")))
    c = by_name(r)
    assert c["docker"]["ok"] is False and "docker" in c["docker"]["detail"]
    assert c["sandbox"]["ok"] is False


def test_stale_image_names_build_and_never_runs_the_runner():
    fake = FakeRun(**{"pca-sandbox:dev": (0, "0000000000000000\n", "")})
    sb = by_name(diagnose(run=fake))["sandbox"]
    assert sb["ok"] is False
    assert "stale" in sb["detail"] and "`pca doctor --build`" in sb["detail"]
    assert fake.runner_calls() == []


def test_absent_image_names_build():
    fake = FakeRun(**{"pca-sandbox:dev": (1, "", "Error: No such image: pca-sandbox:dev")})
    sb = by_name(diagnose(run=fake))["sandbox"]
    assert sb["ok"] is False
    assert "absent" in sb["detail"] and "`pca doctor --build`" in sb["detail"]
    assert fake.runner_calls() == []


def test_not_contained_fails_with_its_detail():
    fake = FakeRun(probe=probe_says(ok=False, detail="/sys/class/net lists eth0, lo"))
    sb = by_name(diagnose(run=fake))["sandbox"]
    assert sb["ok"] is False
    assert "not contained" in sb["detail"] and "eth0" in sb["detail"]


def test_pca_imported_from_elsewhere_fails():
    fake = FakeRun(probe=probe_says(file="/usr/lib/python3/site-packages/pca/__init__.py"))
    sb = by_name(diagnose(run=fake))["sandbox"]
    assert sb["ok"] is False and "/repo/src/pca" in sb["detail"]


def test_probe_without_marker_fails():
    sb = by_name(diagnose(run=FakeRun(probe=(0, "hello\n", ""))))["sandbox"]
    assert sb["ok"] is False and "printed no PCA-DOCTOR line" in sb["detail"]


def test_no_build_refusal_names_doctor_build():
    sb = by_name(diagnose(run=FakeRun(probe=(2, "", REFUSAL))))["sandbox"]
    assert sb["ok"] is False
    assert "`pca doctor --build`" in sb["detail"] and "PCA_NO_BUILD=1" in sb["detail"]


def test_runner_env_drops_inherited_pca_variables(monkeypatch):
    for k, v in {"PCA_TARGET": "/nonexistent/target", "PCA_INPUT": "/nonexistent/input",
                 "PCA_IMAGE": "bogus:tag", "PCA_RW_DIRS": "/x:1g", "PCA_DRY_RUN": "1"}.items():
        monkeypatch.setenv(k, v)
    fake = FakeRun()
    r = diagnose(run=fake)
    calls = fake.runner_calls()
    assert calls
    for _, e in calls:
        assert {k for k in e if k.startswith("PCA_")} == {"PCA_NO_BUILD"}
        assert e["PCA_NO_BUILD"] == "1"
        assert "PATH" in e
    assert by_name(r)["sandbox"]["ok"] is True


def test_build_runs_pass_without_no_build_then_the_probe(monkeypatch):
    monkeypatch.setenv("PCA_TARGET", "/nonexistent")
    fake = FakeRun(**{"pca-sandbox:dev": (0, "0000000000000000\n", "")})
    r = diagnose(run=fake, build=True)
    calls = fake.runner_calls()
    assert [argv for argv, _ in calls] == [[RUNNER, "python", "-c", "pass"],
                                           [RUNNER, "python", "-c", doctor.PROBE]]
    assert not any(k.startswith("PCA_") for k in calls[0][1])
    assert calls[1][1]["PCA_NO_BUILD"] == "1"
    assert by_name(r)["sandbox"]["ok"] is True


def test_build_failure_fails_sandbox():
    fake = FakeRun(**{"pca-sandbox:dev": (1, "", "Error: No such image"), "pass": (1, "", "docker build failed")})
    sb = by_name(diagnose(run=fake, build=True))["sandbox"]
    assert sb["ok"] is False
    assert "building pca-sandbox:dev failed" in sb["detail"] and "docker build failed" in sb["detail"]
    assert len(fake.runner_calls()) == 1


def test_model_server_refused_fails_model():
    r = diagnose(get=fake_get(refuse=True))
    m = by_name(r)["model"]
    assert m["ok"] is False
    assert "did not answer" in m["detail"] and "Connection refused" in m["detail"]
    assert r["ok"] is False


def test_model_absent_names_the_model():
    m = by_name(diagnose(get=fake_get(models=("llama3:8b",))))["model"]
    assert m["ok"] is False
    assert "qwen3-coder:30b" in m["detail"] and "ollama pull" in m["detail"]


def test_untagged_model_matches_latest():
    r = diagnose(model="qwen2.5-coder", get=fake_get(models=("qwen2.5-coder:latest",)))
    assert by_name(r)["model"]["ok"] is True


def test_grammar_import_failure_names_the_module():
    def load(name):
        if name == "tree_sitter_rust":
            raise ImportError("no rust")
        return importlib.import_module(name)

    lang = by_name(diagnose(load=load))["languages"]
    assert lang["ok"] is False and "tree_sitter_rust" in lang["detail"]
    assert lang["data"]["parsed"] == ["python", "typescript", "tsx", "javascript"]


def test_languages_report_versions_and_no_pins_in_a_checkout():
    lang = by_name(diagnose())["languages"]
    assert lang["ok"] is True
    assert set(lang["data"]["parsed"]) == {"python", "typescript", "tsx", "javascript", "rust"}
    assert lang["data"]["versions"]["tree-sitter"] == "0.26.1"
    assert lang["data"]["pins"] is None


def test_installed_pins_are_compared(monkeypatch):
    monkeypatch.setattr(assets, "mode", lambda: "installed")
    monkeypatch.setattr(importlib.metadata, "requires", lambda name: ["httpx>=0.27", "tree-sitter==9.9.9"])
    lang = by_name(diagnose())["languages"]
    assert lang["ok"] is False
    assert "tree-sitter 0.26.1 is installed, pca pins 9.9.9" in lang["detail"]


def test_installed_without_metadata_reports_no_pins(monkeypatch):
    monkeypatch.setattr(assets, "mode", lambda: "installed")

    def no_dist(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "requires", no_dist)
    assert doctor._pins() is None
    lang = by_name(diagnose())["languages"]
    assert lang["ok"] is True
    assert lang["data"]["pins"] is None


def test_absent_images_warn_but_do_not_fail():
    fake = FakeRun(**{"pca-node:dev": (1, "", "Error: No such image"),
                      "pca-rust:dev": (1, "", "Error: No such image")})
    code, out = main(["doctor", "--json"], run=fake)
    r = json.loads(out)
    img = by_name(r)["images"]
    assert code == 0
    assert img["ok"] is False and img["required"] is False
    assert "pca-node:dev absent" in img["detail"]
    assert r["ok"] is True


def test_unreadable_recipe_reports_every_check(monkeypatch):
    def broken(root=None):
        raise FileNotFoundError(2, "No such file or directory", "/x/docker/entrypoint.sh")

    monkeypatch.setattr(env, "base_stamp", broken)
    fake = FakeRun()
    code, out = main(["doctor", "--json"], run=fake)
    r = json.loads(out)
    assert code == 1
    assert out.count("\n") == 1
    assert [c["name"] for c in r["checks"]] == list(doctor.NAMES)
    c = by_name(r)
    assert c["assets"]["ok"] is False and "docker/entrypoint.sh" in c["assets"]["detail"]
    assert c["sandbox"]["ok"] is False and "no recipe stamp" in c["sandbox"]["detail"]
    assert fake.runner_calls() == []
    assert not fake.touched("pca-sandbox:dev")


def test_json_prints_one_object():
    code, out = main(["doctor", "--json"])
    assert code == 0
    assert out.count("\n") == 1
    r = json.loads(out)
    assert r["command"] == "doctor" and r["ok"] is True


def test_text_prints_one_line_per_check():
    code, out = main(["doctor"])
    lines = out.splitlines()
    assert code == 0
    assert len(lines) == 7
    assert [line.split()[1] for line in lines] == list(doctor.NAMES)
    assert all(line.split()[0] == "ok" for line in lines)


def test_failing_required_check_exits_1():
    code, out = main(["doctor"], get=fake_get(refuse=True))
    assert code == 1
    model_line = next(line for line in out.splitlines() if line.split()[1] == "model")
    assert model_line.startswith("  FAIL")


def test_eval_refuses_when_installed(monkeypatch):
    monkeypatch.setattr(assets, "mode", lambda: "installed")
    buf = io.StringIO()
    code = cli.main(["eval", "leaderboard", "--json"], deps=cli.Deps(), out=buf)
    assert code == 2
    assert "checkout" in json.loads(buf.getvalue())["error"]
