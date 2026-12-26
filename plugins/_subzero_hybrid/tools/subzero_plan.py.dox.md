# subzero_plan.py DOX

## Purpose

- Own the `subzero_plan` agent tool: the hybrid layer as an
  explicit, inspectable operation — decompose a job, rank its
  branches, return the plan as data, and (only behind the
  plugin's gated-decomposition flag) execute the tree.

## Ownership

- `subzero_plan.py` owns argument validation and the
  stage-1/stage-2 dispatch decision.
- `helpers/hybrid/engine.py` owns everything the tool calls:
  config, plan building, gated execution, rendering.

## Runtime Contracts

- With `gated_decomposition: false` (default) the tool is
  read-only: it walks the tree with a dry executor and
  returns scores, prune reasons, stats and the ledger line.
- With the flag on, leaves are subordinate turns created via
  `tools/call_subordinate.get_or_create_subordinate` in the
  `subzero_hybrid` slot, created on the event loop before the
  synchronous tree runs in a worker thread; each leaf bridges
  back through `run_coroutine_threadsafe` with the configured
  `leaf_timeout_seconds` bound.
- Executor failures surface as an `error:` line with the
  partial journal rendered; the tool never raises for a leaf
  failure.
- The tool never writes files, never touches the
  `_tool_access` policy store, and returns `break_loop=False`
  in all paths — the plan informs the agent's next step, it
  does not end the turn.

## Verification

- `pytest plugins/_subzero_hybrid/tests/test_subzero_hybrid.py -q`
  covers both flag states with a recording executor.
