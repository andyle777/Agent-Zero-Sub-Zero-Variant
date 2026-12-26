"""SZ-3 frozen regression suite — health tests.

The suite itself lives in regression_cases.json (development
slice) and regression_cases_sealed.json (sealed holdout).
These tests guard the instrument, per the candidate's own
health metrics: every capability cell carries >=5 cases
before it may carry a claim; the sealed slice stays within
15-20% of the total; the development slice scores full
against current behaviour (a changed behaviour means a
versioned case edit, never a silent expectation drift);
and the sealed slice is never scored by the default run.
"""

from plugins._subzero_hybrid.tests import regression


def test_every_cell_carries_at_least_five_cases():
    cases = regression.load_cases(regression.DEV_CASES_PATH)
    cells: dict[str, int] = {}
    for case in cases:
        cells[case["cell"]] = cells.get(case["cell"], 0) + 1
    assert cells, "development slice is empty"
    for cell, count in cells.items():
        assert count >= 5, f"cell {cell} has {count} cases (< 5)"


def test_sealed_fraction_within_bounds():
    sealed, total, fraction = regression.sealed_fraction()
    assert sealed >= 1
    assert 0.15 <= fraction <= 0.20, (
        f"sealed slice is {sealed} of {total} ({fraction:.0%})")


def test_development_slice_scores_full():
    result = regression.score_dev()
    failures = [d for d in result["detail"] if d["grade"] != "full"]
    assert failures == [], f"non-full dev cases: {failures}"


def test_sealed_slice_not_scored_by_default_run():
    dev_ids = {
        case["id"]
        for case in regression.load_cases(regression.DEV_CASES_PATH)
    }
    sealed_ids = {
        case["id"]
        for case in regression.load_cases(regression.SEALED_CASES_PATH)
    }
    assert dev_ids.isdisjoint(sealed_ids)
    scored_ids = {d["id"] for d in regression.score_dev()["detail"]}
    assert scored_ids == dev_ids
