import numpy as np
import pytest

from galen.load.scenario_scaffold import ScenarioError, ScenarioParams, render_script, scenario_hash
from galen.load.stats import Rep, bootstrap_ci, minimality, summarize
from galen.patch.apply import PatchError, apply_edits
from galen.verify.patch_scope import check_scope


def test_scaffold_deterministic_and_typed():
    p = ScenarioParams()
    assert render_script(p) == render_script(ScenarioParams()) and scenario_hash(p) == scenario_hash(ScenarioParams())
    assert scenario_hash(p) != scenario_hash(ScenarioParams(seed=2))
    for bad in (dict(path_template="/x; rm -rf /{id}"), dict(path_template="/api/orders"), dict(vus=0), dict(vus="20"), dict(sleep_s=-1), dict(duration_s=True)):
        with pytest.raises(ScenarioError):
            ScenarioParams(**bad).validate()


def test_bootstrap_ci_covers_mean_and_summarize():
    rng = np.random.default_rng(3)
    x = rng.normal(10, 1, 200)
    lo, hi = bootstrap_ci(x, 2000, 1)
    assert lo < 10 < hi and hi - lo < 0.6
    s = summarize(Rep(np.array([10.0, 20, 30, 40, 5000]), np.array([200, 200, 200, 200, 503]), 5.0))
    assert s["error_rate"] == 0.2 and s["errors"] == 1 and s["throughput_ok_rps"] == 0.8 and s["p99_ms"] > s["p50_ms"]


SRC = "a = 1\nb = 2\nc = 3\n"


def test_apply_ok_and_diff(tmp_path):
    (tmp_path / "m.py").write_text(SRC)
    r = apply_edits(str(tmp_path), [{"path": "m.py", "start_line": 2, "end_line": 2, "expected_original": "b = 2", "replacement": "b = 20"}])
    assert (tmp_path / "m.py").read_text() == "a = 1\nb = 20\nc = 3\n" and "-b = 2" in r["diff"] and "+b = 20" in r["diff"]


@pytest.mark.parametrize("edit,code", [
    ({"start_line": 2, "end_line": 2, "expected_original": "b = 999", "replacement": "x"}, "EXPECTED_ORIGINAL_MISMATCH"),
    ({"start_line": 2, "end_line": 9, "expected_original": "b = 2", "replacement": "x"}, "RANGE"),
    ({"start_line": 0, "end_line": 1, "expected_original": "a = 1", "replacement": "x"}, "RANGE"),
    ({"start_line": 2, "end_line": 2, "expected_original": "b = 2", "replacement": "b = ("}, "SYNTAX_ERROR"),
])
def test_apply_failures_leave_file_untouched(tmp_path, edit, code):
    (tmp_path / "m.py").write_text(SRC)
    with pytest.raises(PatchError) as e:
        apply_edits(str(tmp_path), [{"path": "m.py", **edit}])
    assert e.value.code == code and (tmp_path / "m.py").read_text() == SRC


def test_apply_missing_file(tmp_path):
    with pytest.raises(PatchError) as e:
        apply_edits(str(tmp_path), [{"path": "nope.py", "start_line": 1, "end_line": 1, "expected_original": "x", "replacement": "y"}])
    assert e.value.code == "MISSING_FILE"


@pytest.mark.parametrize("path,ok", [
    ("orders/service.py", True), ("orders/db.py", True), ("tests/test_orders.py", False), ("orders/test_x.py", False),
    ("load/scenario.k6.js", False), ("config/thresholds.toml", False), ("bench/ground_truth/P03.json", False),
    ("../etc/passwd", False), ("/abs/path.py", False), (".galen/runs/x/ledger.jsonl", False)])
def test_scope_refusal_R7(path, ok):
    assert (check_scope([{"path": path}]) == []) is ok


def test_scope_requires_existing_source():
    assert check_scope([{"path": "new_file.py"}], existing={"orders/service.py"})
    assert not check_scope([{"path": "orders/service.py"}], existing={"orders/service.py"})


def test_minimality():
    m = minimality([{"path": "a.py", "start_line": 3, "end_line": 5}], "a.py", {"a.py"})
    assert m == {"lines_changed": 3, "files_touched": 1, "files": ["a.py"], "on_causal_chain": True}
    assert not minimality([{"path": "z.py", "start_line": 1, "end_line": 1}], "a.py", {"a.py"})["on_causal_chain"]
