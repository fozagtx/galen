"""galen watch: runs the full machine when a new commit touches handlers, ORM models, queries, pool/timeout/retry configs
or dependency manifests, using the merge-base against the baseline ref."""
from __future__ import annotations

import time

from .change import endpoint_scope, git_ingest


def evaluate_head(repo: str, baseline: str, last_seen: str | None):
    """Returns (head_sha, should_run, files). Pure git; no model."""
    head = git_ingest.resolve_sha(repo, "HEAD")
    if head == last_seen:
        return head, False, []
    mb = git_ingest.merge_base(repo, baseline, head)
    files = git_ingest.changed_files(repo, mb, head)
    return head, endpoint_scope.touches_trigger(files), files


def watch(repo: str, baseline: str, runs_dir: str, interval: float = 10, once: bool = False, target_dir: str = "") -> int:
    from .pipeline import Run
    last = None
    while True:
        head, go, files = evaluate_head(repo, baseline, last)
        if head != last:
            print(f"[watch] HEAD {head[:8]}: {'triggering run' if go else 'no trigger files; skipped'} ({len(files)} files changed vs merge-base)", flush=True)
            if go:
                mb = git_ingest.merge_base(repo, baseline, head)
                run = Run.create(repo, mb, head, runs_dir, target_dir=target_dir)
                st = run.run_to_end()
                print(f"[watch] run {run.run_id}: {st['outcome']} {st['outcome_detail']}", flush=True)
            last = head
        if once:
            return 0
        time.sleep(interval)
