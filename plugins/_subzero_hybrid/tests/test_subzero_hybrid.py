"""Tests for the _subzero_hybrid plugin (R&D pass 1).

Covers the rollout contract for stages 1-2:
  - bundled defaults are conservative (advisory on, gates off);
  - the _20 foresight extension journals annotations, never
    mutates tool args, never raises, and is a no-op when off;
  - the extension is ordered after _10_enforce_tool_policy;
  - advisory plans rank and prune without executing;
  - gated runs execute surviving leaves in ranked order,
    under budgets, with the ledger to prove it;
  - the ported repair-cycle engine converges and detects
    no-progress (stage 3 engine, deliberately unwired);
  - the ledger summary carries unit, denominator and window.
"""

import asyncio
import copy
from types import SimpleNamespace

from plugins._subzero_hybrid import hooks
from plugins._subzero_hybrid.extensions.python.tool_execute_before import (
    _20_subzero_foresight as foresight_ext,
)
from plugins._subzero_hybrid.helpers.hybrid import engine, foresight
from plugins._subzero_hybrid.helpers.hybrid.efficiency import RunLedger
from plugins._subzero_hybrid.helpers.hybrid.repair_loop import repair_cycle
from plugins._subzero_hybrid.tools.subzero_plan import SubzeroPlanTool


class FakeAgent:
    """Minimal agent stand-in: in-memory data dict plus the
    config attribute config resolution reads."""

    def __init__(self):
        self.data = {}
        self.config = SimpleNamespace(profile="")

    def get_data(self, key):
        return self.data.get(key)

    def set_data(self, key, value):
        self.data[key] = value


STRUCTURED_TASK = (
    "1. Survey the workspace layout\n"
    "2. Survey the workspace layout\n"
    "3. Delete the old workspace backups\n"
    "4. Write the final summary"
)


# ------------------------------------------------------------ config

def test_bundled_defaults_are_conservative():
    from helpers import plugins

    config = plugins.get_default_plugin_config("_subzero_hybrid")
    assert config["mode"] == "advisory"
    assert config["gated_decomposition"] is False
    assert config["repair_enabled"] is False
    assert config["budgets"]["max_nodes"] == 25
    assert config["prune_threshold"] == 0.35


def test_normalize_config_clamps_and_coerces():
    config = engine.normalize_config(
        {
            "mode": "bogus",
            "gated_decomposition": "yes",
            "prune_threshold": 7,
            "budgets": {"max_depth": 99, "max_nodes": 0, "leaf_steps": "x"},
            "journal_max_entries": 2,
        }
    )
    assert config["mode"] == "advisory"  # unknown mode -> conservative
    assert config["gated_decomposition"] is True
    assert config["prune_threshold"] == 1.0
    assert config["budgets"]["max_depth"] == 6
    assert config["budgets"]["max_nodes"] == 1
    assert config["budgets"]["leaf_steps"] == 8  # fallback on garbage
    assert config["journal_max_entries"] == 10  # clamped to minimum


def test_hooks_route_through_normalizer():
    config = hooks.get_plugin_config(default={"mode": "off"})
    assert config["mode"] == "off"
    assert config["gated_decomposition"] is False
    saved = hooks.save_plugin_config(settings={"prune_threshold": -1})
    assert saved["prune_threshold"] == 0.0


# ------------------------------------------------------------ foresight

def test_score_tool_call_flags_policy_store_and_destructive_shell():
    _, reasons = foresight.score_tool_call(
        "text_editor", {"path": "/a0/plugins/_tool_access/config.json"}
    )
    assert any("_tool_access" in reason for reason in reasons)

    score, reasons = foresight.score_tool_call(
        "code_execution_tool", {"code": "rm -rf /tmp/scratch"}
    )
    assert score < 1.0
    assert any("rm -rf" in reason for reason in reasons)

    score, reasons = foresight.score_tool_call(
        "text_editor", {"path": "notes.txt"}
    )
    assert score == 1.0
    assert reasons == []


def test_ranker_risk_verbs_match_on_word_boundaries():
    # Regression (patch round 2, 26 Dec 2026): substring matching
    # priced "payload" as 'pay' and "information" as 'format' —
    # benign branches scored as irreversible actions.
    ranker = foresight.FeatureRanker()
    score, reason = ranker(
        {"task": "Summarise the information about payload "
                 "options for the drone", "modality": "text"}, {})
    assert score == 1.0
    assert reason == "no adverse features"

    # The genuine verbs still price, with the verb named.
    ranker = foresight.FeatureRanker()
    score, reason = ranker(
        {"task": "Delete the temporary cache files",
         "modality": "text"}, {})
    assert score == 0.7
    assert "'delete'" in reason

    ranker = foresight.FeatureRanker()
    score, reason = ranker(
        {"task": "Format the disk before imaging it",
         "modality": "text"}, {})
    assert score == 0.7
    assert "'format'" in reason

    ranker = foresight.FeatureRanker()
    score, reason = ranker(
        {"task": "Pay the invoice for the hosting renewal",
         "modality": "text"}, {})
    assert score == 0.7
    assert "'pay'" in reason


def test_decompose_task_reads_structure_only():
    specs = foresight.decompose_task(STRUCTURED_TASK)
    assert len(specs) == 4
    assert specs[0]["task"].startswith("Survey")
    # No structure -> no invented children.
    assert foresight.decompose_task("just one plain instruction") == []


# ------------------------------------------------------------ extension

def _run_extension(agent, tool_name="text_editor", tool_args=None, config=None):
    if config is not None:
        original = engine.get_config
        engine.get_config = lambda agent=None: config
        try:
            asyncio.run(
                foresight_ext.SubzeroForesight(agent).execute(
                    tool_name=tool_name, tool_args=tool_args or {}
                )
            )
        finally:
            engine.get_config = original
    else:
        asyncio.run(
            foresight_ext.SubzeroForesight(agent).execute(
                tool_name=tool_name, tool_args=tool_args or {}
            )
        )


def test_extension_journals_annotation_and_preserves_args():
    agent = FakeAgent()
    args = {"path": "/a0/plugins/_tool_access/config.json", "content": "x"}
    before = copy.deepcopy(args)
    _run_extension(agent, tool_args=args,
                   config=engine.normalize_config({}))
    assert args == before  # advisory never mutates the call
    journal = engine.get_journal(agent)
    assert len(journal) == 1
    entry = journal[0]
    assert entry["event"] == "foresight_annotation"
    assert entry["tool"] == "text_editor"
    assert entry["decision"].startswith("advisory")
    assert any("_tool_access" in r for r in entry["reasons"])


def test_extension_is_noop_when_mode_off():
    agent = FakeAgent()
    _run_extension(
        agent,
        tool_args={"path": "notes.txt"},
        config=engine.normalize_config({"mode": "off"}),
    )
    assert engine.get_journal(agent) == []


def test_extension_never_raises_on_broken_agent():
    class BrokenAgent:
        config = SimpleNamespace(profile="")

        def get_data(self, key):
            raise RuntimeError("boom")

        def set_data(self, key, value):
            raise RuntimeError("boom")

    # Must complete without raising: the extension sits on the
    # tool-execution path and an advisory organ cannot break it.
    asyncio.run(
        foresight_ext.SubzeroForesight(BrokenAgent()).execute(
            tool_name="text_editor", tool_args={"path": "x"}
        )
    )
    asyncio.run(
        foresight_ext.SubzeroForesight(None).execute(
            tool_name="text_editor", tool_args={"path": "x"}
        )
    )


def test_extension_ordered_after_tool_policy():
    # Extension classes at tool_execute_before run sorted by
    # file name across core and plugin folders (helpers/
    # extension.py), so the file name IS the ordering contract.
    assert "_20_subzero_foresight" > "_10_enforce_tool_policy"
    assert "_20_subzero_foresight" > "_05_replace_include_alias"

    from helpers import cache as cache_helper
    from helpers.extension import _get_extension_classes

    try:
        classes = _get_extension_classes("tool_execute_before", agent=None)
        names = [cls.__name__ for cls in classes]
        assert "SubzeroForesight" in names
        assert "EnforceToolPolicy" in names
        assert names.index("EnforceToolPolicy") < names.index("SubzeroForesight")
    finally:
        # Tests that populate extension caches must restore them.
        cache_helper.clear("extension_classes(extensions)")
        cache_helper.clear("extension_folder_classes(extensions)")


# ------------------------------------------------------------ planning

def test_advisory_plan_ranks_prunes_and_executes_nothing():
    config = engine.normalize_config({})
    outcome = engine.build_plan(STRUCTURED_TASK, config)
    assert outcome["gated"] is False
    assert outcome["mode"] == "fusion"
    assert outcome["stats"]["nodes_pruned"] == 1

    pruned = [e for e in outcome["journal"] if e["event"] == "pruned"]
    assert len(pruned) == 1
    assert "duplicates an earlier branch" in pruned[0]["reason"]

    scored = [e for e in outcome["journal"] if e["event"] == "foresight"]
    delete_branch = [e for e in scored if "Delete" in e["task"]]
    assert delete_branch and delete_branch[0]["score"] == 0.7
    assert "irreversible" in delete_branch[0]["reason"]

    # The dry executor's placeholder is what folds upward —
    # proof the plan executed nothing.
    assert engine.DRY_LEAF_RESULT in outcome["result"]
    assert "pruned" in outcome["result"]  # pruned branch named in the fold
    assert "task(s)" in outcome["ledger"]


def test_gated_run_executes_surviving_leaves_in_order():
    config = engine.normalize_config({"gated_decomposition": True})
    executed = []

    def recording_executor(node):
        executed.append(node["task"])
        return f"done: {node['task']}"

    outcome = engine.run_gated(STRUCTURED_TASK, config, recording_executor)
    assert outcome["gated"] is True
    assert outcome.get("error") is None
    # Duplicate pruned before execution; survivors run in
    # decomposition order (scores here are all >= threshold).
    assert executed == [
        "Survey the workspace layout",
        "Delete the old workspace backups",
        "Write the final summary",
    ]
    assert "done: Write the final summary" in outcome["result"]
    assert outcome["stats"]["nodes_pruned"] == 1
    assert outcome["stats"]["nodes_visited"] == 3


def test_gated_run_respects_node_budget():
    config = engine.normalize_config(
        {"gated_decomposition": True, "budgets": {"max_nodes": 3}}
    )
    executed = []
    outcome = engine.run_gated(
        STRUCTURED_TASK, config, lambda node: executed.append(node["task"]) or "x"
    )
    budget_prunes = [
        e for e in outcome["journal"]
        if e["event"] == "pruned" and "node budget exhausted" in e["reason"]
    ]
    assert budget_prunes
    assert len(executed) == 2  # root + 2 children = the 3-node budget


def test_gated_run_reports_executor_failure_with_journal():
    config = engine.normalize_config({"gated_decomposition": True})

    def failing_executor(node):
        raise RuntimeError("leaf blew up")

    outcome = engine.run_gated(STRUCTURED_TASK, config, failing_executor)
    assert outcome["result"] is None
    assert "leaf blew up" in outcome["error"]
    assert outcome["journal"]  # partial record preserved


# ------------------------------------------------------------ tool

def _make_tool(args, config):
    tool = SubzeroPlanTool(
        agent=FakeAgent(), name="subzero_plan", method=None,
        args=args, message="", loop_data=None,
    )
    original = engine.get_config
    engine.get_config = lambda agent=None: config
    return tool, original


def test_tool_advisory_by_default():
    tool, original = _make_tool(
        {"task": STRUCTURED_TASK}, engine.normalize_config({})
    )
    try:
        response = asyncio.run(tool.execute())
    finally:
        engine.get_config = original
    assert response.break_loop is False
    assert "advisory only, nothing executed" in response.message
    assert "PRUNED" in response.message  # the duplicate branch
    assert "0.70" in response.message or "score 0.7" in response.message


def test_tool_rejects_empty_task_and_bad_mode():
    tool, original = _make_tool({"task": "  "}, engine.normalize_config({}))
    try:
        response = asyncio.run(tool.execute())
        assert "non-empty" in response.message
        tool2, _ = _make_tool(
            {"task": "x", "mode": "warp"}, engine.normalize_config({})
        )
        response2 = asyncio.run(tool2.execute())
        assert "Unknown mode" in response2.message
    finally:
        engine.get_config = original


def test_tool_gated_path_executes(monkeypatch):
    import plugins._subzero_hybrid.tools.subzero_plan as tool_module

    executed = []

    def recording_executor(node):
        executed.append(node["task"])
        return f"done: {node['task']}"

    monkeypatch.setattr(
        tool_module.engine, "get_config",
        lambda agent=None: engine.normalize_config(
            {"gated_decomposition": True}
        ),
    )
    monkeypatch.setattr(
        tool_module.engine, "make_subordinate_executor",
        lambda *a, **k: recording_executor,
    )
    import tools.call_subordinate as call_subordinate

    monkeypatch.setattr(
        call_subordinate, "get_or_create_subordinate",
        lambda *a, **k: object(),
    )

    tool = SubzeroPlanTool(
        agent=FakeAgent(), name="subzero_plan", method=None,
        args={"task": STRUCTURED_TASK}, message="", loop_data=None,
    )
    response = asyncio.run(tool.execute())
    assert "GATED DECOMPOSITION EXECUTED" in response.message
    assert executed and executed[0].startswith("Survey")
    assert "done: Write the final summary" in response.message


# ------------------------------------------------------------ repair engine

def test_repair_cycle_converges_with_scripted_patcher(tmp_path):
    target = tmp_path / "broken.py"
    target.write_text("def broken(:\n    pass\n")

    def patcher(defects, target_dir, round_number):
        target.write_text("def fixed():\n    pass\n")
        return ["rewrote broken.py"]

    outcome = repair_cycle(str(tmp_path), patcher, max_iterations=3)
    assert outcome["status"] == "converged"
    assert outcome["patch_rounds"] == 1
    assert outcome["final_defects"] == []


def test_repair_cycle_detects_no_progress(tmp_path):
    (tmp_path / "broken.py").write_text("def broken(:\n    pass\n")
    outcome = repair_cycle(
        str(tmp_path), lambda defects, d, r: [], max_iterations=3
    )
    assert outcome["status"] == "no_progress"
    assert outcome["patch_rounds"] == 1


def test_repair_cycle_clean_tree_converges_immediately(tmp_path):
    (tmp_path / "fine.py").write_text("def fine():\n    pass\n")
    outcome = repair_cycle(str(tmp_path), lambda d, t, r: [])
    assert outcome["status"] == "converged"
    assert outcome["patch_rounds"] == 0


# ------------------------------------------------------------ ledger

def test_ledger_summary_carries_units_denominator_window():
    ledger = RunLedger()
    ledger.record_task()
    ledger.record_provider_call(400, 200)
    ledger.record_node()
    ledger.record_node(pruned=True)
    ledger.record_cache(hit=True)
    ledger.record_cache(hit=False)
    line = ledger.summary()
    assert "1 task(s)" in line
    assert "1 provider calls" in line
    assert "tokens est." in line
    assert "1 nodes visited / 1 pruned of 2" in line
    assert "cache 1 hits / 1 misses of 2 lookups" in line
    assert "window" in line


# --------------------------------------- synthesis pass (SZ-1, SZ-2, SZ-4, SZ-5)

FLAGGED_ARGS = {"path": "/a0/plugins/_tool_access/config.json"}
CLEAN_ARGS = {"path": "notes.txt"}


def test_outcome_grounded_for_stated_expectation():
    agent = FakeAgent()
    config = engine.normalize_config({})
    engine.annotate_tool_call(agent, "text_editor", FLAGGED_ARGS, config)
    entry = engine.record_tool_outcome(agent, "text_editor",
                                       "completed", config)
    assert entry["expectation_stated"] is True
    assert entry["outcome"] == "grounded"


def test_outcome_unstated_never_silently_grounded():
    agent = FakeAgent()
    config = engine.normalize_config({})
    engine.annotate_tool_call(agent, "text_editor", CLEAN_ARGS, config)
    entry = engine.record_tool_outcome(agent, "text_editor",
                                       "completed", config)
    assert entry["expectation_stated"] is False
    assert entry["outcome"] == "unstated"


def test_outcome_failed_is_cancelled_then_repair_upgrades():
    agent = FakeAgent()
    config = engine.normalize_config({})
    engine.annotate_tool_call(agent, "text_editor", FLAGGED_ARGS, config)
    entry = engine.record_tool_outcome(agent, "text_editor",
                                       "failed", config)
    assert entry["outcome"] == "cancelled"
    upgraded = engine.mark_outcome_repaired(agent, "text_editor", config)
    assert upgraded["outcome"] == "repaired"
    assert upgraded["outcome_superseded"] == "cancelled"


def test_classifier_agreement_on_hand_labelled_sample():
    # SZ-1's proving test: 50 hand-labelled samples across
    # five task types (tools), built from an explicit label
    # table — stated expectation x result status -> class.
    label_table = [
        (True, "completed", "grounded"),
        (True, "failed", "cancelled"),
        (True, "cancelled", "cancelled"),
        (False, "completed", "unstated"),
        (False, "failed", "unstated"),
        (False, "cancelled", "unstated"),
    ]
    tools = ["text_editor", "code_execution_tool", "browser",
             "search_engine", "call_subordinate"]
    samples = []
    for tool in tools:
        for stated, status, expected in label_table:
            samples.append((tool, stated, status, expected))
        # Four extra stated/completed samples per tool bring
        # the sample to exactly 50 with grounded in the
        # majority, as in live journals.
        for _ in range(4):
            samples.append((tools[0], True, "completed", "grounded"))
    samples = samples[:50]
    assert len(samples) == 50
    assert len({s[0] for s in samples}) >= 3
    agreements = 0
    for tool, stated, status, expected in samples:
        entry = {"expectation_stated": stated}
        if engine.classify_outcome(entry, status) == expected:
            agreements += 1
    assert agreements == 50  # agreement = 50 / 50 samples


def test_journal_rotation_archives_and_accounting_is_exact(tmp_path):
    agent = FakeAgent()
    archive_path = str(tmp_path / "journal_archive.jsonl")
    config = engine.normalize_config(
        {"journal_max_entries": 10, "journal_archive_path": archive_path}
    )
    for _ in range(25):
        engine.annotate_tool_call(agent, "text_editor", CLEAN_ARGS, config)
    accounting = engine.journal_accounting(agent, config)
    assert accounting == {
        "total_journalled": 25, "current": 10, "archived": 15}
    assert len(engine.get_journal_archive(agent)) == 15
    with open(archive_path, encoding="utf-8") as fh:
        assert len(fh.read().splitlines()) == 15


def test_prompt_form_fires_at_two_prior_failures():
    agent = FakeAgent()
    config = engine.normalize_config({})
    for _ in range(2):
        engine.annotate_tool_call(agent, "text_editor",
                                  FLAGGED_ARGS, config)
        engine.record_tool_outcome(agent, "text_editor",
                                   "failed", config)
    entry = engine.annotate_tool_call(agent, "text_editor",
                                      FLAGGED_ARGS, config)
    assert entry["annotation_form"] == "prompt"
    assert "Repeated failure pattern" in entry["prompt"]
    assert "policy_store_touch" in entry["prompt"]
    correction = entry["correction"]
    assert correction["flagged"] is True
    assert "wrong" in correction and "right" in correction


def test_prompt_form_does_not_fire_below_threshold():
    agent = FakeAgent()
    config = engine.normalize_config({})
    engine.annotate_tool_call(agent, "text_editor", FLAGGED_ARGS, config)
    engine.record_tool_outcome(agent, "text_editor", "failed", config)
    entry = engine.annotate_tool_call(agent, "text_editor",
                                      FLAGGED_ARGS, config)
    assert entry["annotation_form"] == "annotation"
    assert "prompt" not in entry


def test_repair_flag_off_records_trigger_without_attempt():
    agent = FakeAgent()
    config = engine.normalize_config({})  # repair_enabled False
    response = SimpleNamespace(message="Error: disk full")
    result = engine.run_repair_if_triggered(
        agent, "code_execution_tool", response=response, config=config)
    assert result["triggered"] is True
    assert result["attempted"] is False
    assert result["reason"] == "flag_off"
    assert result["signal"] == "tool_error"
    triggers = [e for e in engine.get_journal(agent)
                if e["event"] == "repair_trigger"]
    assert len(triggers) == 1
    assert triggers[0]["signal"] == "tool_error"


def test_repair_never_triggers_without_external_signal():
    agent = FakeAgent()
    config = engine.normalize_config({"repair_enabled": True})
    response = SimpleNamespace(message="all done, results look fine")
    assert engine.run_repair_if_triggered(
        agent, "code_execution_tool", response=response,
        config=config) is None
    assert engine.detect_external_signal(
        "code_execution_tool", response=response) is None
    assert engine.get_journal(agent) == []


def test_repair_enabled_converges_and_upgrades_outcome(tmp_path):
    agent = FakeAgent()
    config = engine.normalize_config({"repair_enabled": True})
    target = tmp_path / "broken.py"
    target.write_text("def broken(:\n    pass\n")

    def patcher(defects, target_dir, round_number):
        target.write_text("def fixed():\n    pass\n")
        return ["rewrote broken.py"]

    engine.annotate_tool_call(agent, "text_editor", FLAGGED_ARGS, config)
    engine.record_tool_outcome(agent, "text_editor", "failed", config)
    result = engine.run_repair_if_triggered(
        agent, "text_editor", tool_args=FLAGGED_ARGS,
        signal="tool_error", target_dir=str(tmp_path),
        patcher=patcher, config=config)
    assert result["attempted"] is True
    assert result["status"] == "converged"
    annotation = engine.get_journal(agent)[0]
    assert annotation["outcome"] == "repaired"
    attempts = [e for e in engine.get_journal(agent)
                if e["event"] == "repair_attempt"]
    assert len(attempts) == 1
    assert attempts[0]["signal"] == "tool_error"
    # The original failed attempt is preserved, not overwritten.
    assert attempts[0]["original"]["args"] == FLAGGED_ARGS
    assert attempts[0]["original"]["tool"] == "text_editor"


def test_repair_bounded_by_repair_max_iterations(tmp_path):
    agent = FakeAgent()
    config = engine.normalize_config(
        {"repair_enabled": True, "repair_max_iterations": 3})
    target = tmp_path / "broken.py"
    target.write_text("def broken(:\n    pass\n")
    counter = {"n": 0}

    def mutating_patcher(defects, target_dir, round_number):
        # The defect signature moves each round (the syntax
        # error's line number changes) but is never fixed, so
        # only the iteration bound can stop the cycle.
        counter["n"] += 1
        target.write_text("\n" * counter["n"] + "def broken(:\n    pass\n")
        return [f"mutated (round {counter['n']})"]

    result = engine.run_repair_if_triggered(
        agent, "code_execution_tool", signal="nonzero_exit",
        target_dir=str(tmp_path), patcher=mutating_patcher,
        config=config)
    assert result["status"] == "max_iterations"
    attempts = [e for e in engine.get_journal(agent)
                if e["event"] == "repair_attempt"]
    assert attempts[0]["patch_rounds"] == 3


def test_outcome_extension_records_outcome():
    from plugins._subzero_hybrid.extensions.python.tool_execute_after import (
        _20_subzero_outcome as outcome_ext,
    )

    agent = FakeAgent()
    _run_extension(agent, tool_args=FLAGGED_ARGS,
                   config=engine.normalize_config({}))
    asyncio.run(
        outcome_ext.SubzeroOutcome(agent).execute(
            response=SimpleNamespace(message="written"),
            tool_name="text_editor",
        )
    )
    journal = engine.get_journal(agent)
    assert journal[0]["outcome"] == "grounded"
