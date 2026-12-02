from src.cache import wake_worker
from src.database import pool
from src.errors import Problem
from src.models import audit, datasets, runs


def submit(data, actor_id, key):
    lineage = None
    if data.baseline_run_id is not None or data.holdout_lots:
        lineage = {
            "baseline_run_id": str(data.baseline_run_id) if data.baseline_run_id else None,
            "inherited_holdout_lots": data.holdout_lots,
            "compared_holdout_lots": data.holdout_lots,
        }
    with pool.connection() as conn:
        if datasets.retrieve(conn, data.dataset_id) is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        if data.baseline_run_id is not None and runs.retrieve(conn, data.baseline_run_id) is None:
            raise Problem(404, "baseline_run_missing", "The continuity baseline run was not found.")
        run, created = runs.enqueue(conn, data, actor_id, key, lineage=lineage)
        if run["dataset_id"] != data.dataset_id or run["parameters"] != data.parameters.model_dump():
            raise Problem(409, "request_key_conflict", "Use a different idempotency key for this run.")
        if created:
            audit.record(conn, actor_id, "run.queued", run["id"],
                         {"dataset_id": str(data.dataset_id),
                          "baseline_run_id": str(data.baseline_run_id) if data.baseline_run_id else None,
                          "holdout_lots": data.holdout_lots})
    if created:
        wake_worker()
    return run


def detail(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    return run


def list_runs(state, limit, offset):
    with pool.connection() as conn:
        return runs.latest(conn, state.value if state else None, limit, offset)
