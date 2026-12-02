"""FastAPI entry point for the local evidence platform."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from safety_platform.api.common import APIError, error_response
from safety_platform.api.routes import experiments, models, requirements, runs, scenarios, trace
from safety_platform.api.scenario_archive import InvalidArchive
from safety_platform.domain.registry import DEFAULT_REGISTRY, ScenarioRegistry, UnknownScenarioTypeError
from safety_platform.jobs.repository import VisualRunBusy
from safety_platform.platform import Platform
from safety_platform.sim.bundle import BundleIntegrityError
from safety_platform.sim.snapshot_store import reap_snapshots
from safety_platform.storage.repository import EvidenceIntegrityError

logger = logging.getLogger(__name__)


def create_app(var_dir: Path | None = None, *, registry: ScenarioRegistry = DEFAULT_REGISTRY) -> FastAPI:
    platform = Platform.open(var_dir, registry=registry)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        platform.initialize()
        reap_snapshots(platform.snapshot_root)
        try:
            yield
        finally:
            platform.db.engine.dispose()

    app = FastAPI(title="MetaDrive Safety Platform", lifespan=lifespan)
    app.state.platform = platform
    for router in (requirements.router, scenarios.router, runs.router, trace.router, models.router,
                   experiments.router):
        app.include_router(router, prefix="/api")

    @app.exception_handler(APIError)
    async def api_error(_, exc: APIError):
        return JSONResponse(error_response(exc.code, str(exc)), status_code=exc.status)

    @app.exception_handler(HTTPException)
    async def http_error(_, exc: HTTPException):
        return JSONResponse(error_response("http_error", str(exc.detail)), status_code=exc.status_code,
                            headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def validation_error(_, exc):
        details = [{"loc": error["loc"], "msg": error["msg"], "type": error["type"]} for error in exc.errors()]
        return JSONResponse(error_response("invalid_parameters", "request parameters failed validation", details),
                            status_code=422)

    @app.exception_handler(KeyError)
    async def missing(_, exc):
        return JSONResponse(error_response("not_found", "the requested record was not found"), status_code=404)

    @app.exception_handler(UnknownScenarioTypeError)
    async def unknown_type(_, exc):
        return JSONResponse(error_response("unknown_template", str(exc)), status_code=422)

    @app.exception_handler(InvalidArchive)
    async def invalid_archive(_, exc):
        return JSONResponse(error_response("invalid_bundle", str(exc)), status_code=422)

    @app.exception_handler(BundleIntegrityError)
    @app.exception_handler(EvidenceIntegrityError)
    async def integrity(_, exc):
        return JSONResponse(error_response("evidence_integrity", str(exc)), status_code=409)

    @app.exception_handler(VisualRunBusy)
    async def visual_busy(_, exc):
        return JSONResponse(error_response("visual_run_busy", str(exc)), status_code=409)

    @app.exception_handler(IntegrityError)
    async def conflict(_, exc):
        return JSONResponse(error_response("conflict", "the record conflicts with existing data"),
                            status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(_, exc):
        return JSONResponse(error_response("invalid_parameters", str(exc)), status_code=422)

    @app.exception_handler(Exception)
    async def unexpected(_, exc):
        logger.error("Unhandled API error", exc_info=exc)
        return JSONResponse(error_response("internal_error", "an internal error occurred"), status_code=500)

    return app
