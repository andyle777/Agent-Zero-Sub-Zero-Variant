"""SZ-3 regression runner (standalone, not a pytest module).

Scores the frozen development slice and appends a dated
entry to regression_archive.md, with the scored
configuration recorded alongside the result (the archive —
not a champion configuration — is the record; synthesis
SZ-3). The sealed holdout slice is scored only with
--sealed, rarely, and reported separately: a divergence
between slices is suspected tuning-to-the-suite.

Usage (framework runtime, from the repository root):
    python -m plugins._subzero_hybrid.tests.run_regression
    python -m plugins._subzero_hybrid.tests.run_regression --sealed
"""

import argparse
import datetime
import os
import sys

sys.path.insert(0, os.getcwd())

from plugins._subzero_hybrid.helpers.hybrid import engine  # noqa: E402
from plugins._subzero_hybrid.tests import regression  # noqa: E402

_ARCHIVE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "regression_archive.md")


def _format_cells(result):
    lines = []
    for cell in sorted(result["cells"]):
        counts = result["cells"][cell]
        total = sum(counts.values())
        lines.append(
            f"  {cell}: {counts['full']} full / {counts['partial']} "
            f"partial / {counts['failed']} failed of {total} cases"
        )
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sealed", action="store_true",
                        help="also score the sealed holdout slice")
    args = parser.parse_args()

    config = engine.normalize_config({})
    stamp = datetime.date.today().isoformat()
    lines = [f"## {stamp} — regression run", ""]
    lines.append(
        "Scored configuration: plugin defaults as normalised "
        f"(mode={config['mode']}, prune_threshold="
        f"{config['prune_threshold']}, budgets={config['budgets']}, "
        f"journal_max_entries={config['journal_max_entries']})."
    )
    lines.append("")
    lines.append("Development slice:")
    dev = regression.score_dev()
    lines.extend(_format_cells(dev))
    failed = [d for d in dev["detail"] if d["grade"] == "failed"]
    if failed:
        lines.append(
            "  failed cases: " + ", ".join(d["id"] for d in failed))
    if args.sealed:
        sealed_count, total, fraction = regression.sealed_fraction()
        lines.append("")
        lines.append(
            f"Sealed holdout slice ({sealed_count} of {total} cases, "
            f"{fraction:.0%}):"
        )
        sealed = regression.score_sealed()
        lines.extend(_format_cells(sealed))
    lines.append("")
    entry = "\n".join(lines)

    print(entry)
    with open(_ARCHIVE, "a", encoding="utf-8") as fh:
        fh.write(entry + "\n")
    print(f"(appended to {os.path.basename(_ARCHIVE)})")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
