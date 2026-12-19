import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
BENCH = os.path.join(os.path.dirname(HERE), "bench")
os.environ["SAVANT_BACKEND"] = "none"  # deterministic tests never call a model
SCEN = {"vus": 40, "duration_s": 8, "sleep_s": 0.05, "seed": 1337}


def _real_run(tmp_path_factory, case):
    from galen import casebuild
    from galen.pipeline import Run
    root = tmp_path_factory.mktemp(case)
    built = casebuild.build_case(BENCH, case, str(root / "repo"))
    run = Run.create(built["repo"], built["baseline"], built["candidate"], str(root / "runs"), SCEN, reps=1)
    run.run_to_end()
    return run, built


@pytest.fixture(scope="session")
def p03(tmp_path_factory):
    """REAL k6 run against the real planted-fault target; stops BLOCKED at DIAGNOSE (no SUBQ_API_KEY)."""
    return _real_run(tmp_path_factory, "P03")


@pytest.fixture(scope="session")
def c01(tmp_path_factory):
    """REAL k6 run against the healthy control; must end NO_ACTION."""
    return _real_run(tmp_path_factory, "C01")
