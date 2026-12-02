from contextlib import asynccontextmanager
import logging

from typing import Annotated

from fastapi import Depends, FastAPI, Query

from src.cache import client
from src.config import settings
from src.database import migrate, pool
from src.domain import contract, decision
from src.enums import Role
from src.errors import configure_errors
from src.middleware import limit_body, request_context
from src.models import audit
from src.routes import auth, authorizations, datasets, reviews, runs
from src.security import require


@asynccontextmanager
async def lifespan(_app):
    settings.validate()
    pool.open(wait=True)
    try:
        migrate()
        if settings.seed_demo:
            from scripts.seed_demo import seed
            try:
                seed()
            except Exception:
                logging.getLogger(__name__).exception("Demo seed failed")
        yield
    finally:
        client.close()
        pool.close()


app = FastAPI(title=contract.TITLE, description=contract.WORKFLOW, version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
configure_errors(app)
app.middleware("http")(limit_body)
app.middleware("http")(request_context)
for router in (auth.router, datasets.router, runs.router, reviews.router, authorizations.router):
    app.include_router(router, prefix="/api")


@app.get("/healthz", tags=["Operations"])
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@app.get("/api/workflow", tags=["Operations"])
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE, "handoff_route": "/api/runs/{run_id}/release/cover-board-coupons",
        "authorization": {
            "withdraw_route": "POST /api/authorizations/withdraw",
            "withdraw_aliases": ["POST /api/withdrawals", "POST /api/authorizations",
                                 "POST /api/lot-authorizations/withdraw", "POST /api/lots/{lot}/withdraw"],
            "list_route": "GET /api/authorizations",
            "status_route": "GET /api/authorizations/lots/{lot}",
            "overview_route": "GET /api/issuance/overview",
            "handover_readback_route": "GET /api/runs/{run_id}/handover",
            "retrain_route": "POST /api/runs/{run_id}/retrain",
            "stop_rule": "Any run that fit on or was accepted against a withdrawn lot stops issuance immediately; "
                         "already computed runs cannot be re-issued; the handover receipt keeps the original "
                         "conclusion and aggregate MAE while the withdrawn raw measurements and per-sample "
                         "predictions are purged.",
            "resume_rule": "Retrain on the remaining authorized fit lots with the surviving original holdout lots "
                           "fixed; the new version must meet holdout_gap_mae_mm <= 0.70 and each surviving holdout "
                           "lot's gap MAE and rebound MAE must be no higher than the original run.",
            "exhausted_rule": "When every original holdout lot is withdrawn, retrain is refused and issuance stays stopped.",
        },
    }


@app.get("/api/audit", tags=["Operations"])
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
