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
| 3. Gated repair | **Wired, default off** (synthesis pass SZ-2, 26 Dec 2026) | With `repair_enabled: true`, the `tool_execute_after` extension offers every result to the repair wiring: it triggers only on an external signal (test failure, tool error, non-zero exit, policy denial, tool exception — never the model's own assessment), runs `repair_loop.py`'s cycle bounded by `repair_max_iterations`, journals every attempt with its signal, and preserves the original failed attempt. With the flag off (default), a trigger is journalled and no attempt is made. A caller or registered patcher plus a target directory are required; the wiring never improvises either. |

## Synthesis pass additions (26 Dec 2026)

- **Acceptance-phase outcomes (SZ-1).** Every foresight
  annotation now carries an outcome class — *grounded* /
  *repaired* / *cancelled* / *unstated* — written at result
  time by the `tool_execute_after` extension
  (`_20_subzero_outcome`). An annotation that stated no
  expectation records *unstated*, never a silent *grounded*.
- **Journal archive (SZ-4).** Rotation moves entries to an
  append-only archive (JSONL, `journal_archive_path`) plus
  an in-memory accounting record; `total == current +
  archived` holds exactly (`engine.journal_accounting`).
- **Prompt, not recast (SZ-5).** When the journal shows
  ≥2 prior surfaced failures for the same tool and error
  class, the annotation takes prompt form: it names the
  pattern, requires the agent to state what went wrong and
  regenerate, and flags any correction with the wrong→right
  pair adjacent.
- **Frozen regression suite (SZ-3).** `tests/
  regression_cases.json` (27 development cases in 5
  capability cells, all ≥5 per cell) plus a sealed holdout
  slice (`regression_cases_sealed.json`, 6 of 33 cases);
  score with `tests/run_regression.py`, results archive to
  `tests/regression_archive.md`.
- **Decomposition measurement protocol (SZ-6).**
  `docs/subzero-decomposition-measurement-protocol.md` —
  the pre-registered claim bar and multiple-baseline design
  Stage 2 must satisfy before any default-on discussion.

Disabling the plugin removes the extension and the tool from
the agent's paths entirely — the plugin is inert when
disabled, and with default config it changes no execution
behaviour (stage 1 journals only).

## NemoClaw patterns (Stage-1 port, 26 Dec 2026)

Four patterns from NVIDIA's NemoClaw, fitted to what this
plugin already had — principles only, no upstream code:

- **Desired-state config** — already native here:
  `default_config.yaml` declares the defaults and
  `normalize_config` reconciles any scoped config against
  them with coercion and clamps.
- **Plan-before-apply** — `engine.plan_config_change` diffs a
  proposed config against the current one *after* both sides
  are normalized, so the operator sees the effective change —
  including values normalization would clamp, coerce away, or
  drop outright as unknown/malformed (reported as adjustments)
  — before anything is saved. It is a report; it writes
  nothing.
- **Trust tiers** — `engine.TRUST_TIERS` declares the
  boundary each surface lives under: `advisory` (journals
  only), `gated` (executes only through `call_subordinate`),
  `flag-gated` (the repair engine — wired behind
  `repair_enabled`, SZ-2, default off), and `policy-owned`
  (`_tool_access`, never written here). The plan step checks
  a proposed config against the tiers and reports the repair
  flag's state (wired, enabled, default) instead of silently
  saving.
- **Trace → eval loop** — `engine.mine_journal` mines the
  foresight journal (this plugin's trace store) for recurring
  low-score and pruned shapes and returns candidate eval
  findings with denominators. Tree runs record their branch
  entries (foresight / pruned) onto the same journal via
  `engine.record_tree_journal`, so the pruned family is
  minable from it too. Adoption is a human adding a
  test case; nothing self-modifies. The held-out gate for
  plugin changes stays the verification rule in this
  plugin's AGENTS.md: plugin tests plus the tool-policy
  suites, then the full suite.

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
helpers/hybrid/repair_loop.py    repair cycle engine (wired behind repair_enabled, SZ-2)
helpers/hybrid/foresight.py      deterministic decomposer + rankers
helpers/hybrid/engine.py         config, journal (+ archive/outcomes), plan/gated wiring, repair wiring
tools/subzero_plan.py            the plan/execute tool
extensions/python/tool_execute_before/_20_subzero_foresight.py
extensions/python/tool_execute_after/_20_subzero_outcome.py   outcome classes (SZ-1) + repair trigger (SZ-2)
tests/test_subzero_hybrid.py     plugin tests
tests/regression_cases*.json    SZ-3 frozen suite + sealed slice; tests/regression.py scores it
```
