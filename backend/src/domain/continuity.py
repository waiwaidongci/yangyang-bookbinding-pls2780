"""Withdrawal retrain continuity gate.

After a supplier withdraws one board lot's measurement authorization the model is
refit on the remaining fit lots while every still-authorized original holdout lot
stays in the acceptance set.  The new version may resume issuing only when it both
passes the original release threshold and, for *each* surviving original holdout
lot, neither binding-response mean absolute error is worse than the original run.
"""

# Reported MAEs are rounded to six decimals by the algorithm; allow rounding noise.
TOLERANCE = 1e-9

GAP_FIELD = "holdout_gap_mae_mm"
REBOUND_FIELD = "holdout_rebound_mae_deg"


def error_map(lot_metrics):
    """Index per-lot metric rows by lot name."""
    return {row["lot"]: row for row in (lot_metrics or [])}


def compare(baseline_lot_metrics, candidate_lot_metrics, holdout_lots=None):
    """Compare candidate per-lot MAEs against the frozen original version.

    ``holdout_lots`` is the ordered list of original holdout lots that remain
    authorized.  When omitted the candidate's own lot list is used.
    """
    baseline = error_map(baseline_lot_metrics)
    candidate = error_map(candidate_lot_metrics)
    lots = list(holdout_lots or [row["lot"] for row in (candidate_lot_metrics or [])])
    items = []
    all_within = bool(lots)
    for lot in lots:
        old = baseline.get(lot)
        new = candidate.get(lot)
        if old is None or new is None:
            items.append({
                "lot": lot,
                "supplier": (new or old or {}).get("supplier"),
                "coupons": (new or old or {}).get("coupons"),
                "baseline_gap_mae_mm": old[GAP_FIELD] if old else None,
                "candidate_gap_mae_mm": new[GAP_FIELD] if new else None,
                "gap_not_higher": False,
                "baseline_rebound_mae_deg": old[REBOUND_FIELD] if old else None,
                "candidate_rebound_mae_deg": new[REBOUND_FIELD] if new else None,
                "rebound_not_higher": False,
                "comparable": False,
            })
            all_within = False
            continue
        gap_ok = new[GAP_FIELD] <= old[GAP_FIELD] + TOLERANCE
        rebound_ok = new[REBOUND_FIELD] <= old[REBOUND_FIELD] + TOLERANCE
        items.append({
            "lot": lot,
            "supplier": new.get("supplier") or old.get("supplier"),
            "coupons": new.get("coupons", old.get("coupons")),
            "baseline_gap_mae_mm": old[GAP_FIELD],
            "candidate_gap_mae_mm": new[GAP_FIELD],
            "gap_delta_mm": round(new[GAP_FIELD] - old[GAP_FIELD], 6),
            "gap_not_higher": bool(gap_ok),
            "baseline_rebound_mae_deg": old[REBOUND_FIELD],
            "candidate_rebound_mae_deg": new[REBOUND_FIELD],
            "rebound_delta_deg": round(new[REBOUND_FIELD] - old[REBOUND_FIELD], 6),
            "rebound_not_higher": bool(rebound_ok),
            "comparable": True,
        })
        all_within = all_within and gap_ok and rebound_ok
    return {
        "rule": "each surviving original holdout lot: gap MAE and rebound MAE must be <= original",
        "metric_fields": [GAP_FIELD, REBOUND_FIELD],
        "tolerance": TOLERANCE,
        "holdout_lots": lots,
        "lots": items,
        "eligible": bool(lots) and all_within,
    }


def surviving_holdout_lots(root_lot_metrics, withdrawn_lots):
    """Preserve the original holdout order, dropping withdrawn lots."""
    withdrawn = set(withdrawn_lots or [])
    return [row["lot"] for row in (root_lot_metrics or []) if row["lot"] not in withdrawn]
