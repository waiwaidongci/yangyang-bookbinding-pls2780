import json
import logging

from src.database import pool
from src.domain import algorithm, continuity, decision
from src.domain.contract import Parameters
from src.models import audit, authorizations, datasets, runs


logger = logging.getLogger(__name__)


def process_one():
    with pool.connection() as conn:
        job = runs.claim(conn)
        if job is None:
            return False
        dataset = datasets.retrieve(conn, job["dataset_id"])
        lineage = job.get("lineage") or {}
        baseline_report = None
        baseline_id = lineage.get("baseline_run_id")
        if baseline_id:
            baseline_run = runs.retrieve(conn, baseline_id)
            if baseline_run is not None and baseline_run.get("report"):
                baseline_report = baseline_run["report"]
    result = None
    report = None
    failure = None
    try:
        parameters = Parameters.model_validate(job["parameters"])
        inherited_holdout = lineage.get("inherited_holdout_lots")
        result = algorithm.evaluate(dataset["rows"], parameters, holdout_lots=inherited_holdout)
        records = result["records"]
        if not records or any(set(record) != set(records[0]) for record in records):
            raise ValueError("Calculation returned inconsistent output rows.")
        report = {
            "dataset_sha256": dataset["checksum"],
            "observations": dataset["row_count"],
            "metrics": result["metrics"],
            "lot_metrics": result["lot_metrics"],
            "diagnostics": result["diagnostics"],
            "handoff": decision.handoff(result),
            "artifact": {"columns": list(records[0]), "records": records},
        }
        if baseline_report is not None:
            baseline_lot_metrics = (
                baseline_report.get("lot_metrics")
                or baseline_report.get("metrics", {}).get("lot_metrics")
                or []
            )
            comparison = continuity.compare(
                baseline_lot_metrics, result["lot_metrics"],
                holdout_lots=lineage.get("compared_holdout_lots") or inherited_holdout,
            )
            report["continuity"] = comparison
            report["handoff"]["continuity_eligible"] = comparison["eligible"]
            report["handoff"]["eligible"] = bool(
                report["handoff"]["eligible"] and comparison["eligible"]
            )
            report["handoff"]["recovery_action"] = (
                "resume_cover_board_issuance" if comparison["eligible"]
                else "keep_issuance_suspended_retain_authorized_holdouts"
            )
        json.dumps(report, allow_nan=False)
    except ValueError as error:
        failure = str(error)[:300]
        report = None
    except Exception:
        logger.exception("Run %s failed", job["id"])
        failure = "Calculation failed. Review the runtime log and submit a new run."
        report = None
    with pool.connection() as conn:
        saved = runs.finish(conn, job["id"], job["claim_token"], report, failure)
    if saved:
        if not failure and result is not None:
            try:
                with pool.connection() as conn:
                    authorizations.record_usage(conn, job["id"], result)
            except Exception:
                logger.exception("Failed to record batch usage for run %s", job["id"])
        with pool.connection() as conn:
            audit.record(conn, job["created_by"], "run.failed" if failure else "run.succeeded", job["id"], {"attempt": job["attempts"]})
    return True
