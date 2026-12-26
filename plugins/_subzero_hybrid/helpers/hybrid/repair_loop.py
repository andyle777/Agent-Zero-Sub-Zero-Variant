"""The semi-autonomous repair cycle (26 Dec 2026).

Ported from Samus's scaffold prototype (~/workspace/samus/
scaffold/repair_loop.py) into the _subzero_hybrid plugin,
R&D pass 1 (26 Dec 2026). One deliberate difference: the
IrohRedux JS organ is opt-in here — diagnose() only traces
JavaScript when handed an existing IrohRedux CLI path
(Agent Zero deployments are not assumed to carry Samus's
engine), while Python diagnosis (ast + pyflakes when present)
always runs. The cycle engine itself is unchanged. Wiring
history: R&D pass 1 landed the engine unwired (rollout
stage 3); the synthesis pass (SZ-2) wired it —
engine.run_repair_if_triggered runs the cycle behind
repair_enabled (default off), offered every tool result by
the tool_execute_after extension and triggered only on
external failure signals (see the plugin README).

The loop the Sub-Zero campaign ran by hand — scan, diagnose,
patch, re-scan, test — turned into an engine:

    diagnose → patch → re-diagnose → decide: loop, or stop.

The loop is the engine; the PATCHER is a caller-supplied
callback. That split is deliberate: this module knows how to
tell whether code is broken and whether a fix changed
anything, and it knows nothing about how to write the fix.
Any patcher — a model, a script, a human with a function —
plugs into the same bounded, journalled cycle.

Perception is by tracing, not guessing (Andy's doctrine):
  - JavaScript targets are diagnosed by the real IrohRedux
    engine when one is configured: the file is executed/traced
    and scanned; engine error lines and scan findings are the
    defects. Exit codes are not trusted — the JSONL output is
    parsed, because the trace is the evidence.
  - Python targets are parsed with the ast module (syntax
    defects), plus pyflakes when it is importable (it is not
    installed in this VM today, so the ast path is what runs —
    the code takes pyflakes the day it appears, no edit needed).

Hard bounds, all of them structural:
  - max_iterations caps the patch rounds;
  - NO-PROGRESS detection: if a diagnose pass returns the same
    defect signature as the pass before the last patch, the
    cycle stops — a loop that cannot change its own findings
    is burning compute, not repairing;
  - every pass, patch action and decision is journalled;
  - the HUMAN GATE: this module writes nothing itself except
    through the caller's patcher, sends nothing, pushes
    nothing, and only ever works inside the target directory
    it was handed. Nothing leaves the machine from here.
"""

import ast
import json
import os
import subprocess

NODE = "node"
SKIP_DIRS = {".git", "node_modules", "__pycache__"}
FILE_TIMEOUT_SECONDS = 60


# ---------------------------------------------------------- diagnose
def diagnose_js(path, iroh_cli):
    """Defects in one JS file, per the IrohRedux trace/scan.
    An engine "error" line (syntax, reference, runtime) is one
    defect; each scan finding is one defect. A clean file —
    no error lines, no findings — returns []."""
    defects = []
    try:
        proc = subprocess.run(
            [NODE, iroh_cli, path, "--scan"],
            capture_output=True, text=True,
            timeout=FILE_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [{"file": path, "kind": "engine_unavailable",
                 "detail": f"{type(e).__name__}: {e}"}]
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            # The traced program's own stdout shares this
            # channel (a console.log of a number arrives as a
            # bare "1"). Only engine objects are evidence.
            continue
        if obj.get("type") == "error":
            defects.append({
                "file": path, "kind": "error",
                "detail": f"{obj.get('name')}: "
                          f"{obj.get('message')}"})
        elif obj.get("type") == "scan":
            for f in obj.get("findings") or []:
                defects.append({
                    "file": path,
                    "kind": f"finding:{f.get('code')}",
                    "detail": str(f.get("message") or "")})
    return defects


def diagnose_py(path):
    """Defects in one Python file: syntax errors via ast, and
    pyflakes findings when pyflakes is importable."""
    defects = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            source = fh.read()
    except OSError as e:
        return [{"file": path, "kind": "unreadable",
                 "detail": str(e)}]
    try:
        ast.parse(source, filename=path)
    except SyntaxError as e:
        defects.append({
            "file": path, "kind": "error",
            "detail": f"SyntaxError: {e.msg} "
                      f"(line {e.lineno})"})
        return defects  # pyflakes on unparseable code adds noise
    try:
        from pyflakes.api import check
        from pyflakes.reporter import Reporter
        import io
        out = io.StringIO()
        check(source, path, Reporter(out, out))
        for line in out.getvalue().splitlines():
            if line.strip():
                defects.append({"file": path, "kind": "finding",
                                "detail": line.strip()})
    except ImportError:
        pass  # ast-only is the standing fallback; see docstring
    return defects


def diagnose(target_dir, iroh_cli=None):
    """All defects under target_dir, sorted by file for a
    stable signature. Read-only: diagnosing never writes.
    Python files are always diagnosed; JavaScript files are
    diagnosed only when iroh_cli names an existing IrohRedux
    CLI — without the organ, JS files are skipped rather than
    reported clean on no evidence."""
    js_organ = bool(iroh_cli) and os.path.isfile(str(iroh_cli))
    defects = []
    for root, dirs, files in os.walk(target_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in sorted(files):
            path = os.path.join(root, name)
            if name.endswith((".js", ".mjs")):
                if js_organ:
                    defects.extend(diagnose_js(path, iroh_cli))
            elif name.endswith(".py"):
                defects.extend(diagnose_py(path))
    return defects


def defect_signature(defects):
    """The identity of a diagnose pass: the set of (file, kind,
    detail). No-progress means this set survives a patch round
    unchanged."""
    return frozenset(
        (d["file"], d["kind"], d["detail"]) for d in defects)


# ------------------------------------------------------------- cycle
def repair_cycle(target_dir, patcher, max_iterations=5,
                 iroh_cli=None):
    """Run the bounded repair cycle over target_dir.

    patcher(defects, target_dir, round_number) -> list of
    action descriptions (strings). It is the ONLY writer in
    the cycle; the loop itself never edits a file.

    Returns {"status", "patch_rounds", "diagnose_passes",
    "journal", "final_defects"} with status one of:
      "converged"     — a diagnose pass found nothing;
      "no_progress"   — a patch round left the defect
                        signature unchanged; stopped early;
      "max_iterations"— budget spent, defects remain;
      "patcher_error" — the patcher raised; stopped, journal
                        carries the error.
    """
    journal = []
    previous_signature = None
    patch_rounds = 0
    diagnose_passes = 0
    defects = []
    for round_number in range(1, max_iterations + 2):
        defects = diagnose(target_dir, iroh_cli=iroh_cli)
        diagnose_passes += 1
        signature = defect_signature(defects)
        entry = {"round": round_number, "defects": defects,
                 "defect_count": len(defects)}
        if not defects:
            entry["decision"] = "converged — no defects"
            journal.append(entry)
            return {"status": "converged",
                    "patch_rounds": patch_rounds,
                    "diagnose_passes": diagnose_passes,
                    "journal": journal, "final_defects": []}
        if signature == previous_signature:
            entry["decision"] = (
                "no progress — defect signature unchanged "
                "after the last patch round; stopping")
            journal.append(entry)
            return {"status": "no_progress",
                    "patch_rounds": patch_rounds,
                    "diagnose_passes": diagnose_passes,
                    "journal": journal, "final_defects": defects}
        if round_number > max_iterations:
            entry["decision"] = (
                f"max_iterations ({max_iterations}) spent — "
                "defects remain; stopping")
            journal.append(entry)
            return {"status": "max_iterations",
                    "patch_rounds": patch_rounds,
                    "diagnose_passes": diagnose_passes,
                    "journal": journal, "final_defects": defects}
        try:
            actions = patcher(defects, target_dir, round_number)
        except Exception as e:  # a broken patcher stops the loop
            entry["decision"] = (
                f"patcher raised {type(e).__name__}: {e}; "
                "stopping")
            journal.append(entry)
            return {"status": "patcher_error",
                    "patch_rounds": patch_rounds,
                    "diagnose_passes": diagnose_passes,
                    "journal": journal, "final_defects": defects}
        patch_rounds += 1
        entry["actions"] = list(actions or [])
        entry["decision"] = "patched — re-diagnosing"
        journal.append(entry)
        previous_signature = signature
    # Unreachable: the loop always returns by round
    # max_iterations + 1. Kept as a guard, not a path.
    return {"status": "max_iterations",
            "patch_rounds": patch_rounds,
            "diagnose_passes": diagnose_passes,
            "journal": journal, "final_defects": defects}
