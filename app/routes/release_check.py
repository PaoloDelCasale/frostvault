"""The version in use and the Release Check (#924, ADR-0060)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..api_models import ResponseModel, passthrough
from ..database import db
from ..services import release_check
from ..services.audit_events import audit_log
from .deps import _actor, current_user


router = APIRouter()


class ReleaseCheckUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_enabled: bool


class VersionStatus(ResponseModel):
    model_config = ConfigDict(extra="forbid")
    version: str | None = Field(description="The release in use; null for a build that is not a release.")
    state: Literal["unversioned", "off", "unknown", "current", "available"] = Field(description="Not a release, check off, newest release not read (lately), in use, or newer than the one in use.")
    check_enabled: bool
    available_version: str | None = Field(description="The newest release, only when it is newer than the one in use.")
    release_notes_url: str | None = Field(description="Notes of the available release, or of the one in use.")


@router.get("/api/version", response_model=passthrough(VersionStatus))
def version_status(_: dict[str, Any] = Depends(current_user)):
    with db() as connection:
        return release_check.view(release_check.load(connection))


@router.put("/api/version", response_model=passthrough(VersionStatus))
def update_release_check(action: ReleaseCheckUpdate, request: Request,
                         _: dict[str, Any] = Depends(current_user)):
    """Switch the Release Check; turned on, it asks at once when it is due."""
    with db() as connection:
        release_check.save(connection, enabled=action.check_enabled)
        audit_log("release_check_updated", connection=connection, actor=_actor(request),
                  enabled=action.check_enabled)
    release_check.run_due(db)
    with db() as connection:
        return release_check.view(release_check.load(connection))
