"""Real probe of how much context the keyless OpenCode Savant model accepts. Attaches a file of increasing size containing one
secret code in the middle and asks for it back. Records usage reported by OpenCode (not estimates) and any error.
Usage: python bench/probe_context.py 100000 250000 500000 1000000   (target ESTIMATED tokens, chars/4)"""
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from galen.savant.opencode_backend import parse_events, split_chunks  # noqa: E402

MODEL = "opencode/subq-savant-1.4-free"


def make_file(path: str, tokens: int, code: str) -> None:
    n = tokens * 4 // 60
    with open(path, "w") as f:
        for i in range(n):
            f.write(f"LOG-cand-orders-{i:08d} INFO orders request path=/orders/{i % 2000} status=200\n")
            if i == n // 2:
                f.write(f"NOTE the secret recall code is {code}\n")


def main():
    out = []
    for t in map(int, sys.argv[1:]):
        code = f"ZX{t}Q"
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "context.txt")
            make_file(p, t, code)
            files = []
            for i, part in enumerate(split_chunks(open(p).read()), start=1):
                pp = os.path.join(d, f"part{i:02d}.txt")
                open(pp, "w").write(part)
                files += ["-f", pp]
            t0 = time.time()
            try:
                r = subprocess.run(["opencode", "run", "-m", MODEL, "--format", "json", *files,
                                    "What is the secret recall code in the attached files? Answer with the code only."],
                                   capture_output=True, text=True, timeout=900)
                ev = parse_events(r.stdout)
                row = {"target_tokens_estimated": t, "file_bytes": os.path.getsize(p), "rc": r.returncode, "answer": ev["text"][:80],
                       "recalled": code in ev["text"], "usage": ev["usage"], "errors": ev["errors"][:2], "stderr": r.stderr[-200:]}
            except subprocess.TimeoutExpired:
                row = {"target_tokens_estimated": t, "error": "timeout 900s"}
            row["wall_s"] = round(time.time() - t0, 1)
        print(json.dumps(row), flush=True)
        out.append(row)
    json.dump(out, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", "context_probe.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
