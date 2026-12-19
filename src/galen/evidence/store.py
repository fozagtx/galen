"""Append-only content-addressed evidence store. SQLite is an index and integrity record only: the model never
sees chunks from it. Blobs live under blobs/<sha[:2]>/<sha>; rows are never updated, only inserted."""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass

from ..util import sha256_bytes
from .ids import parse_ref

SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts(
  artifact_id TEXT PRIMARY KEY, kind TEXT NOT NULL, window TEXT, svc TEXT, path TEXT, commit_sha TEXT,
  sha256 TEXT NOT NULL, nlines INTEGER NOT NULL, ledger_seq INTEGER, meta TEXT);
CREATE TABLE IF NOT EXISTS spans(win TEXT, span_id TEXT, line INTEGER, PRIMARY KEY(win, span_id));
CREATE TABLE IF NOT EXISTS windows(win TEXT PRIMARY KEY, start_ts REAL, end_ts REAL, meta TEXT);
CREATE TABLE IF NOT EXISTS facts(fact_id TEXT PRIMARY KEY, key TEXT, text TEXT, value TEXT, refs TEXT, sha256 TEXT);
CREATE TABLE IF NOT EXISTS commits(sha TEXT PRIMARY KEY, subject TEXT, author TEXT, date TEXT, body TEXT, sha256 TEXT);
CREATE TABLE IF NOT EXISTS hunks(ref_id TEXT PRIMARY KEY, sha TEXT, file TEXT, new_start INTEGER, new_len INTEGER,
  old_start INTEGER, old_len INTEGER, artifact_id TEXT);
"""


@dataclass
class Resolved:
    ref_id: str
    kind: str
    text: str            # exact stored text of the referenced item (line, range, hunk, fact)
    sha256: str          # sha256 of the stored item text (what ingestion recorded)
    window: str | None
    artifact_id: str | None
    path: str | None = None
    commit: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    ts: float | None = None


class EvidenceStore:
    def __init__(self, root: str):
        self.root = root
        self.blob_dir = os.path.join(root, "blobs")
        os.makedirs(self.blob_dir, exist_ok=True)
        self.db = sqlite3.connect(os.path.join(root, "index.db"))
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self._lines_cache: dict[str, list[str]] = {}

    # ---- blobs
    def put_blob(self, data: bytes) -> str:
        sha = sha256_bytes(data)
        d = os.path.join(self.blob_dir, sha[:2])
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, sha)
        if not os.path.exists(p):
            with open(p, "wb") as f:
                f.write(data)
        return sha

    def blob_path(self, sha: str) -> str:
        return os.path.join(self.blob_dir, sha[:2], sha)

    def read_blob(self, sha: str) -> bytes:
        with open(self.blob_path(sha), "rb") as f:
            return f.read()

    def blob_intact(self, sha: str) -> bool:
        try:
            return sha256_bytes(self.read_blob(sha)) == sha
        except OSError:
            return False

    # ---- artifacts
    def add_artifact(self, artifact_id: str, kind: str, text: str, window: str | None = None, svc: str | None = None,
                     path: str | None = None, commit: str | None = None, ledger_seq: int | None = None,
                     meta: dict | None = None) -> dict:
        if self.db.execute("SELECT 1 FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone():
            raise ValueError(f"artifact exists (append-only): {artifact_id}")
        data = text.encode("utf-8")
        sha = self.put_blob(data)
        nlines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        self.db.execute("INSERT INTO artifacts VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (artifact_id, kind, window, svc, path, commit, sha, nlines, ledger_seq, json.dumps(meta or {})))
        self.db.commit()
        return {"artifact_id": artifact_id, "sha256": sha, "nlines": nlines}

    def artifact(self, artifact_id: str) -> dict | None:
        r = self.db.execute("SELECT artifact_id,kind,window,svc,path,commit_sha,sha256,nlines,ledger_seq,meta "
                            "FROM artifacts WHERE artifact_id=?", (artifact_id,)).fetchone()
        if not r:
            return None
        k = ["artifact_id", "kind", "window", "svc", "path", "commit", "sha256", "nlines", "ledger_seq", "meta"]
        d = dict(zip(k, r))
        d["meta"] = json.loads(d["meta"] or "{}")
        return d

    def artifacts(self, kind: str | None = None, window: str | None = None) -> list[dict]:
        q, a = "SELECT artifact_id FROM artifacts WHERE 1=1", []
        if kind:
            q += " AND kind=?"; a.append(kind)
        if window:
            q += " AND window=?"; a.append(window)
        return [self.artifact(r[0]) for r in self.db.execute(q + " ORDER BY artifact_id", a)]

    def lines(self, artifact_id: str) -> list[str]:
        if artifact_id not in self._lines_cache:
            a = self.artifact(artifact_id)
            if not a:
                return []
            self._lines_cache[artifact_id] = self.read_blob(a["sha256"]).decode("utf-8").split("\n")
            if self._lines_cache[artifact_id] and self._lines_cache[artifact_id][-1] == "":
                self._lines_cache[artifact_id].pop()
        return self._lines_cache[artifact_id]

    # ---- windows, spans, facts, commits, hunks
    def set_window(self, win: str, start_ts: float, end_ts: float, meta: dict | None = None):
        self.db.execute("INSERT OR REPLACE INTO windows VALUES (?,?,?,?)", (win, start_ts, end_ts, json.dumps(meta or {})))
        self.db.commit()

    def window(self, win: str):
        r = self.db.execute("SELECT start_ts,end_ts FROM windows WHERE win=?", (win,)).fetchone()
        return r

    def index_span(self, win: str, span_id: str, line: int):
        self.db.execute("INSERT OR IGNORE INTO spans VALUES (?,?,?)", (win, span_id, line))

    def add_fact(self, fact_id: str, key: str, text: str, value, refs: list[str]):
        self.db.execute("INSERT INTO facts VALUES (?,?,?,?,?,?)",
                        (fact_id, key, text, json.dumps(value), json.dumps(refs), sha256_bytes(text.encode())))
        self.db.commit()

    def facts(self) -> list[dict]:
        return [{"fact_id": r[0], "key": r[1], "text": r[2], "value": json.loads(r[3]), "refs": json.loads(r[4])}
                for r in self.db.execute("SELECT fact_id,key,text,value,refs FROM facts ORDER BY fact_id")]

    def add_commit(self, sha: str, subject: str, author: str, date: str, body: str):
        txt = f"{sha} {subject}\n{author} {date}\n{body}"
        self.db.execute("INSERT OR IGNORE INTO commits VALUES (?,?,?,?,?,?)", (sha, subject, author, date, body, sha256_bytes(txt.encode())))
        self.db.commit()

    def add_hunk(self, ref_id, sha, file, old_start, old_len, new_start, new_len, artifact_id):
        self.db.execute("INSERT OR IGNORE INTO hunks VALUES (?,?,?,?,?,?,?,?)",
                        (ref_id, sha, file, new_start, new_len, old_start, old_len, artifact_id))

    def commit_db(self):
        self.db.commit()

    def set_meta(self, key: str, value) -> None:
        self.db.execute("CREATE TABLE IF NOT EXISTS run_meta(key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute("INSERT OR REPLACE INTO run_meta VALUES (?,?)", (key, json.dumps(value)))
        self.db.commit()

    def get_meta(self, key: str):
        if not self.db.execute("SELECT name FROM sqlite_master WHERE name='run_meta'").fetchone():
            return None
        r = self.db.execute("SELECT value FROM run_meta WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else None

    # ---- ref resolution (used by the verifier and get_evidence)
    def resolve(self, ref_id: str) -> Resolved | None:
        p = parse_ref(ref_id)
        if not p:
            return None
        k, pt = p.kind, p.parts
        if ref_id.startswith("FACT-F-"):
            r = self.db.execute("SELECT text,sha256 FROM facts WHERE fact_id=?", (ref_id[5:],)).fetchone()
            r = r or self.db.execute("SELECT text,sha256 FROM facts WHERE fact_id=?", (ref_id,)).fetchone()
            return Resolved(ref_id, "metric_fact", r[0], r[1], None, None) if r else None
        if k in ("log_line", "metric_fact", "profile_frame", "k6_record"):
            aid = {"log_line": f"log:{pt.get('win')}:{pt.get('svc')}", "metric_fact": f"met:{pt.get('win')}",
                   "profile_frame": f"prof:{pt.get('win')}", "k6_record": f"k6:{pt.get('win')}"}[k]
            a = self.artifact(aid)
            if not a:
                return None
            n = int(pt["line"])
            ls = self.lines(aid)
            if n < 1 or n > len(ls):
                return None
            return Resolved(ref_id, k, ls[n - 1], sha256_bytes(ls[n - 1].encode()), a["window"], aid, line_start=n,
                            line_end=n, ts=line_ts(ls[n - 1]))
        if k == "span":
            win, sid = pt["win"], pt["span"]
            r = self.db.execute("SELECT line FROM spans WHERE win=? AND span_id=?", (win, sid)).fetchone()
            if not r:
                return None
            aid = f"span:{win}"
            ln = self.lines(aid)[r[0] - 1]
            return Resolved(ref_id, "span", ln, sha256_bytes(ln.encode()), win, aid, line_start=r[0], line_end=r[0], ts=line_ts(ln))
        if k in ("source_range", "config_key"):
            aid = f"{'src' if k == 'source_range' else 'cfg'}:{pt['path']}@{pt['sha']}"
            a = self.artifact(aid)
            if not a:  # allow short/long sha prefixes
                row = self.db.execute("SELECT artifact_id FROM artifacts WHERE artifact_id LIKE ? AND kind=?",
                                      (f"{'src' if k == 'source_range' else 'cfg'}:{pt['path']}@{pt['sha'][:7]}%", k)).fetchone()
                a = self.artifact(row[0]) if row else None
            if not a:
                return Resolved(ref_id, k, "", "", None, None, path=pt["path"], commit=pt["sha"]) if False else None
            ls = self.lines(a["artifact_id"])
            s = int(pt["a"]); e = int(pt["b"] or s)
            txt = "\n".join(ls[s - 1:e]) if 1 <= s <= e <= len(ls) else ""
            return Resolved(ref_id, k, txt, sha256_bytes(txt.encode()) if txt else "", None, a["artifact_id"], path=pt["path"],
                            commit=a["commit"], line_start=s if 1 <= s <= e <= len(ls) else -1, line_end=e)
        if k == "diff_hunk":
            r = self.db.execute("SELECT artifact_id FROM hunks WHERE ref_id=?", (ref_id,)).fetchone()
            if not r:
                for (rid,) in self.db.execute("SELECT ref_id FROM hunks WHERE ref_id LIKE ?", (f"DIFF-{pt['sha'][:7]}%#hunk{pt['n']}",)):
                    r = self.db.execute("SELECT artifact_id FROM hunks WHERE ref_id=?", (rid,)).fetchone()
                    ref_id = rid
                    break
            if not r:
                return None
            a = self.artifact(r[0])
            txt = "\n".join(self.lines(r[0]))
            return Resolved(ref_id, "diff_hunk", txt, a["sha256"], None, r[0], path=a["path"], commit=a["commit"])
        if k == "commit":
            r = self.db.execute("SELECT subject,author,date,body,sha256,sha FROM commits WHERE sha LIKE ?", (pt["sha"] + "%",)).fetchone()
            if not r:
                return None
            txt = f"{r[5]} {r[0]}\n{r[1]} {r[2]}\n{r[3]}"
            return Resolved(ref_id, "commit", txt, r[4], None, None, commit=r[5])
        return None


def line_ts(line: str) -> float | None:
    """Unix seconds from an ISO-prefixed log line or a JSON record with ts / start_unix_ms; else None."""
    import datetime
    s = line.lstrip()
    try:
        if s.startswith("{"):
            o = json.loads(s)
            if "start_unix_ms" in o:
                return o["start_unix_ms"] / 1000.0
            if "t" in o:
                return float(o["t"])
            s = str(o.get("ts", ""))
        tok = s.split(" ", 1)[0]
        if len(tok) >= 20 and tok[4] == "-" and tok.endswith("Z"):
            return datetime.datetime.fromisoformat(tok.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None
    return None
