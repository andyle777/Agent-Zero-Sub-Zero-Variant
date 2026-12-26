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
  - The repair cycle is not wired to any tool in this pass
    (rollout stage 3); repair_loop.py is ported and tested as
    an engine only.
"""

import asyncio
import concurrent.futures
import time

from plugins._subzero_hybrid.helpers.hybrid import foresight
from plugins._subzero_hybrid.helpers.hybrid.efficiency import RunLedger
from plugins._subzero_hybrid.helpers.hybrid.rlm import RecursiveTaskTree

PLUGIN_NAME = "_subzero_hybrid"
JOURNAL_DATA_KEY = "_subzero_hybrid_journal"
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


def _append_journal(agent, entry, config):
    journal = get_journal(agent)
    journal.append(entry)
    limit = int(config.get("journal_max_entries") or 200)
    overflow = len(journal) - limit
    if overflow > 0:
        del journal[:overflow]
    return entry


# ------------------------------------------------------------- advisory

def annotate_tool_call(agent, tool_name, tool_args, config=None):
    """Stage 1 (advisory foresight): score one impending tool
    call and journal the annotation. Returns the entry, or
    None when the plugin is off. Never mutates tool_args and
    never raises — the extension that calls this sits on the
    tool-execution path, and an advisory organ must not be
    able to break execution."""
    try:
        cfg = config if config is not None else get_config(agent)
        if cfg.get("mode") == "off":
            return None
        score, reasons = foresight.score_tool_call(
            tool_name, tool_args if isinstance(tool_args, dict) else {}
        )
        entry = {
            "event": "foresight_annotation",
            "time": time.time(),
            "tool": tool_name,
            "score": round(float(score), 3),
            "reasons": reasons,
            "mode": cfg.get("mode"),
            "gated_decomposition": bool(cfg.get("gated_decomposition")),
            "decision": "advisory — execution unaffected",
        }
        if agent is not None:
            _append_journal(agent, entry, cfg)
        return entry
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
    result, then the ledger line. The full journal stays on
    the agent for inspection."""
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
