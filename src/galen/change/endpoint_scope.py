"""Map a diff to affected endpoints: route table -> handler module -> transitive intra-repo imports."""
from __future__ import annotations

import ast
import os


def _module_to_file(root: str, mod: str) -> str | None:
    p = mod.replace(".", "/")
    for cand in (p + ".py", p + "/__init__.py"):
        if os.path.exists(os.path.join(root, cand)):
            return cand
    return None


def parse_routes(root: str) -> dict[str, str]:
    """Reads a literal ROUTES = {"GET /x": "pkg.mod"} from routes.py (anywhere in the tree)."""
    for dp, _, fs in os.walk(root):
        if "routes.py" in fs:
            tree = ast.parse(open(os.path.join(dp, "routes.py"), encoding="utf-8").read())
            for n in ast.walk(tree):
                if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "ROUTES" for t in n.targets):
                    try:
                        return dict(ast.literal_eval(n.value))
                    except Exception:
                        return {}
    return {}


def imports_of(root: str, relfile: str) -> set[str]:
    try:
        tree = ast.parse(open(os.path.join(root, relfile), encoding="utf-8").read())
    except (SyntaxError, OSError):
        return set()
    out = set()
    for n in ast.walk(tree):
        mods = []
        if isinstance(n, ast.Import):
            mods = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
            mods = [n.module] + [f"{n.module}.{a.name}" for a in n.names]
        for m in mods:
            f = _module_to_file(root, m)
            if f:
                out.add(f)
    return out


def reachable(root: str, start: str) -> set[str]:
    seen, stack = set(), [start]
    while stack:
        f = stack.pop()
        if f in seen:
            continue
        seen.add(f)
        stack.extend(imports_of(root, f) - seen)
    return seen


def scope_endpoints(root: str, changed_files: list[str]) -> dict:
    routes = parse_routes(root)
    endpoints, affected, protected = [], [], set()
    changed = set(changed_files)
    for route, mod in routes.items():
        hf = _module_to_file(root, mod)
        if not hf:
            continue
        reach = reachable(root, hf)
        # config files belong to the package directory with the same stem (config/orders.toml -> orders/)
        pkgs = {os.path.dirname(f) for f in reach}
        cfg_hit = [c for c in changed if c.startswith("config/") and os.path.splitext(os.path.basename(c))[0] in pkgs]
        hit = sorted((reach & changed) | set(cfg_hit))
        endpoints.append({"route": route, "handler": hf, "reachable": sorted(reach), "changed_hits": hit})
        if hit:
            affected.append(route)
            protected |= reach
    return {"endpoints": endpoints, "affected": affected, "protected_paths": sorted(protected)}


TRIGGER_PATTERNS = ("handler", "service", "route", "model", "query", "queries", "db", "pool", "timeout", "retry", "gateway",
                    "config/", "requirements", "pyproject", "package.json", "go.mod", "pom.xml", "Cargo.toml")


def touches_trigger(files: list[str]) -> bool:
    """Watch mode: does a commit touch handlers, ORM models, queries, pool/timeout/retry configs or dependency manifests?"""
    return any(any(t in f.lower() for t in TRIGGER_PATTERNS) for f in files)
