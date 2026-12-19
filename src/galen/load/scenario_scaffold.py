"""Deterministic k6 scenario scaffold with typed parameters. No shell strings, no free-form script text."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from ..util import sha256_text

_PATH = re.compile(r"^/[A-Za-z0-9_./-]*\{id\}[A-Za-z0-9_./-]*$")


class ScenarioError(ValueError):
    pass


@dataclass(frozen=True)
class ScenarioParams:
    path_template: str = "/api/orders/{id}"
    vus: int = 40
    duration_s: int = 30
    sleep_s: float = 0.05
    seed: int = 1337
    id_max: int = 2000

    def validate(self) -> "ScenarioParams":
        if not isinstance(self.path_template, str) or not _PATH.match(self.path_template):
            raise ScenarioError("path_template must be a plain path containing {id}")
        for name, lo, hi in (("vus", 1, 1000), ("duration_s", 1, 3600), ("id_max", 1, 10_000_000), ("seed", 0, 2**31)):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise ScenarioError(f"{name} must be an int in [{lo},{hi}]")
        if isinstance(self.sleep_s, bool) or not isinstance(self.sleep_s, (int, float)) or not 0 <= self.sleep_s <= 10:
            raise ScenarioError("sleep_s must be a number in [0,10]")
        return self

    def as_dict(self) -> dict:
        return asdict(self)


_TEMPLATE = """import http from 'k6/http';
import { sleep } from 'k6';
export const options = {
  vus: %(vus)d,
  duration: '%(duration_s)ds',
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
};
const SEED = %(seed)d;
const ID_MAX = %(id_max)d;
const PATH = %(path_json)s;
const SLEEP = %(sleep_s)s;
function lcg(x) { return (1664525 * x + 1013904223) %% 4294967296; }
export default function () {
  const k = lcg(SEED + __VU * 1000003 + __ITER * 7919);
  const id = 1 + (lcg(k) %% ID_MAX);
  http.get(__ENV.BASE_URL + PATH.replace('{id}', String(id)));
  sleep(SLEEP);
}
"""


def render_script(p: ScenarioParams) -> str:
    p.validate()
    return _TEMPLATE % {"vus": p.vus, "duration_s": p.duration_s, "seed": p.seed, "id_max": p.id_max,
                        "path_json": json.dumps(p.path_template), "sleep_s": repr(float(p.sleep_s))}


def scenario_hash(p: ScenarioParams) -> str:
    """Hash of the exact script (port-independent: base URL comes from the environment)."""
    return sha256_text(render_script(p))
