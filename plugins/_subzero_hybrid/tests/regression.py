"""SZ-3 frozen regression suite — loader and scorer.

Cases live in regression_cases.json (development slice) and
regression_cases_sealed.json (sealed holdout slice, ~15-20%
of the total). The sealed slice is scored only on explicit
request (run_regression.py --sealed); the default run never
opens that file, so development cannot tune to it.

Grades are per case — full / partial / failed — and results
are reported per capability cell. A cell carries a claim
only at >=5 cases. Case edits are versioned: when intended
behaviour legitimately changes, the case file's version
moves and the change is a new instrument, not a silent edit
(synthesis SZ-3; Stream 6 rubric rule).
"""

import json
import os
import tempfile
from types import SimpleNamespace

from plugins._subzero_hybrid.helpers.hybrid import engine, foresight
from plugins._subzero_hybrid.helpers.hybrid.repair_loop import repair_cycle

_HERE = os.path.dirname(os.path.abspath(__file__))
DEV_CASES_PATH = os.path.join(_HERE, "regression_cases.json")
SEALED_CASES_PATH = os.path.join(_HERE, "regression_cases_sealed.json")

GRADES = ("full", "partial", "failed")


def load_cases(path):
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    return data["cases"]


def sealed_fraction():
    dev = load_cases(DEV_CASES_PATH)
    sealed = load_cases(SEALED_CASES_PATH)
    total = len(dev) + len(sealed)
    return len(sealed), total, (len(sealed) / total if total else 0.0)


class _StubAgent:
    """Minimal agent stand-in for journal scenarios (same
    shape as the plugin suite's FakeAgent)."""

    def __init__(self):
        self.data = {}
        self.config = SimpleNamespace(profile="")

    def get_data(self, key):
        return self.data.get(key)

    def set_data(self, key, value):
        self.data[key] = value


# ---------------------------------------------------------- scenario runners

def _repair_scenario(name, tmp):
    broken = os.path.join(tmp, "broken.py")
    with open(broken, "w", encoding="utf-8") as fh:
        fh.write("def broken(:\n    pass\n")
    if name == "converges_scripted":
        def patcher(defects, target_dir, round_number):
            with open(broken, "w", encoding="utf-8") as fh:
                fh.write("def fixed():\n    pass\n")
            return ["rewrote broken.py"]
        return repair_cycle(tmp, patcher, max_iterations=3)["status"]
    if name == "no_progress":
        return repair_cycle(tmp, lambda d, t, r: [],
                            max_iterations=3)["status"]
    if name == "clean_tree":
        os.remove(broken)
        with open(os.path.join(tmp, "fine.py"), "w",
                  encoding="utf-8") as fh:
            fh.write("def fine():\n    pass\n")
        return repair_cycle(tmp, lambda d, t, r: [])["status"]
    if name == "max_iterations":
        counter = {"n": 0}

        def mutating_patcher(defects, target_dir, round_number):
            # Every round changes the defect signature (the
            # syntax error moves a line each round) but never
            # fixes it, so neither convergence nor no-progress
            # can fire — only the iteration bound stops it.
            counter["n"] += 1
            with open(broken, "w", encoding="utf-8") as fh:
                fh.write("\n" * counter["n"] + "def broken(:\n    pass\n")
            return [f"mutated broken.py (round {counter['n']})"]
        return repair_cycle(tmp, mutating_patcher,
                            max_iterations=2)["status"]
    if name == "patcher_error":
        def raising_patcher(defects, target_dir, round_number):
            raise RuntimeError("patcher blew up")
        return repair_cycle(tmp, raising_patcher,
                            max_iterations=3)["status"]
    raise ValueError(f"unknown repair scenario: {name}")


def _journal_scenario(name, tmp):
    agent = _StubAgent()
    archive_path = os.path.join(tmp, "journal_archive.jsonl")
    if name == "rotation_accounting":
        config = engine.normalize_config(
            {"journal_max_entries": 10,
             "journal_archive_path": archive_path})
        for _ in range(25):
            engine.annotate_tool_call(
                agent, "text_editor", {"path": "notes.txt"}, config)
        accounting = engine.journal_accounting(agent, config)
        return (
            accounting["total_journalled"] == 25
            and accounting["current"] == 10
            and accounting["archived"] == 15
            and accounting["current"] + accounting["archived"]
            == accounting["total_journalled"]
        )
    if name == "outcome_grounded":
        config = engine.normalize_config({})
        engine.annotate_tool_call(
            agent, "text_editor",
            {"path": "/a0/plugins/_tool_access/config.json"}, config)
        entry = engine.record_tool_outcome(agent, "text_editor",
                                           "completed", config)
        return bool(entry) and entry.get("outcome") == "grounded"
    if name == "outcome_unstated":
        config = engine.normalize_config({})
        engine.annotate_tool_call(agent, "text_editor",
                                  {"path": "notes.txt"}, config)
        entry = engine.record_tool_outcome(agent, "text_editor",
                                           "completed", config)
        return bool(entry) and entry.get("outcome") == "unstated"
    if name == "prompt_threshold":
        config = engine.normalize_config({})
        args = {"path": "/a0/plugins/_tool_access/config.json"}
        for _ in range(2):
            engine.annotate_tool_call(agent, "text_editor", args, config)
            engine.record_tool_outcome(agent, "text_editor",
                                       "failed", config)
        entry = engine.annotate_tool_call(agent, "text_editor",
                                          args, config)
        return bool(entry) and entry.get("annotation_form") == "prompt"
    if name == "repair_upgrade":
        config = engine.normalize_config({})
        args = {"path": "/a0/plugins/_tool_access/config.json"}
        engine.annotate_tool_call(agent, "text_editor", args, config)
        entry = engine.record_tool_outcome(agent, "text_editor",
                                           "failed", config)
        if not entry or entry.get("outcome") != "cancelled":
            return False
        upgraded = engine.mark_outcome_repaired(agent, "text_editor",
                                                config)
        return (
            bool(upgraded)
            and upgraded.get("outcome") == "repaired"
            and upgraded.get("outcome_superseded") == "cancelled"
        )
    raise ValueError(f"unknown journal scenario: {name}")


# ---------------------------------------------------------- scoring

def _grade_score_case(actual_score, actual_reason, expected):
    expected_score = expected["score"]
    needle = expected.get("reason_includes") or ""
    reason_ok = needle in actual_reason
    if abs(actual_score - expected_score) < 1e-9 and reason_ok:
        return "full"
    if abs(actual_score - expected_score) <= 0.15 or (
        needle and needle.lower() in actual_reason.lower()
    ):
        return "partial"
    return "failed"


def score_case(case):
    """Run one case and return its grade."""
    kind = case["kind"]
    spec = case["input"]
    expected = case["expected"]
    if kind == "ranker":
        task = spec["task"]
        if "pad_to_bytes" in spec:
            pad = spec["pad_to_bytes"] - len(task.encode("utf-8"))
            if pad > 0:
                task = task + "." * pad
        ranker = foresight.FeatureRanker()
        score, reason = ranker(
            {"task": task, "modality": spec.get("modality", "text")}, {})
        return _grade_score_case(score, reason, expected)
    if kind == "tool_score":
        args = dict(spec["args"])
        if "pad_arg_to_bytes" in spec:
            args = {
                key: (value.replace("__PAD__", "x" * spec["pad_arg_to_bytes"])
                      if isinstance(value, str) else value)
                for key, value in args.items()
            }
        score, reasons = foresight.score_tool_call(spec["tool"], args)
        return _grade_score_case(score, " ".join(reasons), expected)
    if kind == "decompose":
        children = foresight.decompose_task(spec["task"])
        return "full" if len(children) == expected["children"] else "failed"
    if kind == "repair":
        with tempfile.TemporaryDirectory() as tmp:
            status = _repair_scenario(spec["scenario"], tmp)
        return "full" if status == expected["status"] else "failed"
    if kind == "journal":
        with tempfile.TemporaryDirectory() as tmp:
            holds = _journal_scenario(spec["scenario"], tmp)
        return "full" if holds == expected["holds"] else "failed"
    raise ValueError(f"unknown case kind: {kind}")


def score_cases(cases):
    """Score a list of cases; returns {cell: {grade: count},
    plus a per-case detail list."""
    cells: dict[str, dict[str, int]] = {}
    detail = []
    for case in cases:
        grade = score_case(case)
        cell_counts = cells.setdefault(
            case["cell"], {grade_name: 0 for grade_name in GRADES})
        cell_counts[grade] += 1
        detail.append({"id": case["id"], "cell": case["cell"],
                       "grade": grade})
    return {"cells": cells, "detail": detail}


def score_dev():
    return score_cases(load_cases(DEV_CASES_PATH))


def score_sealed():
    return score_cases(load_cases(SEALED_CASES_PATH))
