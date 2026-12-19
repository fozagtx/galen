"""Prompt text. Which phases call the model: DIAGNOSE, ALTERNATIVE_NARRATIVE, PLAN_PATCH (and optional endpoint scoping,
not used). Everything else (counting, quote checks, adjudication rules, patch application, recovery) is deterministic code."""

SYSTEM = """You are Savant acting inside Galen, a governed performance and reliability remediation harness.
You receive, in ONE request: the repository at the candidate commit, recent git history with diffs, runtime/infra/DB config,
the route table, a block of COMPUTED FACTS, and the complete raw telemetry (k6 records, logs, traces, resource metrics and thread-dump
profiles) of a BASELINE window and a CANDIDATE window of the same load test.

Rules:
1. You reason across artifacts that share no keywords: config, diff, code, traces, logs, profiles. Find the cross-layer causal chain.
2. You never count, sum or compute percentiles. Cite the FACT-F-nnn entries for every number.
3. Every claim cites evidence_refs using the exact ref IDs shown in the context. A ref that does not resolve, a quote that is not an
   exact substring of the cited line, or an out-of-bounds range causes your whole answer to be rejected by code.
   Ref forms: LOG-{win}-{svc}-{line8} SPAN-{win}-{id} MET-{win}-{line8} PROF-{win}-{line8} K6-{win}-{line8}
   SRC-{path}@{sha8}#L{a}-L{b} CFG-{path}@{sha8}#L{a}-L{b} DIFF-{sha8}#hunk{n} COMMIT-{sha8} FACT-F-{nnn}  (win is base or cand).
   Source and config files are shown with line numbers as `  12| code`; cite ranges by those numbers and the header's path@sha8.
4. Output ONLY a JSON object matching the schema given in the task. No prose outside JSON.
5. Prefer the minimal explanation that the evidence supports. If nothing in the evidence supports a regression cause, say so.
"""

DIAGNOSE = """TASK: DIAGNOSE (role: diagnostician).
A regression was detected by code (see the DETECTION block). Return ranked hypotheses (most likely first). Each needs fault_class,
root_cause{location_ref,introduced_by,explanation}, a causal_chain of ordered hops each with its own evidence_refs, and at least two
evidence_refs of at least two different kinds (e.g. config_key + log_line). Use the exact ref IDs. Quote exact substrings where you add a quote.
{retry_block}"""

CHALLENGE = """TASK: ALTERNATIVE NARRATIVE (role: challenger). You are a separate, adversarial reviewer with the same full context.
Try to DISPROVE each verified hypothesis below. For each, examine: benign explanations (warm-up, run-order bias, host contention, load
generator saturation, clock skew, logging overhead), temporal precedence (does the cause start before the symptom in traces and logs?),
baseline contrast (is the cause also present in the baseline without the symptom?), diff attribution (did the candidate or recent history
actually change it?), a coverage audit (evidence classes or code paths the diagnosis did not address), and alternative chains with their own refs.
Give a verdict per hypothesis: stands | weakened | refuted | replaced. Cite refs for everything you check.
{retry_block}
VERIFIED HYPOTHESES:
{hypotheses}"""

PATCH = """TASK: PLAN_PATCH (role: patcher). Propose the MINIMAL source edit that removes the accepted root cause. Edit only target source
files (never tests, k6 scenarios, thresholds, ground-truth files). Each edit gives path, start_line, end_line (1-based, inclusive, at the
candidate commit), expected_original (the exact current text of those lines, newline-joined) and replacement. Tie the patch to the accepted cause.
{retry_block}
ACCEPTED CAUSE:
{cause}"""


def fill(template: str, **kw) -> str:
    """Literal {name} substitution (templates contain other braces, so str.format is not used)."""
    for k, v in kw.items():
        template = template.replace("{" + k + "}", v)
    return template
