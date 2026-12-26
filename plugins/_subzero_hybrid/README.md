# Sub-Zero Hybrid

The RLM/LLM hybrid layer from Samus's scaffold
(`~/workspace/samus/scaffold/`, design: `hybrid-design.md`),
ported into the Sub-Zero Variant as a bundled plugin.
R&D pass 1, 26 Dec 2026.

## What it is

A 4-for-1 mode architecture — **LLM** (single-pass
prediction), **RLM** (recursive decomposition and folding),
**AGENT** (flat tool loop), **FUSION** (the cross, and the
main mode) — plus the machinery that keeps it honest:
prediction foresight (branches scored before they run, prunes
journalled with reasons), tree budgets, content-hash caching,
an efficiency ledger that reports compute proxies with units
and denominators, and a bounded semi-autonomous repair cycle.

## Rollout — staged, each stage behind config

| Stage | State in this pass | Behaviour |
|---|---|---|
| 1. Advisory foresight | **Implemented, default on** | The `_20_subzero_foresight` extension scores every tool call and journals the annotation on the agent; the `subzero_plan` tool returns ranked plans as data. Nothing is enforced; tool arguments are never touched. |
| 2. Gated decomposition | **Implemented, default off** | With `gated_decomposition: true`, `subzero_plan` executes the ranked tree: pruned branches never run, budgets bind, leaves are subordinate turns dispatched through `tools/call_subordinate.py`. |
| 3. Gated repair | **Not wired** | The repair-cycle engine is ported and tested (`helpers/hybrid/repair_loop.py`) but no tool exposes it. `repair_enabled` is a reserved flag. This is the next stage. |

Disabling the plugin removes the extension and the tool from
the agent's paths entirely — the plugin is inert when
disabled, and with default config it changes no execution
behaviour (stage 1 journals only).

## Composition with the Sub-Zero campaign fixes

- **Policy stays the only choke point.** The foresight
  extension is `_20_…`, so it runs *after*
  `_tool_access`'s `_10_enforce_tool_policy`: foresight never
  ranks a call policy would deny, and its annotations are
  never an allow/deny input (#2151/#2153 doctrine).
- **Subordinates are tree children.** Gated leaves go through
  `call_subordinate`, so the #2149 superior-policy
  intersection applies to every leaf.
- **The policy store is untouchable.** No component here
  writes under `plugins/_tool_access/`; the foresight
  scorer names such a touch in its annotation, and the
  #2152 guard refuses the write itself.
- **Scheduled runs carry their profile** (#2148) — inherited
  from the framework; nothing here creates scheduler tasks.

## Honest limits

- The ranker and decomposer in this pass are deterministic
  (structure-first decomposition; size/modality/duplication/
  risk features). The scaffold's provider-backed ranker is
  the documented upgrade behind the same (score, reason)
  contract; until it lands, foresight quality is the
  features' quality.
- The ledger measures compute proxies (tokens est. vs
  reported, calls, nodes, cache hits). Electricity and
  water figures are **unmeasured** — no conversion is
  invented anywhere in this plugin.
- The gated subordinate executor is exercised in tests with
  a recording executor; its live path is the framework's own
  `run_subordinate`, unchanged.

## Layout

```
plugin.yaml / default_config.yaml / hooks.py   manifest, defaults, config normalization
helpers/hybrid/rlm.py            recursive task tree (ported engine)
helpers/hybrid/efficiency.py     RunLedger accounting (ported)
helpers/hybrid/repair_loop.py    repair cycle engine (ported; stage 3, unwired)
helpers/hybrid/foresight.py      deterministic decomposer + rankers
helpers/hybrid/engine.py         config, journal, plan/gated wiring
tools/subzero_plan.py            the plan/execute tool
extensions/python/tool_execute_before/_20_subzero_foresight.py
tests/test_subzero_hybrid.py     plugin tests
```
