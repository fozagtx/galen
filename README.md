<h1 align="center">galen</h1>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/model-SubQ%20Savant%201.4-7E3FB2" alt="SubQ Savant 1.4">
  <img src="https://img.shields.io/badge/%23BuiltWithSavant-contest-black" alt="#BuiltWithSavant">
</p>

galen is an MCP server that finds why a commit got slow under load and proves the fix. It load-tests the baseline and candidate commits with k6, gives SubQ Savant the whole repository, the diff, the configs and every raw trace and log from both runs in one request, and only reports a fix after the same load test passes again.

Every step is written to a hash-chained ledger. Citations the model makes are checked against the stored evidence, and any finding with a fabricated or altered citation is rejected.

<p align="center">
  <img src="assets/detect.gif" alt="galen running k6 against two commits of the P03 case and detecting a regression" width="900">
  <br><sub>Real k6 runs on case P03, played at 3× speed.</sub>
</p>

## Use as an MCP server

galen runs on macOS and Linux with Python 3.12, [k6](https://grafana.com/docs/k6/latest/set-up/install-k6/) and git. The model is SubQ Savant through [OpenCode](https://opencode.ai), which serves `opencode/subq-savant-1.4-free` without an API key.

### 1. Install

```bash
git clone https://github.com/fozagtx/galen && cd galen
uv venv --python 3.12 && uv pip install -e ".[dev]"
.venv/bin/galen doctor
```

`doctor` checks Python packages, git, k6, disk space, the Savant backend and the integrity of every stored ledger. Docker is optional.

### 2. Connect OpenCode

The repository ships an `opencode.json`. Start OpenCode in the `galen` folder and it loads the server. To use galen from another project, add this entry with absolute paths:

```json
{
  "model": "opencode/subq-savant-1.4-free",
  "mcp": {
    "galen-mcp": {
      "type": "local",
      "command": ["/absolute/galen/.venv/bin/galen", "--runs-dir", "/absolute/galen/.galen/runs", "mcp", "--transport", "stdio"],
      "environment": { "SAVANT_BACKEND": "opencode" }
    }
  }
}
```

The server exposes eight tools: `step`, `get_state`, `get_ledger`, `verify_ledger`, `get_evidence`, `doctor`, `render_report` and `run_benchmark`. The driving agent advances the run one legal action at a time with `step`. Anything outside the legal next actions is refused and logged. [`AGENTS.md`](AGENTS.md) gives OpenCode the workflow.

### 3. Run your first case

The bundled case P03 is a small multi-service shop with a planted connection-pool fault: one commit drops an explicit pool size and the next holds a connection while it calls another service.

```bash
.venv/bin/galen build-case P03 --out /tmp/p03
.venv/bin/galen run --repo /tmp/p03 --baseline HEAD~1 --candidate HEAD --duration 15 --until DETECT
```

This runs the same k6 scenario against both commits and stops after detection. Remove `--until DETECT` to continue through diagnosis, the adversarial review, patching and the recovery re-run.

## How a run works

1. **Load.** Both commits run the identical k6 scenario with the same seed, users and duration. Scenarios take typed parameters only, never shell strings.
2. **Collect.** Traces, application and database logs, pool metrics and k6 records go into a content-addressed evidence store.
3. **Detect.** Code computes percentiles, error rates and throughput. Healthy controls and intentional throttling end in `NO_ACTION`.
4. **Diagnose.** The repository, diff, configs, computed facts and all raw telemetry are packed into one Savant request. Every citation in the answer is checked for existence, hash, quote, line range and time window.
5. **Challenge.** A separate Savant pass tries to disprove the diagnosis with benign explanations such as warm-up, host contention or load-generator saturation.
6. **Patch and prove.** The patch is applied in a scratch worktree, built and tested, then the k6 scenario re-runs. `FIXED_VERIFIED` requires a statistical recovery test to pass. Patches may not touch tests, scenarios or thresholds.

`galen verify --run <run_id>` recomputes the hash chain and reports the first edited, deleted or reordered record.

## Measured results

**Detection on case P03.** Three separate real k6 runs, 15 seconds per commit, on an Apple silicon Mac:

| Signal | Candidate vs baseline |
|--------|----------------------:|
| p99 latency | 3.45× to 4.83× (+266 to +296 ms) |
| Error rate | +37.7 to +38.6 points |
| Successful throughput | 0.23× |

Verdict in all three: `REGRESSION`.

**Context accepted by `opencode/subq-savant-1.4-free`.** A random code was planted in filler text of increasing size, and the model was asked to return it ([`bench/probe_context.py`](bench/probe_context.py), raw results in [`bench/results`](bench/results)):

| Input tokens (reported by the API) | Code recalled | Time |
|-----------------------------------:|:-------------:|-----:|
| 32,298 | yes | 4.8 s |
| 199,953 | yes | 5.5 s |
| 415,209 | yes | 13.0 s |
| 773,549 | yes | 17.5 s |
| 1,490,207 | yes | 41.5 s |
| 2,010,299 | yes | 62.6 s |

Larger probes were refused by OpenCode, which does not attach files over 10 MiB. Packs above about 2M tokens need the direct API (`SUBQ_API_KEY`, `SAVANT_BACKEND=api`).

The test suite has 76 tests: `.venv/bin/python -m pytest -q`.

## Commands

| Command | Purpose |
|---------|---------|
| `galen doctor` | Check the runtime |
| `galen build-case <case> --out <dir>` | Create a benchmark case repository |
| `galen run --repo <dir> --baseline <ref> --candidate <ref>` | Run the full loop |
| `galen verify --run <run_id>` | Recompute the ledger hash chain |
| `galen report --run <run_id> --out report.html` | Render the HTML report |
| `galen watch --repo <dir> --baseline origin/main` | Run on new commits that touch handlers, queries, pool, timeout or retry config |
| `galen bench --suite bench/suite.yaml` | Run the benchmark arms |
| `galen mcp --transport stdio` | Start the MCP server |

A GitHub Action that runs the loop on pull requests is in [`action/`](action).

Licensed under [MIT](LICENSE).
