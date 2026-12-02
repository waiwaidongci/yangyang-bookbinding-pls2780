"""Authorization withdrawal workflow: stop issuance, purge restricted data, retrain.

The workflow implements the studio's withdrawal rule:

* Recording a supplier withdrawal immediately suspends every run whose model fit
  on or was accepted against the withdrawn whole lot (tracked in
  ``run_batch_usage``).
* The withdrawn lot's raw observations are removed from its datasets and its
  per-sample predictions are removed from every run report; the frozen release
  conclusion and aggregate acceptance errors remain readable as a handover
  receipt.
* A retrain copies the remaining authorized observations into a new batch and
  refits with the surviving original holdout lots fixed.  The worker attaches the
  per-lot continuity comparison against the original version; approval (and thus
  issuance) resumes only when the original gap gate and every per-lot
  gap/rebound comparison pass.
* When all original holdout lots are withdrawn no acceptance set remains and
  retraining is refused with ``holdout_exhausted`` (issuance stays stopped).
"""
import hashlib
import json
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from src.database import pool
from src.errors import Problem
from src.models import audit, authorizations as authz_model, datasets, reviews, runs
from src.schemas.authorizations import RetrainInput
from src.schemas.runs import RunInput
from src.domain.contract import Parameters


DEFAULT_WITHDRAWAL_REASON = "Supplier withdrew measurement authorization for this board lot."


def _checksum(rows):
    return hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _run_state_map(conn, run_ids):
    if not run_ids:
        return {}
    uuid_ids = [run_id if isinstance(run_id, UUID) else UUID(str(run_id)) for run_id in run_ids]
    rows = conn.execute(
        "SELECT id, state, dataset_id FROM runs WHERE id = ANY(%s)", (uuid_ids,),
    ).fetchall()
    return {row["id"]: row for row in rows}


def _affected_runs(conn, lot, usage_rows, purged_run_ids):
    run_ids = {row["run_id"] for row in usage_rows} | {UUID(str(run_id)) for run_id in purged_run_ids}
    states = _run_state_map(conn, run_ids)
    roles_by_run = {}
    for usage in usage_rows:
        roles_by_run.setdefault(usage["run_id"], []).append(usage["role"])
    result = []
    for run_id in sorted(run_ids, key=str):
        state_row = states.get(run_id)
        result.append({
            "run_id": str(run_id),
            "state": state_row["state"] if state_row else None,
            "dataset_id": str(state_row["dataset_id"]) if state_row else None,
            "used_lot_roles": sorted(set(roles_by_run.get(run_id, []))),
            "issuance": "suspended",
        })
    return result


def _withdrawal_payload(row, *, already_exists=False):
    return {
        "id": str(row["id"]),
        "supplier": row["supplier"],
        "lot": row["lot"],
        "reason": row["reason"],
        "withdrawn_by": str(row["withdrawn_by"]),
        "created_at": row["created_at"].isoformat() if hasattr(row["created_at"], "isoformat") else row["created_at"],
        "already_withdrawn": already_exists,
    }


def withdraw(data, actor_id):
    lot = data.lot
    reason = (data.reason or DEFAULT_WITHDRAWAL_REASON).strip() or DEFAULT_WITHDRAWAL_REASON
    with pool.connection() as conn:
        existing = authz_model.by_lot(conn, lot)
        if existing is not None:
            usage_rows = authz_model.usage_for_lot(conn, lot)
            affected = _affected_runs(conn, lot, usage_rows, [])
            return {
                "withdrawal": _withdrawal_payload(existing, already_exists=True),
                "status": "withdrawn",
                "purged": {"datasets": [], "reports": [], "raw_measurements_removed": 0,
                           "per_sample_predictions_removed": 0},
                "affected_runs": affected,
                "issuance": {"status": "suspended",
                             "blocked_run_ids": [item["run_id"] for item in affected]},
            }

        dataset_rows = conn.execute(
            """SELECT id, name, rows FROM datasets
               WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(rows) AS e
                             WHERE e->>'lot' = %s)""",
            (lot,),
        ).fetchall()
        usage_rows = authz_model.usage_for_lot(conn, lot)
        if not dataset_rows and not usage_rows:
            raise Problem(404, "lot_not_found",
                          f"No observations or model usage reference board lot {lot}.")

        supplier = data.supplier
        if not supplier:
            for dataset_row in dataset_rows:
                for row in dataset_row["rows"]:
                    if row.get("lot") == lot and row.get("supplier"):
                        supplier = row["supplier"]
                        break
                if supplier:
                    break
        if not supplier and usage_rows:
            supplier = next((u["supplier"] for u in usage_rows if u["supplier"]), None)

        withdrawal = authz_model.insert_withdrawal(
            conn, lot=lot, supplier=supplier, reason=reason[:600], actor_id=actor_id,
        )
        if withdrawal is None:  # pragma: no cover - raced with a concurrent withdrawal
            existing = authz_model.by_lot(conn, lot)
            return withdraw(data, actor_id)

        # 1) Remove the withdrawn lot's raw measurements from every observation batch.
        purged_datasets = []
        raw_removed = 0
        for dataset_row in dataset_rows:
            rows = dataset_row["rows"]
            kept = [row for row in rows if row.get("lot") != lot]
            removed = len(rows) - len(kept)
            raw_removed += removed
            conn.execute(
                "UPDATE datasets SET rows=%s, row_count=%s, checksum=%s WHERE id=%s",
                (Jsonb(kept), len(kept), _checksum(kept), dataset_row["id"]),
            )
            purged_datasets.append({
                "dataset_id": str(dataset_row["id"]), "name": dataset_row["name"],
                "removed_rows": removed, "remaining_rows": len(kept),
            })

        # 2) Remove the withdrawn lot's per-sample predictions from stored reports.
        #    Also backfill run_batch_usage for runs whose usage row was missing so
        #    the issuance gate can never lose track of a model that used the lot.
        purged_reports = []
        predictions_removed = 0
        succeeded = conn.execute(
            "SELECT id, report FROM runs WHERE state='succeeded' AND report IS NOT NULL",
        ).fetchall()
        for run_row in succeeded:
            report = run_row["report"]
            records = (report or {}).get("artifact", {}).get("records", [])
            removed_records = [record for record in records if record.get("lot") == lot]
            if not removed_records:
                continue
            kept_records = [record for record in records if record.get("lot") != lot]
            removed = len(removed_records)
            predictions_removed += removed
            report["artifact"]["records"] = kept_records
            conn.execute("UPDATE runs SET report=%s WHERE id=%s", (Jsonb(report), run_row["id"]))
            purged_reports.append(str(run_row["id"]))
            holdout_lots = set((report.get("diagnostics") or {}).get("holdout_lots") or [])
            lot_supplier = next((record.get("supplier") for record in removed_records if record.get("supplier")), supplier)
            authz_model.record_lot_usage(
                conn, run_row["id"], lot, lot_supplier,
                "holdout" if lot in holdout_lots else "fit", removed,
            )

        usage_rows = authz_model.usage_for_lot(conn, lot)
        affected = _affected_runs(conn, lot, usage_rows, purged_reports)
        audit.record(conn, actor_id, "authorization.withdrawn", withdrawal["id"], {
            "lot": lot, "supplier": supplier, "reason": reason,
            "affected_run_ids": [item["run_id"] for item in affected],
            "purged_datasets": purged_datasets,
            "purged_report_run_ids": purged_reports,
            "raw_measurements_removed": raw_removed,
            "per_sample_predictions_removed": predictions_removed,
        })
        return {
            "withdrawal": _withdrawal_payload(withdrawal),
            "status": "withdrawn",
            "purged": {
                "datasets": purged_datasets,
                "reports": purged_reports,
                "raw_measurements_removed": raw_removed,
                "per_sample_predictions_removed": predictions_removed,
            },
            "affected_runs": affected,
            "issuance": {"status": "suspended",
                         "blocked_run_ids": [item["run_id"] for item in affected]},
            "next_action": f"POST /api/runs/{affected[0]['run_id']}/retrain" if affected else None,
        }


def list_withdrawals(limit, offset):
    with pool.connection() as conn:
        return authz_model.latest(conn, limit, offset)


def lot_status(lot):
    with pool.connection() as conn:
        withdrawal = authz_model.by_lot(conn, lot)
        if withdrawal is None:
            return {"lot": lot, "status": "authorized", "withdrawal": None}
        usage = authz_model.usage_for_lot(conn, lot)
        return {
            "lot": lot,
            "status": "withdrawn",
            "withdrawal": _withdrawal_payload(withdrawal),
            "used_by_runs": [str(row["run_id"]) for row in usage],
        }


def overview():
    with pool.connection() as conn:
        withdrawals = authz_model.latest(conn, 100, 0)
        withdrawn = {row["lot"] for row in withdrawals}
        suspended = conn.execute(
            """SELECT DISTINCT u.run_id FROM run_batch_usage u
               JOIN lot_withdrawals w ON w.lot = u.lot""",
        ).fetchall()
        stopped_runs = []
        for row in conn.execute(
            "SELECT id, report FROM runs WHERE state='succeeded' AND report IS NOT NULL",
        ).fetchall():
            lot_metrics = row["report"].get("lot_metrics") or []
            holdouts = [item["lot"] for item in lot_metrics]
            if holdouts and all(lot in withdrawn for lot in holdouts):
                stopped_runs.append(str(row["id"]))
    return {
        "withdrawn_lots": sorted(withdrawn),
        "withdrawals": [_withdrawal_payload(row) for row in withdrawals],
        "suspended_run_ids": [str(row["run_id"]) for row in suspended],
        "holdout_exhausted_run_ids": stopped_runs,
        "issuance": "stopped" if stopped_runs and withdrawn else "issuing",
    }


def issuance_state_for_run(conn, run):
    """Derived issuance state of one run against the current authorization registry."""
    withdrawn = authz_model.withdrawn_lots(conn)
    usage = authz_model.usage_for_run(conn, run["id"])
    used_lots = list(dict.fromkeys(row["lot"] for row in usage))
    affected_lots = [lot for lot in used_lots if lot in withdrawn]
    report = run.get("report") or {}
    root_holdouts = [item["lot"] for item in report.get("lot_metrics", [])] \
        or report.get("diagnostics", {}).get("holdout_lots", [])
    remaining_holdouts = [lot for lot in root_holdouts if lot not in withdrawn]
    if affected_lots:
        status = "suspended"
    elif root_holdouts and not remaining_holdouts:
        status = "stopped"
    else:
        status = "issuable"
    return {
        "status": status,
        "affected_lots": affected_lots,
        "used_lots": used_lots,
        "original_holdout_lots": root_holdouts,
        "remaining_holdout_lots": remaining_holdouts,
        "withdrawn_lots": sorted(withdrawn),
    }


def ensure_issuable(conn, run):
    state = issuance_state_for_run(conn, run)
    if state["status"] == "issuable":
        return state
    if state["status"] == "stopped":
        raise Problem(
            409, "holdout_exhausted",
            f"Run {run['id']} has no authorized original holdout batches left; issuance is stopped.",
            extra={"issuance": state},
        )
    raise Problem(
        409, "authorization_withdrawn",
        f"Run {run['id']} used withdrawn board lot(s): {', '.join(state['affected_lots'])}. "
        "New handover issuance is stopped; the frozen conclusion and aggregate errors "
        "remain available at GET /api/runs/{run_id}/handover.",
        extra={"issuance": state},
    )


def handover_receipt(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
        state = issuance_state_for_run(conn, run)
    report = run.get("report")
    handoff = (report or {}).get("handoff")
    metrics = (report or {}).get("metrics")
    return {
        "run_id": str(run["id"]),
        "dataset_id": str(run["dataset_id"]),
        "dataset_sha256": (report or {}).get("dataset_sha256"),
        "state": run["state"],
        "issued": bool(review is not None and review["verdict"] == "approve"),
        "review": review,
        "release_conclusion": {
            "verdict": review["verdict"] if review else None,
            "reviewer": review["reviewer"] if review else None,
            "review_note": review["note"] if review else None,
            "reviewed_at": review["created_at"].isoformat() if review and hasattr(review["created_at"], "isoformat") else (review["created_at"] if review else None),
            "rule": handoff and {key: handoff[key] for key in ("metric", "operator", "threshold")},
            "observed_gap_mae_mm": handoff["observed"] if handoff else (metrics or {}).get("holdout_gap_mae_mm"),
            "eligible": handoff["eligible"] if handoff else None,
            "action": handoff["action"] if handoff else None,
        },
        "overall_acceptance_error": metrics,
        "per_lot_acceptance_error": (report or {}).get("lot_metrics"),
        "continuity": (report or {}).get("continuity"),
        "issuance": state,
        "readback_only": True,
    }


def _resolve_root_run(conn, run):
    """Follow lineage to the original version whose acceptance set is the baseline."""
    current = run
    seen = set()
    while True:
        lineage = current.get("lineage") or {}
        baseline_id = lineage.get("baseline_run_id")
        if not baseline_id or current["id"] in seen:
            return current
        seen.add(current["id"])
        ancestor = runs.retrieve(conn, baseline_id)
        if ancestor is None:
            return current
        current = ancestor


def retrain(run_id, actor_id, payload: RetrainInput | None = None):
    payload = payload or RetrainInput()
    with pool.connection() as conn:
        target = runs.retrieve(conn, run_id)
        if target is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if target["state"] != "succeeded" or not target.get("report"):
            raise Problem(409, "run_not_complete", "A completed successful run is required as the retrain baseline.")
        root = _resolve_root_run(conn, target)
        root_report = root["report"]
        root_lot_metrics = root_report.get("lot_metrics") or []
        root_holdouts = [item["lot"] for item in root_lot_metrics] \
            or root_report.get("diagnostics", {}).get("holdout_lots", [])
        withdrawn = authz_model.withdrawn_lots(conn)
        surviving = [lot for lot in root_holdouts if lot not in withdrawn]
        if not surviving:
            raise Problem(
                409, "holdout_exhausted",
                "All original holdout board lots have withdrawn authorization; "
                "there is no acceptance set left for a retrained version and issuance stays stopped.",
                extra={"root_run_id": str(root["id"]),
                       "original_holdout_lots": root_holdouts,
                       "withdrawn_lots": sorted(withdrawn),
                       "issuance": "stopped"},
            )

        source_dataset = datasets.retrieve(conn, target["dataset_id"])
        if source_dataset is None:
            raise Problem(404, "dataset_missing", "The baseline run's observation batch was not found.")
        source_rows = source_dataset["rows"]
        remaining_rows = [row for row in source_rows if row.get("lot") not in withdrawn]
        missing_holdouts = [lot for lot in surviving if not any(row.get("lot") == lot for row in remaining_rows)]
        if missing_holdouts:
            raise Problem(
                409, "holdout_data_missing",
                "Authorized original holdout lots are absent from the retained observations: " + ", ".join(missing_holdouts),
            )

        new_parameters = payload.effective_parameters()
        if new_parameters is None:
            target_parameters = Parameters.model_validate(target["parameters"])
            new_parameters = Parameters(components=target_parameters.components)

        base_name = source_dataset["name"]
        suffix = f"#retrain-{uuid4().hex[:10]}"
        max_base = 120 - len(suffix)
        new_name = (base_name[:max_base] + suffix) if len(base_name) + len(suffix) > 120 else base_name + suffix
        new_checksum = _checksum(remaining_rows)
        new_dataset, _created = datasets.insert(conn, new_name, new_checksum, remaining_rows, actor_id)

        lineage = {
            "kind": "authorization_retrain",
            "baseline_run_id": str(root["id"]),
            "root_run_id": str(root["id"]),
            "parent_run_id": str(target["id"]),
            "inherited_holdout_lots": surviving,
            "compared_holdout_lots": surviving,
            "withdrawn_lots": sorted(withdrawn),
            "reason": payload.reason or "Retrain after lot authorization withdrawal.",
        }
        run_input = RunInput(dataset_id=new_dataset["id"], parameters=new_parameters)
        request_key = f"retrain:{target['id']}:{uuid4().hex}"
        run, created = runs.enqueue(conn, run_input, actor_id, request_key, lineage=lineage)
        audit.record(conn, actor_id, "authorization.retrain_queued", run["id"], {
            "parent_run_id": str(target["id"]),
            "root_run_id": str(root["id"]),
            "new_dataset_id": str(new_dataset["id"]),
            "withdrawn_lots": sorted(withdrawn),
            "inherited_holdout_lots": surviving,
            "created": created,
        })
    from src.cache import wake_worker
    if created:
        wake_worker()
    return run
