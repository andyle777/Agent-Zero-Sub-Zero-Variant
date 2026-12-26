# Sub-Zero Hybrid Plugin DOX

## Purpose

- Own the bundled RLM/LLM hybrid layer: advisory foresight
  over tool calls and gated recursive task decomposition,
  ported from Samus's scaffold prototype.

## Ownership

- `helpers/hybrid/rlm.py` owns the recursive task tree
  (budgets, foresight pruning, content-hash cache, journal).
- `helpers/hybrid/efficiency.py` owns run accounting
  (RunLedger summary lines with unit, denominator, window).
- `helpers/hybrid/repair_loop.py` owns the repair-cycle
  engine; it is deliberately not wired to any tool yet.
- `helpers/hybrid/foresight.py` owns the deterministic
  decomposer and the (score, reason) rankers.
- `helpers/hybrid/engine.py` owns config normalization,
  the per-agent journal, plan building, gated execution and
  the subordinate leaf executor.
- `hooks.py` routes both config hook directions through
  `engine.normalize_config`.
- `extensions/python/tool_execute_before/` owns the advisory
  annotation; `tools/` owns the `subzero_plan` tool.

## Local Contracts

- The foresight extension file is `_20_…` by contract: it
  must run after `_tool_access`'s `_10_enforce_tool_policy`.
  Never rename it below `_20`, and never let its output feed
  an allow/deny decision.
- Advisory mode never mutates tool arguments, never raises
  into the execution path, and journals on the agent only.
- Gated decomposition executes only through
  `tools/call_subordinate.py` dispatch, so superior policy
  intersection (#2149) covers every leaf; no component here
  writes under `plugins/_tool_access/` (#2152).
- Defaults stay conservative: `gated_decomposition: false`,
  `repair_enabled: false`. The repair tool is rollout
  stage 3 and must not be wired without its own pass.
- Ledger figures keep estimates and provider-reported usage
  in separate fields; no energy or water conversion is
  claimed anywhere in this plugin.

## Verification

- Run `pytest plugins/_subzero_hybrid/tests/test_subzero_hybrid.py -q`.
- After any change here, also run the tool-policy suites
  (`tests/test_tool_policy.py`, `tests/test_tool_action_policy.py`)
  and the full suite before calling the tree clean.

## Child DOX Index

No child DOX files.
