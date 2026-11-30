"""Template metadata, immutable scene versions and portable native bundles."""

from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Path, Request, Response
from pydantic import Field
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from safety_platform.api.common import APIError, Input, Page, Services, fields, scenario_view
from safety_platform.api.scenario_archive import MAX_UPLOAD_BYTES, export_zip, import_spec
from safety_platform.domain.registry import sample_specs, validate_spec
from safety_platform.domain.spec import ScenarioSpec
from safety_platform.platform import Platform
from safety_platform.sim.builder import build_native
from safety_platform.storage.models import Scenario, ScenarioVersion

router = APIRouter(tags=["scenarios"])


class LinkInput(Input):
    requirement_version_id: UUID
    scenario_version_id: UUID


class SampleInput(Input):
    count: Annotated[int, Field(strict=True, ge=1, le=100)]
    seed: Annotated[int, Field(strict=True)]


def _store(platform: Platform, scenario_id: UUID, spec: ScenarioSpec) -> dict:
    with platform.new_bundle_directory(scenario_id) as directory:
        bundle = build_native(spec, directory, registry=platform.scenarios.registry)
        version = platform.scenarios.create_version(scenario_id, spec, bundle)
    return scenario_view(version)


def _version(platform: Platform, scenario_id: UUID, version_id: UUID) -> ScenarioVersion:
    with platform.db.session() as session:
        row = session.get(ScenarioVersion, version_id)
        if row is None or row.scenario_id != scenario_id:
            raise KeyError(version_id)
        return row


@router.get("/templates")
def templates(platform: Services, include_history: bool = False):
    return [
        {"template_id": item.template_id, "template_version": item.template_version,
         "json_schema": item.json_schema, "form_fields": item.form_fields}
        for item in platform.scenarios.registry.list(include_history=include_history)
    ]


@router.post("/templates/{template_id}/sample")
def sample(template_id: Annotated[str, Path(max_length=100)], data: SampleInput, platform: Services):
    return sample_specs(template_id, data.count, data.seed, registry=platform.scenarios.registry)


@router.post("/scenarios/links", status_code=201)
def link(data: LinkInput, platform: Services):
    row = platform.scenarios.link(data.requirement_version_id, data.scenario_version_id)
    return fields(row, "id requirement_version_id scenario_version_id status created_at")


@router.post("/scenarios/import", status_code=201)
async def import_scenario(request: Request, platform: Services, scenario_id: UUID | None = None):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/zip":
        raise APIError(415, "unsupported_media_type", "upload a scenario ZIP with Content-Type application/zip")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_UPLOAD_BYTES:
            raise APIError(413, "upload_too_large", "scenario ZIP exceeds the upload size limit")
        data.extend(chunk)
    return await run_in_threadpool(_import, platform, data, scenario_id)


def _import(platform: Platform, data: bytearray, scenario_id: UUID | None):
    if scenario_id is not None:
        _check_scene(platform, scenario_id)
    spec = import_spec(data, platform.scenarios.registry)
    return _store(platform, scenario_id or uuid4(), spec)


@router.post("/scenarios", status_code=201)
def create(data: dict[str, Any], platform: Services):
    spec = validate_spec(data, registry=platform.scenarios.registry)
    return _store(platform, uuid4(), spec)


@router.get("/scenarios")
def search(platform: Services, page: Page, template_id: str | None = None, requirement_id: UUID | None = None):
    rows = platform.scenarios.search(template_id=template_id, requirement_id=requirement_id,
                                     offset=page.offset, limit=page.limit)
    return page.result([scenario_view(row) for row in rows])


def _check_scene(platform: Platform, scenario_id: UUID) -> None:
    with platform.db.session() as session:
        if session.get(Scenario, scenario_id) is None:
            raise KeyError(scenario_id)


@router.get("/scenarios/{scenario_id}")
def get(scenario_id: UUID, platform: Services):
    with platform.db.session() as session:
        head = session.get(Scenario, scenario_id)
        if head is None:
            raise KeyError(scenario_id)
        row = session.scalar(select(ScenarioVersion).where(
            ScenarioVersion.scenario_id == scenario_id, ScenarioVersion.version == head.current_version))
        return scenario_view(row)


@router.post("/scenarios/{scenario_id}/versions", status_code=201)
def create_version(scenario_id: UUID, data: dict[str, Any], platform: Services):
    _check_scene(platform, scenario_id)
    return _store(platform, scenario_id, validate_spec(data, registry=platform.scenarios.registry))


@router.get("/scenarios/{scenario_id}/versions")
def versions(scenario_id: UUID, platform: Services, page: Page):
    _check_scene(platform, scenario_id)
    with platform.db.session() as session:
        rows = session.scalars(select(ScenarioVersion).where(
            ScenarioVersion.scenario_id == scenario_id).order_by(
            ScenarioVersion.version.desc()).offset(page.offset).limit(page.limit))
        return page.result([scenario_view(row) for row in rows])


@router.get("/scenarios/{scenario_id}/versions/{version_id}")
def version(scenario_id: UUID, version_id: UUID, platform: Services):
    return scenario_view(_version(platform, scenario_id, version_id))


@router.get("/scenarios/{scenario_id}/versions/{version_id}/export")
def export(scenario_id: UUID, version_id: UUID, platform: Services):
    _version(platform, scenario_id, version_id)
    with platform.scenarios.verified_bundle_snapshot(version_id, scratch_root=platform.snapshot_root) as snapshot:
        return Response(export_zip(snapshot), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="scenario-{version_id}.zip"'})
