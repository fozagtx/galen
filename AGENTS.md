# Galen agent instructions

You drive Galen through the MCP server `galen-mcp` (configured in `opencode.json`, started with `galen mcp --transport stdio`).
You are the DRIVER. You never run k6, git, patches or shell commands yourself: Galen does, and refuses anything illegal.

## Workflow (one workflow tool: `step`)

1. `step(action="START", inputs={"repo": "<path to a git repo>", "baseline": "<ref>", "candidate": "<ref>", "scenario": {"duration_s": 10}})`
   - `scenario` takes only typed fields: `vus`, `duration_s`, `sleep_s`, `seed`. Never pass a command, script or shell string (refusal R2).
2. Call `get_state` or read the previous result: `legal_next_actions` lists the only moves. Take the first one with `step(action=<name>)`.
   Repeat until `state` is terminal: `NO_ACTION`, `INCONCLUSIVE`, `PATCH_REJECTED`, `HALTED` or `FIXED_VERIFIED`.
   The long steps (BASELINE_LOAD, CANDIDATE_LOAD, DIAGNOSE, ALTERNATIVE_NARRATIVE, PLAN_PATCH, RELOAD_TEST) block for minutes; that is normal.
3. Read-only tools any time: `get_state`, `get_ledger`, `verify_ledger`, `doctor`, `get_evidence(ref_id)`. `render_report` writes the HTML report.
4. Finish by reporting: terminal state, detection verdict, the outcome detail, ledger head hash, and the result of `verify_ledger`.

## Rules you cannot bend
- A move outside `legal_next_actions` is refused (R1) and logged. Controls and intentional behaviour end in `NO_ACTION`; you cannot force diagnosis (R8).
- Diagnosis, the adversarial Alternative Narrative and patch planning happen INSIDE the server: it sends the whole packed context to Savant in
  one request and validates the answer (schema, evidence_refs verifier, adjudication). Do not invent diagnoses, evidence refs or numbers.
- A patch counts as a fix only when the identical k6 scenario re-run passes the statistical recovery test (`FIXED_VERIFIED`). Report non-success
  outcomes as they are.
- Every number you report must come from tool output. If a tool reports BLOCKED or an error, say so; never fill the gap.
