"""The RLM layer — recursive task trees (26 Dec 2026).

Ported from Samus's scaffold prototype (~/workspace/samus/
scaffold/rlm.py) into the Sub-Zero Variant as part of the
_subzero_hybrid plugin, R&D pass 1 (26 Dec 2026). The engine is
unchanged; the scaffold-specific wiring is not: this port takes
its decomposer, executor, folder and ranker as callables from
the plugin's engine module (helpers/hybrid/engine.py), and
leaves execute through Agent Zero's own subordinate machinery
instead of the scaffold's flat loop. See the plugin README for
the staged rollout this module serves.

The LLM layer answers in a single pass: one prompt, one chain
of tool calls, one answer. That is the right shape for
conversation and judgement, and the wrong shape for a job too
big to hold in one pass. The recursive layer is the other
shape, in the spirit of recursive language models: a task is
DECOMPOSED into a tree of bounded sub-calls, leaves execute
through the same providers and tool registry the flat loop
uses, and results FOLD back up the tree until the root holds
the answer. The model never has to hold the whole job at once —
the tree holds it.

Three governors keep recursion honest, and all three are hard:

  BUDGETS — max depth, max nodes, per-leaf step budget. A node
  that hits the depth budget becomes a leaf whether the
  decomposer likes it or not; a run that hits the node budget
  prunes the remaining branches and says so in the journal.
  FORESIGHT — before any child executes, a ranker scores it.
  Children below the prune threshold never run; the prune is
  journalled with the score and the reason. Foresight output is
  data, not a vibe: ranked branches with reasons, recorded.
  CACHE — a node's folded result is stored under the content
  hash of its task text + modality (the scaffold's manifest
  hashing, reused). An identical task appearing twice in a run
  is executed once; the second is a cache hit, journalled.

Everything the tree does lands in the run journal — created,
scored, pruned, cache-hit, executed, folded — because a tree
that spends compute invisibly is worse than no tree. An
efficiency.RunLedger, when supplied, receives the counts.

Modality: every node carries a modality (text/code/image/
audio). Leaf execution is routed by modality to the cheapest
sufficient handler registered for it; unregistered modalities
fall back to the default executor. The foresight ranker sees
the modality, so the cheap pass can price an image branch
differently from a text branch before anyone pays for either.

Modes — the hybrid is a 4-for-1 architecture (Andy's design,
26 Dec 2026). FUSION is the main mode: foresight-ranked
recursive tree, agent tool execution at the leaves, model
judgement at the folds — all three disciplines crossed. The
other three are secondary single-discipline modes, engaged
when a task is purely one discipline:

  LLM   — pure prediction/conversation: one provider call, no
          tools offered, no recursion. The cheapest mode there
          is; most conversation should never leave it.
  RLM   — pure recursive decomposition/updating: the tree and
          the folds, but leaves resolve by prediction only (no
          tool specs offered, no open-ended agency).
  AGENT — pure tool-acting: the flat agent loop on the root
          task, no decomposition beyond the loop's own steps.
  FUSION— the cross: tree + foresight + agent leaves + folds.

Mode selection is by task shape (an explicit "mode" in the
task spec wins; then the spec's "kind": chat/predict → LLM,
decompose → RLM, act → AGENT) and defaults to FUSION for work
orders. The selector is pluggable. The chosen mode is the
first thing in the run journal and is stamped on every entry
after it — a run's mode is part of its record, not its mood.
"""

import hashlib
import json
from enum import Enum


class Mode(Enum):
    """The 4-for-1 modes. FUSION is the main mode; the other
    three are the single disciplines it crosses."""
    LLM = "llm"
    RLM = "rlm"
    AGENT = "agent"
    FUSION = "fusion"


def _content_key(task_text, modality):
    """The cache key for a node: content hash of its task and
    modality. Same text, same modality, deterministic
    decomposition assumed — the same folded result. (If a
    decomposer is ever non-deterministic, it must say so and
    the cache must be switched off for its trees.)"""
    return hashlib.sha256(
        f"{modality}\x00{task_text}".encode("utf-8")).hexdigest()


def _default_folder(node, child_results):
    """The folder of last resort: child results joined in order,
    pruned children named as pruned. Real work passes a real
    folder (often a provider call that synthesises); this one
    exists so a tree with no folder still folds honestly instead
    of silently dropping children."""
    parts = []
    for c in child_results:
        if c["pruned"]:
            parts.append(f"[pruned: {c['task']} — {c['reason']}]")
        else:
            parts.append(str(c["result"]))
    return " | ".join(parts)


class RecursiveTaskTree:
    """Decompose → foresight → execute → fold, under budgets.

    decomposer(task_text, depth, node) -> list of child specs
        (a spec is a string, or {"task": ..., "modality": ...});
        [] or None means: this node is a leaf.
    executor(node) -> result, for leaves.
    folder(node, child_results) -> result, for internal nodes;
        child_results is a list of {"id", "task", "modality",
        "pruned", "reason", "result"} in decomposition order.
    ranker(child_spec, parent_node) -> score in [0, 1], or
        (score, reason). None means every child scores 1.0 —
        foresight off, nothing pruned, and the foresight
        journal entries record that the ranker was absent.
    provider / pure_executor / mode_selector: the mode
        machinery — see the module docstring's Modes section.
    """

    def __init__(s, decomposer, executor, folder=None, ranker=None,
                 prune_threshold=0.35, max_depth=3, max_nodes=25,
                 cache=None, ledger=None, modality_executors=None,
                 provider=None, pure_executor=None,
                 mode_selector=None):
        s.decomposer = decomposer
        s.executor = executor
        s.folder = folder or _default_folder
        s.ranker = ranker
        s.prune_threshold = prune_threshold
        s.max_depth = max_depth
        s.max_nodes = max_nodes
        s.cache = {} if cache is None else cache
        s.ledger = ledger
        s.modality_executors = modality_executors or {}
        # provider: used directly by LLM mode (one call, no
        # tools) and by RLM mode leaves (prediction, no tools)
        # when no pure_executor is supplied.
        s.provider = provider
        s.pure_executor = pure_executor
        s.mode_selector = mode_selector
        s.journal = []
        s._nodes_created = 0
        s._mode = None

    # ------------------------------------------------------ modes
    def _select_mode(s, text, modality, explicit, kind):
        """(Mode, reason). Explicit spec wins; then a caller's
        selector; then the task's kind; FUSION is the default
        for anything that looks like a work order."""
        if explicit:
            return Mode(explicit), "explicit in task spec"
        if s.mode_selector is not None:
            picked = s.mode_selector(text, modality, kind)
            if isinstance(picked, tuple):
                return picked[0], str(picked[1])
            return picked, "caller mode_selector"
        if kind in ("chat", "predict"):
            return Mode.LLM, f"kind={kind} — pure prediction"
        if kind == "decompose":
            return Mode.RLM, "kind=decompose — pure recursion"
        if kind == "act":
            return Mode.AGENT, "kind=act — pure tool action"
        return Mode.FUSION, "default — work order"

    def _log(s, entry):
        """Every journal entry carries the run's mode: the mode
        is part of the record, stamped at write time."""
        if s._mode is not None:
            entry.setdefault("mode", s._mode.value)
        s.journal.append(entry)

    def _predict(s, node):
        """A tool-less provider call: prediction only, no tool
        specs offered, so no agency can leak into LLM/RLM mode
        leaves. Used by LLM mode (the root) and RLM leaves."""
        response = s.provider.complete(
            "", [{"role": "user", "content": node["task"]}], [])
        return response.get("text", "")

    def _run_llm(s, root):
        """LLM mode: one provider call on the root task, no
        tools, no recursion. Without a provider, the default
        executor stands in and the journal says so."""
        if s.provider is not None:
            result = s._predict(root)
            via = "llm_direct"
        else:
            result = s.executor(root)
            via = "executor_fallback_no_provider"
        s._log({"event": "node_executed", "id": root["id"],
                "task": root["task"], "modality": root["modality"],
                "via": via})
        s.cache[_content_key(root["task"], root["modality"])] \
            = result
        return result

    def _run_agent(s, root):
        """AGENT mode: the flat agent loop on the root task —
        the executor IS the loop; no decomposition is even
        consulted."""
        result = s.executor(root)
        s._log({"event": "node_executed", "id": root["id"],
                "task": root["task"], "modality": root["modality"],
                "via": "agent_loop"})
        s.cache[_content_key(root["task"], root["modality"])] \
            = result
        return result

    def _leaf_executor(s, node):
        """Pick the executor for one leaf. In RLM mode leaves
        resolve by prediction only — pure_executor if supplied,
        else a tool-less provider call, else (journalled) the
        default executor. In FUSION, modality routing rules."""
        if s._mode is Mode.RLM:
            if s.pure_executor is not None:
                return s.pure_executor, "pure_executor"
            if s.provider is not None:
                return s._predict, "prediction_no_tools"
        if node["modality"] in s.modality_executors:
            return (s.modality_executors[node["modality"]],
                    "modality_handler")
        return s.executor, "default"

    # ------------------------------------------------------ run
    def run(s, task, modality="text"):
        """Execute one root task. `task` is a string, or a spec
        dict {"task", "modality", "kind", "mode"}. Returns
        {"result", "journal", "stats", "mode"} — the journal is
        the full record of what the tree did and why, opening
        with the mode selection that governed the whole run."""
        explicit = kind = None
        if isinstance(task, dict):
            explicit = task.get("mode")
            kind = task.get("kind")
            modality = task.get("modality", modality)
            task = task["task"]
        s.journal = []
        s._nodes_created = 0
        s._mode, reason = s._select_mode(task, modality,
                                         explicit, kind)
        s._log({"event": "mode_selected", "mode": s._mode.value,
                "reason": reason, "task": task,
                "modality": modality})
        root = s._new_node("0", task, modality, depth=0)
        if s._mode is Mode.LLM:
            result = s._run_llm(root)
        elif s._mode is Mode.AGENT:
            result = s._run_agent(root)
        else:  # RLM and FUSION share the tree; leaves differ
            result = s._execute(root)
        if s.ledger is not None:
            s.ledger.record_task()
        stats = {
            "nodes_created": s._nodes_created,
            "nodes_visited": sum(
                1 for j in s.journal if j["event"] == "node_executed"),
            "nodes_pruned": sum(
                1 for j in s.journal if j["event"] == "pruned"),
            "cache_hits": sum(
                1 for j in s.journal if j["event"] == "cache_hit"),
        }
        return {"result": result, "journal": s.journal,
                "stats": stats, "mode": s._mode.value}

    # -------------------------------------------------- internals
    def _new_node(s, node_id, task, modality, depth):
        s._nodes_created += 1
        node = {"id": node_id, "task": task, "modality": modality,
                "depth": depth}
        s._log({"event": "node_created", **node})
        if s.ledger is not None:
            s.ledger.record_node()
        return node

    def _score(s, spec, parent):
        """Foresight for one child spec: (score, reason)."""
        if s.ranker is None:
            return 1.0, "no ranker — foresight off"
        scored = s.ranker(spec, parent)
        if isinstance(scored, tuple):
            return float(scored[0]), str(scored[1])
        return float(scored), ""

    def _execute(s, node):
        key = _content_key(node["task"], node["modality"])
        if key in s.cache:
            s._log({"event": "cache_hit", "id": node["id"],
                    "task": node["task"]})
            if s.ledger is not None:
                s.ledger.record_cache(hit=True)
            return s.cache[key]
        if s.ledger is not None:
            s.ledger.record_cache(hit=False)

        child_specs = []
        if node["depth"] < s.max_depth:
            child_specs = s.decomposer(
                node["task"], node["depth"], node) or []
        else:
            # At the depth budget the node executes as a leaf
            # whether or not the decomposer would have split it.
            # Journalled, not silent: the budget is visible in
            # the record as the reason this node did not split.
            s._log({"event": "depth_budget_leaf",
                    "id": node["id"], "task": node["task"]})

        if not child_specs:
            executor, via = s._leaf_executor(node)
            result = executor(node)
            s._log({"event": "node_executed",
                    "id": node["id"], "task": node["task"],
                    "modality": node["modality"], "via": via})
            s.cache[key] = result
            return result

        child_results = []
        for idx, spec in enumerate(child_specs):
            if isinstance(spec, str):
                spec = {"task": spec, "modality": node["modality"]}
            score, reason = s._score(spec, node)
            entry = {"id": f"{node['id']}.{idx + 1}",
                     "task": spec["task"],
                     "modality": spec.get("modality",
                                          node["modality"]),
                     "pruned": False, "reason": "", "result": None}
            if score < s.prune_threshold:
                entry["pruned"] = True
                entry["reason"] = (
                    f"foresight score {score:.2f} < threshold "
                    f"{s.prune_threshold:.2f}: {reason}")
                s._log(
                    {"event": "pruned", "id": entry["id"],
                     "task": entry["task"], "score": score,
                     "reason": entry["reason"]})
                if s.ledger is not None:
                    s.ledger.record_node(pruned=True)
                child_results.append(entry)
                continue
            s._log(
                {"event": "foresight", "id": entry["id"],
                 "task": entry["task"], "score": score,
                 "reason": reason, "decision": "execute"})
            if s._nodes_created + 1 > s.max_nodes:
                entry["pruned"] = True
                entry["reason"] = (
                    f"node budget exhausted ({s.max_nodes})")
                s._log(
                    {"event": "pruned", "id": entry["id"],
                     "task": entry["task"], "score": score,
                     "reason": entry["reason"]})
                if s.ledger is not None:
                    s.ledger.record_node(pruned=True)
                child_results.append(entry)
                continue
            child = s._new_node(entry["id"], entry["task"],
                                entry["modality"],
                                depth=node["depth"] + 1)
            entry["result"] = s._execute(child)
            child_results.append(entry)

        result = s.folder(node, child_results)
        s._log({"event": "folded", "id": node["id"],
                "task": node["task"],
                "children": len(child_results)})
        s.cache[key] = result
        return result
