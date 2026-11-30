"""Persistent run requests, evidence lookup, and per-run JPEG streaming."""

import asyncio
import os
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Response, WebSocket, WebSocketDisconnect
from pydantic import Field, StrictBool
from sqlalchemy import exists, func, select, union_all
from starlette.concurrency import run_in_threadpool

from safety_platform.api.common import Input, Page, Services, label_view, run_detail, run_view
from safety_platform.jobs.repository import TERMINAL_STATUSES
from safety_platform.sim.frames import frame_expired
from safety_platform.storage.models import (
    RequirementScenarioLink, RequirementVersion, RunJob, SafetyLabel, ScenarioVersion, SimulationRun,
    SafetyLabelInput,
)

router = APIRouter(tags=["runs"])
RunStatus = Literal["queued", "running", "completed", "failed", "stopped"]
Label = Literal["safe", "unsafe", "unknown"]
TtcFilter = Annotated[float, Query(ge=0, le=10)]


class NewRun(Input):
    scenario_version_id: UUID
    visualize: StrictBool = False


class ManualLabel(Input):
    run_id: UUID
    value: Literal["safe", "unsafe"]
    operator: Annotated[str, Field(min_length=1, max_length=100)]
    reason: Annotated[str, Field(min_length=1, max_length=16000)]


@router.post("/runs", status_code=202)
def create(data: NewRun, platform: Services):
    return run_view(platform.jobs.enqueue(data.scenario_version_id, data.visualize), None)


@router.get("/runs")
def search(platform: Services, page: Page, status: RunStatus | None = None,
           scenario_version_id: UUID | None = None, scenario_id: UUID | None = None,
           requirement_id: UUID | None = None, label: Label | None = None,
           min_ttc: TtcFilter | None = None, max_ttc: TtcFilter | None = None,
           collision: bool | None = None, out_of_road: bool | None = None):
    if min_ttc is not None and max_ttc is not None and min_ttc > max_ttc:
        raise ValueError("min_ttc must be less than or equal to max_ttc")

    # Older evidence already has a run ID and has no queue record.
    ids = union_all(select(RunJob.id), select(SimulationRun.id).where(
        ~exists().where(RunJob.id == SimulationRun.id)
    )).subquery()
    latest_revision = select(func.max(SafetyLabel.revision)).where(
        SafetyLabel.run_id == ids.c.id
    ).correlate(ids).scalar_subquery()
    query = (select(RunJob, SimulationRun, SafetyLabel)
             .select_from(ids)
             .outerjoin(RunJob, RunJob.id == ids.c.id)
             .outerjoin(SimulationRun, SimulationRun.id == ids.c.id)
             .outerjoin(SafetyLabel, (SafetyLabel.run_id == ids.c.id)
                        & (SafetyLabel.revision == latest_revision)))
    scene_version = func.coalesce(RunJob.scenario_version_id, SimulationRun.scenario_version_id)
    if status is not None:
        query = query.where(func.coalesce(RunJob.status, SimulationRun.status) == status)
    if scenario_version_id is not None:
        query = query.where(scene_version == scenario_version_id)
    if scenario_id is not None:
        query = query.join(ScenarioVersion, ScenarioVersion.id == scene_version).where(
            ScenarioVersion.scenario_id == scenario_id)
    if requirement_id is not None:
        linked = (select(1).select_from(RequirementScenarioLink)
                  .join(RequirementVersion).where(
                      RequirementScenarioLink.scenario_version_id == scene_version,
                      RequirementVersion.requirement_id == requirement_id))
        query = query.where(linked.exists())
    if label is not None:
        query = query.where(SafetyLabel.value == label)
    if min_ttc is not None:
        query = query.where(SimulationRun.min_ttc >= min_ttc)
    if max_ttc is not None:
        query = query.where(SimulationRun.min_ttc <= max_ttc)
    if collision is not None:
        query = query.where(SimulationRun.collision == collision)
    if out_of_road is not None:
        query = query.where(SimulationRun.out_of_road == out_of_road)
    query = query.order_by(func.coalesce(RunJob.created_at, SimulationRun.created_at).desc(),
                           ids.c.id).offset(page.offset).limit(page.limit)
    with platform.db.session() as session:
        return page.result([run_view(job, evidence, latest) for job, evidence, latest in session.execute(query)])


@router.get("/runs/{run_id}")
def get(run_id: UUID, platform: Services):
    return run_detail(platform, run_id)


@router.post("/runs/{run_id}/stop")
def stop(run_id: UUID, platform: Services):
    platform.jobs.stop(run_id)
    return run_detail(platform, run_id)


@router.get("/runs/{run_id}/trajectory")
def trajectory(run_id: UUID, platform: Services):
    return Response(platform.runs.read_verified_trajectory(run_id), media_type="application/json")


@router.post("/labels", status_code=201)
def label(data: ManualLabel, platform: Services):
    return label_view(platform.runs.set_safety_label(
        data.run_id, SafetyLabelInput(data.value, data.operator, data.reason)))


@router.get("/runs/{run_id}/labels")
def label_history(run_id: UUID, platform: Services):
    platform.runs.get(run_id)
    return [label_view(item) for item in platform.runs.label_history(run_id)]


def _latest_frame(path, previous):
    try:
        with path.open("rb") as frame:
            metadata = os.fstat(frame.fileno())
            stamp = (metadata.st_ino, metadata.st_mtime_ns)
            return (stamp, frame.read()) if stamp != previous else (previous, None)
    except FileNotFoundError:
        return None, None


@router.websocket("/runs/{identifier}/frames")
async def frames(websocket: WebSocket, identifier: str):
    try:
        run_id = UUID(identifier)
    except ValueError:
        await websocket.close(code=1008)
        return
    platform = websocket.app.state.platform
    job = await run_in_threadpool(platform.jobs.get, run_id)
    if job is None or not job.visualize:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    path = platform.frame_path(run_id)
    stamp = None
    try:
        while True:
            # Read status before opening the frame so the terminal poll sees
            # the last frame the worker published.
            job = await run_in_threadpool(platform.jobs.get, run_id)
            if job.error == "worker_interrupted" or frame_expired(job.finished_at):
                await websocket.close(code=1000)
                return
            stamp, frame = await run_in_threadpool(_latest_frame, path, stamp)
            if frame is not None:
                await websocket.send_bytes(frame)
            if job.status in TERMINAL_STATUSES:
                # Confirm that the last image sent on this connection is the retained terminal frame.
                await websocket.close(code=1000, reason="terminal_frame" if stamp is not None else "")
                return
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=0.10)
            except TimeoutError:
                continue
            if message["type"] == "websocket.disconnect":
                return
    except (WebSocketDisconnect, OSError):
        return
