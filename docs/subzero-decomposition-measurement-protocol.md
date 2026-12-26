# Sub-Zero — Gated Decomposition Measurement Protocol (SZ-6)

Pre-registered measurement protocol for Stage 2 gated
decomposition in the `_subzero_hybrid` plugin. Written
**before** the first measurement run, on branch
`subzero-synthesis-1` (26 Dec 2026), implementing candidate
SZ-6 of the research synthesis
(`synthesis-candidates.md`, Part A). This document changes
no Stage 2 code and flips no default: `gated_decomposition`
stays `false` until evidence collected under this protocol
says otherwise and Andy rules on it.

## The question

Does gated decomposition — executing the ranked task tree
with subordinate leaves — earn its complexity over the flat
agent loop, measured on **task outcomes**, for the task
families where it is exercised?

Today that question is unanswerable from evidence. This
protocol is the cheapest honest way to answer it in either
direction.

## Claim bar (fixed in advance)

A benefit claim for a task family requires **all** of:

1. **Three demonstrations** of the effect at three different
   times (separate measurement blocks on separate occasions),
   in the same direction.
2. Demonstrations in **≥2 task families**.
3. Each phase (decomposition-off block, decomposition-on
   block) carries **≥5 completed tasks** per family — a
   phase with fewer data points is reported as exploratory
   and carries no claim.
4. The effect is stated with its denominator: completed
   tasks per family per phase. No pooled cross-family
   percentage is a claim; families are reported separately
   and a pooled figure, if shown, is labelled descriptive.

A single non-demonstration is weak evidence against the
effect (at per-tier power 0.80, three tiers agree only
~51.2% of the time even for real effects — Kratochwill et
al., WWC single-case standards, 2010; 2020 simulation
caveat). Non-effects are published in the same report as
successes, in the same table, with the same denominators.

## Design: multiple baseline across behaviours

A learned habit does not wash out, so an ABAB reversal
design is invalid here. Instead:

- Decomposition is enabled for **one task family at a
  time**, staggered: family B starts its on-phase only
  after family A has completed at least one full
  off/on block pair, family C after B, and so on.
- Within a family, tasks run in **blocks** (off-block,
  then on-block), never interleaved task-by-task — block
  assignment is recorded in the run log before the block
  starts.
- Task families are named before the first run (e.g.
  multi-file code change, research-and-summarise,
  data transformation). A family invented after seeing
  results is a new family and starts from zero.

## Outcome source: the journal, never the foresight score

Outcomes come from the foresight journal's acceptance-phase
record (SZ-1): every tool call carries an outcome class —
*grounded*, *repaired*, *cancelled*, *unstated* — written
at result time. Per family per phase, the report carries:

- completed tasks (denominator);
- tool calls per completed task;
- outcome-class counts with denominators (grounded /
  repaired / cancelled / unstated, of all journalled calls
  in the phase);
- repair success rate = repaired / *surfaced* failures
  only (cancelled + repaired), with the floor caveat that
  unsurfaced failures are invisible to this measure.

**Foresight scores are never an outcome.** A decomposition
configuration is not scored, ranked, or selected by the
foresight annotations it produces: the ranker is a proxy
judge, and optimising against a proxy has a fitted expiry
(Gao, Schulman & Hilton, ICML 2023). Plan quality is judged
only by what the tasks did.

## Procedure

1. Pick the first task family; record it and the block
   sizes here (amendment log below) before running.
2. Run the off-block (flag off, advisory mode as usual).
   The journal accumulates either way — advisory foresight
   is default-on and is not the variable under test.
3. Run the on-block (`gated_decomposition: true` in a
   scoped config for that family's profile only).
4. Score the phase from the journal outcome classes;
   archive the scored configuration (plugin config +
   this protocol version) alongside the result — the SZ-3
   regression archive convention applies.
5. Repeat for the staggered families. A demonstration is
   one family's off/on comparison meeting the pre-set
   direction (fewer cancelled calls per completed task,
   or more completed tasks per block, as declared per
   family before its first block).

## Stopping and decision rules

- **Stop early for harm:** if an on-block shows a
  cancelled-call rate more than double its family's
  off-block rate (same denominator rules), stop that
  family's on-phase and report it as a negative
  demonstration.
- **Default-on decision:** only after the claim bar is
  met, and only by Andy's explicit ruling. Meeting the
  bar makes decomposition *eligible* for a default
  discussion; it does not flip the default by itself.
- **Negative result:** if three families complete the
  protocol with no demonstration, the protocol closes
  with a negative report and Stage 2 stays default-off.
  That is a successful protocol outcome, not a failed
  one — the question was answered.

## Amendment log

Amendments are appended, dated, and never rewrite the
claim bar retroactively. A changed bar starts a new
protocol version and prior blocks are reported under the
version they ran under.

| Date | Amendment |
|---|---|
| 2026-12-26 | Protocol written (SZ-6, synthesis pass). No family selected yet; no blocks run. |
