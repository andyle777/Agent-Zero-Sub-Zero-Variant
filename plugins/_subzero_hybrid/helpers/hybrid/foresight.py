"""Deterministic foresight for Agent Zero tasks and tool calls.

The scaffold hybrid (hybrid-design.md §3, §10) ranks branches
with a provider call against an anchored rubric. This port's
default ranker is deterministic and model-free, on purpose:
the rollout's stage 1 is advisory, and advisory output that
needs a model call on every tool execution would tax the hot
path and make the annotations non-reproducible. The features
are the cheap ones the design names — branch size, modality,
duplication, irreversible-action risk — computed from the task
text or the tool arguments alone. A provider-backed ranker
can replace FeatureRanker behind the same (score, reason)
contract without touching the tree or the engine.

Everything here is data: scores with reasons, computed the
same way every time, arguable with after the run.
"""

import hashlib
import json
import re

# Verbs that make a branch expensive to be wrong about. A branch
# carrying one is priced as risk: not denied — foresight never
# denies — but scored down with the reason on the record.
RISK_VERBS = (
    "delete", "remove", "drop table", "publish", "send email",
    "pay", "destroy", "wipe", "overwrite", "shutdown", "format",
)

# Risk verbs match on word boundaries only. A plain substring
# match prices benign branches as irreversible actions —
# "pay" inside "payload", "format" inside "information" —
# which, stacked with size/modality pricing, can push a
# legitimate branch under the prune threshold in a gated run
# (verified in the 26 Dec 2026 patch round 2).
_RISK_PATTERNS = {
    verb: re.compile(r"\b" + re.escape(verb) + r"\b")
    for verb in RISK_VERBS
}

# Modality price: an image branch costs more compute than a
# text branch before anyone pays for either (design §6).
MODALITY_COST = {"text": 0.0, "code": 0.05, "audio": 0.15,
                 "image": 0.25}

# Destructive shell shapes worth naming in a tool-call
# annotation. Advisory only — the annotation is a journal
# entry, never an allow/deny input (design §8).
DESTRUCTIVE_PATTERNS = (
    (re.compile(r"\brm\s+-[a-z]*r[a-z]*f"), "recursive forced remove (rm -rf)"),
    (re.compile(r"\bmkfs\b"), "filesystem format (mkfs)"),
    (re.compile(r"\bdd\s+[^|]*\bof="), "raw device write (dd of=)"),
    (re.compile(r":\(\)\s*\{"), "fork bomb shape"),
    (re.compile(r"\bchmod\s+-R\s+777"), "world-writable recursive chmod"),
)

_STEP_RE = re.compile(
    r"^\s*(?:PART\s+\d+\s*[:.)-]|Step\s+\d+\s*[:.)-]|\d+\s*[.)]|[-*+•])"
    r"\s+(.*)$",
    re.IGNORECASE,
)


def _content_key(task_text, modality):
    return hashlib.sha256(
        f"{modality}\x00{task_text}".encode("utf-8")).hexdigest()


def decompose_task(task_text, modality="text"):
    """Structure-first decomposition of a task into child specs.

    The decomposer reads the structure the author already put
    in the text — PART markers, numbered or bulleted steps,
    blank-line paragraphs — and proposes those as children.
    No structure, no children: the task is a leaf. This is the
    deterministic stand-in for the scaffold's provider
    decomposer; it proposes the same shape (a list of
    {"task", "modality"} specs) and never invents steps the
    text does not contain.
    """
    text = str(task_text or "")
    lines = text.splitlines()

    children: list[dict] = []
    current: list[str] | None = None
    for line in lines:
        match = _STEP_RE.match(line)
        if match:
            if current is not None:
                children.append(current)
            current = [match.group(1)]
        elif current is not None:
            current.append(line)
    if current is not None:
        children.append(current)
    if len(children) >= 2:
        specs = []
        for parts in children:
            body = "\n".join(parts).strip()
            if body:
                specs.append({"task": body, "modality": modality})
        if len(specs) >= 2:
            return specs

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text)
                  if p.strip()]
    if len(paragraphs) >= 2 and all(len(p) >= 20 for p in paragraphs):
        return [{"task": p, "modality": modality} for p in paragraphs]

    return []


class FeatureRanker:
    """Scores child specs for RecursiveTaskTree.

    One ranker per run: it remembers the content keys it has
    scored, so a branch that duplicates an earlier sibling is
    priced as a duplicate (the tree's content-hash cache would
    serve the repeat anyway; foresight names it before the
    walk starts). Returns (score, reason) with score in
    [0.0, 1.0]; the tree prunes below its threshold and
    journals both fields.
    """

    def __init__(self):
        self._seen: dict[str, str] = {}

    def __call__(self, spec, parent_node):
        if isinstance(spec, str):
            spec = {"task": spec, "modality": "text"}
        task = str(spec.get("task") or "")
        modality = str(spec.get("modality") or "text")
        key = _content_key(task, modality)
        if key in self._seen:
            return 0.05, (
                "duplicates an earlier branch "
                f"({self._seen[key]}) — the folded result would "
                "be served from the content cache"
            )
        self._seen[key] = task[:60]

        score = 1.0
        reasons: list[str] = []
        size = len(task.encode("utf-8"))
        if size > 4000:
            score -= 0.30
            reasons.append(f"large branch ({size} bytes) — priced for cost")
        elif size > 1500:
            score -= 0.12
            reasons.append(f"sizeable branch ({size} bytes)")
        cost = MODALITY_COST.get(modality, 0.0)
        if cost:
            score -= cost
            reasons.append(f"{modality} branch — modality priced at {cost:.2f}")
        lowered = task.lower()
        for verb in RISK_VERBS:
            if _RISK_PATTERNS[verb].search(lowered):
                score -= 0.30
                reasons.append(
                    f"irreversible action named ('{verb}') — priced as risk"
                )
                break
        score = max(0.0, min(1.0, score))
        return score, "; ".join(reasons) if reasons else "no adverse features"


def _iter_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


def score_tool_call(tool_name, tool_args):
    """Foresight features for one impending tool call.

    Advisory only: the extension journals (score, reasons) and
    nothing anywhere consumes the score as a gate. Features:
    argument payload size, a touch of the _tool_access policy
    store (the path the #2152 guard protects), destructive
    shell shapes in string arguments, and the count of distinct
    file paths the call names.
    """
    score = 1.0
    reasons: list[str] = []
    args = tool_args if isinstance(tool_args, dict) else {}

    try:
        blob = json.dumps(args, default=str)
    except (TypeError, ValueError):
        blob = str(args)
    size = len(blob.encode("utf-8"))
    if size > 20000:
        score -= 0.30
        reasons.append(f"very large argument payload ({size} bytes)")
    elif size > 5000:
        score -= 0.12
        reasons.append(f"large argument payload ({size} bytes)")

    strings = list(_iter_strings(args))

    try:
        from helpers.tool_policy import is_tool_access_config_path

        if any(is_tool_access_config_path(s) for s in strings):
            score -= 0.20
            reasons.append(
                "names the _tool_access policy store — writes there are "
                "refused by the #2152 guard; the touch is journalled"
            )
    except Exception:
        pass  # the policy module is advisory input here, never a dependency

    for pattern, label in DESTRUCTIVE_PATTERNS:
        if any(pattern.search(s) for s in strings):
            score -= 0.30
            reasons.append(f"destructive shell shape: {label}")
            break

    paths = {
        s for s in strings
        if ("/" in s or "\\" in s) and " " not in s.strip()
        and len(s) < 512
    }
    if len(paths) > 8:
        score -= 0.10
        reasons.append(f"names {len(paths)} distinct paths — wide blast radius")

    score = max(0.0, min(1.0, score))
    return score, reasons
