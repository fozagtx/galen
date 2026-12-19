"""Real git ingestion. All git calls use argv lists (no shell strings)."""
from __future__ import annotations

import fnmatch
import io
import os
import re
import subprocess
import tarfile

from ..evidence.store import EvidenceStore

CONFIG_EXT = (".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".env", ".properties")
CONFIG_NAMES = ("Dockerfile", "docker-compose.yml", "docker-compose.yaml", "Makefile")
OPENAPI_NAMES = ("openapi.json", "openapi.yaml", "openapi.yml", "swagger.json")
DROPPABLE = ["*/node_modules/*", "node_modules/*", "vendor/*", "*/vendor/*", "*.lock", "package-lock.json", "poetry.lock",
             "uv.lock", "dist/*", "build/*", "*.min.js", "*_pb2.py", "*/generated/*", "generated/*", "*.sqlite", "*.png", "*.jpg"]
MAX_FILE = 1_000_000


def git(repo: str, *args: str, check: bool = True, raw: bool = False):
    p = subprocess.run(["git", "-C", repo, *args], capture_output=True, check=False)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout if raw else p.stdout.decode("utf-8", errors="replace")


def resolve_sha(repo: str, ref: str) -> str:
    return git(repo, "rev-parse", "--verify", ref + "^{commit}").strip()


def merge_base(repo: str, a: str, b: str) -> str:
    return git(repo, "merge-base", a, b).strip()


def changed_files(repo: str, base: str, cand: str) -> list[str]:
    return [l for l in git(repo, "diff", "--name-only", f"{base}..{cand}").splitlines() if l]


def commits_between(repo: str, base: str, cand: str) -> list[str]:
    return [l for l in git(repo, "rev-list", "--reverse", f"{base}..{cand}").splitlines() if l]


def history_before(repo: str, base: str, n: int) -> list[str]:
    return [l for l in git(repo, "rev-list", f"--max-count={n}", base).splitlines() if l]


def is_droppable(path: str) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in DROPPABLE)


def file_kind(path: str) -> str:
    base = os.path.basename(path)
    if base in OPENAPI_NAMES:
        return "openapi"
    if path.endswith(CONFIG_EXT) or base in CONFIG_NAMES or base.startswith(".env"):
        return "config_key"
    return "source_range"


def snapshot(repo: str, sha: str, dest: str) -> None:
    """Export the tree at sha into dest (isolated checkout via git archive; no working-tree mutation)."""
    os.makedirs(dest, exist_ok=True)
    data = git(repo, "archive", "--format=tar", sha, raw=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        tf.extractall(dest, filter="data")


def list_files(repo: str, sha: str) -> list[str]:
    return [l for l in git(repo, "ls-tree", "-r", "--name-only", sha).splitlines() if l]


def read_file(repo: str, sha: str, path: str) -> str | None:
    b = git(repo, "show", f"{sha}:{path}", raw=True, check=False)
    if not b or len(b) > MAX_FILE or b"\x00" in b:
        return None
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return None


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def parse_hunks(patch: str) -> list[dict]:
    """Split a `git show -p` body into hunks: [{file, old_start, old_len, new_start, new_len, text}]."""
    out, cur_file, cur = [], None, None
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            cur = None
            cur_file = line.split(" b/", 1)[-1]
        elif line.startswith("@@"):
            m = _HUNK.match(line)
            cur = {"file": cur_file, "old_start": int(m.group(1)), "old_len": int(m.group(2) or 1),
                   "new_start": int(m.group(3)), "new_len": int(m.group(4) or 1), "lines": [line]}
            out.append(cur)
        elif cur is not None and not line.startswith(("--- ", "+++ ", "index ")):
            cur["lines"].append(line)
    for h in out:
        h["text"] = "\n".join(h.pop("lines"))
    return out


def ingest_change(store: EvidenceStore, repo: str, base: str, cand: str, history: int = 5, ledger_seq: int | None = None) -> dict:
    """Ingest commits, diff hunks, config and source snapshots into the evidence store. Returns a summary."""
    b8, c8 = base[:8], cand[:8]
    in_range = commits_between(repo, base, cand)
    older = history_before(repo, base, history)
    listing = []
    for sha in in_range + older:
        fmt = git(repo, "show", "-s", "--format=%an%x1f%aI%x1f%s%x1f%b", sha).rstrip("\n").split("\x1f")
        store.add_commit(sha, fmt[2], fmt[0], fmt[1], fmt[3] if len(fmt) > 3 else "")
        patch = git(repo, "show", "--format=", "-p", "--no-color", "--no-ext-diff", sha)
        hunks = parse_hunks(patch)
        refs = []
        for i, h in enumerate(hunks, start=1):
            ref = f"DIFF-{sha[:8]}#hunk{i}"
            aid = f"diffhunk:{ref}"
            store.add_artifact(aid, "diff_hunk", f"{h['file']}\n{h['text']}\n", path=h["file"], commit=sha, ledger_seq=ledger_seq)
            store.add_hunk(ref, sha, h["file"], h["old_start"], h["old_len"], h["new_start"], h["new_len"], aid)
            refs.append({"ref": ref, "file": h["file"], "new_start": h["new_start"], "new_len": h["new_len"]})
        listing.append({"sha": sha, "in_range": sha in in_range, "subject": fmt[2], "hunks": refs})
    store.set_meta("commit_order", [c["sha"] for c in listing])
    store.set_meta("in_range", in_range)
    store.commit_db()
    files_cand = list_files(repo, cand)
    changed = changed_files(repo, base, cand)
    n_src = n_cfg = 0
    for sha, paths in ((cand, files_cand), (base, [p for p in changed if p in set(list_files(repo, base))])):
        for p in paths:
            txt = read_file(repo, sha, p)
            if txt is None:
                continue
            kind = file_kind(p)
            prefix = "cfg" if kind in ("config_key", "openapi") else "src"
            aid = f"{prefix}:{p}@{sha[:8]}"
            if store.artifact(aid):
                continue
            store.add_artifact(aid, "config_key" if prefix == "cfg" else "source_range", txt, path=p, commit=sha,
                               ledger_seq=ledger_seq, meta={"droppable": is_droppable(p), "file_kind": kind})
            n_cfg += prefix == "cfg"
            n_src += prefix == "src"
    return {"base": base, "candidate": cand, "commits": listing, "changed_files": changed, "source_files": n_src,
            "config_files": n_cfg}
