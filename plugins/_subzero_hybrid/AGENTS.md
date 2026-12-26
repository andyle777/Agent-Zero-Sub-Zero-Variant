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
  engine. It was wired in the synthesis pass (SZ-2) by
  `engine.run_repair_if_triggered` and the
  `tool_execute_after` extension, behind `repair_enabled`.
- `helpers/hybrid/foresight.py` owns the deterministic
  decomposer and the (score, reason) rankers.
- `helpers/hybrid/engine.py` owns config normalization,
  the per-agent journal (acceptance-phase outcomes SZ-1,
  append-only rotation archive SZ-4, prompt-form pattern
  annotations SZ-5), plan building, gated execution, the
  subordinate leaf executor, and the Stage 3 repair wiring.
  It also owns the NemoClaw pattern set landed 26 Dec 2026:
  the declared trust tiers (`TRUST_TIERS`), the config plan
  step (`plan_config_change`) and journal trace mining
  (`mine_journal`).
- `hooks.py` routes both config hook directions through
  `engine.normalize_config`.
- `extensions/python/tool_execute_before/` owns the advisory
  annotation; `extensions/python/tool_execute_after/` owns
  outcome recording and the repair trigger; `tools/` owns
  the `subzero_plan` tool.
- `tests/regression.py` + `regression_cases*.json` own the
  SZ-3 frozen regression suite (development + sealed
  slices); `tests/run_regression.py` scores it into
  `tests/regression_archive.md`.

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
  `repair_enabled: false`. The repair wiring (synthesis
  SZ-2) triggers only on an external signal (test failure,
  tool error, non-zero exit, policy denial, tool
  exception) — never on the model's own assessment — is
  bounded by `repair_max_iterations`, journals every
  attempt with its signal, and preserves the original
  failed attempt. It must never write under
  `plugins/_tool_access/`.
- `plan_config_change` is a report, never a save path: it
  diffs normalized configs, surfaces normalization
  adjustments and trust-tier violations, and reports the
  repair flag's state — repair is wired behind
  `repair_enabled` (SZ-2) and defaults off, so a proposed
  `repair_enabled: true` is a policy-owned surface change,
  not a claim on a non-existent capability. It writes
  nothing. `mine_journal` findings are candidate eval
  cases for the plugin tests — proposals with
  denominators, adopted only by a human adding a test.
- Journal entries are never dropped: rotation moves them
  to the append-only archive (SZ-4), and an annotation
  with no stated expectation records outcome `unstated`,
  never a silent `grounded` (SZ-1).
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
