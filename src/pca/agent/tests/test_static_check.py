"""PLAN 4.3: the static check runs before the container and refuses a broken patch."""
from pca.agent.loop import fix
from pca.agent.tests.conftest import SELECTOR
from pca.agent.tests.test_loop import FIX_ANSWER, FakeVerifier, scripted

UNDEFINED = 'EDIT {n}\n```python\ndef total(items):\n    """Sum of item prices."""\n    return sum(i.price for i in itemz)\n```\n'


def _calls_with_itemz(v):
    return [c for c in v.calls if c and "itemz" in c]


def test_static_check_refuses_before_verifier(repo, baseline, tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "static-check")
    v = FakeVerifier(baseline)
    res = fix(repo, SELECTOR, scripted(UNDEFINED, FIX_ANSWER), v, str(tmp_path / "run"), max_attempts=2)
    assert res.status == "fixed"
    a0 = res.attempts[0]
    assert a0.status == "refused"
    assert "F821" in a0.detail and "itemz" in a0.detail
    assert not _calls_with_itemz(v)


def test_feature_off_unchanged(repo, baseline, tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "")
    v = FakeVerifier(baseline)
    res = fix(repo, SELECTOR, scripted(UNDEFINED, FIX_ANSWER), v, str(tmp_path / "run"), max_attempts=2)
    assert _calls_with_itemz(v)
    assert res.attempts[0].status != "refused"


def test_clean_fix_reaches_verifier(repo, baseline, tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "static-check")
    v = FakeVerifier(baseline)
    res = fix(repo, SELECTOR, scripted(FIX_ANSWER), v, str(tmp_path / "run"), max_attempts=2)
    assert res.status == "fixed"
    assert len(res.attempts) == 1
    assert len(v.calls) >= 2


def test_feedback_in_next_prompt(repo, baseline, tmp_path, monkeypatch):
    monkeypatch.setenv("PCA_FEATURES", "static-check")
    v = FakeVerifier(baseline)
    run = tmp_path / "run"
    fix(repo, SELECTOR, scripted(UNDEFINED, FIX_ANSWER), v, str(run), max_attempts=2)
    text = (run / "attempt-02" / "prompt.txt").read_text()
    assert "refused before the tests ran" in text and "F821" in text
