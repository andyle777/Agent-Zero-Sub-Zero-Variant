# STAGED — Sub-Zero proposals (4 ADAPT cells; Samus's code only)

Execution state this pass: text inspection only for dispositions.
Verified by text: `repair_enabled` default is False
(`plugins/_subzero_hybrid/helpers/hybrid/engine.py` line 60,
`"repair_enabled": False`; test at line 73 of the hybrid suite
asserts it). Google-150 P1 (repair-journal redact-by-construction)
has LANDED (head `be3fb3a4`) — not re-proposed. Google-150 P2
(relative two-pole evaluation replacing the circular agreement
test) is STILL UNLANDED: the circular test is still in the tree —
`test_classifier_agreement_on_hand_labelled_sample` at line 683 of
`plugins/_subzero_hybrid/tests/test_subzero_hybrid.py`, asserting
`agreements == 50` (line 714). None of the four cells below touches
P2; P2 remains a standing proposal from Google-150, not re-staged.
The held synth commit `c7a348d` was not touched. A hybrid-suite run
attempted from a partial copy failed collection
(`ModuleNotFoundError: No module named 'plugins'` — the suite must
run from the repo root), and a repo-root run in the DOVE 3.11 venv
also errored at collection (full-repo dependencies absent in that
venv); baseline for this branch is therefore NOT ESTABLISHED in
this pass — the recorded Seven-Repo Landing suite figure
(3,757 passed, per the task brief) is not re-claimed as run here.

## SZ-1 — DP Synthetic Training Data (ADAPT) — PROPOSAL
Source: GOOGLE-DP-SYNTHETIC-TRAINING-DATA-FINETUNING-2026.md.
Rule to adopt in Sub-Zero's test-corpus practice: a synthetic
stand-in is generated once, then inspected/shared freely in repair
work — but because no DP-SGD fine-tune exists in Sub-Zero's stack,
any such corpus carries NO formal DP guarantee and must be labelled
exactly that way (header field `dp_guarantee: none — synthetic
stand-in, not DP-generated`). Test plan at landing: a corpus-header
checker test asserting the label is present and no epsilon figure
appears anywhere in the corpus metadata.

## SZ-2 — Guardrailed AMIE (ADAPT) — PROPOSAL
Source: GOOGLE-GAMIE-PHYSICIAN-OVERSIGHT-2026.md.
Rule: a separate checker pass runs over repair outputs before they
are presented; the human decision stays asynchronous and
artefact-based; the checked line is repair-safety. No clinician
accountability structure is claimed. Test plan at landing: checker
receives a seeded unsafe repair output and must flag it; a clean
output passes unchanged; checker cannot mutate the output.

## SZ-3 — Parfait private AI (ADAPT) — PROPOSAL
Source: GOOGLE-PARFAIT-PRIVATE-AI-2026.md.
Rule: audit Sub-Zero's privacy/redaction claims under the four
pillars (transparency / data minimization / data anonymization /
external verifiability), grading each claim asserted -> formal ->
verifiable, and moving claims toward externally checkable where
possible. Distinct from the landed P1 redaction fix — this is a
claims-audit discipline. Deliverable at landing: a claims table in
the hybrid plugin docs with one row per claim, pillar, grade, and
the check that would raise the grade.

## SZ-4 — Smart Paste (ADAPT) — PROPOSAL (stance already held)
Source: GOOGLE-SMART-PASTE-2026.md.
Sub-Zero's repair path already defaults to off (`repair_enabled:
false`, verified above). The cell generalises the stance: any
suggested repair stays a shown diff requiring explicit acceptance,
never a silent apply; suggestion thresholds are set for precision
over coverage. No mechanism is imported. Disposition is therefore
also NO-CHANGE for current behaviour — the proposal is the written
generalisation, to be added to the hybrid docs at landing.
