from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from packages.story_core.file_project_store import FileProjectStore
from packages.story_core.opening_build import execution, runtime
from packages.story_core.product_presentation import problem
from apps.api.services.ending_planning import ending_planning_jobs


class OutlinePlanGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["initial", "regenerate", "extend"] = "initial"
    guidance: str = Field(default="", max_length=1000)
    restart_from: Literal[
        "outline_foundation",
        "character_roster",
        "chapter_window",
    ] | None = None

    @field_validator("guidance", mode="before")
    @classmethod
    def trim_guidance(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class VolumeWorkflowGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    guidance: str = Field(default="", max_length=1000)

    @field_validator("guidance", mode="before")
    @classmethod
    def trim_guidance(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class EndingPlanningRequest(VolumeWorkflowGenerationRequest):
    outline: dict[str, Any] | None = None


def _raise_volume_workflow_write_error(
    exc: Exception,
    *,
    operation: str,
) -> None:
    if not isinstance(exc, ValueError):
        detail = re.sub(r"\s+", " ", str(exc)).strip()[:500]
        raise HTTPException(
            status_code=502,
            detail=(
                f"{operation}_generation_failed:{type(exc).__name__}:"
                f"{detail or 'no_detail'}"
            ),
        ) from exc
    detail = str(exc)
    if detail in {
        "outline_changed_during_volume_design",
        "project_generation_in_progress",
    }:
        raise HTTPException(status_code=409, detail=detail) from exc
    if "generation_failed" in detail or detail in {
        "runtime_unavailable",
        "invalid_next_volume_json",
    }:
        raise HTTPException(status_code=502, detail=detail) from exc
    raise HTTPException(status_code=422, detail=detail) from exc


def register_file_project_outline_routes(
    router: APIRouter,
    *,
    store_for: Callable[[str], FileProjectStore],
    planning_generator: Callable[[], Any],
    assert_mutation_allowed: Callable[[FileProjectStore], None] = lambda _: None,
) -> None:
    @router.get("/file-projects/{project_id}/outline/ending-audit")
    def get_ending_audit(project_id: str) -> dict[str, Any]:
        from packages.story_core.ending_audit import read_ending_audit
        return read_ending_audit(store_for(project_id))

    @router.put("/file-projects/{project_id}/outline/ending-audit")
    def update_ending_audit(project_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        from packages.story_core.ending_audit import save_ending_audit
        store = store_for(project_id)
        if not isinstance(payload.get("item"), dict) or not isinstance(payload.get("base_version"), str):
            raise HTTPException(status_code=422, detail="ending_audit_invalid_payload")
        try:
            return save_ending_audit(store, item=payload["item"], base_version=payload["base_version"],
                                     assert_allowed=lambda: assert_mutation_allowed(store))
        except ValueError as exc:
            raise HTTPException(status_code=409 if str(exc) == "ending_audit_changed" else 422, detail=str(exc)) from exc

    @router.get("/file-projects/{project_id}/outline/ending-plan")
    def get_ending_plan(project_id: str) -> dict[str, Any]:
        return {"job": ending_planning_jobs.current(store_for(project_id))}

    @router.post("/file-projects/{project_id}/outline/ending-plan")
    def start_ending_plan(project_id: str, payload: EndingPlanningRequest) -> dict[str, Any]:
        store = store_for(project_id)
        try:
            return ending_planning_jobs.start(
                store, planning_generator(), draft=payload.outline, guidance=payload.guidance,
                assert_mutation_allowed=lambda: assert_mutation_allowed(store),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/file-projects/{project_id}/outline")
    def get_file_project_outline(project_id: str) -> dict[str, Any]:
        try:
            return store_for(project_id).author_outline()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/file-projects/{project_id}/outline/volume-workflow")
    def get_file_project_volume_workflow(
        project_id: str,
        target_chapter: int,
    ) -> dict[str, Any]:
        try:
            store = store_for(project_id)
            workflow = store.volume_workflow_status(target_chapter)
            if runtime.enabled(store):
                try:
                    authority = execution.capture(store)
                except ValueError as exc:
                    workflow["opening"] = {"can_generate": False, "message": problem(exc)["message"]}
                else:
                    workflow["opening"] = {"can_generate": authority["chapter_number"] == target_chapter}
            elif target_chapter == 1 and workflow["status"] == "volume_missing" and (
                (store.opening_directions() or {}).get("selected_id")
            ):
                workflow["opening"] = {"can_generate": False, "message": "请先准备首卷规划。"}
            return workflow
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/file-projects/{project_id}/outline/volumes/next")
    def design_file_project_next_volume(
        project_id: str,
        payload: VolumeWorkflowGenerationRequest | None = None,
    ) -> dict[str, Any]:
        try:
            return store_for(project_id).design_next_volume(
                planning_generator(),
                guidance=payload.guidance if payload else "",
            )
        except Exception as exc:
            _raise_volume_workflow_write_error(exc, operation="next_volume")

    @router.post("/file-projects/{project_id}/outline/volumes/{volume_id}/detail")
    def generate_file_project_volume_detail(
        project_id: str,
        volume_id: str,
        payload: VolumeWorkflowGenerationRequest | None = None,
    ) -> dict[str, Any]:
        try:
            return store_for(project_id).generate_volume_detail(
                planning_generator(),
                volume_id=volume_id,
                guidance=payload.guidance if payload else "",
            )
        except Exception as exc:
            _raise_volume_workflow_write_error(exc, operation="volume_detail")

    @router.post("/file-projects/{project_id}/outline/chapter-window")
    def generate_file_project_chapter_window(
        project_id: str,
        payload: VolumeWorkflowGenerationRequest | None = None,
    ) -> dict[str, Any]:
        store = store_for(project_id)
        assert_mutation_allowed(store)
        try:
            return store.generate_chapter_window(
                planning_generator(), guidance=payload.guidance if payload else "",
            )
        except Exception as exc:
            _raise_volume_workflow_write_error(exc, operation="chapter_window")

    @router.get("/file-projects/{project_id}/outline/extension-readiness")
    def get_file_project_outline_extension_readiness(
        project_id: str,
    ) -> dict[str, Any]:
        try:
            return store_for(project_id).outline_extension_readiness()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/file-projects/{project_id}/outline/generate")
    def generate_file_project_outline_plan(
        project_id: str,
        payload: OutlinePlanGenerationRequest,
    ) -> dict[str, Any]:
        store = store_for(project_id)
        try:
            kwargs: dict[str, Any] = {
                "mode": payload.mode,
                "guidance": payload.guidance,
            }
            if payload.restart_from is not None:
                kwargs["restart_from"] = payload.restart_from
            return store.generate_outline_plan(planning_generator(), **kwargs)
        except ValueError as exc:
            detail = str(exc)
            if (
                detail == "outline_planning_generation_failed"
                and exc.__cause__ is not None
            ):
                cause = exc.__cause__
                cause_text = re.sub(r"\s+", " ", str(cause)).strip()[:500]
                detail = (
                    f"{detail}:{type(cause).__name__}:"
                    f"{cause_text or 'no_detail'}"
                )
            status_code = (
                502 if detail.startswith("outline_planning_generation_failed") else 422
            )
            raise HTTPException(status_code=status_code, detail=detail) from exc

    @router.get("/file-projects/{project_id}/outline/generation-checkpoints")
    def get_outline_generation_checkpoints(project_id: str) -> dict[str, Any]:
        return store_for(project_id).outline_generation_checkpoints()

    @router.put("/file-projects/{project_id}/outline")
    def update_file_project_outline(
        project_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return store_for(project_id).update_project_outline(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
