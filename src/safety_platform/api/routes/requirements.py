"""Create, browse and revise versioned safety requirements."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from pydantic import Field
from sqlalchemy import select

from safety_platform.api.common import Input, Page, Services, fields
from safety_platform.storage.models import Requirement, RequirementCreate, RequirementUpdate, RequirementVersion

router = APIRouter(prefix="/requirements", tags=["requirements"])

Title = Annotated[str, Field(min_length=1, max_length=300)]
Category = Annotated[str, Field(min_length=1, max_length=100)]
Description = Annotated[str, Field(max_length=16000)]
Source = Annotated[str, Field(max_length=300)]


class RequirementRevision(Input):
    title: Title | None = None
    description: Description | None = None
    category: Category | None = None
    priority: Category | None = None
    source: Source | None = None


class NewRequirement(Input):
    code: Category
    title: Title
    description: Description = ""
    category: Category = "general"
    priority: Category = "medium"
    source: Source = ""


def requirement_view(head: Requirement, version: RequirementVersion) -> dict:
    return {**fields(version, "id requirement_id version title description category priority source created_at"),
            "code": head.code, "archived": head.archived}


def _view(platform, version: RequirementVersion) -> dict:
    with platform.db.session() as session:
        return requirement_view(session.get(Requirement, version.requirement_id), version)


@router.post("", status_code=201)
def create(data: NewRequirement, platform: Services):
    return _view(platform, platform.requirements.create(RequirementCreate(**data.model_dump())))


@router.get("")
def search(platform: Services, page: Page, category: str | None = None, priority: str | None = None,
           archived: bool = False, text: str | None = None):
    versions = platform.requirements.search(category=category, priority=priority, archived=archived,
                                            text=text, offset=page.offset, limit=page.limit)
    with platform.db.session() as session:
        heads = {row.id: row for row in session.scalars(select(Requirement).where(
            Requirement.id.in_([version.requirement_id for version in versions])))}
    return page.result([requirement_view(heads[version.requirement_id], version) for version in versions])


@router.get("/{requirement_id}")
def get(requirement_id: UUID, platform: Services):
    with platform.db.session() as session:
        head = session.get(Requirement, requirement_id)
        if head is None:
            raise KeyError(requirement_id)
        version = session.scalar(select(RequirementVersion).where(
            RequirementVersion.requirement_id == requirement_id,
            RequirementVersion.version == head.current_version))
        return requirement_view(head, version)


@router.get("/{requirement_id}/versions")
def versions(requirement_id: UUID, platform: Services, page: Page):
    with platform.db.session() as session:
        head = session.get(Requirement, requirement_id)
        if head is None:
            raise KeyError(requirement_id)
        records = session.scalars(select(RequirementVersion).where(
            RequirementVersion.requirement_id == requirement_id).order_by(
            RequirementVersion.version.desc()).offset(page.offset).limit(page.limit))
        return page.result([requirement_view(head, version) for version in records])


@router.patch("/{requirement_id}")
def revise(requirement_id: UUID, data: RequirementRevision, platform: Services):
    if not any(value is not None for value in data.model_dump().values()):
        raise ValueError("at least one requirement field must be supplied")
    return _view(platform, platform.requirements.revise(
        requirement_id, RequirementUpdate(**data.model_dump())))


@router.delete("/{requirement_id}", status_code=204)
def archive(requirement_id: UUID, platform: Services):
    platform.requirements.archive(requirement_id)
