# FrontierMemory v1.2 integration

This is an evaluation adapter. It compiles public trajectories into a temporary HubStore, separates user feedback from tool failures, and exports a standalone UTF-8 Markdown folder. The source corpus, HubStore, checkpoints, and task logs stay outside Git. The default path does not call a provider or read model credentials. It drops raw episode highlights and promotes assistant workflow notes only after positive user feedback. Automatic curation uses the Hub trust gate and never sets the manual-edit flag.

## Reproduce the local smoke test

Use an independent checkout of [FrontierMemory](https://github.com/letta-ai/frontiermemory/tree/e3fb91b76776749453a21169e209b81a6af5406b) at the pinned commit. The compatibility patch is local to that checkout. It handles macOS copy semantics, zero matching verifier labels, SOCKS dependencies and Harbor job paths. For Docker task runs it defaults the environment build allowance to 3× unless the caller has specified a multiplier. The patch leaves the agent and verifier time limits alone. It has no effect on orphan processes that already exist.

```bash
# From the Raw Memory repository root
set -eu
root="$PWD"
work="$(mktemp -d)"
git clone https://github.com/letta-ai/frontiermemory.git "$work/upstream"
git -C "$work/upstream" checkout --detach e3fb91b76776749453a21169e209b81a6af5406b
patch="$root/benchmarks/frontiermemory/frontiermemory-e3fb91b.patch"
git -C "$work/upstream" apply --check "$patch"
git -C "$work/upstream" apply "$patch"
test -f "$work/upstream/tests/test_raw_memory_portability.py"
uv venv --python 3.12 "$work/env"
uv pip install --python "$work/env/bin/python" -e "$work/upstream[dev]"
export PATH="$work/env/bin:$PATH"
export PYTHONPATH="$root/packages/hub/src:$root/packages/collectors/src:$root/packages/eval/src"
export LITELLM_LOCAL_MODEL_COST_MAP=True HARBOR_TELEMETRY=off
(cd "$work/upstream" && python -m pytest -q)
python benchmarks/frontiermemory/validate_local.py --upstream "$work/upstream"
```

For an optional manifest check, fetch the public **task definitions** with `harbor dataset download letta-ai/frontier-memory@v1.2 --output-dir "$work/tasks"`, then repeat the last command with `--tasks "$work/tasks/frontier-memory"`. This does not fetch the [gated training corpus](https://huggingface.co/datasets/letta-ai/frontier-memory-corpus).

The local script verifies the pinned fixture hashes. It runs the real adapter from its packaged sources in a child process, then uses the upstream format verifier, Harbor trajectory parser, and native task-agent memory seeding and cleanup. It replaces container setup with a temporary filesystem and replaces the task model with the upstream smoke oracle. The scorer reads the rewards from the unmodified smoke verifier with filesystem paths remapped. The control runs second to detect leftover state. **Neither result measures task quality.** See [local smoke evidence](local-smoke.json). The optional configuration pass uses Harbor's `--print-config` and `JobPlan.from_config` to resolve 1 generation trial and two sets of 45 task locks. This avoids starting an engine. No target solution is executed. The pinned Harbor version warns about overlapping artifact sources at `/logs/artifacts` and `/logs/artifacts/model.patch`. Keep the released task definitions intact. Check for a retained patch and matching digests before interpreting trial results. `harbor run --dry-run` still checks the Docker daemon on this host.

## Standalone generation and Docker runs

```bash
python -m context_eval.frontier_memory_harness \
  --evidence "$work/upstream/smoke/corpus" --memory "$work/memory" --logs "$work/logs"
frontier-memory check-memory "$work/memory"

# Run only where the Linux Docker engine and required disk/memory are available.
frontier-memory build-memory-task --corpus "$work/upstream/smoke/corpus" --out "$work/task"
harbor run -p "$work/task" -a context_eval.frontier_memory_harness:RawMemoryDreamAgent \
  -m local/deterministic -e docker -y --jobs-dir "$work/jobs" --job-name raw-memory-smoke
frontier-memory check-memory "$work/jobs/raw-memory-smoke"

# Print a plan. Do not execute paid tasks until credentials, cost, and dataset terms are approved.
frontier-memory run-tasks --harness codex -m openai/gpt-6-sol -k 3 \
  --jobs-dir "$work/jobs" --memory "$work/memory" --dry-run
```

For the full comparison, generate memory from the approved v1.2 corpus on a capable worker, record the source and memory digests and generation time, and run paired jobs with identical task harness, model, effort, and attempts. The control omits `--memory`. Use distinct absolute job directories, verify 15 tasks × 3 valid attempts per arm, and keep `frontier-memory score --json` reports separate. Check invalid trials, digest mismatches, and the three world-MCP tasks before aggregating. A task with a missing reward is an infrastructure failure. Keep the official submission archive and model outputs private until reviewed.

Cloud synthesis requires `--use-llm` (Harbor `--ak use_llm=true`), an explicit Gemini or Vertex model and a runtime-injected credential scoped to the corresponding provider. Use public authorized evidence only. Provider failure, a partial parse, overlapping folders, a nonempty destination, and invalid static links fail the run. The loader does not fetch metadata credentials. Generation without cloud synthesis is labeled `local/deterministic`.
