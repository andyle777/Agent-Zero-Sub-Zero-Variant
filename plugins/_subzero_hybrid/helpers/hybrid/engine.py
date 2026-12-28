"""Engine wiring for the _subzero_hybrid plugin.

Connects the ported hybrid layer (rlm.py, efficiency.py,
repair_loop.py) to Agent Zero: plugin config resolution and
normalization, the per-agent foresight journal, the advisory
annotation the tool_execute_before extension records, the
ranked-plan builder behind the subzero_plan tool, and — behind
the gated_decomposition flag — real tree execution whose
leaves are subordinate agents dispatched through Agent Zero's
own call_subordinate machinery (so the #2149 superior-policy
intersection applies to every leaf).

Composition rules (hybrid-design.md §8, non-negotiable):
  - Policy stays the only choke point. Nothing here dispatches
    a tool or a leaf around helpers/tool_policy.py; leaves are
    ordinary subordinate agents whose own tool calls re-enter
    the standard pipeline.
  - Foresight output is data. Annotations and scores are
    journalled, never consumed as an allow/deny input.
  - The repair cycle was engine-only in R&D pass 1. The
    synthesis pass (SZ-2) wires it behind repair_enabled
    (default still off): it may trigger only on an external
    signal, is bounded by repair_max_iterations, journals
    every attempt with its triggering signal, and preserves
    the original failed attempt.
  - Every foresight annotation carries an acceptance-phase
    outcome (SZ-1), written at result time by the
    tool_execute_after extension: grounded / repaired /
    cancelled / unstated. An unstated expectation records
    "unstated", never a silent "grounded".
  - Journal rotation archives instead of dropping (SZ-4):
    entries past the bound move to an append-only archive,
    and total == current + archived holds exactly, always.
"""

import asyncio
import concurrent.futures
import copy
import hashlib
import json
import os
import re
import time

from plugins._subzero_hybrid.helpers.hybrid import foresight
from plugins._subzero_hybrid.helpers.hybrid import repair_loop
from plugins._subzero_hybrid.helpers.hybrid.efficiency import RunLedger
from plugins._subzero_hybrid.helpers.hybrid.rlm import RecursiveTaskTree

PLUGIN_NAME = "_subzero_hybrid"
JOURNAL_DATA_KEY = "_subzero_hybrid_journal"
JOURNAL_TOTAL_KEY = "_subzero_hybrid_journal_total"
JOURNAL_ARCHIVE_KEY = "_subzero_hybrid_journal_archive"
SUBORDINATE_SLOT = "subzero_hybrid"
DRY_LEAF_RESULT = "[advisory plan — leaf not executed]"

DEFAULT_CONFIG = {
    "mode": "advisory",
    "gated_decomposition": False,
    "repair_enabled": False,
    "repair_max_iterations": 3,
    "iroh_cli_path": "",
    "budgets": {"max_depth": 3, "max_nodes": 25, "leaf_steps": 8},
    "prune_threshold": 0.35,
    "journal_max_entries": 200,
    "journal_archive_path": "",
    "leaf_timeout_seconds": 1800,
}

_MODES = ("advisory", "off")


def _clamp(value, low, high, fallback):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def _as_bool(value, fallback):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return fallback


def normalize_config(config):
    """Merge a raw plugin config over DEFAULT_CONFIG with
    coercion and clamps. Unknown or malformed values fall back
    to the conservative default; this function never raises,
    because it runs inside the get_plugin_config hook on the
    tool-execution hot path."""
    raw = dict(config) if isinstance(config, dict) else {}
    out = dict(DEFAULT_CONFIG)

    mode = str(raw.get("mode") or "").strip().lower()
    out["mode"] = mode if mode in _MODES else DEFAULT_CONFIG["mode"]
    out["gated_decomposition"] = _as_bool(
        raw.get("gated_decomposition"), DEFAULT_CONFIG["gated_decomposition"]
    )
    out["repair_enabled"] = _as_bool(
        raw.get("repair_enabled"), DEFAULT_CONFIG["repair_enabled"]
    )
    out["repair_max_iterations"] = int(
        _clamp(raw.get("repair_max_iterations"), 1, 10,
               DEFAULT_CONFIG["repair_max_iterations"])
    )
    out["iroh_cli_path"] = str(raw.get("iroh_cli_path") or "")
    budgets_raw = raw.get("budgets")
    budgets = dict(budgets_raw) if isinstance(budgets_raw, dict) else {}
    defaults = DEFAULT_CONFIG["budgets"]
    out["budgets"] = {
        "max_depth": int(_clamp(budgets.get("max_depth"), 0, 6,
                                defaults["max_depth"])),
        "max_nodes": int(_clamp(budgets.get("max_nodes"), 1, 200,
                                defaults["max_nodes"])),
        "leaf_steps": int(_clamp(budgets.get("leaf_steps"), 1, 64,
                                 defaults["leaf_steps"])),
    }
    out["prune_threshold"] = _clamp(
        raw.get("prune_threshold"), 0.0, 1.0, DEFAULT_CONFIG["prune_threshold"]
    )
    out["journal_max_entries"] = int(
        _clamp(raw.get("journal_max_entries"), 10, 5000,
               DEFAULT_CONFIG["journal_max_entries"])
    )
    out["journal_archive_path"] = str(
        raw.get("journal_archive_path") or "")
    out["leaf_timeout_seconds"] = int(
        _clamp(raw.get("leaf_timeout_seconds"), 10, 7200,
               DEFAULT_CONFIG["leaf_timeout_seconds"])
    )
    return out


def get_config(agent=None):
    """Resolve the plugin config for an agent through the
    framework's scoped resolution (project/profile, project,
    user/profile, user, bundled default), normalized."""
    from helpers import plugins

    return normalize_config(plugins.get_plugin_config(PLUGIN_NAME, agent=agent))


# --------------------------------- desired state, plan, trust tiers
#
# NemoClaw patterns, landed by the Stage-1 port (26 Dec 2026) and
# fitted to this plugin's existing shapes — principles only, no
# upstream code. The plugin already had desired-state config
# (default_config.yaml + normalize_config above); what it lacked
# was the rest of the loop around it:
#
#   plan-before-apply — plan_config_change() diffs a proposed
#     config against the current one AFTER normalization on both
#     sides, so the operator sees the change that would actually
#     take effect (including the values normalization would clamp
#     or coerce away) before anything is saved. It is a report:
#     it writes nothing and changes no behaviour.
#   trust tiers — TRUST_TIERS declares, per surface, what the
#     hybrid layer may do there. The tiers name the boundaries
#     the README and the rollout stages already enforce in prose;
#     declaring them as data lets the plan step check a proposed
#     config against them and report the state of the surfaces
#     it governs (see the repair flag state in the plan below).
#   trace -> eval — mine_journal() mines the per-agent foresight
#     journal (this plugin's trace store) for recurring failure
#     shapes and returns them as candidate eval findings with
#     denominators. The store holds both the advisory
#     annotations and the branch entries (foresight / pruned)
#     that record_tree_journal() records from decomposition
#     runs, so both pattern families are minable from the one
#     journal. Findings are proposals: adopting one means a
#     human adds a case to the plugin tests, never an automatic
#     change — the same propose-then-approve split as the plan.

TRUST_TIERS = {
    "advisory": {
        "surfaces": ("foresight extension", "subzero_plan advisory path"),
        "rule": "journals and returns data only; never mutates tool "
                "arguments, never an allow/deny input",
    },
    "gated": {
        "surfaces": ("subzero_plan gated path",),
        "rule": "executes only behind gated_decomposition, and only "
                "through call_subordinate so the superior-policy "
                "intersection covers every leaf",
    },
    "flag-gated": {
        "surfaces": ("repair cycle engine",),
        "rule": "wired behind repair_enabled (synthesis SZ-2) and "
                "defaults off; triggers only on an external signal, "
                "never on the model's own assessment; enabling it "
                "is an operator config change the plan reports, "
                "not a capability claim",
    },
    "policy-owned": {
        "surfaces": ("tool policy (_tool_access)",),
        "rule": "owned by the tool-policy plugin; this plugin never "
                "writes there and foresight never feeds its decisions",
    },
}


def tier_for_surface(surface):
    """The trust tier a named surface belongs to, or None."""
    for tier, spec in TRUST_TIERS.items():
        if surface in spec["surfaces"]:
            return tier
    return None


def _flatten(config, prefix=""):
    flat = {}
    for key, value in config.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, prefix=name + "."))
        else:
            flat[name] = value
    return flat


def plan_config_change(current_raw, proposed_raw):
    """Plan a config change: normalize both sides and report the
    effective diff before anything is applied.

    Returns a dict with:
      changes    — [{field, from, to}] over normalized values;
      adjustments — [{field, raw, effective}] where the proposed
        raw value would not survive normalization (clamped,
        coerced, or unknown-mode fallback): the part of the plan
        an operator most needs to see, because it is where a
        saved config silently stops meaning what was typed. A
        proposed field with no counterpart in the normalized
        config at all — an unknown key, or a malformed value
        whose structure normalization replaced with defaults —
        is reported here too, with effective None: the part of
        the proposal that would be dropped entirely;
      violations — trust-tier violations in the proposed config.
        None are currently defined. repair_enabled true is NOT
        one: repair is wired behind that flag (synthesis SZ-2,
        canonical per Andy's ruling 27 Dec 2026) and defaults
        off, so enabling it claims no non-existent capability —
        the plan reports the flag's state under "repair"
        instead. Violations are reported, never enforced here —
        config saving stays the framework's, and this plan is
        data;
      repair     — the repair flag's state: {wired, enabled,
        default}. wired is True (SZ-2: engine.run_repair_if_
        triggered, called by the tool_execute_after extension);
        enabled is the proposed config's effective
        repair_enabled; default is the bundled default (False);
      summary    — one line, counts with denominators.
    """
    current = _flatten(normalize_config(current_raw))
    proposed_config = normalize_config(proposed_raw)
    proposed = _flatten(proposed_config)
    proposed_raw_flat = _flatten(
        proposed_raw if isinstance(proposed_raw, dict) else {})

    changes = [
        {"field": field, "from": current.get(field),
         "to": proposed.get(field)}
        for field in sorted(set(current) | set(proposed))
        if current.get(field) != proposed.get(field)
    ]
    adjustments = [
        {"field": field, "raw": proposed_raw_flat[field],
         "effective": proposed.get(field)}
        for field in sorted(proposed_raw_flat)
        if field in proposed
        and proposed_raw_flat[field] != proposed[field]
    ]
    # Fields normalization dropped outright (unknown key, or a
    # malformed value — e.g. budgets as a scalar — whose leaves
    # never made it into the normalized config) are adjustments
    # too: without this pass a typo'd key would appear in no
    # change, no adjustment and no violation, and the saved
    # config would silently revert that field to defaults.
    adjustments += [
        {"field": field, "raw": proposed_raw_flat[field],
         "effective": None}
        for field in sorted(proposed_raw_flat)
        if field not in proposed
    ]
    adjustments.sort(key=lambda item: item["field"])
    violations = []
    repair = {
        "wired": True,
        "enabled": bool(proposed_config.get("repair_enabled")),
        "default": bool(DEFAULT_CONFIG["repair_enabled"]),
    }
    summary = (
        f"config plan: {len(changes)} change(s), "
        f"{len(adjustments)} normalization adjustment(s), "
        f"{len(violations)} trust-tier violation(s) "
        f"over {len(proposed)} effective fields compared")
    return {
        "changes": changes,
        "adjustments": adjustments,
        "violations": violations,
        "repair": repair,
        "summary": summary,
    }


def mine_journal(journal, min_occurrences=2, low_score_below=None):
    """Mine a foresight journal for recurring failure shapes and
    return candidate eval findings: [{pattern, key, count,
    entries}] where entries is the denominator (journal entries
    examined). Two pattern families: repeated low-score foresight
    annotations for one tool, and repeated pruned branches for
    one task text. Findings at or over min_occurrences are
    candidates for the plugin test suite; adopting one is a
    human decision, exactly as in CR-2's authorship step.
    min_occurrences is the "recurring" bar and must be a
    positive integer — anything else raises ValueError rather
    than quietly returning every observed pattern. A boolean
    score is a flag, not a measurement, and never counts as a
    low score."""
    if isinstance(min_occurrences, bool) \
            or not isinstance(min_occurrences, int) \
            or min_occurrences < 1:
        raise ValueError(
            "min_occurrences must be a positive integer, "
            f"got {min_occurrences!r}")
    threshold = DEFAULT_CONFIG["prune_threshold"] \
        if low_score_below is None else low_score_below
    counts = {}
    for entry in journal or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("event") in ("foresight_annotation", "foresight"):
            # The agent journal keys annotations by tool; a tree
            # journal keys its foresight entries by task. Both are
            # traces of the same organ, so both feed the pattern.
            score = entry.get("score")
            if isinstance(score, (int, float)) \
                    and not isinstance(score, bool) \
                    and score < threshold:
                key = ("low-score",
                       str(entry.get("tool") or entry.get("task")))
                counts[key] = counts.get(key, 0) + 1
        elif entry.get("event") == "pruned":
            key = ("pruned", str(entry.get("task")))
            counts[key] = counts.get(key, 0) + 1
    total = len(journal or [])
    return [
        {"pattern": pattern, "key": key, "count": count,
         "entries": total}
        for (pattern, key), count in sorted(counts.items())
        if count >= min_occurrences
    ]


def record_tree_journal(agent, journal, config=None):
    """Record a decomposition tree's branch entries on the
    agent journal — the store mine_journal() mines.

    A tree run's journal mixes bookkeeping (node_created,
    node_executed, cache_hit) with the branch decisions that
    are the run's product: the foresight scores and the pruned
    branches. Only the branch entries are recorded here, as
    faithful copies, through the same bounded append path the
    annotations use (rotation and SZ-4 accounting included).
    Without this step the pruned pattern family could never
    be mined from an agent journal: tree journals were
    returned to the caller and dropped, while the agent
    journal only ever received foresight annotations (S-4).
    Returns the number of entries recorded."""
    if agent is None:
        return 0
    cfg = config if config is not None else get_config(agent)
    recorded = 0
    for entry in journal or []:
        if isinstance(entry, dict) \
                and entry.get("event") in ("foresight", "pruned"):
            _append_journal(agent, dict(entry), cfg)
            recorded += 1
    return recorded


# ------------------------------------------------------------- journal

def get_journal(agent):
    """The agent's foresight journal: a bounded list stored on
    the agent instance (in-memory only; it is run telemetry,
    not chat state)."""
    if agent is None:
        return []
    journal = agent.get_data(JOURNAL_DATA_KEY)
    if not isinstance(journal, list):
        journal = []
        agent.set_data(JOURNAL_DATA_KEY, journal)
    return journal


def _default_archive_path():
    try:
        from helpers.files import get_abs_path

        return get_abs_path(
            "usr", "plugins", PLUGIN_NAME, "journal_archive.jsonl")
    except Exception:
        return ""


def _archive_entries(agent, entries, config):
    """SZ-4: rotation moves entries to an append-only archive
    instead of deleting them. The in-memory archive list on
    the agent is the accounting record; the JSONL file (when a
    path resolves) is its durable copy. A failed file write
    never loses an entry — the in-memory list already holds
    it, and the accounting equality is stated over that list.
    """
    if agent is None or not entries:
        return
    archive = agent.get_data(JOURNAL_ARCHIVE_KEY)
    if not isinstance(archive, list):
        archive = []
        agent.set_data(JOURNAL_ARCHIVE_KEY, archive)
    archive.extend(entries)
    path = str((config or {}).get("journal_archive_path") or "")
    if not path:
        path = _default_archive_path()
    if path:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                for entry in entries:
                    fh.write(json.dumps(entry, default=str) + "\n")
        except Exception:
            pass  # the in-memory archive above is the record


def get_journal_archive(agent):
    """Entries rotated out of the working journal (SZ-4), in
    the order they were journalled."""
    if agent is None:
        return []
    archive = agent.get_data(JOURNAL_ARCHIVE_KEY)
    return archive if isinstance(archive, list) else []


def journal_accounting(agent, config=None):
    """Exact journal accounting (SZ-4's proving check):
    total_journalled == current + archived, at any time, with
    the denominator being all journalled entries."""
    journal = get_journal(agent)
    archive = get_journal_archive(agent)
    total = 0
    if agent is not None:
        stored = agent.get_data(JOURNAL_TOTAL_KEY)
        total = stored if isinstance(stored, int) else 0
    return {
        "total_journalled": total,
        "current": len(journal),
        "archived": len(archive),
    }


def _append_journal(agent, entry, config):
    journal = get_journal(agent)
    journal.append(entry)
    if agent is not None:
        stored = agent.get_data(JOURNAL_TOTAL_KEY)
        agent.set_data(
            JOURNAL_TOTAL_KEY,
            (stored if isinstance(stored, int) else 0) + 1,
        )
    limit = int(config.get("journal_max_entries") or 200)
    overflow = len(journal) - limit
    if overflow > 0:
        _archive_entries(agent, journal[:overflow], config)
        del journal[:overflow]
    return entry


# ------------------------------------------------------------- advisory

OUTCOME_CLASSES = ("grounded", "repaired", "cancelled", "unstated")


def error_class_for(reasons):
    """The error class of an annotation, from its foresight
    reasons. Classes are the pattern key SZ-5 counts over:
    two failures share a class when foresight named the same
    kind of trouble for both."""
    for reason in reasons or []:
        text = str(reason)
        if "_tool_access" in text:
            return "policy_store_touch"
        if "destructive shell shape" in text:
            return "destructive_shell"
        if "argument payload" in text:
            return "oversize_payload"
        if "distinct paths" in text:
            return "wide_blast_radius"
    return "clean"


def _prior_failures(journal, tool_name, error_class):
    """Journal entries for the same tool and error class whose
    outcome was cancelled — surfaced failures, the only ones a
    pattern may be counted from."""
    return [
        entry for entry in journal
        if entry.get("event") == "foresight_annotation"
        and entry.get("tool") == tool_name
        and entry.get("error_class") == error_class
        and entry.get("outcome") == "cancelled"
    ]


def annotate_tool_call(agent, tool_name, tool_args, config=None):
    """Stage 1 (advisory foresight): score one impending tool
    call and journal the annotation. Returns the entry, or
    None when the plugin is off. Never mutates tool_args and
    never raises — the extension that calls this sits on the
    tool-execution path, and an advisory organ must not be
    able to break execution.

    The entry carries the acceptance-phase fields (SZ-1):
    whether foresight stated an expectation, and the outcome
    slot the tool_execute_after extension fills at result
    time. When the journal shows a repeated failure pattern
    for this tool and error class (>=2 prior surfaced
    failures), the annotation takes prompt form (SZ-5): it
    names the pattern and requires the agent to state what
    went wrong and regenerate, instead of silently annotating
    the correct call; any correction it carries is flagged,
    with the wrong->right pair adjacent."""
    try:
        cfg = config if config is not None else get_config(agent)
        if cfg.get("mode") == "off":
            return None
        score, reasons = foresight.score_tool_call(
            tool_name, tool_args if isinstance(tool_args, dict) else {}
        )
        error_class = error_class_for(reasons)
        entry = {
            "event": "foresight_annotation",
            "time": time.time(),
            "tool": tool_name,
            "score": round(float(score), 3),
            "reasons": reasons,
            "mode": cfg.get("mode"),
            "gated_decomposition": bool(cfg.get("gated_decomposition")),
            "decision": "advisory — execution unaffected",
            "error_class": error_class,
            "expectation_stated": bool(reasons) or float(score) < 1.0,
            "outcome": None,
            "outcome_time": None,
            "annotation_form": "annotation",
        }
        if agent is not None:
            priors = _prior_failures(
                get_journal(agent), tool_name, error_class)
            if error_class != "clean" and len(priors) >= 2:
                entry["annotation_form"] = "prompt"
                entry["prompt"] = (
                    f"Repeated failure pattern: '{tool_name}' has "
                    f"failed {len(priors)} times before with error "
                    f"class '{error_class}'. State what went wrong "
                    "in those attempts and how this call removes "
                    "that cause, then regenerate the call. "
                    "(Sub-Zero foresight prompt — an elicited "
                    "correction, not a silent one.)"
                )
                entry["correction"] = {
                    "flagged": True,
                    "wrong": (
                        f"{tool_name} call failing with "
                        f"{error_class}"),
                    "right": (
                        "the regenerated call, with the stated "
                        "cause removed"),
                }
            _append_journal(agent, entry, cfg)
        return entry
    except Exception:
        return None


# ------------------------------------------------------------- outcomes

def classify_outcome(entry, status):
    """The acceptance-phase outcome class (SZ-1) for one
    journalled call. status is the result-time fact:
    "completed" (a result was produced and stood), "failed"
    (an error result, dropped), or "cancelled" (no result —
    abandoned). Rules, in order:

      - no expectation was ever stated -> "unstated", never
        a silent "grounded";
      - completed -> "grounded";
      - failed or cancelled -> "cancelled" (the contribution
        was never accepted); a later converged repair upgrades
        it to "repaired" via mark_outcome_repaired.
    """
    if not entry.get("expectation_stated"):
        return "unstated"
    if status == "completed":
        return "grounded"
    return "cancelled"


def _latest_annotation(agent, tool_name, outcome_marker):
    journal = get_journal(agent)
    for entry in reversed(journal):
        if (
            entry.get("event") == "foresight_annotation"
            and entry.get("tool") == tool_name
            and entry.get("outcome") == outcome_marker
        ):
            return entry
    return None


def record_tool_outcome(agent, tool_name, status, config=None):
    """Write the outcome class onto the newest annotation for
    this tool that has none yet (SZ-1). Called at result time
    by the tool_execute_after extension. Returns the entry, or
    None when there is nothing to record. Never raises."""
    try:
        if agent is None:
            return None
        entry = _latest_annotation(agent, tool_name, None)
        if entry is None:
            return None
        entry["outcome"] = classify_outcome(entry, status)
        entry["outcome_time"] = time.time()
        return entry
    except Exception:
        return None


def mark_outcome_repaired(agent, tool_name, config=None):
    """Upgrade the newest cancelled annotation for this tool
    to "repaired" (SZ-1/SZ-2): the work was recovered by a
    repair cycle after its failure. The superseded class is
    kept on the entry — the journal does not rewrite its own
    history. Never raises."""
    try:
        if agent is None:
            return None
        entry = _latest_annotation(agent, tool_name, "cancelled")
        if entry is None:
            return None
        entry["outcome_superseded"] = "cancelled"
        entry["outcome"] = "repaired"
        entry["outcome_time"] = time.time()
        return entry
    except Exception:
        return None


# ------------------------------------------------------------- repair (SZ-2)

# Repair may trigger ONLY on an external signal — a fact
# about the world, never the model's assessment of its own
# work (Huang et al., ICLR 2024: intrinsic self-correction
# degrades accuracy on every benchmark tested once oracle
# stopping is removed; CRITIC, ICLR 2024: the gains come
# from tool-interacted critique). The known signal set:
EXTERNAL_SIGNALS = (
    "test_failure",
    "tool_error",
    "nonzero_exit",
    "policy_denial",
    "tool_exception",
)

_NONZERO_EXIT_RE = re.compile(
    r"(?:exit|return)\s*code[:\s]+([1-9][0-9]*)", re.IGNORECASE)
_TEST_FAILURE_RE = re.compile(r"\bFAILED\b|tests? failed", re.IGNORECASE)

_REPAIR_PATCHER = None


def register_repair_patcher(patcher):
    """Register the patcher the wired repair cycle uses when
    a caller does not supply one. A patcher is
    patcher(defects, target_dir, round_number) -> [actions];
    it is the only writer in the cycle (repair_loop's own
    contract). Registration is explicit and in-process —
    nothing is discovered or loaded implicitly."""
    global _REPAIR_PATCHER
    _REPAIR_PATCHER = patcher


def _response_text(response):
    if response is None:
        return ""
    return str(getattr(response, "message", "") or "")


def detect_external_signal(tool_name, response=None, error=None,
                           signal=None):
    """Classify the external signal a tool result carries, or
    return None. A clean result carries no signal, and no
    signal means no repair — the model's opinion that its
    work "could be better" is not in this function's
    vocabulary, deliberately."""
    if signal is not None:
        return signal if signal in EXTERNAL_SIGNALS else None
    if error is not None:
        return "tool_exception"
    text = _response_text(response)
    if not text:
        return None
    if _NONZERO_EXIT_RE.search(text):
        return "nonzero_exit"
    if _TEST_FAILURE_RE.search(text):
        return "test_failure"
    stripped = text.lstrip()
    if stripped.startswith(("Error:", "ERROR", "Traceback")):
        return "tool_error"
    return None


def _value_fingerprint(value):
    """SHA-256 digest + byte length of a value's canonical
    byte form — never the value itself. Strings fingerprint
    their UTF-8 encoding, bytes fingerprint as-is, and every
    other value fingerprints its sorted-key JSON form (with
    str() as the fallback for unserialisable values)."""
    if isinstance(value, str):
        raw = value.encode("utf-8", errors="replace")
    elif isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
    else:
        try:
            raw = json.dumps(value, sort_keys=True,
                             default=str).encode("utf-8")
        except Exception:
            raw = str(value).encode("utf-8", errors="replace")
    return {"sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw)}


def _redact_args(tool_args):
    """Redaction by construction (P1): the repair-attempt
    record stores the argument KEYS plus a digest + byte
    length per value — never a raw value. Tool arguments
    routinely carry file contents, code and paths, and SZ-4
    rotation persists journal entries to an append-only
    archive, so raw values must never enter the journal."""
    if not isinstance(tool_args, dict):
        return {"keys": [], "values": {"__value__": _value_fingerprint(tool_args)}}
    values = {}
    for key in tool_args:
        values[str(key)] = _value_fingerprint(tool_args[key])
    return {"keys": sorted(values), "values": values}


def run_repair_if_triggered(agent, tool_name, tool_args=None,
                            response=None, error=None, signal=None,
                            target_dir=None, patcher=None,
                            config=None):
    """Stage 3 wiring (SZ-2). Called at result time.

    Behaviour, in order:
      - no external signal -> None; nothing is journalled and
        nothing is attempted;
      - signal present, repair_enabled false (the default) ->
        the trigger is journalled with its signal and the
        decision "flag off"; no attempt is made;
      - signal present, flag on -> the original failed attempt
        is journalled BEFORE any repair runs, preserved
        whatever happens — by reference only (tool, argument
        keys + per-value digests, result digest; P1);
        the repair cycle then runs bounded by
        repair_max_iterations, and every attempt is journalled
        with its triggering signal. A converged cycle upgrades
        the call's outcome to "repaired" (SZ-1).

    The cycle needs a target directory and a patcher (the
    caller's, or the registered one). Without both, the
    attempt is journalled as not executed — repair is never
    improvised around a missing organ. Repair runs inside
    the agent loop under the same tool policy as any other
    work and never writes under plugins/_tool_access/.
    Never raises."""
    try:
        cfg = config if config is not None else get_config(agent)
        sig = detect_external_signal(tool_name, response=response,
                                     error=error, signal=signal)
        if sig is None:
            return None
        result = {"triggered": True, "attempted": False,
                  "signal": sig, "status": None}
        if agent is None:
            return result
        if not cfg.get("repair_enabled"):
            _append_journal(agent, {
                "event": "repair_trigger",
                "time": time.time(),
                "tool": tool_name,
                "signal": sig,
                "decision": "repair_enabled is false — trigger "
                            "recorded, no attempt made",
            }, cfg)
            result["reason"] = "flag_off"
            return result
        # P1: the original attempt is identified by reference
        # only — argument keys + per-value digest/length, and
        # a digest + length of the result's string form. Raw
        # argument values and raw result excerpts never enter
        # the journal (and therefore never the SZ-4 archive).
        result_text = _response_text(response)
        original = {
            "tool": tool_name,
            "args": _redact_args(tool_args or {}),
            "result_digest": (_value_fingerprint(result_text)
                              if result_text else None),
            "error": (f"{type(error).__name__}: {error}"
                      if error is not None else None),
        }
        effective_patcher = patcher or _REPAIR_PATCHER
        if effective_patcher is None or not target_dir:
            _append_journal(agent, {
                "event": "repair_attempt",
                "time": time.time(),
                "tool": tool_name,
                "signal": sig,
                "original": original,
                "decision": "no patcher or no target directory "
                            "available — attempt recorded, cycle "
                            "not executed",
            }, cfg)
            result["reason"] = "no_patcher_or_target"
            return result
        outcome = repair_loop.repair_cycle(
            target_dir,
            effective_patcher,
            max_iterations=int(cfg.get("repair_max_iterations") or 3),
            iroh_cli=cfg.get("iroh_cli_path") or None,
        )
        _append_journal(agent, {
            "event": "repair_attempt",
            "time": time.time(),
            "tool": tool_name,
            "signal": sig,
            "original": original,
            "status": outcome["status"],
            "patch_rounds": outcome["patch_rounds"],
            "decision": f"repair cycle finished: {outcome['status']}",
        }, cfg)
        result["attempted"] = True
        result["status"] = outcome["status"]
        if outcome["status"] == "converged":
            mark_outcome_repaired(agent, tool_name, cfg)
        return result
    except Exception:
        return None


# ------------------------------------------------------------- planning

def _decomposer(task_text, depth, node):
    return foresight.decompose_task(task_text, node.get("modality", "text"))


def _build_tree(config, executor, ledger):
    budgets = config["budgets"]
    return RecursiveTaskTree(
        decomposer=_decomposer,
        executor=executor,
        ranker=foresight.FeatureRanker(),
        prune_threshold=config["prune_threshold"],
        max_depth=budgets["max_depth"],
        max_nodes=budgets["max_nodes"],
        ledger=ledger,
    )


def build_plan(task_text, config, mode="fusion", modality="text"):
    """Stage 1 plan: decompose and rank the task, walk the
    tree with a dry executor, and return the ranked plan as
    data. Nothing is executed; pruned branches and the
    foresight journal are the product."""
    ledger = RunLedger()
    tree = _build_tree(config, executor=lambda node: DRY_LEAF_RESULT,
                       ledger=ledger)
    outcome = tree.run({"task": task_text, "modality": modality,
                        "mode": mode})
    return {
        "gated": False,
        "mode": outcome["mode"],
        "result": outcome["result"],
        "journal": outcome["journal"],
        "stats": outcome["stats"],
        "ledger": ledger.summary(),
    }


def run_gated(task_text, config, executor, mode="fusion", modality="text"):
    """Stage 2 (gated decomposition): the same tree, with a
    real leaf executor. An executor failure stops the run and
    is reported with the partial journal — the tree's record
    up to the failure is evidence, not waste."""
    ledger = RunLedger()
    tree = _build_tree(config, executor=executor, ledger=ledger)
    try:
        outcome = tree.run({"task": task_text, "modality": modality,
                            "mode": mode})
    except Exception as exc:  # leaf executor or folder failure
        return {
            "gated": True,
            "mode": mode,
            "result": None,
            "error": f"{type(exc).__name__}: {exc}",
            "journal": tree.journal,
            "stats": None,
            "ledger": ledger.summary(),
        }
    return {
        "gated": True,
        "mode": outcome["mode"],
        "result": outcome["result"],
        "journal": outcome["journal"],
        "stats": outcome["stats"],
        "ledger": ledger.summary(),
    }


# ------------------------------------------------- subordinate leaves

def make_subordinate_executor(parent_agent, subordinate, loop, timeout):
    """Leaf executor for gated runs: each leaf task is one
    subordinate turn, dispatched through tools/call_subordinate
    so registration (and with it the #2149 superior-policy
    intersection) is the framework's own. The tree is
    synchronous and runs in a worker thread; the subordinate's
    monologue runs on the event loop — this bridges the two
    without blocking the loop."""
    from tools.call_subordinate import run_subordinate

    def execute(node):
        coroutine = run_subordinate(parent_agent, subordinate,
                                    node["task"])
        future = asyncio.run_coroutine_threadsafe(coroutine, loop)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise TimeoutError(
                f"subordinate leaf exceeded {timeout}s: {node['task'][:80]}"
            )

    return execute


# ------------------------------------------------------------- render

def render_plan(outcome):
    """Render a plan or gated-run outcome as tool output text:
    the branch table first (score, decision, reason), then the
    result, then the ledger line. The run's branch journal is
    recorded on the agent (record_tree_journal) for inspection
    and mining."""
    lines = []
    gated = outcome.get("gated")
    lines.append(
        "Sub-Zero Hybrid plan"
        + (" — GATED DECOMPOSITION EXECUTED" if gated
           else " — advisory only, nothing executed")
    )
    lines.append(f"mode: {outcome.get('mode')}")
    branches = [
        entry for entry in outcome.get("journal", [])
        if entry.get("event") in ("foresight", "pruned")
    ]
    if branches:
        lines.append("branches:")
        for entry in branches:
            decision = "PRUNED" if entry["event"] == "pruned" else "execute"
            task = str(entry.get("task") or "").replace("\n", " ")
            if len(task) > 100:
                task = task[:97] + "..."
            lines.append(
                f"  [{decision}] score {entry.get('score')}: {task} "
                f"— {entry.get('reason') or ''}"
            )
    else:
        lines.append("branches: none — the task is a single leaf")
    if outcome.get("error"):
        lines.append(f"error: {outcome['error']}")
    elif outcome.get("result") is not None:
        lines.append("result:")
        lines.append(str(outcome["result"]))
    if outcome.get("stats"):
        stats = outcome["stats"]
        lines.append(
            "stats: "
            f"{stats['nodes_visited']} nodes visited, "
            f"{stats['nodes_pruned']} pruned, "
            f"{stats['cache_hits']} cache hits "
            f"of {stats['nodes_created']} nodes created"
        )
    lines.append(outcome.get("ledger") or "")
    return "\n".join(lines)
