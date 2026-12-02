"""Deterministic domain tests for the lot-authorization withdrawal workflow.

These tests need no PostgreSQL or Redis: they exercise the PLS split/metrics,
the inherited-holdout continuity rule and the withdrawal request normalization
directly against the fixed synthetic fixture.
"""
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from src.domain import algorithm, continuity  # noqa: E402
from src.domain.contract import Parameters  # noqa: E402
from src.domain.fixture import sample_rows  # noqa: E402
from src.schemas.authorizations import WithdrawInput  # noqa: E402


@pytest.fixture(scope="module")
def rows():
    return sample_rows()


@pytest.fixture(scope="module")
def baseline(rows):
    return algorithm.evaluate(rows, Parameters())


def test_baseline_uses_three_whole_lot_holdouts(baseline):
    assert baseline["diagnostics"]["holdout_lots"] == [
        "board-lot-01", "board-lot-05", "board-lot-09",
    ]
    assert baseline["diagnostics"]["split_mode"] == "supplier_quartile"
    assert baseline["metrics"]["holdout_gap_mae_mm"] <= 0.70
    assert [m["lot"] for m in baseline["lot_metrics"]] == [
        "board-lot-01", "board-lot-05", "board-lot-09",
    ]
    assert all(m["coupons"] == 15 for m in baseline["lot_metrics"])


def test_inherited_holdout_keeps_surviving_original_lots(rows, baseline):
    revoked = {"board-lot-05"}
    kept = [row for row in rows if row["lot"] not in revoked]
    surviving = continuity.surviving_holdout_lots(baseline["lot_metrics"], revoked)
    assert surviving == ["board-lot-01", "board-lot-09"]

    retrained = algorithm.evaluate(kept, Parameters(), holdout_lots=surviving)
    assert retrained["diagnostics"]["split_mode"] == "inherited_original_holdout"
    assert retrained["diagnostics"]["holdout_lots"] == ["board-lot-01", "board-lot-09"]

    comparison = continuity.compare(baseline["lot_metrics"], retrained["lot_metrics"], surviving)
    # The fit set is unchanged when only a holdout lot is revoked, so the model
    # and the surviving per-lot errors are reproduced exactly.
    assert comparison["eligible"] is True
    for item in comparison["lots"]:
        assert item["gap_not_higher"] and item["rebound_not_higher"]
        assert item["candidate_gap_mae_mm"] == item["baseline_gap_mae_mm"]
        assert item["candidate_rebound_mae_deg"] == item["baseline_rebound_mae_deg"]


def test_revoking_fit_lot_can_break_continuity(rows, baseline):
    revoked = {"board-lot-02"}
    kept = [row for row in rows if row["lot"] not in revoked]
    surviving = continuity.surviving_holdout_lots(baseline["lot_metrics"], revoked)
    retrained = algorithm.evaluate(kept, Parameters(), holdout_lots=surviving)
    comparison = continuity.compare(baseline["lot_metrics"], retrained["lot_metrics"], surviving)
    assert comparison["eligible"] is False
    assert any(
        not (item["gap_not_higher"] and item["rebound_not_higher"])
        for item in comparison["lots"]
    )


def test_all_holdouts_withdrawn_leaves_empty_acceptance(rows, baseline):
    revoked = {"board-lot-01", "board-lot-05", "board-lot-09"}
    surviving = continuity.surviving_holdout_lots(baseline["lot_metrics"], revoked)
    assert surviving == []
    with pytest.raises(ValueError, match="(?i)at least one original holdout"):
        algorithm.evaluate(rows, Parameters(), holdout_lots=surviving)


def test_unknown_inherited_lot_rejected(rows):
    with pytest.raises(ValueError, match="missing from the observations"):
        algorithm.evaluate(rows, Parameters(), holdout_lots=["board-lot-99"])


def test_compare_requires_every_lot_and_both_metrics():
    baseline_metrics = [
        {"lot": "L1", "supplier": "S", "coupons": 6,
         "holdout_gap_mae_mm": 0.10, "holdout_rebound_mae_deg": 1.0},
        {"lot": "L2", "supplier": "S", "coupons": 6,
         "holdout_gap_mae_mm": 0.20, "holdout_rebound_mae_deg": 2.0},
    ]
    worse_gap = [
        {"lot": "L1", "supplier": "S", "coupons": 6,
         "holdout_gap_mae_mm": 0.11, "holdout_rebound_mae_deg": 0.9},
        {"lot": "L2", "supplier": "S", "coupons": 6,
         "holdout_gap_mae_mm": 0.19, "holdout_rebound_mae_deg": 1.9},
    ]
    result = continuity.compare(baseline_metrics, worse_gap, ["L1", "L2"])
    assert result["eligible"] is False
    l1 = next(item for item in result["lots"] if item["lot"] == "L1")
    assert l1["gap_not_higher"] is False and l1["rebound_not_higher"] is True
    l2 = next(item for item in result["lots"] if item["lot"] == "L2")
    assert l2["gap_not_higher"] is True and l2["rebound_not_higher"] is True


def test_withdraw_input_accepts_canonical_and_alias_fields():
    canonical = WithdrawInput(lot="board-lot-05", supplier="FIBER", reason="ok")
    assert canonical.lot == "board-lot-05" and canonical.supplier == "FIBER"

    alias = WithdrawInput(batch_lot="board-lot-07", supplier_name="LINEN", note="withdrawn")
    assert alias.lot == "board-lot-07" and alias.supplier == "LINEN" and alias.reason == "withdrawn"

    with pytest.raises(Exception):
        WithdrawInput(reason="no lot")
