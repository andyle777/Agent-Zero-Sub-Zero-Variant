# Sub-Zero R&D — Maintainer Proposals

Written in the Sub-Zero Variant R&D pass (26 Dec 2026) for the
three deferred upstream issues that are design questions
rather than defects: **#2066**, **#2115**, **#2103**. Each
proposal is grounded in the merged tree at `5933e91a`, states a
recommendation, names the decision only a maintainer can make,
and sketches the implementation and test plan so the decision
is the only missing piece. No code in this document has been
implemented; these are decision-ready designs, not changes.

---

## 1. #2066 — Relax leaked-call recovery for Anthropic `<invoke>` replies

### Where it stands

Strict recovery of leaked alternate-format tool calls lives in
`helpers/extract_tools.py` (`extract_leaked_tool_request`),
driven by `extensions/python/message_loop_result/_05_leaked_tool_call.py`.
The extension already enforces the two properties any
relaxation must keep: recovered names are checked against the
agent's tool allowlist (`name not in name_map.values()` →
no recovery), and the original response is preserved in
`raw_response`. Replies the strict policy rejects fall through
to Context Doctor (`plugins/_context_doctor`), whose
`suppress_xml` (`plugins/_context_doctor/helpers/context_doctor.py`)
erases any unparseable reply containing `<` and `>` to `{}`.

The reporter's data (27 captured Sonnet `<invoke>` replies,
50-call A/B, two live long tasks) says the strict policy
recovers ~7 of 27 real replies where a relaxed variant
recovers 24, with zero incorrect executions observed. The
variants at issue: code-fenced calls, calls followed by a
self-correction note, repeated identical calls, several
different calls, a call followed by a fabricated `tool_result`,
and parameter values containing markup.

### Recommendation

Adopt the reporter's relaxed rules **for `<invoke>` only**,
in core, as an extension of `extract_leaked_tool_request`:

1. A reply qualifies only if it **starts** with one complete
   `<invoke>` (optionally inside one code fence). Leading
   prose still rejects — this keeps "prose that mentions
   `<invoke>`" and intended examples in running text safe.
2. Execute only the **first** complete call; drop everything
   after it — repeats, later calls, notes, and fabricated
   tool results. Agent Zero runs one tool per turn anyway, and
   dropping a fabricated result keeps invented output out of
   history. Log "first of N calls" when N > 1.
3. Parse parameters in document order so values may contain
   markup (e.g. `rg -c '</invoke>' chat.json`).
4. DSML and `<function=>` policies stay strict and unchanged;
   the relaxation is scoped to the Anthropic format whose
   models demonstrably emit these variants.
5. Split the `suppress_xml` prose problem into its own change:
   a complete prose answer that merely mentions tags in
   backticks should survive as a thought. Suppress only text
   that *starts* with markup, or exempt backticked spans.

### Decision for the maintainer

- Accept the one real departure: a reply consisting **only**
  of a fenced call would execute, where today's rule is
  "quoted never runs". The data says a lone fenced call is
  an action, not an example; the risk is nonzero and is the
  maintainer's to accept.
- Core vs user extension: core, because the failure mode
  (turns erased to `{}`) is silent and hits exactly the
  users least able to diagnose it.

### Implementation and test sketch

- Extend the `<invoke>` branch of `extract_leaked_tool_request`
  with a `first_call_only` parse; the `_05` extension and its
  allowlist/`raw_response` behaviour need no changes.
- Fixtures: the reporter's 27 captured replies as a test
  corpus in `tests/test_leaked_tool_calls.py` style, asserting
  per-variant recover/drop outcomes; a fabricated-`tool_result`
  case asserting the fabrication never reaches history;
  `tests/test_leaked_tool_call_integration.py` for the
  end-to-end turn.
- Context Doctor corpus: prose-with-backticked-tags cases in
  `plugins/_context_doctor/tests/` asserting the reply is kept
  as a thought under the narrowed suppression rule.

---

## 2. #2115 — Apply behaviour at the bottom of the system prompt

### Where it stands

System-prompt sections are appended in extension filename
order at the `system_prompt` point: `_10` main, `_11` tools,
`_12` MCP, `_13` secrets/skills, `_14` project,
`_16` promptinclude (all `system_prompt.append(...)`). The
Behaviour Adjustment plugin's section is the exception:
`plugins/_behavior_adjustment/extensions/python/system_prompt/_20_behavior_prompt.py`
runs `system_prompt.insert(0, prompt)` — it jumps the queue to
position 0 regardless of its filename.

Because behaviour rules are per-project, position 0 is the
most expensive place they could sit: provider prompt caches
key on the prefix, so switching projects or editing one rule
invalidates the cached prefix for the entire prompt — the
reporter's complaint, confirmed in code.

### Recommendation

Change `insert(0, prompt)` to `append(prompt)`. The `_20`
extension already runs after `_14_project_prompt` and
`_16_promptinclude`, so appending lands behaviour at the
bottom, beside the other per-project content — the reporter's
suggested neighbourhood — and a rule edit then invalidates
only the tail of the prompt. It is a one-line mechanism
change; nothing else in the plugin reads the section's
position.

If maintainers judge that some deployments need behaviour at
the top (the "models attend to early instructions" argument),
make the position a plugin setting — `position: bottom`
default, `top` available — rather than keeping the current
unconditional insert. Do not leave it implicit in an
`insert(0)` that contradicts the file's own `_20` name.

### Decision for the maintainer

- Whether instruction salience at position 0 is worth the
  cache cost as the *default*. The reporter's counter stands:
  anything that must sit at the very top can be put in agent
  configuration, which is not per-project by default.
- Whether the `top` option is worth carrying at all, or the
  move should be unconditional.

### Implementation and test sketch

- One-line change in `_20_behavior_prompt.py` (plus the
  setting, if adopted, in the plugin's `default_config.yaml`
  and its config normalizer).
- Test: assemble a system prompt with behaviour, project and
  promptinclude sections present and assert the behaviour
  section's index is after the project section; a second
  assertion that editing the rules file changes only the
  final section's bytes (prefix stability), in
  `plugins/_behavior_adjustment/tests/` or the existing
  prompt-assembly tests.

---

## 3. #2103 — Read-only command allowlist for the A0 CLI remote-exec gate

### Where it stands

The reporter's citations are exact in this tree:
`plugins/_a0_connector/tools/code_execution_remote.py`
classifies by runtime only — `_runtime_requires_write_access`
(line 44) returns true for `terminal`/`python`/`nodejs`, and
the dispatch (line ~112) refuses every shell command when the
connected CLI is in read-only file mode, while
`text_editor_remote.py` already splits reads from writes per
operation. The gate is per-runtime, not per-command, so
read-only mode has zero shell observability.

The campaign deferred this issue for one structural reason
that still holds: **classification must be evaluated on the
CLI host, before execution, and the CLI is a separate
codebase.** A backend-only change would advertise a capability
no CLI honours. This proposal therefore specifies both halves
and the contract between them, and sequences them so the
backend never claims what the CLI cannot enforce.

### Recommendation

Adopt the reporter's design, with the sequencing made
explicit:

**CLI half (separate A0 CLI codebase — the enforcing half)**
1. Parse, don't pattern-match: a real shell parse; strip env
   prefixes; any redirection to a file, command substitution,
   shell expansion, or unparseable construct classifies the
   command as mutating (fail closed).
2. Pipes may chain only allowlisted commands. The static
   allowlist is the reporter's: `ls, tree, pwd, cat, head,
   tail, wc, file, stat, du, df, grep, rg, which, whoami,
   uname, hostname, date, ps, id, env` (print form), and
   `git` restricted to `status/log/diff/show/branch`; `find`
   only without `-delete`/`-exec`/`-fprint`.
3. Python/Node runtimes stay fully gated — the allowlist is
   shell-only. `input_remote` keystrokes to an interactive
   *shell* session get the same classification; keystrokes
   into interactive applications stay blocked in read-only.
4. A CLI setting ("read-only mode: allow inspection
   commands", default **off**) and a one-line TUI notice when
   a command is auto-allowed.

**Backend half (this repository — the honouring half)**
5. Accept an `exec_policy` advertisement in the exec metadata
   the backend already consumes (`remote_exec_metadata_for_sid`):
   `{allow_readonly_shell: bool, allowlist_version: int}`.
   No advertisement → today's behaviour, byte for byte.
6. When every candidate SID is read-only but advertises
   `allow_readonly_shell`, pass the command text through with
   the dispatch instead of returning the F3 refusal; the CLI
   classifies and enforces. The backend does **not** classify
   commands itself — it cannot parse for a shell it does not
   run, and a second classifier would drift from the first.
7. Audit: the classification decision (`allowed_readonly` /
   `blocked_mutating`) is emitted into the session output by
   the CLI and surfaced in the tool result, so a user can see
   why a command ran or did not.

**Sequencing:** CLI half first (or both behind the
advertisement): the backend change is inert until a CLI
advertises the policy, so landing it first is safe — but it
must not ship with UI or docs claiming the feature works
until a CLI release enforces it.

### Alternative considered

A dedicated `runtime=inspect` with a hardcoded allowlist
(the reporter's alternative) is simpler to audit and needs
no protocol change, at the cost of the model having to pick
the right runtime and no reuse of interactive sessions. If
the CLI maintainers reject per-command classification, this
is the fallback the backend can support with the same
`exec_policy` advertisement shape.

### Decision for the maintainer

- Default for the CLI toggle: off (recommended — consent
  stays explicit) vs on with the minimal list.
- Whether classification lives in the CLI (recommended) or
  is ever duplicated backend-side (recommended: never).

### Implementation and test sketch

- Backend: extend the metadata plumbing beside
  `remote_exec_metadata_for_sid`; branch in
  `code_execution_remote.execute` on the advertisement;
  tests beside `tests/test_remote_input_policy.py` asserting
  (a) no advertisement → refusal text unchanged, (b)
  advertisement + read-only → dispatch proceeds and the
  classification result is surfaced, (c) advertisement never
  widens write access for `python`/`nodejs` runtimes.
- CLI: parser/classifier unit tests over a corpus of
  read-only and mutating commands, including the fail-closed
  shapes (redirection, substitution, `find -exec`).

---

*End of proposals. The remaining deferred issues from the
campaign, with their second-pass verdicts, are recorded in the
campaign log's R&D section.*
