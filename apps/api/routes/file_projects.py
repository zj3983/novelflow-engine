from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import inspect
import json
import logging
import os
import re
import shutil
from pathlib import Path
from threading import RLock, Lock
from typing import Annotated, Any, Callable, Literal, Mapping
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Path as ApiPath, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from packages.story_core.book_dissection import diagnose_project_chapter, dissect_reference_text
from packages.story_core.file_project_creation import FileProjectCreateSpec, create_file_project
from packages.story_core.generation_progress import generation_progress
from packages.story_core.file_project_store import FileProjectStore
from packages.story_core.cover_image_provider import CoverImageError, OpenAICoverImageProvider
from packages.story_core.cover_renderer import CoverRenderError, normalize_cover_title, render_cover
from packages.story_core.skill_packs import ProjectSkill, resolve_enabled_skill_ids, resolve_enabled_skill_module_ids
from packages.story_core.models import (
    AgentRuntimeState,
    AgentSettings,
    ForeshadowingState,
    ForeshadowingStatus,
    NovelProject,
)
from packages.story_core.model_gateway import RuntimeModelGateway
from packages.story_core.build_graph.contracts import (
    BuildDiagnostic,
    BuildGraphError,
    BuildRevisionConflict,
    BuildRunConflict,
    BuildTaskStateError,
)
from packages.story_core.persistence.project_locking import project_update_lock
from packages.story_core.opening_directions import LLMOpeningDirectionGenerator
from packages.story_core.outline_planning_generation import LLMOutlinePlanningGenerator
from packages.story_core.simplified_review import build_simplified_review, user_facing_generation_error
from packages.story_core.publishing_assets import (
    CoverPromptGenerator,
    FanqieSynopsis,
    SynopsisGenerator,
    build_publishing_context,
)
from packages.story_core.publication_platforms import PUBLICATION_PLATFORMS, READER_CHANNEL_NAMES
from packages.story_core.runtime_config import (
    ImageRuntimeConfigurationError,
    resolve_image_runtime,
    resolve_stage_runtime,
)
from packages.story_core.world_enrichment import WorldEnrichmentError, enrich_project_world
from packages.story_core.world_build.runner import WorldBuildGraphCancelled, WorldBuildGraphFailure
from packages.story_core.workflow_steps import merge_workflow_step, normalize_workflow_artifact, normalize_workflow_step
from apps.api.services.file_project_lifecycle import (
    FileProjectLifecycleError,
    activate_project,
    archive_project,
    delete_trashed_project,
    restore_project,
    trash_project,
)
from apps.api.services.continuous_generation import (
    ACTIVE_STATUSES as CONTINUOUS_ACTIVE_STATUSES,
    SAFE_RECOVERY_PHASES,
    ContinuousGenerationJobStore,
    ContinuousGenerationRunner,
)
from apps.api.routes.file_project_candidates import register_file_project_candidate_routes
from apps.api.routes.file_project_outline import register_file_project_outline_routes


router = APIRouter()
opening_direction_generator = LLMOpeningDirectionGenerator()
outline_planning_generator = LLMOutlinePlanningGenerator()
synopsis_generator = SynopsisGenerator()
cover_prompt_generator = CoverPromptGenerator()
# Kept as an explicit alias/seam for route tests and compatible image providers.
OpenAICompatibleCoverImageProvider = OpenAICoverImageProvider
cover_image_provider = OpenAICompatibleCoverImageProvider()
shuangwen_model_gateway = RuntimeModelGateway()
FILE_ID_PREFIX = "file:"
FILE_GENERATION_JOB_STALE_SECONDS = 15 * 60
FILE_GENERATION_JOB_STEP_LIMIT = 200
_file_generation_executor = ThreadPoolExecutor(max_workers=1)
_chapter_window_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="chapter-window")
_file_generation_jobs: dict[str, dict[str, object]] = {}
_active_file_generation_jobs: dict[str, str] = {}
_file_generation_jobs_lock = Lock()
_file_generation_session = uuid4().hex
_world_build_executor = ThreadPoolExecutor(max_workers=1)
_world_build_jobs: dict[str, dict[str, object]] = {}
_active_world_build_jobs: dict[str, str] = {}
_world_build_jobs_lock = RLock()
_build_orchestration_executor = ThreadPoolExecutor(max_workers=1)
_build_orchestration_jobs: dict[str, dict[str, object]] = {}
_active_build_orchestration_jobs: dict[str, str] = {}
_continuous_generation_executor = ThreadPoolExecutor(max_workers=1)
_active_continuous_generation_jobs: dict[str, str] = {}
# Plan rule: "Add a dedicated single-worker executor" for the
# continuation bootstrap. Body generation and bootstrap share
# a single worker to keep the disk state coherent.
_continuation_bootstrap_executor = ThreadPoolExecutor(max_workers=1)
_continuation_bootstrap_checkpoints: dict[str, dict[str, object]] = {}
_continuation_bootstrap_lock = Lock()


class FileProjectRegenerateRequest(BaseModel):
    chapter_number: int
    variant: str | None = None
    guidance: str | None = None


class FileProjectGenerateNextRequest(BaseModel):
    chapter_direction_id: str | None = None


class OpeningDirectionGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    guidance: str = Field(default="", max_length=1000)

    @field_validator("guidance", mode="before")
    @classmethod
    def trim_guidance(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class FileProjectGenerationJobRequest(BaseModel):
    candidate_only: bool = False
    require_accepted_plan: bool = False
    chapter_number: int | None = None
    operation: Literal["polish", "expand", "review_repair", "context_review"] | None = None
    source_candidate_id: str | None = None
    variant: str | None = None
    guidance: str | None = None
    chapter_direction_id: str | None = None


class FileProjectContinuousGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    count: Literal[2, 5, 10, 20] = 5


class FileProjectUpdateRequest(BaseModel):
    title: str | None = None
    game_title: str | None = None
    seed_outline: str | None = None
    world_summary: str | None = None
    current_focus: str | None = None
    author_constraints: list[str] | None = None
    world_blueprint: dict[str, Any] | None = None
    character_profiles: list[dict[str, Any]] | None = None
    relationship_graph: list[dict[str, Any]] | None = None
    enabled_skill_ids: list[str] | None = None
    enabled_skill_module_ids: list[str] | None = None
    project_skills: list[ProjectSkill] | None = None
    status: str | None = None
    pipeline_stage: str | None = None


class BuildWorkbenchValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    payload: dict[str, Any]


class BuildWorkbenchArtifactCommitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=1)
    payload: dict[str, Any]


class BuildWorkbenchRepairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=1)


class BuildWorkbenchPreflightRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=1)
    operation: Literal["rerun", "repair"]


class BuildWorkbenchRerunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    expected_revision: int = Field(ge=1)


class BuildWorkbenchOrchestrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["continue", "rebuild_stale", "next"]


class BuildWorkbenchOpeningRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_graph_revision: int | None = Field(default=None, ge=0)


class BookDissectionReferenceRequest(BaseModel):
    text: str
    genre: str = ""
    focus: str = ""


class BookDissectionChapterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter_number: int | None = None
    body: str | None = Field(default=None, max_length=200_000)


class PromptTemplateUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1)
    expected_version: str | None = Field(default=None, min_length=1, max_length=80)


class PublishingGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    guidance: str = Field(default="", max_length=1000)
    expected_synopsis_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expected_cover_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expected_cover_title: str | None = Field(default=None, max_length=160)

    @field_validator("guidance", mode="before")
    @classmethod
    def trim_guidance(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class SynopsisUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    tags: list[Annotated[str, Field(strict=True, min_length=1, max_length=32)]] = Field(min_length=4, max_length=8)
    body: str = Field(min_length=1, max_length=2000)
    expected_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, value: Any) -> Any:
        if not isinstance(value, list) or any(not isinstance(tag, str) for tag in value):
            raise ValueError("tags_must_be_list_of_strings")
        normalized: list[str] = []
        seen: set[str] = set()
        for tag in value:
            clean = tag.strip()
            if not clean or clean in seen:
                continue
            normalized.append(clean)
            seen.add(clean)
        if not 4 <= len(normalized) <= 8:
            raise ValueError("tags_must_contain_4_to_8_unique_values")
        return normalized

    @field_validator("body", mode="before")
    @classmethod
    def trim_body(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class CoverPromptUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    prompt: str = Field(min_length=1, max_length=2000)

    @field_validator("prompt", mode="before")
    @classmethod
    def trim_prompt(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class ForeshadowingLedgerItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    text: str
    first_chapter: int = Field(ge=0)
    last_touched_chapter: int | None = Field(default=None, ge=0)
    status: ForeshadowingStatus = "open"
    payoff_plan: str = ""
    resolved_chapter: int | None = Field(default=None, ge=0)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("foreshadowing_text_required")
        return normalized

    @model_validator(mode="after")
    def validate_resolution(self) -> "ForeshadowingLedgerItemRequest":
        last_touched_chapter = (
            self.last_touched_chapter
            if self.last_touched_chapter is not None
            else self.first_chapter
        )
        if last_touched_chapter < self.first_chapter:
            raise ValueError("last_touched_chapter_before_first_chapter")
        if (
            self.resolved_chapter is not None
            and self.resolved_chapter < last_touched_chapter
        ):
            raise ValueError("resolved_chapter_before_last_touched_chapter")
        if self.status == "resolved":
            if self.resolved_chapter is None:
                raise ValueError("resolved_chapter_required")
        elif self.status in {"open", "reinforced"} and self.resolved_chapter is not None:
            raise ValueError("unresolved_status_has_resolved_chapter")
        return self

    def to_domain(self) -> ForeshadowingState:
        payload = self.model_dump()
        if payload["last_touched_chapter"] is None:
            payload["last_touched_chapter"] = self.first_chapter
        return ForeshadowingState.model_validate(payload)


class ForeshadowingLedgerUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ForeshadowingLedgerItemRequest]
    base_version: str | None = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _export_root() -> Path:
    configured = os.getenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR")
    if configured:
        return Path(configured).resolve()
    return (Path.cwd() / "data" / "exported-projects").resolve()


def _strip_file_prefix(value: str) -> str:
    return value[len(FILE_ID_PREFIX) :] if value.startswith(FILE_ID_PREFIX) else value


def _file_id(value: str) -> str:
    return value if value.startswith(FILE_ID_PREFIX) else f"{FILE_ID_PREFIX}{value}"


def _public_project_id(store: FileProjectStore) -> str:
    return _file_id(store.root.name)


def _file_generation_job_log_dir(store: FileProjectStore) -> Path:
    return store.story_system_dir / "generation-jobs"


def _world_build_job_log_dir(store: FileProjectStore) -> Path:
    return store.story_system_dir / "world-build-jobs"


def _persist_world_build_job(job: dict[str, object]) -> None:
    project_root = str(job.get("_project_root", "")).strip()
    job_id = str(job.get("job_id", "")).strip()
    if not project_root or not job_id:
        return
    log_dir = Path(project_root) / ".story-system" / "world-build-jobs"
    log_dir.mkdir(parents=True, exist_ok=True)
    payload = {key: value for key, value in job.items() if not str(key).startswith("_")}
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    for target in (log_dir / f"{job_id}.json", log_dir / "latest.json"):
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        temporary.write_text(serialized, encoding="utf-8")
        temporary.replace(target)


def _load_world_build_job(store: FileProjectStore, job_id: str | None = None) -> dict[str, object] | None:
    filename = f"{job_id}.json" if job_id else "latest.json"
    path = _world_build_job_log_dir(store) / filename
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not str(payload.get("job_id", "")).strip():
        return None
    payload["_project_root"] = str(store.root)
    return _reconcile_world_build_job(store, payload)


def _build_orchestration_job_response(job: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in job.items() if not str(key).startswith("_")}


def _persist_build_orchestration_job(job: dict[str, object]) -> None:
    root = str(job.get("_project_root") or "")
    job_id = str(job.get("job_id") or "")
    if not root or not job_id:
        return
    log_dir = Path(root) / ".story-system" / "build-orchestration-jobs"
    log_dir.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(_build_orchestration_job_response(job), ensure_ascii=False, indent=2)
    for target in (log_dir / f"{job_id}.json", log_dir / "latest.json"):
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        temporary.write_text(serialized, encoding="utf-8")
        temporary.replace(target)


def _load_build_orchestration_job(store: FileProjectStore, job_id: str | None = None) -> dict[str, object] | None:
    filename = f"{job_id}.json" if job_id else "latest.json"
    path = store.root / ".story-system" / "build-orchestration-jobs" / filename
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not str(payload.get("job_id") or ""):
        return None
    if payload.get("status") in {"queued", "running"}:
        return {**payload, "status": "interrupted", "error_code": "build_orchestration_interrupted"}
    return payload


def _has_active_build_orchestration_job(project_id: str) -> bool:
    normalized = _strip_file_prefix(project_id)
    with _world_build_jobs_lock:
        job_id = _active_build_orchestration_jobs.get(normalized)
        job = _build_orchestration_jobs.get(job_id or "")
        if job is None or job.get("status") not in {"queued", "running"}:
            _active_build_orchestration_jobs.pop(normalized, None)
            return False
        return True


def _update_build_orchestration_job(job_id: str, **updates: object) -> None:
    with _world_build_jobs_lock:
        job = _build_orchestration_jobs.get(job_id)
        if job is None or job.get("status") in {"completed", "failed", "conflicted", "interrupted"}:
            return
        job.update(updates)
        job["updated_at"] = _now_iso()
        _persist_build_orchestration_job(job)


def _next_build_orchestration_task(graph, state, mode: str) -> str | None:
    allowed = {"stale"} if mode == "rebuild_stale" else {"ready", "stale", "validation_failed"}
    for task_id in graph.definition.ordered_task_ids:
        task = state.tasks[task_id]
        if task.status not in allowed:
            continue
        if all(state.tasks[dependency].status == "completed" for dependency in graph.spec(task_id).task.dependencies):
            return task_id
    return None


def _project_world_revision(store: FileProjectStore) -> str:
    """Hash the project's world-bearing state for change detection.

    The store has no built-in monotonic revision, so derive one from the
    fields the world-build job is allowed to overwrite.  An author who
    manually edits the project between job start and final persistence
    gets a different hash and the job is marked conflicted.
    """

    from packages.story_core.opening_build.runtime import enabled, settings, source_revision
    if enabled(store):
        if settings(store).get("execution"):
            from packages.story_core.opening_build.execution import source_fingerprint
            return source_fingerprint(store)
        return source_revision(store)
    if hasattr(store, "world_revision"):
        return str(store.world_revision())
    project = store.project() if hasattr(store, "project") else {}
    if not isinstance(project, dict):
        return ""
    payload = {
        "project_id": str(project.get("project_id", "")).strip(),
        "title": str(project.get("title", "")).strip(),
        "world_summary": str(project.get("world_summary", "")).strip(),
        "current_focus": str(project.get("current_focus", "")).strip(),
        "world_blueprint": project.get("world_blueprint") or {},
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return sha256(serialized.encode("utf-8")).hexdigest()


_WORLD_BUILD_ERROR_USER_MESSAGES: dict[str, str] = {
    "world_build_provider_error": "模型服务暂不可用，请稍后重试。",
    "world_build_validation_error": "本次结果未能通过校验，请重试。",
    "world_build_module_incomplete": "模型返回的设定不完整，请重试。",
    "world_build_unknown": "世界观补全失败，请稍后重试。",
    "world_build_conflict": "世界观已被手动修改，请重新开始补全。",
}


def _world_build_error_code(exc: BaseException) -> str:
    declared_code = str(getattr(exc, "code", "") or "")
    if declared_code == "world_build_conflict":
        return "world_build_conflict"
    if declared_code == "world_build_graph_failed":
        diagnostics = getattr(exc, "diagnostics", ())
        if any(str(getattr(item, "code", "")).startswith("model.") for item in diagnostics):
            return "world_build_provider_error"
        return "world_build_validation_error"
    message = str(exc or "")
    lowered = message.lower()
    if "world_build_module_incomplete" in message:
        return "world_build_module_incomplete"
    if "world_build_module_validation_failed" in message:
        return "world_build_validation_error"
    if any(
        marker in lowered
        for marker in (
            "http",
            "https://",
            "://",
            "api key",
            "api_key",
            "unauthorized",
            "timeout",
            "rate limit",
            "rate_limit",
        )
    ):
        return "world_build_provider_error"
    return "world_build_unknown"


def _world_build_user_message(code: str) -> str:
    return _WORLD_BUILD_ERROR_USER_MESSAGES.get(
        code, _WORLD_BUILD_ERROR_USER_MESSAGES["world_build_unknown"]
    )


def _sanitize_world_build_error_detail(exc: BaseException) -> str:
    """Return the user-facing message only — never the raw code.

    The machine-readable code lives in its own ``error_code`` field on the
    job record so the browser can render plain Chinese without leaking the
    internal ``world_build_*`` taxonomy.
    """
    code = _world_build_error_code(exc)
    return _world_build_user_message(code)


def _reconcile_world_build_job(
    store: FileProjectStore, job: dict[str, object] | None
) -> dict[str, object] | None:
    """Mark a persisted job that is still queued/running after a restart.

    The in-memory executor and active-job map are process-local.  If the
    server restarts, a job that was running becomes a stuck record on disk.
    This helper turns it into ``interrupted`` so the UI can ask the author
    to retry instead of showing infinite progress.
    """

    if job is None:
        return None
    if str(job.get("status")) not in {"queued", "running"}:
        return job
    recovered = {
        **job,
        "status": "interrupted",
        "progress": "服务已重启，请重新开始补全",
        "active_module_status": "interrupted",
        "updated_at": _now_iso(),
    }
    project_root = str(recovered.get("_project_root") or store.root)
    with _world_build_jobs_lock:
        _active_world_build_jobs.pop(_strip_file_prefix(str(recovered.get("project_id", ""))), None)
        _world_build_jobs.pop(str(recovered.get("job_id", "")).strip(), None)
    _persist_world_build_job({**recovered, "_project_root": project_root})
    return recovered


def _has_active_world_build_job(project_id: str) -> bool:
    """Return True iff a world-build job is queued/running for this project.

    Both ``/world-build-jobs`` and the legacy ``/enrich-world`` entry
    point enqueue through :func:`_start_world_build_job`, so a single
    in-memory map of ``project_id -> job_id`` is the only place a
    concurrent writer can be tracked.  (An earlier version of this
    function also checked a separate legacy slot; the two ``check then
    set`` operations were guarded by different locks, which left a tiny
    window where both writers could pass the check and clobber the
    world_blueprint.  Collapsing the two paths into one job entry
    removes that window entirely.)
    """
    normalized = _strip_file_prefix(project_id)
    with _world_build_jobs_lock:
        job_id = _active_world_build_jobs.get(normalized)
        if not job_id:
            return False
        job = _world_build_jobs.get(job_id)
        if job is None:
            _active_world_build_jobs.pop(normalized, None)
            return False
        return str(job.get("status")) in {"queued", "running"}


def _check_world_build_conflict(
    store: FileProjectStore, job_id: str
) -> bool:
    """Mark the job conflicted when the project's world data has changed.

    The author may hand-edit ``world_blueprint`` between job start and
    final persistence.  When that happens the job must not silently
    overwrite the author's edits; the completed artifacts are preserved
    in the job record but ``world_blueprint`` is left untouched.
    """

    with _world_build_jobs_lock:
        job = _world_build_jobs.get(job_id)
    if job is None:
        return False
    stored_revision = str(job.get("project_revision") or "")
    if not stored_revision:
        return False
    current_revision = _project_world_revision(store)
    if stored_revision == current_revision:
        return False
    _update_world_build_job(
        job_id,
        status="conflicted",
        progress="世界观已被手动修改，请重新开始补全",
        active_module_status="conflicted",
        error_code="world_build_conflict",
        error="世界观已被手动修改，请重新开始补全。",
        project_revision=current_revision,
    )
    return True


def _world_build_job_response(job: dict[str, object]) -> dict[str, object]:
    return {
        key: value
        for key, value in job.items()
        if not str(key).startswith("_")
    }


_WORLD_BUILD_TERMINAL_STATUSES = frozenset(
    {"conflicted", "completed", "failed", "interrupted"}
)


def _is_world_build_job_terminal(job_id: str | None) -> bool:
    """Return True when the tracked job has reached a terminal state.

    Once a world-build job is in ``conflicted`` / ``completed`` / ``failed``
    / ``interrupted`` the background loop, the partial-write callback, and
    the final-write path must all stop touching the world blueprint.  The
    job status is the single source of truth — even if the running model
    loop is still firing progress events for an old module, the operator
    has already accepted (or rejected) the result, and the author may have
    hand-edited the world since the conflict was detected.
    """
    if not job_id:
        return False
    with _world_build_jobs_lock:
        job = _world_build_jobs.get(job_id)
        if job is None:
            return False
        return str(job.get("status") or "") in _WORLD_BUILD_TERMINAL_STATUSES


def _update_world_build_job(job_id: str, **updates: object) -> None:
    """Apply a partial update to a world-build job in a single critical section.

    Once the job reaches a terminal status (``conflicted``, ``completed``,
    ``failed``, ``interrupted``) the ``status`` field is locked: subsequent
    progress callbacks must not silently regress it back to ``running``,
    which would let the next module's full write clobber a hand edit the
    author made between modules.  Progress / module-metadata fields may
    still be updated so the UI can keep reflecting what the model is
    producing up to the moment the conflict was detected.
    """
    with _world_build_jobs_lock:
        job = _world_build_jobs.get(job_id)
        if job is None:
            return
        current_status = str(job.get("status") or "")
        if (
            current_status in _WORLD_BUILD_TERMINAL_STATUSES
            and "status" in updates
            and updates["status"] != current_status
        ):
            updates = {k: v for k, v in updates.items() if k != "status"}
        if not updates:
            job["updated_at"] = _now_iso()
            _persist_world_build_job(job)
            return
        job.update(updates)
        job["updated_at"] = _now_iso()
        _persist_world_build_job(job)


def _persist_partial_world_build_artifact(
    store: FileProjectStore,
    artifact: object,
    *,
    job_id: str | None = None,
) -> bool:
    if not isinstance(artifact, dict):
        return True
    module_id = str(artifact.get("module_id", "")).strip()
    if not module_id:
        return True
    # Once the job is in a terminal state (most commonly ``conflicted``
    # after an author edit) the partial artifact must be discarded: the
    # background loop may still be flushing a stale module, but the
    # operator already accepted the conflict and may have hand-edited
    # the world since.  Persisting here would clobber that edit and
    # also let the final-write path's "no revision change" check pass
    # and overwrite the blueprint.
    if _is_world_build_job_terminal(job_id):
        return False
    if job_id and _check_world_build_conflict(store, job_id):
        return False
    current = store.project()
    blueprint = current.get("world_blueprint") if isinstance(current.get("world_blueprint"), dict) else {}
    artifacts = blueprint.get("world_build_artifacts") if isinstance(blueprint.get("world_build_artifacts"), list) else []
    next_artifacts = [
        item for item in artifacts
        if not isinstance(item, dict) or str(item.get("module_id", "")).strip() != module_id
    ]
    next_artifacts.append(artifact)
    next_blueprint = {**blueprint, "world_build_artifacts": next_artifacts}
    store.update_project({"world_blueprint": next_blueprint}, replace_world_blueprint=True)
    if job_id:
        # Refresh the job's stored revision so the next module's conflict
        # check does not trip on this running job's own partial write.  A
        # genuine author edit between modules still produces a different
        # hash and is caught by the check.  The bump is only safe while
        # the job is still active — a terminal job (typically
        # ``conflicted``) must not touch the revision, otherwise the
        # post-enrich final write would compare the job's stale snapshot
        # to the author's just-edited world, see "no change", and
        # overwrite the blueprint.
        if not _is_world_build_job_terminal(job_id):
            with _world_build_jobs_lock:
                tracked_job = _world_build_jobs.get(job_id)
                if tracked_job is not None:
                    tracked_job["project_revision"] = _project_world_revision(store)
                    _persist_world_build_job(tracked_job)
    return True


def _run_world_build_job(job_id: str, project_id: str) -> None:
    store = _store_for(project_id)

    def report_progress(event: dict[str, object]) -> None:
        # Drop progress events for jobs that have already terminated.  The
        # background loop may be flushing a stale module after the author
        # already triggered a conflict; we must not push the new
        # ``status="running"`` back into the job record (the terminal
        # guard in ``_update_world_build_job`` would drop the status but
        # would still accept the rest of the update, which is enough to
        # mislead the UI).  Also drop the partial artifact write: see
        # ``_persist_partial_world_build_artifact`` for the full reason.
        if _is_world_build_job_terminal(job_id):
            return
        message = str(event.get("message", "正在构建世界观")).strip()
        module_id = str(event.get("module_id", "")).strip()
        module_status = str(event.get("status", "running")).strip()
        artifact = event.get("artifact")
        _update_world_build_job(
            job_id,
            status="running",
            progress=message,
            active_module_id=module_id,
            active_module_title=str(event.get("title", "")).strip(),
            active_module_status=module_status,
        )
        if artifact is not None:
            _persist_partial_world_build_artifact(store, artifact, job_id=job_id)

    def cancel_check() -> bool:
        if _is_world_build_job_terminal(job_id):
            return True
        return _check_world_build_conflict(store, job_id)

    try:
        if _is_world_build_job_terminal(job_id):
            return
        if _check_world_build_conflict(store, job_id):
            return
        project_payload = {
            **store.project(),
            "project_id": _public_project_id(store),
            "source_path": str(store.root),
            "active_story_id": _story_id_for(store),
            "story_core_context": store.story_core_context("world"),
        }
        enrich_project = NovelProject.model_validate(project_payload)
        enrich_kwargs: dict[str, object] = {"progress_callback": report_progress}
        # Keep the historical monkeypatch/call signature usable for legacy
        # route tests and non-file integrations, while the real production
        # function receives the persistent store and selects the graph runner.
        try:
            parameters = inspect.signature(enrich_project_world).parameters.values()
            accepts_store = any(
                parameter.name in {"store", "cancel_check"}
                or parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters
            )
        except (TypeError, ValueError):
            accepts_store = True
        if accepts_store:
            enrich_kwargs.update({"store": store, "cancel_check": cancel_check})
        enriched = enrich_project_world(enrich_project, **enrich_kwargs)
        # Final terminal guard before the big ``store.update_project``:
        # ``_check_world_build_conflict`` only flips the job to
        # ``conflicted`` when the author edit produced a different hash,
        # but the conflict detection inside ``_persist_partial_world_build_artifact``
        # may have already pushed the job to ``conflicted`` and the
        # author may have edited again afterwards.  In that window the
        # full write below would compare the job's stored
        # ``project_revision`` (frozen when the conflict was detected)
        # to the current world, see "no change", and overwrite the
        # author's latest hand edit.  Re-check the terminal status here
        # to short-circuit that race.
        if _is_world_build_job_terminal(job_id):
            return
        if _check_world_build_conflict(store, job_id):
            return
        if isinstance(enriched, NovelProject):
            from packages.story_core.world_build.definition import build_world_build_graph
            from packages.story_core.world_build.validators import make_world_validators

            graph = build_world_build_graph(enriched)
            graph_service = store.build_graph_service(
                graph.definition,
                validators=make_world_validators(enriched),
            )
            # Project fields and the graph-to-project marker share one
            # SnapshotStore transaction.  A ready project without its marker
            # would make the next run unable to detect an author edit.
            with _world_build_jobs_lock:
                tracked_job = _world_build_jobs.get(job_id) or {}
                expected_project_revision = str(tracked_job.get("project_revision") or "")
            try:
                store.commit_build_graph_materialization(
                    enriched,
                    graph,
                    graph_service,
                    expected_project_revision=expected_project_revision or None,
                )
            except ValueError as exc:
                if str(exc) == "world_build_conflict":
                    _check_world_build_conflict(store, job_id)
                    raise WorldBuildGraphCancelled(
                        "materialization",
                        (
                            BuildDiagnostic(
                                "world_build_conflict",
                                "world_blueprint",
                                "world-build materialization lost the author-edit race",
                            ),
                        ),
                    ) from exc
                raise
        else:
            enriched_payload = enriched.model_dump(mode="json")
            store.update_project(
                {
                    key: value
                    for key, value in enriched_payload.items()
                    if key in {
                        "title", "world_summary", "current_focus", "author_constraints",
                        "world_blueprint", "character_profiles", "relationship_graph",
                        "enabled_skill_ids", "enabled_skill_module_ids", "status",
                    }
                }
                | {"pipeline_stage": "environment_ready"},
                replace_world_blueprint=True,
            )
    except WorldBuildGraphCancelled as exc:  # pragma: no cover - background race
        if not _is_world_build_job_terminal(job_id):
            _update_world_build_job(
                job_id,
                status="conflicted",
                progress=_world_build_user_message("world_build_conflict"),
                error_code="world_build_conflict",
                error=_world_build_user_message("world_build_conflict"),
                active_module_status="conflicted",
            )
    except WorldBuildGraphFailure as exc:  # pragma: no cover - background safety net
        diagnostic_payload = {
            "task_id": exc.task_id,
            "items": [item.to_dict() for item in exc.diagnostics],
        }
        code = _world_build_error_code(exc)
        _update_world_build_job(
            job_id,
            status="failed",
            progress=_world_build_user_message(code),
            error_code=code,
            error=_sanitize_world_build_error_detail(exc),
            diagnostics=diagnostic_payload,
            active_module_status="error",
        )
    except Exception as exc:  # pragma: no cover - background safety net
        code = _world_build_error_code(exc)
        _update_world_build_job(
            job_id,
            status="failed",
            progress=_world_build_user_message(code),
            error_code=code,
            error=_sanitize_world_build_error_detail(exc),
        )
    else:
        _update_world_build_job(
            job_id,
            status="completed",
            progress="世界观构建完成",
            error="",
            active_module_id="",
            active_module_title="",
            active_module_status="done",
        )
    finally:
        with _world_build_jobs_lock:
            _active_world_build_jobs.pop(_strip_file_prefix(project_id), None)


def _start_world_build_job(project_id: str) -> dict[str, object]:
    store = _store_for(project_id)
    normalized_project_id = _strip_file_prefix(project_id)
    with _world_build_jobs_lock:
        from packages.story_core.opening_build.runtime import enabled
        if enabled(store):
            raise HTTPException(status_code=409, detail="opening_build_use_workbench")
        if _has_active_build_orchestration_job(normalized_project_id):
            raise HTTPException(status_code=409, detail="build_orchestration_in_progress")
        active_job_id = _active_world_build_jobs.get(normalized_project_id)
        if active_job_id:
            active = _world_build_jobs.get(active_job_id)
            if active is not None and str(active.get("status")) in {"queued", "running"}:
                return _world_build_job_response(active)
        # AI repair owns the persisted graph run slot. Check under the same
        # project lock used by repair so a WorldBuild job cannot start beside it.
        with project_update_lock(store.root):
            graph_state = store.build_graph_store().read_state()
            if graph_state is not None and any(task.active_run_id for task in graph_state.tasks.values()):
                raise HTTPException(status_code=409, detail="build_run_in_progress")
        now = _now_iso()
        job_id = f"wbg-{uuid4().hex}"
        job: dict[str, object] = {
            "schema_version": "world-build-job/v1",
            "job_id": job_id,
            "project_id": _public_project_id(store),
            "status": "queued",
            "progress": "等待构建核心规则",
            "active_module_id": "core_rules",
            "active_module_title": "核心规则",
            "active_module_status": "queued",
            "error": "",
            "created_at": now,
            "updated_at": now,
            "project_revision": _project_world_revision(store),
            "_project_root": str(store.root),
        }
        _world_build_jobs[job_id] = job
        _active_world_build_jobs[normalized_project_id] = job_id
        _persist_world_build_job(job)
    _world_build_executor.submit(_run_world_build_job, job_id, project_id)
    return _world_build_job_response(job)


def _persist_file_generation_job(job: dict[str, object]) -> None:
    project_root = str(job.get("_project_root", "")).strip()
    job_id = str(job.get("job_id", "")).strip()
    if not project_root or not job_id:
        return
    log_dir = Path(project_root) / ".story-system" / "generation-jobs"
    log_dir.mkdir(parents=True, exist_ok=True)
    payload = {key: value for key, value in job.items() if not str(key).startswith("_")}
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    for target in (log_dir / f"{job_id}.json", log_dir / "latest.json"):
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        temporary.write_text(serialized, encoding="utf-8")
        temporary.replace(target)


def _load_file_generation_job(store: FileProjectStore, job_id: str | None = None) -> dict[str, object] | None:
    filename = f"{job_id}.json" if job_id else "latest.json"
    path = _file_generation_job_log_dir(store) / filename
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not str(payload.get("job_id", "")).strip():
        return None
    payload["_project_root"] = str(store.root)
    return payload


def _list_file_generation_jobs(store: FileProjectStore, *, limit: int = 30) -> list[dict[str, object]]:
    jobs: list[dict[str, object]] = []
    log_dir = _file_generation_job_log_dir(store)
    try:
        paths = list(log_dir.glob("fgj-*.json"))
    except OSError:
        return jobs
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or not str(payload.get("job_id", "")).strip():
            continue
        jobs.append(payload)
    jobs.sort(key=lambda item: str(item.get("updated_at", "")), reverse=True)
    return jobs[: max(1, min(limit, 100))]


def _sanitize_file_generation_step_item(value: object) -> dict[str, object]:
    return normalize_workflow_step(value)


def _normalize_file_generation_step_artifact(value: object) -> dict[str, object] | list[object] | str | int | float | bool | None:
    return normalize_workflow_artifact(value)


def _infer_file_generation_source(message: str, stage: str | None = None) -> str:
    lowered = message.lower()
    if stage == "review":
        return "reviewer"
    if any(keyword in lowered for keyword in ["model", "llm", "timeout", "request", "response"]):
        return "llm"
    if any(keyword in message for keyword in ["璁板繂", "鍥炲啓", "璐︽湰", "鍐欏洖"]):
        return "memory"
    if any(keyword in message for keyword in ["瀹＄", "鏀圭", "璐ㄩ噺", "鍘嬬缉", "鎻愬彇"]):
        return "reviewer"
    if any(keyword in message for keyword in ["鍐欎綔", "姝ｆ枃", "鍒嗘", "鎵╁啓", "绔犺妭"]):
        return "writer"
    return "orchestrator"


def _infer_file_generation_stage(message: str) -> str:
    lowered = message.lower()
    if "review" in lowered or "瀹＄" in message:
        return "review"
    if "planning" in lowered or "plan" in lowered or "璁″垝" in message:
        return "director"
    if "memory" in lowered or "璁板繂" in message:
        return "memory"
    if any(keyword in message for keyword in ["姝ｆ枃", "鍐欎綔", "绔犺妭", "妯″瀷", "璐ㄩ噺"]):
        return "writer"
    return "orchestrator"


def _user_facing_generation_error(exc: Exception) -> str:
    return user_facing_generation_error(exc)


def _append_file_generation_job_step(
    job: dict[str, object],
    message: str,
    *,
    status: str = "running",
    stage: str | None = None,
    source: str | None = None,
    artifact: object = None,
) -> None:
    cleaned = str(message or "").strip()
    if not cleaned:
        return
    steps = job.get("steps")
    if not isinstance(steps, list):
        steps = []
        job["steps"] = steps
    normalized_status = "running" if status not in {"running", "done", "error", "queued"} else status
    normalized = {"message": cleaned, "status": normalized_status, "stage": stage, "source": source}
    if artifact is not None:
        normalized["artifact"] = artifact
    merge_workflow_step(steps, normalized)
    if len(steps) > FILE_GENERATION_JOB_STEP_LIMIT:
        steps.pop(0)
    _persist_file_generation_job(job)


def _normalise_file_generation_job_steps(job: dict[str, object]) -> list[dict[str, object]]:
    steps: list[dict[str, object]] = []
    for value in job.get("steps", []):
        clean = _sanitize_file_generation_step_item(value)
        if not clean:
            continue
        raw_artifact = value.get("artifact") if isinstance(value, dict) else None
        if raw_artifact is not None:
            normalized_artifact = _normalize_file_generation_step_artifact(raw_artifact)
            if normalized_artifact is not None:
                clean["artifact"] = normalized_artifact
        steps.append(clean)
    if len(steps) != (len(job.get("steps", []) if isinstance(job.get("steps"), list) else [])):
        job["steps"] = steps
    return steps


def _is_hidden_file_project_dir(path: Path) -> bool:
    name = path.name
    return (
        name.startswith((".", "_"))
        or ".backup-" in name
        or ".before-" in name
        or name.endswith(".bak")
        or name.endswith(".backup")
    )


def _stores(*, lifecycle: Literal["active", "archived", "trashed"] | None = None) -> list[FileProjectStore]:
    root = _export_root() / ".trash" if lifecycle == "trashed" else _export_root()
    if not root.exists():
        return []
    stores: list[FileProjectStore] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or _is_hidden_file_project_dir(child):
            continue
        store = FileProjectStore(child)
        if store.exists():
            project_lifecycle = str(store.project().get("project_lifecycle") or "active")
            if lifecycle is None or project_lifecycle == lifecycle:
                stores.append(store)
    return stores


def _store_for(project_id: str) -> FileProjectStore:
    wanted = _strip_file_prefix(project_id)
    if not wanted:
        raise HTTPException(status_code=404, detail="file_project_not_found")

    root = _export_root()
    if root.is_dir():
        direct_root = root / wanted
        if direct_root.exists() and direct_root.is_dir():
            direct_store = FileProjectStore(direct_root)
            if direct_store.exists():
                return direct_store

    for store in _stores():
        if store.root.name == wanted or _strip_file_prefix(_story_id_for(store)) == wanted:
            return store
        project = store.project()
        project_id = str(project.get("project_id") or "")
        if project_id == wanted:
            return store
    raise HTTPException(status_code=404, detail="file_project_not_found")


def _trashed_store_for(project_id: str) -> FileProjectStore:
    wanted = _strip_file_prefix(project_id)
    for store in _stores(lifecycle="trashed"):
        if store.root.name == wanted or _strip_file_prefix(_story_id_for(store)) == wanted:
            return store
        if str(store.project().get("project_id") or "") == wanted:
            return store
    raise HTTPException(status_code=404, detail="file_project_not_found")


def _assert_file_project_lifecycle_mutation_allowed(store: FileProjectStore) -> None:
    story_id = _story_id_for(store)
    project_id = _strip_file_prefix(_public_project_id(store))
    with _file_generation_jobs_lock:
        if _continuous_generation_active_locked(store):
            raise HTTPException(status_code=409, detail="project_generation_in_progress")
        for key in (story_id, project_id, f"file:{project_id}"):
            job_id = _active_file_generation_jobs.get(key)
            job = _file_generation_jobs.get(job_id or "")
            if job and job.get("status") in {"queued", "running"}:
                raise HTTPException(status_code=409, detail="project_generation_in_progress")


def _assert_candidate_mutation_allowed(store: FileProjectStore) -> None:
    with _file_generation_jobs_lock:
        if _continuous_generation_active_locked(store):
            raise HTTPException(status_code=409, detail="project_generation_in_progress")


def _file_project_lifecycle_payload(store: FileProjectStore) -> dict[str, Any]:
    project = store.project()
    return {
        **_project_payload(store),
        "project_lifecycle": str(project.get("project_lifecycle") or "active"),
        "archived_at": str(project.get("archived_at") or ""),
        "trashed_at": str(project.get("trashed_at") or ""),
    }


def _raise_file_project_error(exc: ValueError) -> None:
    detail = str(exc)
    if detail.startswith(
        (
            "chapter_frozen:",
            "chapter_outline_required:",
            "next_volume_required:",
            "volume_detail_required:",
            "volume_detail_incomplete:",
            "opening_candidate_confirmation_required",
            "opening_prose_operation_unsupported",
        )
    ):
        raise HTTPException(status_code=409, detail=detail) from exc
    raise HTTPException(status_code=400, detail=detail) from exc


def _raise_file_project_lifecycle_error(exc: FileProjectLifecycleError) -> None:
    detail = str(exc)
    status_code = 422 if detail == "project_title_confirmation_mismatch" else 409
    raise HTTPException(status_code=status_code, detail=detail) from exc


def _story_id_for(store: FileProjectStore) -> str:
    project = store.project()
    project_id = str(project.get("project_id") or "").strip()
    if project_id:
        return _file_id(project_id)
    return _file_id(store.root.name)


def _file_generation_job_response(job: dict[str, object]) -> dict[str, object]:
    return {
        "job_id": str(job.get("job_id", "")),
        "story_id": str(job.get("story_id", "")),
        "status": str(job.get("status", "")),
        "progress": str(job.get("progress", "")),
        "chapter_number": job.get("chapter_number") if isinstance(job.get("chapter_number"), int) else None,
        "error": str(job.get("error", "")),
        "steps": _normalise_file_generation_job_steps(job),
        "created_at": str(job.get("created_at", "")),
        "updated_at": str(job.get("updated_at", "")),
    }


def _continuous_generation_job_response(job: dict[str, object]) -> dict[str, object]:
    return {
        "schema_version": "continuous-generation-job/v1",
        "job_id": str(job.get("job_id", "")),
        "project_id": str(job.get("project_id", "")),
        "story_id": str(job.get("story_id", "")),
        "status": str(job.get("status", "")),
        "phase": str(job.get("phase", "")),
        "requested_count": int(job.get("requested_count") or 0),
        "completed_count": int(job.get("completed_count") or 0),
        "start_chapter": int(job.get("start_chapter") or 0),
        "current_chapter": int(job.get("current_chapter") or 0),
        "completed_chapters": list(job.get("completed_chapters") or []),
        "review_warnings": list(job.get("review_warnings") or []),
        "candidate_id": str(job.get("candidate_id", "")),
        "stop_requested": bool(job.get("stop_requested")),
        "progress": str(job.get("progress", "")),
        "stop_reason": str(job.get("stop_reason", "")),
        "error": str(job.get("error", "")),
        "created_at": str(job.get("created_at", "")),
        "updated_at": str(job.get("updated_at", "")),
    }


def _active_job_for_story(
    active_jobs: dict[str, str],
    story_id: str,
) -> str | None:
    plain_id = _strip_file_prefix(story_id)
    return active_jobs.get(story_id) or active_jobs.get(plain_id) or active_jobs.get(
        _file_id(plain_id)
    )


def _continuous_job_store(store: FileProjectStore) -> ContinuousGenerationJobStore:
    return ContinuousGenerationJobStore(store.root)


def _fill_upcoming_chapters(store: FileProjectStore) -> None:
    try:
        target = int(store.persisted_state().get("current_chapter") or 0) + 1
        if store.volume_workflow_status(target)["window_missing_chapters"]:
            store.generate_chapter_window(outline_planning_generator)
    except Exception:
        logging.getLogger(__name__).exception("Could not fill upcoming chapter outlines for %s", store.root)


def _queue_chapter_window(store: FileProjectStore, *, wait_for_current: bool = False) -> None:
    future = _chapter_window_executor.submit(_fill_upcoming_chapters, store)
    if wait_for_current:
        target = int(store.persisted_state().get("current_chapter") or 0) + 1
        if store.volume_workflow_status(target)["next_action"] == "generate_chapter_window":
            future.result()


def _run_continuous_generation_job(job_id: str, project_id: str) -> None:
    store = _store_for(project_id)
    story_id = _story_id_for(store)
    try:
        from packages.story_core.opening_build.runtime import enabled as opening_enabled

        if opening_enabled(store):
            _continuous_job_store(store).update(
                job_id,
                status="stopped",
                phase="stopped",
                stop_reason="opening_continuous_generation_unsupported",
                progress="Opening Graph 项目需要逐章人工确认，连续生成已停止",
            )
            return
        ContinuousGenerationRunner().run(
            job_id,
            project_store=store,
            job_store=_continuous_job_store(store),
            after_confirmation=lambda project: _queue_chapter_window(project, wait_for_current=True),
        )
    finally:
        with _file_generation_jobs_lock:
            if _active_job_for_story(
                _active_continuous_generation_jobs, story_id
            ) == job_id:
                for key in {
                    story_id,
                    _strip_file_prefix(story_id),
                    _file_id(_strip_file_prefix(story_id)),
                }:
                    if _active_continuous_generation_jobs.get(key) == job_id:
                        _active_continuous_generation_jobs.pop(key, None)


def _register_continuous_job(story_id: str, job_id: str) -> None:
    _active_continuous_generation_jobs[story_id] = job_id


def _normal_generation_active_locked(store: FileProjectStore) -> bool:
    story_id = _story_id_for(store)
    active_job_id = _active_job_for_story(_active_file_generation_jobs, story_id)
    if not active_job_id:
        return False
    active_job = _file_generation_jobs.get(active_job_id)
    if active_job is None:
        active_job = _load_file_generation_job(store, active_job_id)
        if active_job is not None:
            _file_generation_jobs[active_job_id] = active_job
    if active_job is None:
        return False
    if isinstance(active_job.get("starting_chapter"), int):
        _reconcile_file_generation_job_locked(active_job, store=store)
    return str(active_job.get("status")) in {"queued", "running"}


def _continuous_generation_active_locked(store: FileProjectStore) -> bool:
    story_id = _story_id_for(store)
    jobs = _continuous_job_store(store)
    job_id = _active_job_for_story(_active_continuous_generation_jobs, story_id)
    job = jobs.load(job_id) if job_id else jobs.load()
    if job is None:
        return False
    if not job_id:
        job = jobs.reconcile(
            job,
            official_chapter=int(store.summary().get("current_chapter") or 0),
        )
    if str(job.get("status")) in CONTINUOUS_ACTIVE_STATUSES:
        _register_continuous_job(story_id, str(job.get("job_id") or ""))
        return True
    return False


def _update_file_generation_job(job_id: str, **updates: object) -> None:
    with _file_generation_jobs_lock:
        job = _file_generation_jobs.get(job_id)
        if job is None:
            return
        job.update(updates)
        job["updated_at"] = _now_iso()
        _persist_file_generation_job(job)


def _parse_iso_datetime(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _reconcile_file_generation_job_locked(
    job: dict[str, object], *, store: FileProjectStore | None = None
) -> None:
    story_id = str(job.get("story_id", ""))
    if job.get("status") not in {"queued", "running"}:
        return
    if (job.get("candidate_only") or job.get("operation") == "candidate_review") and job.get("executor_session") != _file_generation_session:
        job.update(status="interrupted", progress="上次创作已中断，内容已保留。",
                   error="generation_interrupted", updated_at=_now_iso())
        _persist_file_generation_job(job)
        if _active_file_generation_jobs.get(story_id) == job.get("job_id"):
            _active_file_generation_jobs.pop(story_id, None)
        return
    if store is not None:
        starting_chapter = int(job.get("starting_chapter") or 0)
        current_chapter = int(store.summary().get("current_chapter") or 0)
        if current_chapter > starting_chapter and job.get("operation") != "candidate_review":
            _append_file_generation_job_step(
                job,
                "生成完成",
                status="done",
                stage="orchestrator",
                source="file-project-route",
                artifact={"reason": "chapter_advanced"},
            )
            job.update(
                {
                    "status": "completed",
                    "progress": "生成完成",
                    "chapter_number": current_chapter,
                    "error": "",
                    "updated_at": _now_iso(),
                }
            )
            _persist_file_generation_job(job)
            story_id = str(job.get("story_id", ""))
            if _active_file_generation_jobs.get(story_id) == job.get("job_id"):
                _active_file_generation_jobs.pop(story_id, None)
            return

    # A quiet model call still belongs to this process. Releasing its slot on
    # elapsed time would allow a second writer while the first is committing.
    if (job.get("candidate_only") or job.get("operation") == "candidate_review") and job.get("executor_session") == _file_generation_session and _active_file_generation_jobs.get(story_id) == job.get("job_id"):
        return
    updated_at = _parse_iso_datetime(job.get("updated_at"))
    if updated_at is None:
        return
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    if (datetime.now(timezone.utc) - updated_at).total_seconds() > FILE_GENERATION_JOB_STALE_SECONDS:
        _append_file_generation_job_step(
            job,
            "生成超时",
            status="error",
            stage="orchestrator",
            source="file-project-route",
            artifact={"reason": "stale_timeout"},
        )
        job.update(
            {
                "status": "failed",
                "progress": "生成超时",
                "error": "生成超时，请稍后重试。",
                "updated_at": _now_iso(),
            }
        )
        _persist_file_generation_job(job)
        if _active_file_generation_jobs.get(story_id) == job.get("job_id"):
            _active_file_generation_jobs.pop(story_id, None)


def _run_file_generation_job(
    job_id: str,
    project_id: str,
    *,
    chapter_number: int | None = None,
    operation: Literal["polish", "expand", "review_repair", "context_review"] | None = None,
    source_candidate_id: str | None = None,
    variant: str | None = None,
    guidance: str | None = None,
    chapter_direction_id: str | None = None,
    candidate_only: bool = False,
    accepted_plan: str | None = None,
    review_candidate_id: str | None = None,
    review_expected: str | None = None,
    revision_guidance: str | None = None,
    opening_direction_guidance: str | None = None,
    direction_source: str | None = None,
) -> None:
    def report_progress(message: str | dict[str, object]) -> None:
        if isinstance(message, dict):
            payload = dict(message)
        else:
            payload = {"message": message}
        display_message = str(payload.get("message", "")).strip()
        if not display_message:
            return
        status = str(payload.get("status", "running")).strip().lower()
        normalized_status = status if status in {"running", "done", "error", "queued"} else "running"
        stage = payload.get("stage")
        if not isinstance(stage, str) or not stage.strip():
            stage = _infer_file_generation_stage(display_message)
        source = payload.get("source")
        if not isinstance(source, str) or not source.strip():
            source = _infer_file_generation_source(display_message, stage)
        artifact = payload.get("artifact")
        with _file_generation_jobs_lock:
            job = _file_generation_jobs.get(job_id)
            author_job = bool(job and (job.get("candidate_only") or job.get("operation") == "candidate_review"))
        # A stage finishing does not release ownership of the whole chapter.
        # Only this worker's outer completion/failure marks an author job done.
        _update_file_generation_job(job_id, status="running" if author_job else normalized_status, progress=display_message)
        if job is not None:
            _append_file_generation_job_step(
                job,
                display_message,
                status=normalized_status,
                stage=stage,
                source=source,
                artifact=artifact,
            )

    story_id = _file_id(_strip_file_prefix(project_id))
    try:
        report_progress(
            {
                "message": "生产任务启动中",
                "status": "running",
                "stage": "orchestrator",
                "source": "file-project-route",
                "artifact": {
                    "reason": "execution_started",
                    "used_modules": ["story_store", "director", "writer", "memory", "runtime_manager"],
                    "inputs": {
                        "project_id": project_id,
                        "chapter_number": chapter_number,
                        "operation": "opening_directions" if opening_direction_guidance is not None else "candidate_review" if review_candidate_id else operation or ("regenerate" if chapter_number else "generate"),
                        "variant": variant or "",
                        "guidance": guidance or "",
                        "chapter_direction_id": chapter_direction_id or "",
                    },
                },
            }
        )
        store = _store_for(project_id)
        with generation_progress(report_progress):
            from packages.story_core.opening_build.runtime import enabled as opening_enabled

            opening_active = opening_enabled(store)
            if opening_active and (
                operation in {"polish", "expand"}
                or (isinstance(chapter_number, int) and chapter_number > 0)
            ):
                raise ValueError("opening_prose_operation_unsupported")
            if opening_direction_guidance is not None:
                generated = store.generate_opening_directions(opening_direction_generator,
                    guidance=opening_direction_guidance, expected_source=direction_source)
            elif review_candidate_id:
                from packages.story_core.candidate_editing import recheck, revise_with_ai
                if revision_guidance is not None:
                    generated = revise_with_ai(store, review_candidate_id, expected=review_expected,
                                               guidance=revision_guidance).to_dict()
                else:
                    generated = recheck(store, review_candidate_id, expected=review_expected).to_dict()
            elif operation == "context_review":
                if not isinstance(chapter_number, int) or chapter_number < 1:
                    raise ValueError("context_review_chapter_required")
                generated = store.run_contextual_prose_review(chapter_number, source_candidate_id=source_candidate_id)
            elif operation == "review_repair":
                if not isinstance(chapter_number, int) or chapter_number < 1:
                    raise ValueError("chapter_number_required_for_review_repair")
                generated = store.repair_chapter_review(chapter_number, source_candidate_id=source_candidate_id)
            elif operation == "polish":
                if not isinstance(chapter_number, int) or chapter_number < 1:
                    raise ValueError("chapter_number_required_for_polish")
                generated = (store.polish_chapter(chapter_number, source_candidate_id=source_candidate_id)
                             if source_candidate_id else store.polish_chapter(chapter_number))
            elif operation == "expand":
                if not isinstance(chapter_number, int) or chapter_number < 1:
                    raise ValueError("chapter_number_required_for_expansion")
                generated = store.expand_chapter(chapter_number)
            else:
                generated = (
                    store.regenerate_chapter(chapter_number, variant=variant, guidance=guidance, persist=False)
                    if isinstance(chapter_number, int) and chapter_number > 0
                    else store.generate_next_chapter(
                    chapter_direction_id=chapter_direction_id,
                    persist=not (opening_active or candidate_only),
                    accept_quality_warnings=not (opening_active or candidate_only),
                    **({"require_review": True} if candidate_only else {}),
                    **({"required_plan_fingerprint": accepted_plan} if accepted_plan else {}),
                )
                )
    except Exception as exc:  # pragma: no cover - background safety net
        friendly_error = _user_facing_generation_error(exc)
        _update_file_generation_job(job_id, status="failed", progress="生成失败", error=friendly_error)
        with _file_generation_jobs_lock:
            job = _file_generation_jobs.get(job_id)
            if job is not None:
                _append_file_generation_job_step(
                    job,
                    f"生产失败：{friendly_error}",
                    status="error",
                    source="file-project-route",
                    artifact={
                        "reason": "generation_exception",
                        "used_modules": ["story_store", "director", "writer", "memory"],
                        "inputs": {
                            "chapter_number": chapter_number,
                            "variant": variant or "",
                            "guidance": guidance or "",
                            "chapter_direction_id": chapter_direction_id or "",
                        },
                        "outputs": {"error": str(exc)},
                    },
                )
    else:
        chapter_number = generated.get("chapter_number") if isinstance(generated, dict) else None
        candidate = generated.get("candidate") if isinstance(generated, dict) else None
        candidate = candidate if isinstance(candidate, dict) else {}
        length_review = (candidate.get("quality_report") or {}).get("length_review") or {}
        if operation == "context_review":
            completion_message = "上下文审稿完成，正文未改动"
        elif candidate and length_review.get("acceptance_pass") is False:
            completion_message = "字数未达标，候选稿已保留，请修订后提交"
        elif candidate:
            completion_message = "候选稿已生成，待确认提交"
        else:
            completion_message = "生成完成"
        _update_file_generation_job(
            job_id,
            status="completed",
            progress=completion_message,
            chapter_number=chapter_number if isinstance(chapter_number, int) else None,
            error="",
        )
        if isinstance(generated, dict) and generated.get("schema_version") == "file-project-generate-next/v1" and generated.get("persisted"):
            _queue_chapter_window(store)
        with _file_generation_jobs_lock:
            job = _file_generation_jobs.get(job_id)
            if job is not None:
                _append_file_generation_job_step(
                    job,
                    completion_message,
                    status="done",
                    source="file-project-route",
                    artifact={
                        "reason": "execution_complete",
                        "used_modules": ["story_store", "director", "writer", "memory", "review"],
                        "outputs": {
                            "generated_chapter": chapter_number,
                            "status": "completed",
                            "chapter_persisted": operation != "context_review" and not bool(candidate),
                            "candidate_id": candidate.get("candidate_id", ""),
                        },
                    },
                )
    finally:
        with _file_generation_jobs_lock:
            if _active_file_generation_jobs.get(story_id) == job_id:
                _active_file_generation_jobs.pop(story_id, None)


def _display_title(project: dict[str, Any], state: dict[str, Any], summary: dict[str, Any], fallback: str) -> str:
    title_candidates = [
        project.get("title"),
        project.get("novel_title"),
        project.get("book_title"),
        project.get("name"),
        summary.get("title"),
        summary.get("novel_title"),
        state.get("title"),
        state.get("novel_title"),
        state.get("book_title"),
    ]
    state_project = state.get("project")
    if isinstance(state_project, dict):
        title_candidates.extend(
            [
                state_project.get("title"),
                state_project.get("novel_title"),
                state_project.get("book_title"),
                state_project.get("name"),
            ]
        )
    for value in title_candidates:
        title = str(value or "").strip()
        if title and len(title) <= 40:
            return title

    for fact in state.get("world_facts") or []:
        text = str(fact or "")
        match = re.search(r"世界.*?[:：]([^，。；!?！？;:.]*)", text)
        if match:
            return match.group(1).strip()
        match = re.search(r"世界观[:：](.{1,40})", text)
        if match:
            return match.group(1).strip()

    title = str(project.get("title") or summary.get("title") or "").strip()
    if title and len(title) <= 24:
        return title
    return fallback


def _project_payload(store: FileProjectStore) -> dict[str, Any]:
    project = store.project()
    state = store.persisted_state()
    enabled_skill_module_ids = resolve_enabled_skill_module_ids(project, state)
    current_chapter = int(state.get("current_chapter") or 0)
    title = _display_title(project, state, {}, store.root.name)
    platform = PUBLICATION_PLATFORMS.get(project.get("publication_platform_id"))
    reader_channel_id = project.get("reader_channel_id")
    reader_channel_name = READER_CHANNEL_NAMES.get(reader_channel_id)
    continuation = project.get("continuation") if isinstance(project.get("continuation"), dict) else {}
    raw_continuation_start = continuation.get("start_after_chapter")
    public_continuation = (
        {"start_after_chapter": raw_continuation_start}
        if isinstance(raw_continuation_start, int)
        and not isinstance(raw_continuation_start, bool)
        and raw_continuation_start >= 1
        else None
    )
    return {
        "project_id": _public_project_id(store),
        "title": title,
        "publication_platform_id": platform.id if platform else None,
        "publication_platform": platform.option() if platform else None,
        "reader_channel": {"id": reader_channel_id, "name": reader_channel_name} if reader_channel_name else None,
        "target_chapter_words": project.get("target_chapter_words"),
        "source_path": str(store.root),
        "seed_outline": str(project.get("seed_outline") or state.get("outline") or ""),
        "world_summary": str(project.get("world_summary") or state.get("outline") or ""),
        "current_focus": str(project.get("current_focus") or ""),
        "author_constraints": project.get("author_constraints") or state.get("author_constraints") or [],
        "world_blueprint": project.get("world_blueprint") or state.get("world_blueprint") or {},
        "character_profiles": project.get("character_profiles") or [],
        "relationship_graph": project.get("relationship_graph") or [],
        "enabled_skill_ids": resolve_enabled_skill_ids(project, state),
        "project_skills": project.get("project_skills", []),
        "enabled_skill_module_ids": (
            list(enabled_skill_module_ids)
            if enabled_skill_module_ids is not None
            else []
        ),
        "skill_module_selection_mode": (
            "legacy_all" if enabled_skill_module_ids is None else "explicit"
        ),
        "status": project.get("status") or "simulating",
        "pipeline_stage": project.get("pipeline_stage") or ("simulating" if current_chapter else "environment_ready"),
        "active_story_id": _story_id_for(store),
        "branches": [
            {
                "story_id": _story_id_for(store),
                "current_chapter": current_chapter,
                "parent_story_id": None,
                "branched_from_chapter": None,
            }
        ],
        "storage_source": "file",
        "publishing_assets": store.publishing_assets(),
        "continuation": public_continuation,
        "project_lifecycle": str(project.get("project_lifecycle") or "active"),
        "archived_at": str(project.get("archived_at") or ""),
        "trashed_at": str(project.get("trashed_at") or ""),
    }


def _publishing_context_for(store: FileProjectStore):
    opening_setup = store.opening_setup()
    opening_brief = opening_setup.get("brief") if isinstance(opening_setup, dict) else {}
    return build_publishing_context(
        project=store.project(),
        state=store.state(),
        opening_brief=opening_brief if isinstance(opening_brief, dict) else {},
        outline=store.project_outline(),
    )


def _public_synopsis(value: Any) -> dict[str, Any]:
    synopsis = dict(value) if isinstance(value, dict) else {}
    return {
        key: synopsis[key]
        for key in ("tags", "body", "format", "updated_at")
        if key in synopsis
    }


def _publishing_asset_version(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return sha256(payload).hexdigest()


def _publishing_write_error(exc: Exception) -> HTTPException:
    return HTTPException(status_code=500, detail="publishing_asset_write_failed")


def _cover_error(exc: Exception) -> HTTPException:
    detail = str(exc)
    if detail == "cover_font_unavailable":
        return HTTPException(status_code=503, detail=detail)
    if detail in {"image_provider_unauthorized", "image_generation_timeout", "unsupported_image_response", "invalid_image_payload", "image_model_unsupported"}:
        return HTTPException(status_code=502, detail=detail)
    return HTTPException(status_code=502, detail="cover_generation_failed")


def _cover_title(store: FileProjectStore) -> str:
    title = str(store.project().get("title") or "").strip()
    if title:
        try:
            return normalize_cover_title(title)
        except CoverRenderError as exc:
            raise ValueError(str(exc)) from exc
    try:
        return normalize_cover_title(_display_title(store.project(), store.state(), store.summary(), store.root.name))
    except CoverRenderError as exc:
        raise ValueError(str(exc)) from exc


def _if_none_match_matches(value: str, etag: str) -> bool:
    """Use RFC weak comparison for GET without accepting malformed substrings."""
    stripped = value.strip()
    if stripped == "*":
        return True
    for raw_tag in value.split(","):
        tag = raw_tag.strip()
        if tag.startswith("W/"):
            tag = tag[2:]
        if len(tag) >= 2 and tag.startswith('"') and tag.endswith('"') and tag == etag:
            return True
    return False


def _story_payload(store: FileProjectStore) -> dict[str, Any]:
    state = store.state()
    history = []
    for number in store.chapter_numbers():
        chapter = dict(store.chapter(number))
        quality = dict(chapter.get("quality_report") or {})
        quality["simplified_review"] = build_simplified_review(quality)
        chapter["quality_report"] = quality
        history.append(chapter)
    current_chapter = int(state.get("current_chapter") or (history[-1].get("chapter_number") if history else 0) or 0)
    return {
        "story_id": _story_id_for(store),
        "outline": str(state.get("outline") or store.project().get("seed_outline") or ""),
        "genre": str(state.get("genre") or ""),
        "style": str(state.get("style") or ""),
        "current_chapter": current_chapter,
        "agent_settings": state.get("agent_settings") or AgentSettings().model_dump(),
        "agent_runtime": state.get("agent_runtime") or AgentRuntimeState().model_dump(),
        "author_constraints": state.get("author_constraints") or [],
        "writing_lessons": state.get("writing_lessons") or [],
        "world_facts": state.get("world_facts") or [],
        "world_snapshot": state.get("world_snapshot") or {},
        "continuity_facts": state.get("continuity_facts") or [],
        "characters": state.get("characters") or [],
        "history": history,
        "parent_story_id": None,
        "branched_from_chapter": None,
        "storage_source": "file",
    }


def _story_overview_payload(store: FileProjectStore) -> dict[str, Any]:
    overview = store.story_overview_data()
    state = overview["state"]
    project = overview["project"]
    chapters = overview["chapters"]
    current_chapter = int(
        state.get("current_chapter")
        or (chapters[-1].get("chapter_number") if chapters else 0)
        or 0
    )
    return {
        "story_id": _story_id_for(store),
        "outline": str(state.get("outline") or project.get("seed_outline") or ""),
        "genre": str(state.get("genre") or ""),
        "style": str(state.get("style") or ""),
        "current_chapter": current_chapter,
        "agent_settings": state.get("agent_settings") or AgentSettings().model_dump(),
        "agent_runtime": state.get("agent_runtime") or AgentRuntimeState().model_dump(),
        "author_constraints": state.get("author_constraints") or [],
        "writing_lessons": state.get("writing_lessons") or [],
        "world_facts": state.get("world_facts") or [],
        "world_snapshot": state.get("world_snapshot") or {},
        "continuity_facts": state.get("continuity_facts") or [],
        "characters": state.get("characters") or [],
        "chapter_count": len(chapters),
        "total_body_chars": sum(int(chapter.get("body_chars") or 0) for chapter in chapters),
        "chapters": chapters,
        "parent_story_id": None,
        "branched_from_chapter": None,
        "storage_source": "file",
    }


def _file_story_store(story_id: str) -> FileProjectStore:
    wanted = _strip_file_prefix(story_id)
    try:
        store = _store_for(story_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(status_code=404, detail="file_story_not_found") from exc
        raise
    if not wanted or _strip_file_prefix(_story_id_for(store)) != wanted:
        raise HTTPException(status_code=404, detail="file_story_not_found")
    return store


def _file_chapter_payload(store: FileProjectStore, chapter_number: int) -> dict[str, Any]:
    from packages.story_core.review.prose_checks import with_prose_annotation_evidence
    try:
        chapter = dict(store.chapter(chapter_number))
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"chapter_not_found:{chapter_number}",
        ) from exc
    quality = with_prose_annotation_evidence(str(chapter.get("body") or ""), dict(chapter.get("quality_report") or {}), backfill_missing_checks=True)
    quality["simplified_review"] = build_simplified_review(quality)
    chapter["quality_report"] = quality
    chapter.pop("updated_story", None)
    return chapter


def _summary_payload(store: FileProjectStore) -> dict[str, Any]:
    project = store.project()
    state = store.persisted_state()
    current_chapter = int(state.get("current_chapter") or 0)
    title = _display_title(project, state, {}, store.root.name)
    return {
        "project_id": _public_project_id(store),
        "title": title,
        "status": project.get("status") or "simulating",
        "pipeline_stage": project.get("pipeline_stage") or ("simulating" if current_chapter else "environment_ready"),
        "active_story_id": _story_id_for(store),
        "current_chapter": current_chapter,
        "source_path": str(store.root),
        "storage_source": "file",
        "project_lifecycle": str(project.get("project_lifecycle") or "active"),
        "archived_at": str(project.get("archived_at") or ""),
        "trashed_at": str(project.get("trashed_at") or ""),
    }


def start_file_generation_job(
    project_id: str,
    payload: FileProjectGenerationJobRequest | None = None,
    *,
    reserved_job_id: str | None = None,
    expected_plan: str | None = None,
) -> dict[str, object]:
    """Queue generation through the shared file-project job runner."""
    store = _store_for(project_id)
    story_id = _story_id_for(store)
    # Restored repair jobs must validate their saved chapter/source, rather
    # than being mistaken for a request to generate the next chapter.
    if reserved_job_id and payload is None:
        reserved_payload = _load_file_generation_job(store, reserved_job_id)
        if reserved_payload and reserved_payload.get("operation") in {"review_repair", "context_review", "polish"}:
            payload = FileProjectGenerationJobRequest(
                chapter_number=reserved_payload.get("target_chapter"),
                operation=reserved_payload["operation"],
                source_candidate_id=reserved_payload.get("source_candidate_id") or None,
            )
    with _file_generation_jobs_lock:
        if _continuous_generation_active_locked(store):
            raise HTTPException(status_code=409, detail="project_generation_in_progress")
    operation = payload.operation if payload else None
    candidate_only = bool(payload and payload.candidate_only)
    accepted_plan = None
    if payload and payload.require_accepted_plan:
        from packages.story_core.longform_lifecycle import require_accepted_plan
        accepted_plan = require_accepted_plan(store, expected=expected_plan)
        if not candidate_only or payload.operation or payload.chapter_number is not None:
            raise HTTPException(422, "candidate_historical_edit_locked")
    target_chapter = (
        payload.chapter_number
        if payload and isinstance(payload.chapter_number, int)
        else None
    )
    if operation in {"polish", "expand", "review_repair", "context_review"} and not (
        isinstance(target_chapter, int) and target_chapter > 0
    ):
        raise HTTPException(
            status_code=422,
            detail="chapter_number_required_for_polish",
        )
    current_chapter = int(store.summary().get("current_chapter") or 0)
    targets_existing_chapter = (
        isinstance(target_chapter, int)
        and target_chapter > 0
        and target_chapter <= current_chapter
    )
    job_operation = (
        operation
        if operation in {"review_repair", "context_review"}
        else "polish"
        if operation in {"polish", "expand"}
        else "regenerate"
        if targets_existing_chapter
        else "generate"
    )
    execution_chapter_number = (
        target_chapter if job_operation in {"polish", "regenerate", "review_repair", "context_review"} else None
    )
    from packages.story_core.opening_build.runtime import enabled as opening_enabled

    if opening_enabled(store) and (
        operation in {"polish", "expand"} or targets_existing_chapter
    ):
        raise HTTPException(status_code=409, detail="opening_prose_operation_unsupported")
    requires_new_chapter_outline = (
        operation not in {"polish", "expand", "review_repair", "context_review"} and not targets_existing_chapter
    )
    if requires_new_chapter_outline and (target_chapter is None or target_chapter > 0):
        next_chapter = target_chapter or current_chapter + 1
        try:
            store.require_volume_detail_for_prose(next_chapter)
        except ValueError as exc:
            _raise_file_project_error(exc)
    variant = payload.variant if payload else None
    guidance = payload.guidance if payload else None
    chapter_direction_id = payload.chapter_direction_id if payload else None
    submit_loaded_job = False
    with _file_generation_jobs_lock:
        if opening_enabled(store) and (
            operation in {"polish", "expand"} or targets_existing_chapter
        ):
            raise HTTPException(status_code=409, detail="opening_prose_operation_unsupported")
        if reserved_job_id:
            reserved = _file_generation_jobs.get(reserved_job_id)
            if reserved is not None:
                return _file_generation_job_response(reserved)
            loaded = _load_file_generation_job(store, reserved_job_id)
            if loaded is not None:
                if loaded.get("operation") in {"candidate_review", "opening_directions"}:
                    # Review recovery is an explicit user action, never prose generation.
                    raise HTTPException(409, "candidate_review_required")
                _file_generation_jobs[reserved_job_id] = loaded
                if loaded.get("status") in {"queued", "running"}:
                    _active_file_generation_jobs[story_id] = reserved_job_id
                    submit_loaded_job = True
                response = _file_generation_job_response(loaded)
                job_id = reserved_job_id
                job_kwargs = {
                    "chapter_number": (
                        loaded.get("target_chapter")
                        if loaded.get("operation") in {"polish", "expand", "regenerate", "review_repair", "context_review"}
                        else None
                    ),
                    "variant": loaded.get("variant") or None,
                    "guidance": loaded.get("guidance") or None,
                }
                if loaded.get("operation") in {"polish", "expand"}:
                    job_kwargs["operation"] = "polish"
                if loaded.get("operation") in {"review_repair", "context_review", "polish"}:
                    job_kwargs["operation"] = loaded["operation"]
                    job_kwargs["source_candidate_id"] = loaded.get("source_candidate_id") or None
                loaded_direction = loaded.get("chapter_direction_id")
                if loaded_direction:
                    job_kwargs["chapter_direction_id"] = loaded_direction
                if loaded.get("candidate_only"):
                    job_kwargs["candidate_only"] = True
                if loaded.get("accepted_plan"):
                    job_kwargs["accepted_plan"] = loaded["accepted_plan"]
                if not submit_loaded_job:
                    return response
            else:
                job_kwargs = {}
        active_job_id = _active_file_generation_jobs.get(story_id)
        if not submit_loaded_job and active_job_id:
            active_job = _file_generation_jobs.get(active_job_id)
            if active_job:
                _reconcile_file_generation_job_locked(active_job, store=store)
            if active_job and active_job.get("status") in {"queued", "running"}:
                return _file_generation_job_response(active_job)

        if submit_loaded_job:
            pass
        else:
            now = _now_iso()
            job_id = reserved_job_id or f"fgj-{uuid4().hex[:12]}"
            job: dict[str, object] = {
                "job_id": job_id,
                "story_id": story_id,
                "project_id": _public_project_id(store),
                "status": "queued",
                "progress": "生成已排队",
                "steps": [
                    {
                        "message": "生成已排队",
                        "status": "queued",
                        "stage": "orchestrator",
                        "source": "file-project-route",
                        "artifact": {
                            "reason": "job_context",
                            "used_modules": [
                                "story_store",
                                "director",
                                "writer",
                                "memory",
                                "outline",
                                "character_agent",
                            ],
                            "inputs": {
                                "project_id": _public_project_id(store),
                                "target_chapter": target_chapter,
                                "operation": job_operation,
                                "variant": variant or "",
                                "guidance": guidance or "",
                                "chapter_direction_id": chapter_direction_id or "",
                                "starting_chapter": int(
                                    store.summary().get("current_chapter") or 0
                                ),
                            },
                            "outputs": {
                                "will_run_generate_next": job_operation == "generate",
                                "will_regen": job_operation == "regenerate",
                                "will_polish": job_operation == "polish",
                            },
                        },
                        "at": now,
                    }
                ],
                "chapter_number": None,
                "target_chapter": target_chapter,
                "operation": job_operation,
                "candidate_only": candidate_only,
                "accepted_plan": accepted_plan,
                "executor_session": _file_generation_session,
                "variant": variant or "",
                "source_candidate_id": payload.source_candidate_id if payload else None,
                "guidance": guidance or "",
                "chapter_direction_id": chapter_direction_id or "",
                "starting_chapter": int(store.summary().get("current_chapter") or 0),
                "error": "",
                "created_at": now,
                "updated_at": now,
                "_project_root": str(store.root),
            }
            _file_generation_jobs[job_id] = job
            _active_file_generation_jobs[story_id] = job_id
            _persist_file_generation_job(job)
            response = _file_generation_job_response(job)

    if not submit_loaded_job:
        job_kwargs = {
            "chapter_number": execution_chapter_number,
            "variant": variant,
            "guidance": guidance,
        }
        if operation in {"polish", "expand"}:
            job_kwargs["operation"] = "polish"
        if operation in {"review_repair", "context_review", "polish"}:
            job_kwargs["operation"] = operation
            job_kwargs["source_candidate_id"] = payload.source_candidate_id if payload else None
        if chapter_direction_id:
            job_kwargs["chapter_direction_id"] = chapter_direction_id
        if candidate_only:
            job_kwargs["candidate_only"] = True
        if accepted_plan:
            job_kwargs["accepted_plan"] = accepted_plan
    try:
        _file_generation_executor.submit(_run_file_generation_job, job_id, project_id, **job_kwargs)
    except Exception:
        with _file_generation_jobs_lock:
            if _active_file_generation_jobs.get(story_id) == job_id:
                _active_file_generation_jobs.pop(story_id, None)
        _update_file_generation_job(job_id, status="failed", progress="创作尚未开始", error="generation_admission_failed")
        raise
    return response


def read_file_generation_job_state(store, job_id=None):
    """Read persisted recovery state without admission, models, or job locks.

    This reader is safe inside a short project lock. The normal job recovery
    endpoint persists the same interrupted disposition on its next read.
    """
    job = _load_file_generation_job(store, job_id)
    if job is None:
        return None
    if (job.get("status") in {"queued", "running"}
            and (job.get("candidate_only") or job.get("operation") == "candidate_review")
            and job.get("executor_session") != _file_generation_session):
        return {**job, "status": "interrupted", "error": "generation_interrupted"}
    return job


def start_opening_direction_job(project_id, *, expected_source, guidance=""):
    """Persist opening preparation in the same executor used for prose."""
    from packages.story_core.opening_build.execution import source_fingerprint
    from packages.story_core.persistence.project_locking import project_update_lock
    store = _store_for(project_id)
    story_id = _story_id_for(store)
    if not isinstance(guidance, str) or len(guidance) > 1000:
        raise HTTPException(422, "opening_guidance_invalid")
    with _file_generation_jobs_lock:
        if _normal_generation_active_locked(store) or _continuous_generation_active_locked(store):
            raise HTTPException(409, "project_generation_in_progress")
        with project_update_lock(store.root):
            if source_fingerprint(store) != expected_source:
                raise HTTPException(409, "candidate_source_changed")
            existing = store.opening_directions() or {}
            if existing.get("selected_id") or int(store.persisted_state().get("current_chapter") or 0):
                raise HTTPException(409, "direction_already_selected")
            now = _now_iso()
            job_id = f"fgj-{uuid4().hex[:12]}"
            job = {"job_id": job_id, "story_id": story_id, "project_id": _public_project_id(store),
                "status": "queued", "progress": "正在准备故事方向", "steps": [],
                "operation": "opening_directions", "candidate_only": True,
                "chapter_number": None, "target_chapter": None, "starting_chapter": 0,
                "executor_session": _file_generation_session, "created_at": now, "updated_at": now,
                "error": "", "_project_root": str(store.root)}
            _persist_file_generation_job(job)
            _file_generation_jobs[job_id] = job
            _active_file_generation_jobs[story_id] = job_id
        try:
            _file_generation_executor.submit(_run_file_generation_job, job_id, project_id,
                opening_direction_guidance=guidance, direction_source=expected_source)
        except Exception:
            _active_file_generation_jobs.pop(story_id, None)
            job.update(status="failed", error="generation_admission_failed", updated_at=_now_iso())
            _persist_file_generation_job(job)
            raise
        return _file_generation_job_response(job)


def start_candidate_review_job(project_id: str, candidate_id: str, *, expected: str,
                               guidance: str | None = None) -> dict[str, object]:
    """Admit a recheck to the existing persisted, single-project job runner."""
    from packages.story_core.candidate_editing import _pending, candidate_authority
    from packages.story_core.persistence.project_locking import project_update_lock

    store = _store_for(project_id)
    if guidance is not None and (not guidance.strip() or len(guidance) > 10000):
        raise HTTPException(422, "candidate_guidance_required")
    story_id = _story_id_for(store)
    with _file_generation_jobs_lock:
        if _normal_generation_active_locked(store) or _continuous_generation_active_locked(store):
            raise HTTPException(409, "project_generation_in_progress")
        with project_update_lock(store.root):
            candidate = _pending(store, candidate_id, expected, refresh_author_inputs=True)
            if guidance is None:
                candidate.review_binding = {**candidate.review_binding, "state": "unchecked"}
                candidate.review_binding.pop("result", None)
                store.candidate_store.save(candidate)
                expected = candidate_authority(candidate)
            else:
                # Do not mutate the saved candidate before AI has produced a
                # revision. Its optimistic authority remains the stored one.
                expected = candidate_authority(store.candidate_store.get(candidate_id))
            now = _now_iso()
            job_id = f"fgj-{uuid4().hex[:12]}"
            job = {"job_id": job_id, "story_id": story_id,
                   "project_id": _public_project_id(store), "status": "queued",
                   "progress": "检查已排队", "steps": [], "operation": "candidate_review",
                   "chapter_number": None, "target_chapter": candidate.chapter_number,
                   "starting_chapter": int(store.summary().get("current_chapter") or 0),
                   "review_candidate_id": candidate_id, "review_expected": expected,
                   "revision_guidance": guidance,
                   "executor_session": _file_generation_session,
                   "error": "", "created_at": now, "updated_at": now,
                   "_project_root": str(store.root)}
            # Persist before making admission visible. A persistence failure
            # cannot leave an active job that was never submitted.
            _persist_file_generation_job(job)
            _file_generation_jobs[job_id] = job
            _active_file_generation_jobs[story_id] = job_id
        try:
            _file_generation_executor.submit(_run_file_generation_job, job_id, project_id,
                review_candidate_id=candidate_id, review_expected=expected, revision_guidance=guidance)
        except Exception:
            _active_file_generation_jobs.pop(story_id, None)
            job.update(status="failed", progress="检查尚未开始",
                       error="candidate_review_unavailable", updated_at=_now_iso())
            _persist_file_generation_job(job)
            raise
        return _file_generation_job_response(job)


def start_continuous_generation_job(
    project_id: str,
    payload: FileProjectContinuousGenerationRequest,
) -> dict[str, object]:
    store = _store_for(project_id)
    story_id = _story_id_for(store)
    with _file_generation_jobs_lock:
        from packages.story_core.opening_build.runtime import enabled as opening_enabled

        if opening_enabled(store):
            raise HTTPException(
                status_code=409,
                detail="opening_continuous_generation_unsupported",
            )
        if _normal_generation_active_locked(store) or _continuous_generation_active_locked(
            store
        ):
            raise HTTPException(status_code=409, detail="project_generation_in_progress")
        current_chapter = int(store.summary().get("current_chapter") or 0)
        job = _continuous_job_store(store).create(
            project_id=_public_project_id(store),
            story_id=story_id,
            count=payload.count,
            start_chapter=current_chapter + 1,
        )
        job_id = str(job["job_id"])
        _register_continuous_job(story_id, job_id)
    _continuous_generation_executor.submit(
        _run_continuous_generation_job,
        job_id,
        project_id,
    )
    return _continuous_generation_job_response(job)


def _load_continuous_generation_job_for_route(
    project_id: str,
    *,
    job_id: str | None = None,
    resume_safe: bool = False,
) -> dict[str, object]:
    store = _store_for(project_id)
    jobs = _continuous_job_store(store)
    job = jobs.load(job_id)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail="continuous_generation_job_not_found",
        )
    if _strip_file_prefix(str(job.get("project_id") or "")) != _strip_file_prefix(
        _public_project_id(store)
    ):
        raise HTTPException(
            status_code=404,
            detail="continuous_generation_job_not_found",
        )
    story_id = _story_id_for(store)
    from packages.story_core.opening_build.runtime import enabled as opening_enabled

    if opening_enabled(store):
        job_id_value = str(job.get("job_id") or "")
        if str(job.get("status") or "") in CONTINUOUS_ACTIVE_STATUSES:
            job = jobs.update(
                job_id_value,
                status="stopped",
                phase="stopped",
                stop_reason="opening_continuous_generation_unsupported",
                progress="Opening Graph 项目需要逐章人工确认，连续生成已停止",
            )
        with _file_generation_jobs_lock:
            for key, active_id in list(_active_continuous_generation_jobs.items()):
                if active_id == job_id_value and (
                    key == story_id
                    or _strip_file_prefix(key) == _strip_file_prefix(story_id)
                ):
                    _active_continuous_generation_jobs.pop(key, None)
        return job
    with _file_generation_jobs_lock:
        registered_job_id = _active_job_for_story(
            _active_continuous_generation_jobs,
            story_id,
        )
    if registered_job_id != str(job.get("job_id") or ""):
        job = jobs.reconcile(
            job,
            official_chapter=int(store.summary().get("current_chapter") or 0),
        )
    should_submit = False
    if resume_safe and str(job.get("status")) in CONTINUOUS_ACTIVE_STATUSES:
        phase = str(job.get("phase") or "")
        if phase in SAFE_RECOVERY_PHASES:
            with _file_generation_jobs_lock:
                active_id = _active_job_for_story(
                    _active_continuous_generation_jobs, story_id
                )
                if not active_id:
                    _register_continuous_job(story_id, str(job["job_id"]))
                    should_submit = True
    if should_submit:
        _continuous_generation_executor.submit(
            _run_continuous_generation_job,
            str(job["job_id"]),
            project_id,
        )
    return job


# ---------------------------------------------------------------------------
# Continuation bootstrap
# ---------------------------------------------------------------------------


def _read_continuation_bootstrap_checkpoint(
    project_root: Path,
) -> dict[str, Any]:
    """Read the bootstrap checkpoint from disk.

    Plan rule: "Progress and artifacts survive reload." The
    endpoint must read the file every time so a route reload
    sees the same status the worker wrote. An in-memory cache
    is only an opportunistic accelerator and must not be the
    source of truth.
    """

    from packages.story_core.continuation_outline_bootstrap import (
        ContinuationOutlineBootstrapper,
    )

    return ContinuationOutlineBootstrapper(
        project_root=project_root,
        planning_generator=object(),
        rolling_generator=object(),
    ).read_checkpoint()


def _run_continuation_bootstrap_job(
    project_id: str,
    project_root: Path,
) -> None:
    """Background entry point: run the bootstrapper and update
    the cached status snapshot.
    """

    from packages.story_core.continuation_outline_bootstrap import (
        ContinuationOutlineBootstrapper,
        LLMRollingWindowGenerator,
        validate_continuation_bootstrap,
    )
    from packages.story_core.outline_planning_generation import (
        LLMOutlinePlanningGenerator,
    )

    try:
        planning = LLMOutlinePlanningGenerator()
        rolling = LLMRollingWindowGenerator()
        bootstrapper = ContinuationOutlineBootstrapper(
            project_root=project_root,
            planning_generator=planning,
            rolling_generator=rolling,
        )
        bootstrapper.run()
    except Exception:
        # Persist a failed status so the API surfaces a
        # stable error to the operator.
        with _continuation_bootstrap_lock:
            _continuation_bootstrap_checkpoints[project_id] = (
                _read_continuation_bootstrap_checkpoint(project_root)
            )
        return

    with _continuation_bootstrap_lock:
        _continuation_bootstrap_checkpoints[project_id] = (
            _read_continuation_bootstrap_checkpoint(project_root)
        )
    # Touch the validator so the result is part of the public
    # status surface.
    validate_continuation_bootstrap(project_root)


def enqueue_continuation_bootstrap(
    project_id: str,
    project_root: Path,
) -> dict[str, Any]:
    """Persist initial progress and submit one bootstrap worker."""

    from packages.story_core.continuation_outline_bootstrap import (
        ContinuationOutlineBootstrapper,
    )

    stripped = _strip_file_prefix(project_id)
    current = _read_continuation_bootstrap_checkpoint(project_root)
    bootstrapper = ContinuationOutlineBootstrapper(
        project_root=project_root,
        planning_generator=object(),
        rolling_generator=object(),
    )
    if (
        current.get("status") == "ready"
        and not bootstrapper.outline_foundation_needs_refresh()
    ):
        current = bootstrapper.refresh_ready_checkpoint(current)
        return {"status": "ready", "checkpoint": current}

    with _continuation_bootstrap_lock:
        cached = _continuation_bootstrap_checkpoints.get(stripped)
        if isinstance(cached, dict) and cached.get("status") in {"queued", "running"}:
            return {"status": "queued", "checkpoint": cached}

    checkpoint = bootstrapper.prepare()
    _continuation_bootstrap_executor.submit(
        _run_continuation_bootstrap_job,
        stripped,
        project_root,
    )
    with _continuation_bootstrap_lock:
        _continuation_bootstrap_checkpoints[stripped] = checkpoint
    return {"status": "queued", "checkpoint": checkpoint}


def init_file_project_routes() -> APIRouter:
    def schedule_upcoming_chapters(project_id: str, store: FileProjectStore) -> None:
        from packages.story_core.opening_build import runtime
        try:
            if runtime.enabled(store):
                start_opening_chapter_window(project_id)
            else:
                _queue_chapter_window(store)
        except Exception:
            # This follow-up runs after the chapter confirmation has committed.
            logging.getLogger(__name__).exception("Could not schedule chapter outlines for %s", project_id)

    register_file_project_outline_routes(
        router,
        store_for=_store_for,
        planning_generator=lambda: outline_planning_generator,
        assert_mutation_allowed=_assert_file_project_lifecycle_mutation_allowed,
    )
    register_file_project_candidate_routes(
        router,
        store_for=_store_for,
        assert_mutation_allowed=_assert_candidate_mutation_allowed,
        project_payload=_project_payload,
        story_payload=_story_payload,
        chapter_confirmed=schedule_upcoming_chapters,
    )

    @router.post("/book-dissection/reference")
    def dissect_book_reference(payload: BookDissectionReferenceRequest) -> dict[str, Any]:
        try:
            return dissect_reference_text(payload.text, genre=payload.genre, focus=payload.focus)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/file-projects")
    def list_file_projects(
        lifecycle: Literal["active", "archived", "trashed"] = "active",
    ) -> list[dict[str, Any]]:
        return [_summary_payload(store) for store in _stores(lifecycle=lifecycle)]

    @router.get("/publication-platforms")
    def list_publication_platforms() -> list[dict[str, Any]]:
        return [platform.option() for platform in PUBLICATION_PLATFORMS.values()]

    @router.post("/file-projects", status_code=201)
    def create_new_file_project(payload: FileProjectCreateSpec) -> dict[str, Any]:
        try:
            created = create_file_project(_export_root(), payload)
        except (ValueError, FileExistsError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {**_project_payload(FileProjectStore(created.root)), "next_path": created.next_path}

    @router.get("/file-projects/{project_id}")
    def get_file_project(project_id: str) -> dict[str, Any]:
        return _project_payload(_store_for(project_id))

    @router.post("/file-projects/{project_id}/publishing/synopsis")
    def generate_file_project_synopsis(
        project_id: str,
        payload: PublishingGenerationRequest,
    ) -> dict[str, Any]:
        store = _store_for(project_id)
        existing = store.publishing_assets()
        synopsis_snapshot = existing.get("synopsis") if isinstance(existing.get("synopsis"), dict) else None
        if (
            payload.expected_synopsis_version is not None
            and _publishing_asset_version(synopsis_snapshot) != payload.expected_synopsis_version
        ):
            raise HTTPException(status_code=409, detail="publishing_asset_stale_synopsis")
        try:
            context = _publishing_context_for(store)
            generated = FanqieSynopsis.model_validate(
                synopsis_generator.generate(
                    context,
                    resolve_stage_runtime("planner"),
                    guidance=payload.guidance,
                )
            )
            saved = store.save_synopsis(
                {
                    **generated.model_dump(mode="json"),
                    "format": context.publication_platform_id or "fanqie",
                    "updated_at": _now_iso(),
                },
                expected_synopsis=synopsis_snapshot,
            )
        except ValueError as exc:
            if str(exc) == "publishing_asset_stale_synopsis":
                raise HTTPException(status_code=409, detail="publishing_asset_stale_synopsis") from exc
            if str(exc) == "publishing_asset_write_failed":
                raise _publishing_write_error(exc) from exc
            if str(exc) == "synopsis_generation_invalid":
                raise HTTPException(status_code=502, detail="synopsis_generation_invalid") from exc
            raise HTTPException(status_code=502, detail="synopsis_generation_failed") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail="synopsis_generation_failed") from exc
        return {"synopsis": _public_synopsis(saved.get("synopsis"))}

    @router.put("/file-projects/{project_id}/publishing/synopsis")
    def update_file_project_synopsis(
        project_id: str,
        payload: SynopsisUpdateRequest,
    ) -> dict[str, Any]:
        store = _store_for(project_id)
        current_synopsis = store.publishing_assets().get("synopsis")
        if (
            payload.expected_version is not None
            and _publishing_asset_version(current_synopsis) != payload.expected_version
        ):
            raise HTTPException(status_code=409, detail="publishing_asset_stale_synopsis")
        try:
            synopsis_payload = {
                "tags": payload.tags,
                "body": payload.body,
                "format": store.project().get("publication_platform_id") or "fanqie",
                "updated_at": _now_iso(),
            }
            if payload.expected_version is not None:
                saved = store.save_synopsis(
                    synopsis_payload,
                    expected_synopsis=current_synopsis,
                )
            else:
                saved = store.save_synopsis(synopsis_payload)
        except ValueError as exc:
            raise _publishing_write_error(exc) from exc
        return {"synopsis": _public_synopsis(saved.get("synopsis"))}

    @router.post("/file-projects/{project_id}/publishing/cover")
    def generate_file_project_cover(
        project_id: str,
        payload: PublishingGenerationRequest,
    ) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            cover_title = _cover_title(store)
            existing = store.publishing_assets()
            cover_snapshot = str((existing.get("cover") or {}).get("prompt") or "")
            current_cover = existing.get("cover")
            if (
                payload.expected_cover_version is not None
                and _publishing_asset_version(current_cover) != payload.expected_cover_version
            ):
                raise ValueError("publishing_asset_stale_cover")
            if payload.expected_cover_title is not None and payload.expected_cover_title != cover_title:
                raise ValueError("publishing_asset_stale_cover")
            synopsis = existing.get("synopsis") if isinstance(existing.get("synopsis"), dict) else {}
            prompt = cover_prompt_generator.generate(
                _publishing_context_for(store),
                resolve_stage_runtime("planner"),
                visual_hook=str(synopsis.get("visual_hook") or ""),
                guidance=payload.guidance,
            )
            prompt_state = store.save_cover_prompt(prompt, expected_prompt=cover_snapshot)
        except ValueError as exc:
            if str(exc) == "publishing_asset_stale_cover":
                raise HTTPException(status_code=409, detail="publishing_asset_stale_cover") from exc
            if str(exc) == "publishing_asset_write_failed":
                raise _publishing_write_error(exc) from exc
            if str(exc) in {"cover_title_invalid", "cover_title_required", "cover_title_too_long"}:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            raise HTTPException(status_code=502, detail="cover_prompt_generation_failed") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail="cover_prompt_generation_failed") from exc

        try:
            image_runtime = resolve_image_runtime()
        except ImageRuntimeConfigurationError:
            return {
                "status": "prompt_ready",
                "reason": "image_provider_not_configured",
                "cover": prompt_state.get("cover"),
            }

        try:
            base_image = cover_image_provider.generate(prompt, image_runtime)
            rendered_image = render_cover(base_image, cover_title)
        except Exception as exc:
            if str(exc) == "cover_font_unavailable":
                try:
                    store.save_cover_base(prompt=prompt, base_image=base_image, model=image_runtime.model, expected_prompt=prompt, expected_title=cover_title)
                except (UnboundLocalError, ValueError) as write_exc:
                    if isinstance(write_exc, ValueError):
                        if str(write_exc) == "publishing_asset_stale_cover":
                            raise HTTPException(status_code=409, detail="publishing_asset_stale_cover") from write_exc
                        raise _publishing_write_error(write_exc) from write_exc
                raise _cover_error(exc) from exc
            mapped = _cover_error(exc)
            raise HTTPException(
                status_code=mapped.status_code,
                detail={
                    "code": str(mapped.detail),
                    "phase": "image",
                    "prompt_saved": True,
                    "cover": prompt_state.get("cover"),
                },
            ) from exc
        try:
            saved = store.save_cover(
                prompt=prompt,
                base_image=base_image,
                rendered_image=rendered_image,
                model=image_runtime.model,
                expected_prompt=prompt,
                expected_title=cover_title,
                rendered_title=cover_title,
            )
        except ValueError as exc:
            if str(exc) == "publishing_asset_stale_cover":
                raise HTTPException(status_code=409, detail="publishing_asset_stale_cover") from exc
            raise _publishing_write_error(exc) from exc
        return {"status": "ready", "cover": saved.get("cover")}

    @router.put("/file-projects/{project_id}/publishing/cover-prompt")
    def update_file_project_cover_prompt(
        project_id: str,
        payload: CoverPromptUpdateRequest,
    ) -> dict[str, Any]:
        try:
            saved = _store_for(project_id).save_cover_prompt(payload.prompt)
        except ValueError as exc:
            raise _publishing_write_error(exc) from exc
        return {"cover": saved.get("cover")}

    @router.post("/file-projects/{project_id}/publishing/cover/render-image")
    def render_file_project_cover_image(project_id: str) -> dict[str, Any]:
        """Render from the saved human-approved prompt without invoking the text model."""
        store = _store_for(project_id)
        existing = store.publishing_assets()
        cover = existing.get("cover") if isinstance(existing.get("cover"), dict) else {}
        prompt = str(cover.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(status_code=404, detail="cover_prompt_not_found")
        try:
            cover_title = _cover_title(store)
        except ValueError as exc:
            if str(exc) in {"cover_title_invalid", "cover_title_required", "cover_title_too_long"}:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            raise HTTPException(status_code=500, detail="publishing_asset_read_failed") from exc
        try:
            image_runtime = resolve_image_runtime()
        except ImageRuntimeConfigurationError:
            return {
                "status": "prompt_ready",
                "reason": "image_provider_not_configured",
                "cover": cover,
            }
        try:
            base_image = cover_image_provider.generate(prompt, image_runtime)
            rendered_image = render_cover(base_image, cover_title)
        except Exception as exc:
            if str(exc) == "cover_font_unavailable":
                try:
                    store.save_cover_base(prompt=prompt, base_image=base_image, model=image_runtime.model, expected_prompt=prompt, expected_title=cover_title)
                except (UnboundLocalError, ValueError) as write_exc:
                    if isinstance(write_exc, ValueError):
                        if str(write_exc) == "publishing_asset_stale_cover":
                            raise HTTPException(status_code=409, detail="publishing_asset_stale_cover") from write_exc
                        raise _publishing_write_error(write_exc) from write_exc
                raise _cover_error(exc) from exc
            raise _cover_error(exc) from exc
        try:
            saved = store.save_cover(
                prompt=prompt,
                base_image=base_image,
                rendered_image=rendered_image,
                model=image_runtime.model,
                expected_prompt=prompt,
                expected_title=cover_title,
                rendered_title=cover_title,
            )
        except ValueError as exc:
            if str(exc) == "publishing_asset_stale_cover":
                raise HTTPException(status_code=409, detail="publishing_asset_stale_cover") from exc
            raise _publishing_write_error(exc) from exc
        return {"status": "ready", "cover": saved.get("cover")}

    @router.post("/file-projects/{project_id}/publishing/cover/render-title")
    def render_file_project_cover_title(project_id: str) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            cover_title = _cover_title(store)
            base_snapshot = store.read_cover_base()
        except ValueError as exc:
            if str(exc) in {"cover_title_invalid", "cover_title_required", "cover_title_too_long"}:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            raise HTTPException(status_code=500, detail="publishing_asset_read_failed") from exc
        if base_snapshot is None:
            raise HTTPException(status_code=404, detail="cover_base_not_found")
        base_image, base_version = base_snapshot
        try:
            rendered = render_cover(base_image, cover_title)
        except Exception as exc:
            raise _cover_error(exc) from exc
        try:
            saved = store.save_rendered_cover(rendered, expected_base_version=base_version, expected_title=cover_title, rendered_title=cover_title)
        except ValueError as exc:
            if str(exc) == "publishing_asset_stale_base":
                raise HTTPException(status_code=409, detail="publishing_asset_stale_base") from exc
            if str(exc) == "publishing_asset_stale_cover":
                raise HTTPException(status_code=409, detail="publishing_asset_stale_cover") from exc
            raise _publishing_write_error(exc) from exc
        return {"status": "ready", "cover": saved.get("cover")}

    @router.get("/file-projects/{project_id}/publishing/cover.png")
    def get_file_project_cover(project_id: str, request: Request, download: int = 0) -> Response:
        store = _store_for(project_id)
        cover = store.publishing_assets().get("cover") or {}
        if not isinstance(cover, dict) or cover.get("rendered_path") != "assets/cover.png":
            raise HTTPException(status_code=404, detail="cover_not_found")
        try:
            image = store.read_rendered_cover()
        except ValueError as exc:
            raise HTTPException(status_code=500, detail="publishing_asset_read_failed") from exc
        if image is None:
            raise HTTPException(status_code=404, detail="cover_not_found")
        etag = f'"{sha256(image).hexdigest()}"'
        if _if_none_match_matches(request.headers.get("if-none-match", ""), etag):
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, max-age=0, must-revalidate"})
        filename = re.sub(r"[^A-Za-z0-9._-]+", "-", _display_title(store.project(), store.state(), store.summary(), "cover"))
        headers = {"ETag": etag, "Cache-Control": "private, max-age=0, must-revalidate"}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{filename or "cover"}.png"'
        else:
            headers["Content-Disposition"] = "inline"
        return Response(content=image, media_type="image/png", headers=headers)


    @router.post("/file-projects/{project_id}/archive")
    def archive_file_project(project_id: str) -> dict[str, Any]:
        store = _store_for(project_id)
        _assert_file_project_lifecycle_mutation_allowed(store)
        return _file_project_lifecycle_payload(archive_project(store))

    @router.post("/file-projects/{project_id}/trash")
    def trash_file_project(project_id: str) -> dict[str, Any]:
        store = _store_for(project_id)
        _assert_file_project_lifecycle_mutation_allowed(store)
        try:
            moved_store = trash_project(store, export_root=_export_root(), move=shutil.move)
        except FileProjectLifecycleError as exc:
            _raise_file_project_lifecycle_error(exc)
        return _file_project_lifecycle_payload(moved_store)

    @router.post("/file-projects/{project_id}/restore")
    def restore_file_project(project_id: str) -> dict[str, Any]:
        try:
            active_store = _store_for(project_id)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            active_store = None
        if active_store is not None:
            _assert_file_project_lifecycle_mutation_allowed(active_store)
            return _file_project_lifecycle_payload(activate_project(active_store))

        store = _trashed_store_for(project_id)
        _assert_file_project_lifecycle_mutation_allowed(store)
        try:
            restored_store = restore_project(store, export_root=_export_root(), move=shutil.move)
        except FileProjectLifecycleError as exc:
            _raise_file_project_lifecycle_error(exc)
        return _file_project_lifecycle_payload(restored_store)

    @router.delete("/file-projects/{project_id}")
    def delete_file_project(project_id: str, confirm_title: str) -> dict[str, Any]:
        store = _trashed_store_for(project_id)
        _assert_file_project_lifecycle_mutation_allowed(store)
        story_id = _story_id_for(store)
        try:
            delete_trashed_project(
                store,
                export_root=_export_root(),
                confirmation_title=confirm_title,
                actual_title=_display_title(store.project(), store.state(), store.summary(), store.root.name),
                remove_tree=shutil.rmtree,
            )
        except FileProjectLifecycleError as exc:
            _raise_file_project_lifecycle_error(exc)
        return {"deleted": True, "project_id": project_id, "deleted_story_ids": [story_id]}

    @router.get("/file-projects/{project_id}/opening-directions")
    def get_opening_directions(project_id: str) -> dict[str, Any]:
        return _store_for(project_id).opening_setup()

    @router.post("/file-projects/{project_id}/opening-directions")
    def generate_opening_directions(
        project_id: str,
        payload: OpeningDirectionGenerationRequest | None = None,
    ) -> dict[str, Any]:
        try:
            guidance = payload.guidance if payload is not None else ""
            return _store_for(project_id).generate_opening_directions(
                opening_direction_generator,
                guidance=guidance,
            )
        except ValueError as exc:
            status_code = 502 if str(exc) == "opening_direction_generation_failed" else 422
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    @router.post("/file-projects/{project_id}/opening-directions/{direction_id}/select")
    def select_opening_direction(project_id: str, direction_id: str) -> dict[str, Any]:
        try:
            return _store_for(project_id).select_opening_direction(direction_id)
        except KeyError as exc:
            detail = str(exc.args[0]) if exc.args else "direction_not_found"
            raise HTTPException(status_code=404, detail=detail) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/file-projects/{project_id}/story-core")
    def get_file_project_story_core(project_id: str) -> dict[str, Any]:
        try:
            return _store_for(project_id).story_core()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.put("/file-projects/{project_id}/story-core")
    def update_file_project_story_core(
        project_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return _store_for(project_id).update_story_core(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/file-projects/{project_id}/continuation-bootstrap")
    def start_continuation_bootstrap(
        project_id: str, response: Response
    ) -> dict[str, Any]:
        """Enqueue the continuation bootstrap for a file project.

        Plan rule: the bootstrap runs in a dedicated single-worker
        executor; the route returns 202 immediately so a refresh
        does not block on the model. A duplicate call short-
        circuits when the persisted checkpoint is already
        ``ready`` and returns 200 so the operator can tell
        the difference between ``enqueued`` and ``no-op``.
        """

        store = _store_for(project_id)
        result = enqueue_continuation_bootstrap(project_id, store.root)
        if result["status"] == "ready":
            response.status_code = status.HTTP_200_OK
            return result
        response.status_code = status.HTTP_202_ACCEPTED
        return result

    @router.get("/file-projects/{project_id}/continuation-bootstrap")
    def get_continuation_bootstrap(project_id: str) -> dict[str, Any]:
        """Return the persisted bootstrap status.

        Plan rule: the status comes from disk, not from
        transient route memory, so a page reload never loses
        progress.
        """

        store = _store_for(project_id)
        return _read_continuation_bootstrap_checkpoint(store.root)

    @router.post("/file-projects/{project_id}/enrich-world")
    def enrich_file_project_world(project_id: str) -> dict[str, object]:
        # Plan rule (Round 11): the legacy synchronous
        # ``/enrich-world`` used to race with the new
        # ``/world-build-jobs`` entry point because they were
        # guarded by different locks.  The new job entry already
        # enforces the "one writer per project" invariant
        # atomically, so the legacy route now just delegates to
        # it.  Clients that need the synchronous result should
        # poll
        # ``GET /file-projects/{id}/world-build-jobs/{job_id}``
        # until ``status`` reaches ``completed``.
        if _has_active_world_build_job(project_id):
            raise HTTPException(status_code=409, detail="world_build_in_progress")
        return _start_world_build_job(project_id)

    def _build_workbench_context(project_id: str):
        from packages.story_core.opening_build.runtime import graph_for, validators_for

        store = _store_for(project_id)
        project = store.project()
        graph = graph_for(store, NovelProject.model_validate(project))
        build_store = store.build_graph_store()
        state = build_store.read_state()
        if state is None:
            raise HTTPException(status_code=409, detail="build_graph_not_initialized")
        if (
            state.graph_id != graph.definition.graph_id
            or set(state.tasks) != set(graph.definition.tasks_by_id)
            or state.definition_fingerprint != graph.definition.definition_fingerprint
        ):
            raise HTTPException(status_code=409, detail="build_graph_state_mismatch")
        from packages.story_core.world_build.validators import make_world_validators

        service = store.build_graph_service(
            graph.definition,
            validators=validators_for(store, NovelProject.model_validate(project)),
        )
        return store, project, graph, build_store, state, service

    def _workbench_preflight_for_artifact(store, artifact, read_log=None):
        call_id = str(getattr(artifact, "prompt_call_id", "") or "")
        if not call_id:
            return None
        try:
            record = (read_log() if read_log else store.prompt_call_log()).get(call_id)
        except Exception:
            return None
        report = record.get("preflight_report") if isinstance(record, Mapping) else None
        return dict(report) if isinstance(report, Mapping) else None

    def _workbench_materialization_status(build_store, state, project_store=None) -> str:
        execution_started = False
        snapshot_store = getattr(build_store, "snapshot_store", None)
        root = getattr(build_store, "root", None)
        if snapshot_store is None or root is None:
            return "not_materialized"
        marker = snapshot_store.read_json(root / ".webnovel" / "build_graph_materialization.json", None)
        if not isinstance(marker, dict):
            return "not_materialized"
        if project_store is not None:
            from packages.story_core.opening_build.runtime import enabled, settings, source_revision
            if enabled(project_store):
                config = settings(project_store)
                execution = config.get("execution")
                if execution:
                    from packages.story_core.opening_build.execution import source_fingerprint
                    if execution.get("source_fingerprint") != source_fingerprint(project_store) or execution.get("graph_revision") != state.graph_revision:
                        return "outdated"
                    execution_started = True
                elif config.get("sync_pending") or config.get("source_revision") != source_revision(project_store):
                    return "outdated"
        if marker.get("graph_id") != state.graph_id:
            return "outdated"
        recorded = marker.get("artifact_revisions")
        if not isinstance(recorded, dict):
            return "outdated"
        current_revisions = {
            task_id: task.current_artifact_revision
            for task_id, task in state.tasks.items()
            if task.status in {"completed", "running"} and task.current_artifact_revision is not None
        }
        try:
            marker_revisions = {str(task_id): int(revision) for task_id, revision in recorded.items()}
        except (TypeError, ValueError):
            return "outdated"
        if marker_revisions != current_revisions:
            return "outdated"
        if any(
            task.status not in {"completed", "running"}
            or (task.status == "running" and task.current_artifact_revision is None)
            for task in state.tasks.values()
        ):
            return "outdated"
        return "in_use" if execution_started else "current"

    def _assert_workbench_planning_task_writable(store, task_id: str) -> None:
        # Call under project_update_lock, before a run or artifact can be written.
        from packages.story_core.opening_build.runtime import enabled, settings, assert_planning_sources_current

        if not enabled(store):
            return
        config = settings(store)
        if config.get("execution"):
            pending = config.get("pending_extension") or {}
            future_tasks = {
                f"chapter_outline_{number}"
                for number in range(max(pending.get("start_chapter", 1), pending.get("published_through", 0) + 1), pending.get("end_chapter", 0) + 1)
            }
            if task_id not in future_tasks:
                raise HTTPException(status_code=403, detail="opening_consumed_planning_locked")
        try:
            assert_planning_sources_current(store)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _invalidate_workbench_readiness(store, project: dict[str, Any]) -> None:
        from packages.story_core.opening_build.runtime import enabled, assert_planning_sources_current
        if enabled(store):
            try:
                assert_planning_sources_current(store)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        if project.get("pipeline_stage") == "environment_ready":
            # Demote first so a crash can only leave a conservatively unready project.
            store.update_project({"pipeline_stage": "world_ready"})

    def _publish_manual_chapter(store, service, task_id):
        if task_id.startswith("chapter_outline_"):
            from packages.story_core.opening_build.runtime import publish_ready_chapter
            with project_update_lock(store.root):
                publish_ready_chapter(store, service.inspect_graph())

    def _workbench_before_commit(store, service, run, base_task_state, expected_project_revision):
        # Called only under commit_run's project lock, before artifact persistence.
        if expected_project_revision is not None and _project_world_revision(store) != expected_project_revision:
            try:
                service.conflict_run(run.run_id, preserve_task_state=base_task_state)
            except BuildRunConflict:
                pass
            raise HTTPException(status_code=409, detail="project_world_changed")
        _invalidate_workbench_readiness(store, store.project())

    def _call_workbench_model(store, task_id: str, prompt: str, max_tokens: int, *, operation: str):
        request = _workbench_model_request(task_id, prompt, max_tokens, operation=operation)
        recorder = None
        call_id = None
        settings_snapshot = None
        try:
            recorder = store.prompt_call_log()
            settings_snapshot = resolve_stage_runtime("planner")
            call_id = recorder.start(
                chapter_number=0,
                stage="planner",
                agent=request.operation,
                user_prompt=request.prompt,
                system_prompt=request.system_prompt,
                provider=str(getattr(settings_snapshot, "provider_id", "") or ""),
                protocol=str(getattr(settings_snapshot, "protocol", "") or ""),
                model=str(getattr(settings_snapshot, "model", "") or ""),
                temperature=getattr(settings_snapshot, "temperature", None),
                requested_max_tokens=request.max_tokens,
                json_mode=True,
            )
        except Exception:
            recorder = None
            call_id = None
        try:
            if settings_snapshot is None:
                from packages.story_core.model_gateway import ModelResponse

                response = replace(
                    ModelResponse.failure(request, "runtime_configuration_unavailable"),
                    preflight_report={
                        "schema_version": "model-preflight/v1",
                        "status": "BLOCKED",
                        "reason": "runtime_configuration_unavailable",
                        "repair_actions": ["检查该阶段的 provider、模型和连接配置后重试。"],
                    },
                )
            elif callable(getattr(shuangwen_model_gateway, "complete_resolved", None)):
                response = shuangwen_model_gateway.complete_resolved(settings_snapshot, request)
            else:
                response = shuangwen_model_gateway.complete_stage("planner", request)
        except Exception:
            from packages.story_core.model_gateway import ModelResponse
            response = ModelResponse.failure(request, "model_call_failed")
        if recorder is not None and call_id:
            try:
                recorder.finish(
                    call_id,
                    status="success" if getattr(response, "ok", False) else "error",
                    provider=str(getattr(response, "provider", "") or ""),
                    model=str(getattr(response, "resolved_model", "") or getattr(response, "model", "") or ""),
                    resolved_model=str(getattr(response, "resolved_model", "") or ""),
                    output=str(getattr(response, "text", "") or "") if getattr(response, "ok", False) else "",
                    error=str(getattr(response, "error", "") or "model_call_failed") if not getattr(response, "ok", False) else "",
                    temperature_omitted=bool(getattr(response, "temperature_omitted", False)),
                    raw=getattr(response, "raw", None),
                    usage=getattr(response, "usage", None),
                    preflight_report=getattr(response, "preflight_report", None),
                )
            except Exception:
                pass
        return response, call_id

    def _workbench_model_request(task_id: str, prompt: str, max_tokens: int, *, operation: str):
        from packages.story_core.model_gateway import ModelRequest

        return ModelRequest(
            prompt=prompt,
            system_prompt="You are a senior Chinese webnovel worldbuilding editor. Return JSON only.",
            provider="",
            model="",
            operation=f"workbench_{operation}_{task_id}",
            max_tokens=max_tokens,
            json_mode=True,
            metadata={"reasoning_effort": "low", "enable_thinking": False, "world_build_task": task_id, "stream": False},
        )

    def _preflight_workbench_model(task_id: str, prompt: str, max_tokens: int, *, operation: str):
        request = _workbench_model_request(task_id, prompt, max_tokens, operation=operation)
        settings_snapshot = resolve_stage_runtime("planner")
        if callable(getattr(shuangwen_model_gateway, "preflight_resolved", None)):
            return shuangwen_model_gateway.preflight_resolved(settings_snapshot, request)
        if callable(getattr(shuangwen_model_gateway, "preflight_stage", None)):
            return shuangwen_model_gateway.preflight_stage(
                "planner", request, runtime_settings=settings_snapshot
            )
        raise RuntimeError("model_preflight_unavailable")

    def _build_workbench_repair_prompt(store, project, graph, service, task_id: str, task_state, artifact):
        from copy import deepcopy

        from packages.story_core.world_build.power_repairs import (
            power_path_repair_scope,
            raw_power_spec_from_artifacts,
        )
        from packages.story_core.world_build.tasks import (
            build_input_contract,
            build_power_path_repair_prompt,
            build_task_prompt,
            repair_fields_for_diagnostics,
        )

        project_model = NovelProject.model_validate(project)
        artifact = deepcopy(artifact)
        diagnostics = tuple(task_state.diagnostics)
        if not diagnostics:
            diagnostics = service.validate(
                task_id, artifact.payload, requested_writes=graph.definition.tasks_by_id[task_id].owns
            ).diagnostics
        if not diagnostics:
            diagnostics = (BuildDiagnostic(
                "repair.user_requested", "payload", "user requested a repair of the current artifact"
            ),)
        contract = deepcopy(build_input_contract(project_model, graph, service, task_id))
        repair_fields = repair_fields_for_diagnostics(graph.spec(task_id), diagnostics)
        if repair_fields is None and graph.spec(task_id).output_fields:
            repair_fields = tuple(graph.spec(task_id).output_fields)
        path_scope = None
        if task_id == "power_system_paths":
            path_scope = power_path_repair_scope(
                artifact.payload,
                diagnostics,
                project_model,
                raw_spec=raw_power_spec_from_artifacts(service),
                progression_mode=graph.power_progression_mode,
            )
            if not path_scope.has_mutations:
                diagnostics = (BuildDiagnostic(
                    "task.repair_scope_unresolved", "paths",
                    "current diagnostics do not identify a safe power path repair scope",
                ),)
                prompt = ""
            else:
                prompt = build_power_path_repair_prompt(
                    graph, task_id, contract, repair_candidate=artifact.payload,
                    diagnostics=diagnostics, scope=path_scope,
                )
        else:
            prompt = build_task_prompt(
                graph, task_id, contract, repair_candidate=artifact.payload,
                diagnostics=diagnostics, repair_fields=repair_fields,
            )
        return {
            "project_model": project_model,
            "artifact": artifact,
            "diagnostics": diagnostics,
            "contract": contract,
            "repair_fields": repair_fields,
            "path_scope": path_scope,
            "prompt": prompt,
        }

    def _workbench_model_failure_diagnostic(operation: str, task_id: str, response: Any) -> BuildDiagnostic:
        report = getattr(response, "preflight_report", None)
        if isinstance(report, dict) and report.get("status") in {"BLOCKED", "SPLIT"}:
            status = str(report.get("status")).lower()
            reason = str(report.get("reason") or "request_not_ready")
            messages = {
                "required_capability_unsupported": "所选模型明确不支持此任务的必需输出能力；正式结果保持不变。",
                "context_limit_unknown_or_optional_context_not_declared": "上下文限额未知，且请求没有可安全裁减的 optional 输入；正式结果保持不变。",
                "required_context_over_limit": "必要上下文超过模型限额；必要事实和执行契约未被裁减。",
                "required_input_over_limit": "必要输入超过模型输入限额；必要事实和执行契约未被裁减。",
                "max_output_limit_exceeded": "任务要求的输出预算超过模型输出限额；正式结果保持不变。",
            }
            return BuildDiagnostic(
                f"model.preflight_{status}",
                f"tasks.{task_id}",
                messages.get(reason, f"模型预检未通过（{reason}）；正式结果保持不变。"),
                details={"preflight": report},
            )
        return BuildDiagnostic(
            f"model.{operation}_request_failed",
            f"tasks.{task_id}",
            "model request failed; the current artifact was kept",
            details={"preflight": report} if isinstance(report, dict) else {},
        )

    @router.get("/file-projects/{project_id}/build-graph")
    def get_file_project_build_graph(project_id: str) -> dict[str, Any]:
        """Return a read-only projection of the persisted production Build Graph."""

        from packages.story_core.opening_build.runtime import graph_for, enabled, settings, next_chapter_window

        store = _store_for(project_id)
        project = store.project()
        graph = graph_for(store, NovelProject.model_validate(project))
        build_store = store.build_graph_store()
        state = build_store.read_state()
        if state is None:
            return {
                "schema_version": "build-workbench/v1",
                "initialized": False,
                "graph_id": graph.definition.graph_id,
                "graph_revision": None,
                "pipeline_stage": project.get("pipeline_stage"),
                "tasks": [],
            }

        if (
            state.graph_id != graph.definition.graph_id
            or set(state.tasks) != set(graph.definition.tasks_by_id)
            or state.definition_fingerprint != graph.definition.definition_fingerprint
        ):
            raise HTTPException(status_code=409, detail="build_graph_state_mismatch")

        tasks: list[dict[str, Any]] = []
        prompt_log = None

        def read_log():
            nonlocal prompt_log
            if prompt_log is None:
                prompt_log = store.prompt_call_log()
            return prompt_log

        for task in graph.definition.tasks:
            task_state = state.tasks[task.task_id]
            revision = task_state.current_artifact_revision
            artifact = build_store.read_artifact(task.task_id, revision) if revision is not None else None
            if revision is not None and artifact is None:
                raise HTTPException(status_code=409, detail="build_graph_artifact_missing")
            tasks.append(
                {
                    "task_id": task.task_id,
                    "title": task.title,
                    "status": task_state.status,
                    "dependencies": list(task.dependencies),
                    "reads": list(task.reads),
                    "owns": list(task.owns),
                    "artifact_revision": revision,
                    "artifact_source": artifact.source if artifact else None,
                    "validation_status": task_state.validation_status,
                    "diagnostics": [item.to_dict() for item in task_state.diagnostics],
                    "provider": artifact.provider if artifact else None,
                    "model": artifact.model if artifact else None,
                    "prompt_call_id": artifact.prompt_call_id if artifact else None,
                    "preflight_report": _workbench_preflight_for_artifact(store, artifact, read_log) if artifact else None,
                }
            )

        opening_config = settings(store) if enabled(store) else {}
        confirmed_through = int(store.state().get("current_chapter") or 0) if opening_config.get("execution") else 0
        materialization_status = _workbench_materialization_status(build_store, state, store)
        window = next_chapter_window(store) if materialization_status == "in_use" else None
        return {
            "schema_version": "build-workbench/v1",
            "initialized": True,
            "opening_graph": bool(opening_config),
            "opening_chapter_count": opening_config.get("chapter_count", 3) if opening_config else None,
            "opening_execution_started": bool(opening_config.get("execution")),
            "opening_planning_pending": bool(opening_config.get("pending_extension")),
            "opening_plan_versions": [
                {key: version[key] for key in ("version", "start_chapter", "end_chapter", "graph_revision")}
                for version in opening_config.get("plan_versions", [])
            ],
            "opening_confirmed_through": confirmed_through,
            "opening_next_volume_available": bool(window and window["next_volume"]),
            "opening_next_chapter_window": window,
            "graph_id": state.graph_id,
            "graph_revision": state.graph_revision,
            "pipeline_stage": project.get("pipeline_stage"),
            "materialization_status": materialization_status,
            "tasks": tasks,
        }

    @router.post("/file-projects/{project_id}/build-graph/opening")
    def activate_file_project_opening_graph(project_id: str, request: BuildWorkbenchOpeningRequest):
        from packages.story_core.opening_build.runtime import activate
        store = _store_for(project_id)
        # Serialize Opening activation with generation job creation. A queued
        # prose worker must not become a confirmed-chapter writer after the
        # project crosses the manual-confirmation boundary.
        with _file_generation_jobs_lock:
            if _normal_generation_active_locked(store) or _continuous_generation_active_locked(store):
                raise HTTPException(status_code=409, detail="project_generation_in_progress")
            with _world_build_jobs_lock:
                if _has_active_world_build_job(_strip_file_prefix(project_id)) or _has_active_build_orchestration_job(_strip_file_prefix(project_id)):
                    raise HTTPException(status_code=409, detail="build_run_in_progress")
                try:
                    activate(store, request.expected_graph_revision)
                except ValueError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
        return get_file_project_build_graph(project_id)

    @router.post("/file-projects/{project_id}/build-graph/opening/input")
    def sync_file_project_opening_input(project_id: str, request: BuildWorkbenchOpeningRequest):
        from packages.story_core.opening_build.runtime import sync_input
        with _world_build_jobs_lock:
            if _has_active_world_build_job(_strip_file_prefix(project_id)) or _has_active_build_orchestration_job(_strip_file_prefix(project_id)):
                raise HTTPException(status_code=409, detail="build_run_in_progress")
            try:
                sync_input(_store_for(project_id), request.expected_graph_revision)
            except (ValueError, BuildGraphError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return get_file_project_build_graph(project_id)

    @router.post("/file-projects/{project_id}/build-graph/opening/volume-detail")
    def extend_file_project_opening_volume(project_id: str, request: BuildWorkbenchOpeningRequest):
        from packages.story_core.opening_build.runtime import extend_chapter_window
        with _world_build_jobs_lock:
            if _has_active_world_build_job(_strip_file_prefix(project_id)) or _has_active_build_orchestration_job(_strip_file_prefix(project_id)):
                raise HTTPException(status_code=409, detail="build_run_in_progress")
            try:
                extend_chapter_window(_store_for(project_id), request.expected_graph_revision)
            except (ValueError, BuildGraphError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return get_file_project_build_graph(project_id)

    @router.post("/file-projects/{project_id}/build-graph/opening/next-volume")
    def extend_file_project_next_volume(project_id: str, request: BuildWorkbenchOpeningRequest):
        from packages.story_core.opening_build.runtime import extend_chapter_window

        with _world_build_jobs_lock:
            if _has_active_world_build_job(_strip_file_prefix(project_id)) or _has_active_build_orchestration_job(_strip_file_prefix(project_id)):
                raise HTTPException(status_code=409, detail="build_run_in_progress")
            try:
                extend_chapter_window(_store_for(project_id), request.expected_graph_revision, next_volume_only=True)
            except (ValueError, BuildGraphError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        return get_file_project_build_graph(project_id)

    def start_opening_chapter_window(project_id: str, expected_graph_revision: int | None = None):
        from packages.story_core.opening_build.runtime import extend_chapter_window, next_chapter_window, publish_ready_chapter, settings

        store = _store_for(project_id)
        with project_update_lock(store.root):
            if (settings(store) or {}).get("pending_extension"):
                state = store.build_graph_store().read_state()
                if expected_graph_revision is not None and state.graph_revision != expected_graph_revision:
                    raise HTTPException(status_code=409, detail="build_graph_changed")
                publish_ready_chapter(store, state)
        with _world_build_jobs_lock:
            config = settings(store) or {}
            if not config.get("pending_extension") and not next_chapter_window(store):
                return None
            if _has_active_build_orchestration_job(project_id):
                active_id = _active_build_orchestration_jobs[_strip_file_prefix(project_id)]
                return _build_orchestration_job_response(_build_orchestration_jobs[active_id])
            if _has_active_world_build_job(project_id):
                raise HTTPException(status_code=409, detail="world_build_in_progress")
            revision = expected_graph_revision
            if revision is None:
                revision = store.build_graph_store().read_state().graph_revision
            try:
                extend_chapter_window(store, revision)
            except (ValueError, BuildGraphError) as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return start_file_project_build_orchestration(project_id, BuildWorkbenchOrchestrationRequest(mode="continue"))

    @router.post("/file-projects/{project_id}/build-graph/opening/chapter-window")
    def prepare_file_project_opening_chapter_window(project_id: str, request: BuildWorkbenchOpeningRequest):
        return start_opening_chapter_window(project_id, request.expected_graph_revision) or {"status": "current"}

    @router.get("/file-projects/{project_id}/build-graph/tasks/{task_id}")
    def get_file_project_build_graph_task(project_id: str, task_id: str) -> dict[str, Any]:
        try:
            store, _project, graph, build_store, state, _service = _build_workbench_context(project_id)
        except BuildGraphError as exc:
            raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
        task = graph.definition.tasks_by_id.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="build_task_not_found")
        task_state = state.tasks[task_id]
        revision = task_state.current_artifact_revision
        artifact = build_store.read_artifact(task_id, revision) if revision is not None else None
        if revision is not None and artifact is None:
            raise HTTPException(status_code=409, detail="build_graph_artifact_missing")
        materialization = store.build_graph_materialization()
        from packages.story_core.opening_build.runtime import enabled, settings
        opening_execution_started = enabled(store) and bool(settings(store).get("execution"))
        return {
            "task_id": task_id,
            "title": task.title,
            "status": task_state.status,
            "editable": graph.spec(task_id).kind == "model" and artifact is not None and not opening_execution_started,
            "artifact": artifact.to_dict() if artifact else None,
            "owns": list(task.owns),
            "validation_status": task_state.validation_status,
            "diagnostics": [item.to_dict() for item in task_state.diagnostics],
            "preflight_report": _workbench_preflight_for_artifact(store, artifact) if artifact else None,
            "materialization_status": _workbench_materialization_status(build_store, state, store),
            "materialization_marker": materialization,
        }

    @router.post("/file-projects/{project_id}/build-graph/tasks/{task_id}/validate")
    def validate_file_project_build_graph_task(
        project_id: str,
        task_id: str,
        request: BuildWorkbenchValidateRequest,
    ) -> dict[str, Any]:
        try:
            _store, _project, graph, _build_store, _state, service = _build_workbench_context(project_id)
            task = graph.definition.tasks_by_id.get(task_id)
            if task is None:
                raise HTTPException(status_code=404, detail="build_task_not_found")
            if graph.spec(task_id).kind != "model":
                raise HTTPException(status_code=403, detail="build_task_not_editable")
            validation = service.validate(task_id, request.payload, requested_writes=task.owns)
        except HTTPException:
            raise
        except BuildGraphError as exc:
            raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
        return validation.to_dict()

    @router.patch("/file-projects/{project_id}/build-graph/tasks/{task_id}/artifact")
    def edit_file_project_build_graph_task(
        project_id: str,
        task_id: str,
        request: BuildWorkbenchArtifactCommitRequest,
    ) -> dict[str, Any]:
        normalized_project_id = _strip_file_prefix(project_id)
        # Match the WorldBuild runner's lock order: active-job lock, then project lock.
        with _world_build_jobs_lock:
            if _has_active_world_build_job(normalized_project_id):
                raise HTTPException(status_code=409, detail="world_build_in_progress")
            store = _store_for(project_id)
            with project_update_lock(store.root):
                try:
                    store, project, graph, build_store, state, service = _build_workbench_context(project_id)
                    task = graph.definition.tasks_by_id.get(task_id)
                    if task is None:
                        raise HTTPException(status_code=404, detail="build_task_not_found")
                    if graph.spec(task_id).kind != "model":
                        raise HTTPException(status_code=403, detail="build_task_not_editable")
                    _assert_workbench_planning_task_writable(store, task_id)
                    task_state = state.tasks[task_id]
                    current_revision = task_state.current_artifact_revision
                    if current_revision != request.expected_revision:
                        raise BuildRevisionConflict(
                            "build_revision_conflict",
                            "artifact revision changed before this edit was saved",
                            details={
                                "task_id": task_id,
                                "expected_revision": request.expected_revision,
                                "current_revision": current_revision,
                            },
                        )
                    validation = service.validate(
                        task_id,
                        request.payload,
                        requested_writes=task.owns,
                    )
                    if not validation.passed:
                        raise HTTPException(status_code=422, detail=validation.to_dict())
                    _invalidate_workbench_readiness(store, project)
                    result = service.edit_artifact(
                        task_id,
                        request.payload,
                        expected_revision=request.expected_revision,
                        requested_writes=task.owns,
                    )
                    _publish_manual_chapter(store, service, task_id)
                except HTTPException:
                    raise
                except BuildRevisionConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildRunConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildGraphError as exc:
                    raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

        return {
            "task_id": task_id,
            "artifact": result.artifact.to_dict() if result.artifact else None,
            "validation": result.validation.to_dict(),
            "disposition": result.disposition,
            "graph_revision": service.inspect_graph().graph_revision,
            "pipeline_stage": store.project().get("pipeline_stage"),
            "materialization_status": _workbench_materialization_status(build_store, service.inspect_graph(), store),
        }

    def _build_workbench_rerun_prompt(store, project, graph, service, task_id: str, *, require_existing: bool):
        from copy import deepcopy

        from packages.story_core.opening_build.runtime import enabled, settings
        from packages.story_core.world_build.tasks import build_input_contract, build_task_prompt

        project_model = NovelProject.model_validate(project)
        rerun_contract = deepcopy(build_input_contract(project_model, graph, service, task_id))
        # Full rerun consumes declared reads and the complete output contract,
        # never the legacy projection of its own task.
        rerun_contract.pop("existing_candidate", None)
        if enabled(store) and settings(store).get("pending_extension"):
            from packages.story_core.world_build.tasks import bounded_json_projection

            confirmed = store.state()

            def recent(key: str, count: int):
                value = confirmed.get(key) or []
                return value[-count:] if isinstance(value, list) else value

            confirmed_context = {
                "current_chapter": confirmed.get("current_chapter", 0),
                "current_focus": confirmed.get("current_focus", ""),
                "chapter_summaries": recent("chapter_summaries", 3),
                "continuity_facts": recent("continuity_facts", 32),
                "timeline": recent("timeline", 12),
                "foreshadowing": recent("foreshadowing", 12),
                "characters": confirmed.get("characters", []),
                "world_facts": confirmed.get("world_facts", []),
                "world_snapshot": confirmed.get("world_snapshot", {}),
            }
            rerun_contract["confirmed_through"] = confirmed.get("current_chapter", 0)
            rerun_contract["confirmed_state"] = bounded_json_projection(
                confirmed_context, chars=8000, items=48, depth=6
            )
            rerun_contract["confirmed_canon"] = bounded_json_projection(
                store._candidate_canon_view(), chars=4000, items=32, depth=5
            )
        prompt = build_task_prompt(graph, task_id, rerun_contract) + (
            "\n这是一次完整任务重跑。请按完整输出契约重新生成本任务的全部输出字段；不要只返回局部 patch。"
            if require_existing else
            "\n请按完整输出契约生成本任务的全部输出字段；不要只返回局部 patch。"
        )
        return prompt, rerun_contract

    def _run_full_workbench_model_task(
        project_id: str,
        task_id: str,
        expected_revision: int | None,
        *,
        require_existing: bool,
        operation: str,
        on_started: Callable[[str], None] | None = None,
        allow_orchestration: bool = False,
        expected_graph_revision: int | None = None,
        expected_project_revision: str | None = None,
    ) -> dict[str, Any]:
        from packages.story_core.world_build.tasks import (
            input_fingerprint,
            parse_task_payload,
            run_read_projection,
        )

        normalized_project_id = _strip_file_prefix(project_id)
        run = None
        base_task_state = None
        prompt = ""
        project_model = None
        # Phase A: admit one model task, snapshot bounded inputs, and persist
        # run ownership while holding only the short admission locks.
        with _world_build_jobs_lock:
            if _has_active_world_build_job(normalized_project_id):
                raise HTTPException(status_code=409, detail="world_build_in_progress")
            if not allow_orchestration and _has_active_build_orchestration_job(normalized_project_id):
                raise HTTPException(status_code=409, detail="build_orchestration_in_progress")
            store = _store_for(project_id)
            with project_update_lock(store.root):
                try:
                    store, project, graph, build_store, state, service = _build_workbench_context(project_id)
                    if expected_graph_revision is not None and state.graph_revision != expected_graph_revision:
                        raise HTTPException(status_code=409, detail="build_graph_changed")
                    from packages.story_core.opening_build.runtime import enabled
                    _assert_workbench_planning_task_writable(store, task_id)
                    if enabled(store):
                        if expected_project_revision is None:
                            expected_project_revision = _project_world_revision(store)
                    if expected_project_revision is not None and _project_world_revision(store) != expected_project_revision:
                        raise HTTPException(status_code=409, detail="project_world_changed")
                    task = graph.definition.tasks_by_id.get(task_id)
                    if task is None:
                        raise HTTPException(status_code=404, detail="build_task_not_found")
                    if graph.spec(task_id).kind != "model":
                        raise HTTPException(status_code=403, detail="build_task_not_rerunnable")
                    task_state = state.tasks[task_id]
                    artifact = service.inspect_artifact(task_id)
                    if require_existing and artifact is None:
                        raise HTTPException(status_code=403, detail="build_task_not_rerunnable")
                    if task_state.current_artifact_revision != expected_revision:
                        raise BuildRevisionConflict(
                            "build_revision_conflict",
                            "artifact revision changed before task rerun started",
                            details={
                                "task_id": task_id,
                                "expected_revision": expected_revision,
                                "current_revision": task_state.current_artifact_revision,
                            },
                        )
                    if task_state.active_run_id:
                        raise HTTPException(status_code=409, detail={
                            "code": "build_run_conflict",
                            "message": "task already has an active Build Graph run",
                            "details": {"task_id": task_id, "run_id": task_state.active_run_id},
                            "diagnostics": [],
                        })
                    if task_state.status not in {"ready", "stale", "validation_failed", "completed"}:
                        raise HTTPException(status_code=409, detail={
                            "code": "build_run_conflict",
                            "message": "task is not in a state that can be rerun",
                            "details": {"task_id": task_id, "status": task_state.status},
                            "diagnostics": [],
                        })

                    base_task_state = task_state
                    prompt, rerun_contract = _build_workbench_rerun_prompt(
                        store, project, graph, service, task_id,
                        require_existing=require_existing,
                    )
                    fingerprint = input_fingerprint(rerun_contract)
                    last_run = max(
                        (item for item in state.runs.values() if item.task_id == task_id),
                        key=lambda item: item.started_at, default=None,
                    )
                    if last_run and last_run.status == "failed" and last_run.input_fingerprint == fingerprint:
                        feedback = [
                            {"field": issue.path, "message": issue.message[:350]}
                            for issue in last_run.diagnostics if not issue.code.startswith(("model.", "build."))
                        ][:8]
                        if feedback:
                            prompt += "\n请修正上次校验发现的问题，再按完整契约返回 JSON。\n" + json.dumps(feedback, ensure_ascii=False)
                    run = service.start_run(
                        task_id,
                        input_fingerprint=fingerprint,
                        read_projection=run_read_projection(graph, task_id, rerun_contract),
                        allow_completed_with_artifact=require_existing,
                    )
                    if on_started is not None:
                        try:
                            on_started(run.run_id)
                        except Exception:
                            service.fail_run(
                                run.run_id,
                                (BuildDiagnostic(
                                    "build.orchestration_record_failed", f"tasks.{task_id}",
                                    "build orchestration progress could not be saved",
                                ),),
                                preserve_task_state=base_task_state,
                            )
                            raise
                except HTTPException:
                    raise
                except BuildRevisionConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildRunConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildTaskStateError as exc:
                    if exc.code in {"build_run_active", "build_task_not_runnable"}:
                        raise HTTPException(status_code=409, detail={
                            "code": "build_run_conflict",
                            "message": str(exc),
                            "details": exc.details,
                            "diagnostics": [],
                        }) from exc
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildGraphError as exc:
                    raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

        assert run is not None and base_task_state is not None

        def fail_rerun(failure: tuple[BuildDiagnostic, ...]) -> None:
            try:
                service.fail_run(run.run_id, failure, preserve_task_state=base_task_state)
            except BuildRunConflict as exc:
                raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
            raise HTTPException(status_code=422, detail={
                "passed": False,
                "diagnostics": [item.to_dict() for item in failure],
            })

        # Phase B: make exactly one full-task model request and validate its
        # complete output without holding the global or project lock.
        response, call_id = _call_workbench_model(
            store, task_id, prompt, graph.spec(task_id).max_tokens, operation=operation
        )
        if not getattr(response, "ok", False):
            fail_rerun((_workbench_model_failure_diagnostic(operation, task_id, response),))
        if not call_id or not str(getattr(response, "provider", "") or "").strip() or not str(
            getattr(response, "resolved_model", "") or getattr(response, "model", "") or ""
        ).strip():
            fail_rerun((BuildDiagnostic(
                f"model.{operation}_provenance_missing", f"tasks.{task_id}",
                "rerun response is missing required model provenance",
            ),))

        candidate, diagnostics = parse_task_payload(
            getattr(response, "text", ""), graph.spec(task_id).output_fields
        )
        if candidate is not None and not diagnostics:
            diagnostics = service.validate(task_id, candidate, requested_writes=task.owns).diagnostics
        if candidate is None or diagnostics:
            fail_rerun(tuple(diagnostics) or (BuildDiagnostic(
                "task.rerun_failed", f"tasks.{task_id}", "full task output could not be validated"
            ),))

        # Phase C: keep the external project revision guard in the same lock
        # boundary as the official Build Graph commit. Core checks graph-owned
        # revisions, but cannot see author edits to project/root source.
        try:
            with project_update_lock(store.root):
                if expected_project_revision is not None and _project_world_revision(store) != expected_project_revision:
                    try:
                        service.conflict_run(
                            run.run_id, message="project world changed during the model run",
                            preserve_task_state=base_task_state,
                        )
                    except BuildRunConflict:
                        pass
                    raise HTTPException(status_code=409, detail="project_world_changed")
                result = service.commit_run(
                    run.run_id,
                    candidate,
                    requested_writes=task.owns,
                    source="llm",
                    provider=str(getattr(response, "provider", "") or "") or None,
                    model=str(getattr(response, "resolved_model", "") or getattr(response, "model", "") or "") or None,
                    prompt_call_id=call_id,
                    preserve_task_state_on_failure=base_task_state,
                    before_commit=lambda: _invalidate_workbench_readiness(store, store.project()),
                )
        except BuildRunConflict as exc:
            raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
        if result.artifact is None:
            raise HTTPException(status_code=422, detail={
                "passed": False,
                "diagnostics": [item.to_dict() for item in result.validation.diagnostics],
            })
        if not allow_orchestration:
            _publish_manual_chapter(store, service, task_id)
        final_state = service.inspect_graph()
        return {
            "task_id": task_id,
            "task": final_state.tasks[task_id].to_dict(),
            "artifact": result.artifact.to_dict(),
            "validation": result.validation.to_dict(),
            "disposition": result.disposition,
            "graph_revision": final_state.graph_revision,
            "pipeline_stage": store.project().get("pipeline_stage"),
            "materialization_status": _workbench_materialization_status(build_store, final_state, store),
            "preflight_report": dict(getattr(response, "preflight_report", {}) or {}),
        }

    @router.post("/file-projects/{project_id}/build-graph/tasks/{task_id}/rerun")
    def rerun_file_project_build_graph_task(
        project_id: str,
        task_id: str,
        request: BuildWorkbenchRerunRequest,
    ) -> dict[str, Any]:
        return _run_full_workbench_model_task(
            project_id, task_id, request.expected_revision,
            require_existing=True, operation="rerun",
        )

    def _run_build_orchestration_task(
        job_id: str, project_id: str, task_id: str,
        expected_graph_revision: int, expected_project_revision: str,
    ) -> int:
        from packages.story_core.world_build.runner import power_candidate_from_dependencies
        from packages.story_core.world_build.tasks import canonical_world_input, task_payload_from_project

        store = _store_for(project_id)
        with project_update_lock(store.root):
            _store, project, graph, _build_store, state, service = _build_workbench_context(project_id)
            if state.graph_revision != expected_graph_revision:
                raise HTTPException(status_code=409, detail="build_graph_changed")
            if _project_world_revision(store) != expected_project_revision:
                raise HTTPException(status_code=409, detail="project_world_changed")
        spec = graph.spec(task_id)
        task_state = state.tasks[task_id]
        project_model = NovelProject.model_validate(project)
        if spec.kind == "model":
            if task_state.current_artifact_revision is not None:
                _run_full_workbench_model_task(
                    project_id, task_id, task_state.current_artifact_revision,
                    require_existing=True, operation="rerun",
                    on_started=lambda run_id: _update_build_orchestration_job(job_id, active_run_id=run_id),
                    allow_orchestration=True,
                    expected_graph_revision=expected_graph_revision,
                    expected_project_revision=expected_project_revision,
                )
                return 2
            legacy_payload = task_payload_from_project(project_model, task_id)
            if not legacy_payload:
                _run_full_workbench_model_task(
                    project_id, task_id, None,
                    require_existing=False, operation="continue",
                    on_started=lambda run_id: _update_build_orchestration_job(job_id, active_run_id=run_id),
                    allow_orchestration=True,
                    expected_graph_revision=expected_graph_revision,
                    expected_project_revision=expected_project_revision,
                )
                return 2
            candidate = legacy_payload
            source = "imported"
        elif spec.kind == "imported":
            from packages.story_core.opening_build.runtime import enabled, settings
            if task_id == "opening_input" and enabled(store):
                candidate = settings(store)["author_input"]
            elif task_id == "world_input":
                current = service.inspect_artifact(task_id)
                previous = current.payload if current is not None and isinstance(current.payload, dict) else None
                candidate = canonical_world_input(project_model, store=store, previous=previous)
            else:
                raise HTTPException(status_code=422, detail="build_imported_task_unknown")
            source = "imported"
        elif spec.kind == "deterministic":
            from packages.story_core.opening_build.runtime import enabled, deterministic_candidate
            opening_task = enabled(store) and task_id in {"world_input", "outline_execution_contract"}
            if task_id != "power_system_final" and not opening_task:
                raise HTTPException(status_code=422, detail="build_deterministic_task_unknown")
            with project_update_lock(store.root):
                if service.inspect_graph().graph_revision != expected_graph_revision:
                    raise HTTPException(status_code=409, detail="build_graph_changed")
                if _project_world_revision(store) != expected_project_revision:
                    raise HTTPException(status_code=409, detail="project_world_changed")
                run = service.start_run(task_id)
            try:
                _update_build_orchestration_job(job_id, active_run_id=run.run_id)
            except Exception:
                service.fail_run(
                    run.run_id,
                    (BuildDiagnostic(
                        "build.orchestration_record_failed", f"tasks.{task_id}",
                        "build orchestration progress could not be saved",
                    ),),
                    preserve_task_state=task_state,
                )
                raise
            try:
                candidate = (
                    deterministic_candidate(store, task_id, project_model, graph) if opening_task else
                    power_candidate_from_dependencies(project_model, service, graph.power_progression_mode)
                )
                validation = service.validate(task_id, candidate, requested_writes=spec.task.owns)
                if not validation.passed:
                    service.fail_run(run.run_id, validation.diagnostics, preserve_task_state=task_state)
                    raise HTTPException(status_code=422, detail={
                        "code": "build_validation_failed",
                        "diagnostics": [item.to_dict() for item in validation.diagnostics],
                    })
                with project_update_lock(store.root):
                    if _project_world_revision(store) != expected_project_revision:
                        try:
                            service.conflict_run(
                                run.run_id, message="project world changed during the deterministic run",
                                preserve_task_state=task_state,
                            )
                        except BuildRunConflict:
                            pass
                        raise HTTPException(status_code=409, detail="project_world_changed")
                    result = service.commit_run(
                        run.run_id, candidate, requested_writes=spec.task.owns,
                        source="deterministic", preserve_task_state_on_failure=task_state,
                        before_commit=lambda: _invalidate_workbench_readiness(store, store.project()),
                    )
                if result.artifact is None:
                    raise HTTPException(status_code=422, detail={
                        "code": "build_validation_failed",
                        "diagnostics": [item.to_dict() for item in result.validation.diagnostics],
                    })
                return 2
            except HTTPException:
                raise
            except BuildRunConflict:
                raise
            except Exception:
                service.fail_run(run.run_id, (
                    BuildDiagnostic("build.deterministic_failed", f"tasks.{task_id}", "deterministic task failed"),
                ), preserve_task_state=task_state)
                raise
        else:
            raise HTTPException(status_code=422, detail="build_task_kind_unknown")

        # Imported project values and the canonical root use the same owner
        # and validator as generated artifacts. Hold the project lock through
        # validation and the readiness-first commit.
        with project_update_lock(store.root):
            current_graph = service.inspect_graph()
            if current_graph.graph_revision != expected_graph_revision:
                raise HTTPException(status_code=409, detail="build_graph_changed")
            if _project_world_revision(store) != expected_project_revision:
                raise HTTPException(status_code=409, detail="project_world_changed")
            current = current_graph.tasks[task_id]
            if current.current_artifact_revision != task_state.current_artifact_revision:
                raise BuildRevisionConflict(
                    "build_revision_conflict", "task changed before import",
                    details={"task_id": task_id},
                )
            validation = service.validate(task_id, candidate, requested_writes=spec.task.owns)
            if not validation.passed:
                raise HTTPException(status_code=422, detail={
                    "code": "build_validation_failed",
                    "diagnostics": [item.to_dict() for item in validation.diagnostics],
                })
            _invalidate_workbench_readiness(store, store.project())
            result = service.commit_candidate(
                task_id, candidate, expected_revision=current.current_artifact_revision,
                source=source, requested_writes=spec.task.owns,
            )
            if result.artifact is None:
                raise HTTPException(status_code=422, detail={
                    "code": "build_validation_failed",
                    "diagnostics": [item.to_dict() for item in result.validation.diagnostics],
                })
            return 1

    def _run_build_orchestration(job_id: str, project_id: str) -> None:
        from packages.story_core.world_build.materialize import (
            materialize_project, materialized_domain_conflicts,
        )

        with _world_build_jobs_lock:
            job = _build_orchestration_jobs[job_id]
            mode = str(job["mode"])
            starting_revision = str(job["project_revision"])
            expected_graph_revision = int(job["graph_revision"])
            confirmed_at_start = job.get("opening_confirmed_through")
        completed: list[str] = []
        next_window_needed = False
        try:
            store = _store_for(project_id)
            from packages.story_core.opening_build import runtime as opening

            def advanced_confirmation(revision):
                pending = (opening.settings(store) or {}).get("pending_extension") if confirmed_at_start is not None else None
                return (pending and pending["confirmed_through"] > confirmed_at_start
                        and pending["source_fingerprint"] == revision)

            _update_build_orchestration_job(job_id, status="running")
            while True:
                next_task_id = None
                with project_update_lock(store.root):
                    _store, project, graph, build_store, state, service = _build_workbench_context(project_id)
                    if state.graph_revision != expected_graph_revision:
                        raise HTTPException(status_code=409, detail="build_graph_changed")
                    revision = _project_world_revision(store)
                    if revision != starting_revision:
                        if not advanced_confirmation(revision):
                            raise HTTPException(status_code=409, detail="project_world_changed")
                        confirmed_at_start = opening.settings(store)["pending_extension"]["confirmed_through"]
                        starting_revision = revision
                    if confirmed_at_start is not None:
                        starting_revision = opening.publish_ready_chapter(store, state) or starting_revision
                    project_model = NovelProject.model_validate(project)
                    from packages.story_core.opening_build.runtime import enabled, settings
                    # Confirmed prose legitimately advances current_arc. During
                    # a versioned future extension, the captured confirmed-state
                    # fingerprint is the source guard; the old world marker is
                    # retained as historical evidence, not a live author-edit gate.
                    conflicts = () if enabled(store) and settings(store).get("pending_extension") else materialized_domain_conflicts(
                        project_model, graph, store.build_graph_materialization(),
                    )
                    if conflicts:
                        raise HTTPException(status_code=409, detail={
                            "code": "project_source_changed", "paths": list(conflicts),
                        })
                    next_task_id = _next_build_orchestration_task(graph, state, mode)
                    readiness = service.build_readiness()
                    if next_task_id is None or (mode == "next" and completed):
                        graph_clean = readiness.ready and all(
                            task.status == "completed" for task in state.tasks.values()
                        )
                        if graph_clean:
                            status = _workbench_materialization_status(build_store, state, store)
                            if status != "current" or project.get("pipeline_stage") != "environment_ready":
                                from packages.story_core.opening_build.runtime import enabled, settings, publish, publish_chapter_window
                                if enabled(store):
                                    if settings(store).get("pending_extension"):
                                        publish_chapter_window(store, graph, service, starting_revision)
                                    else:
                                        publish(store, graph, service, starting_revision)
                                else:
                                    candidate = materialize_project(project_model, graph, service)
                                    store.commit_build_graph_materialization(
                                        candidate, graph, service,
                                        expected_project_revision=starting_revision,
                                    )
                                materialized = True
                            else:
                                materialized = False
                        else:
                            materialized = False
                            unresolved_stale = any(task.status == "stale" for task in state.tasks.values())
                            if mode == "continue" or (mode == "next" and not completed) or (
                                mode == "rebuild_stale" and unresolved_stale
                            ):
                                raise HTTPException(status_code=409, detail={
                                    "code": "build_orchestration_blocked",
                                    "blocked_by": list(readiness.blocked_by) or [
                                        task_id for task_id, task in state.tasks.items()
                                        if task.status != "completed"
                                    ],
                                    "stale_tasks": list(readiness.stale_tasks),
                                    "failed_tasks": list(readiness.failed_tasks),
                                    "review_required_tasks": list(readiness.review_required_tasks),
                                })
                        _update_build_orchestration_job(
                            job_id, status="completed", current_task_id=None,
                            completed_task_ids=completed, next_task_id=next_task_id,
                            materialized=materialized,
                            pipeline_stage=store.project().get("pipeline_stage"),
                        )
                        if materialized and confirmed_at_start is not None:
                            next_window_needed = opening.next_chapter_window(store) is not None
                        return
                    task_title = graph.spec(next_task_id).task.title
                    _update_build_orchestration_job(
                        job_id, current_task_id=next_task_id, current_task_title=task_title,
                        next_task_id=next_task_id, completed_task_ids=completed,
                    )
                try:
                    graph_mutations = _run_build_orchestration_task(
                        job_id, project_id, next_task_id, expected_graph_revision, starting_revision,
                    )
                except HTTPException as exc:
                    with project_update_lock(store.root):
                        revision = _project_world_revision(store)
                        if exc.detail != "project_world_changed" or not advanced_confirmation(revision):
                            raise
                        expected_graph_revision = store.build_graph_store().read_state().graph_revision
                    # A new confirmed chapter changes the model input. Retry the
                    # uncommitted task against its facts through normal admission.
                    continue
                expected_graph_revision += graph_mutations
                with project_update_lock(store.root):
                    current_graph = store.build_graph_store().read_state()
                    if current_graph is None or current_graph.graph_revision != expected_graph_revision:
                        raise HTTPException(status_code=409, detail="build_graph_changed")
                completed.append(next_task_id)
                _update_build_orchestration_job(
                    job_id, current_task_id=None, active_run_id=None,
                    completed_task_ids=list(completed), graph_revision=expected_graph_revision,
                )
        except (HTTPException, BuildGraphError, ValueError) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else exc.to_dict() if isinstance(exc, BuildGraphError) else str(exc)
            code = detail.get("code", "build_orchestration_failed") if isinstance(detail, dict) else str(detail)
            diagnostics = detail.get("diagnostics", []) if isinstance(detail, dict) else []
            _update_build_orchestration_job(
                job_id, status="conflicted" if code in {
                    "build_run_conflict", "build_revision_conflict", "build_graph_changed", "project_world_changed",
                    "project_source_changed", "world_build_in_progress",
                } else "failed",
                error_code=code, diagnostics=diagnostics,
                failure_task_id=next_task_id if "next_task_id" in locals() else None,
                current_task_id=None, active_run_id=None, completed_task_ids=list(completed),
            )
        except Exception:
            _update_build_orchestration_job(
                job_id, status="failed", error_code="build_orchestration_failed",
                failure_task_id=next_task_id if "next_task_id" in locals() else None,
                current_task_id=None, active_run_id=None, completed_task_ids=list(completed),
            )
        finally:
            with _world_build_jobs_lock:
                normalized = _strip_file_prefix(project_id)
                if _active_build_orchestration_jobs.get(normalized) == job_id:
                    _active_build_orchestration_jobs.pop(normalized, None)
            if next_window_needed:
                start_opening_chapter_window(project_id)

    @router.post("/file-projects/{project_id}/build-graph/orchestrations")
    def start_file_project_build_orchestration(
        project_id: str, request: BuildWorkbenchOrchestrationRequest,
    ) -> dict[str, object]:
        from packages.story_core.world_build.materialize import materialized_domain_conflicts

        normalized = _strip_file_prefix(project_id)
        store = _store_for(project_id)
        with _world_build_jobs_lock:
            if _has_active_world_build_job(normalized):
                raise HTTPException(status_code=409, detail="world_build_in_progress")
            if _has_active_build_orchestration_job(normalized):
                raise HTTPException(status_code=409, detail="build_orchestration_in_progress")
            with project_update_lock(store.root):
                _store, project, graph, _build_store, state, service = _build_workbench_context(project_id)
                previous = _load_build_orchestration_job(store)
                from packages.story_core.opening_build.runtime import assert_planning_sources_current
                try:
                    assert_planning_sources_current(store)
                except ValueError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                if previous is not None and previous.get("status") == "interrupted":
                    previous_task_id = str(previous.get("current_task_id") or "")
                    previous_run_id = str(previous.get("active_run_id") or "")
                    if (
                        previous_task_id in state.tasks and previous_run_id
                        and state.tasks[previous_task_id].active_run_id == previous_run_id
                    ):
                        try:
                            service.conflict_run(
                                previous_run_id, message="interrupted build orchestration was not resumed",
                            )
                        except BuildRunConflict:
                            pass
                        state = service.inspect_graph()
                        _persist_build_orchestration_job({**previous, "_project_root": str(store.root)})
                if any(task.active_run_id for task in state.tasks.values()):
                    raise HTTPException(status_code=409, detail="build_run_in_progress")
                from packages.story_core.opening_build.runtime import enabled, settings
                conflicts = () if enabled(store) and settings(store).get("pending_extension") else materialized_domain_conflicts(
                    NovelProject.model_validate(project), graph, store.build_graph_materialization(),
                )
                if conflicts:
                    raise HTTPException(status_code=409, detail={
                        "code": "project_source_changed", "paths": list(conflicts),
                    })
                from packages.story_core.opening_build.runtime import narrow_legacy_window
                if enabled(store) and narrow_legacy_window(store, NovelProject.model_validate(project), state):
                    _store, project, graph, _build_store, state, service = _build_workbench_context(project_id)
                now = _now_iso()
                job_id = f"wbo-{uuid4().hex}"
                job: dict[str, object] = {
                    "schema_version": "build-orchestration-job/v1",
                    "job_id": job_id, "project_id": _public_project_id(store),
                    "mode": request.mode, "status": "queued", "current_task_id": None,
                    "current_task_title": None, "active_run_id": None,
                    "next_task_id": _next_build_orchestration_task(graph, state, request.mode),
                    "completed_task_ids": [], "failure_task_id": None,
                    "diagnostics": [], "error_code": None, "materialized": False,
                    "pipeline_stage": project.get("pipeline_stage"),
                    "project_revision": _project_world_revision(store),
                    "graph_revision": state.graph_revision,
                    "opening_confirmed_through": ((settings(store) or {}).get("pending_extension") or {}).get("confirmed_through") if enabled(store) else None,
                    "created_at": now, "updated_at": now,
                    "_project_root": str(store.root),
                }
                _build_orchestration_jobs[job_id] = job
                _active_build_orchestration_jobs[normalized] = job_id
                try:
                    _persist_build_orchestration_job(job)
                except Exception:
                    _active_build_orchestration_jobs.pop(normalized, None)
                    _build_orchestration_jobs.pop(job_id, None)
                    raise
        _build_orchestration_executor.submit(_run_build_orchestration, job_id, project_id)
        return _build_orchestration_job_response(job)

    @router.get("/file-projects/{project_id}/build-graph/orchestrations/current")
    def get_current_file_project_build_orchestration(project_id: str) -> dict[str, object] | None:
        normalized = _strip_file_prefix(project_id)
        with _world_build_jobs_lock:
            job_id = _active_build_orchestration_jobs.get(normalized)
            job = _build_orchestration_jobs.get(job_id or "")
        if job is not None:
            return _build_orchestration_job_response(job)
        return _load_build_orchestration_job(_store_for(project_id))

    @router.get("/file-projects/{project_id}/build-graph/orchestrations/{job_id}")
    def get_file_project_build_orchestration(project_id: str, job_id: str) -> dict[str, object]:
        if re.fullmatch(r"wbo-[0-9a-f]{32}", job_id) is None:
            raise HTTPException(status_code=404, detail="build_orchestration_job_not_found")
        with _world_build_jobs_lock:
            job = _build_orchestration_jobs.get(job_id)
        if job is not None and job.get("project_id") == _public_project_id(_store_for(project_id)):
            return _build_orchestration_job_response(job)
        saved = _load_build_orchestration_job(_store_for(project_id), job_id)
        if saved is None:
            raise HTTPException(status_code=404, detail="build_orchestration_job_not_found")
        return saved

    @router.post("/file-projects/{project_id}/build-graph/tasks/{task_id}/repair")
    def repair_file_project_build_graph_task(
        project_id: str,
        task_id: str,
        request: BuildWorkbenchRepairRequest,
    ) -> dict[str, Any]:
        from packages.story_core.world_build.power_repairs import (
            merge_power_path_repair,
        )
        from packages.story_core.world_build.tasks import (
            input_fingerprint,
            merge_repair_patch,
            parse_power_path_repair_payload,
            parse_task_payload,
            preserve_existing_non_power_values,
            run_read_projection,
        )

        normalized_project_id = _strip_file_prefix(project_id)
        run = None
        base_task_state = None
        artifact = None
        diagnostics: tuple[BuildDiagnostic, ...] = ()
        path_scope = None
        prompt = ""
        project_model = None
        contract = None
        repair_project_revision = None
        # Phase A: the global job lock and project lock cover only admission,
        # immutable context capture, and persisted run ownership.
        with _world_build_jobs_lock:
            if _has_active_world_build_job(normalized_project_id):
                raise HTTPException(status_code=409, detail="world_build_in_progress")
            if _has_active_build_orchestration_job(normalized_project_id):
                raise HTTPException(status_code=409, detail="build_orchestration_in_progress")
            store = _store_for(project_id)
            with project_update_lock(store.root):
                try:
                    store, project, graph, build_store, state, service = _build_workbench_context(project_id)
                    task = graph.definition.tasks_by_id.get(task_id)
                    if task is None:
                        raise HTTPException(status_code=404, detail="build_task_not_found")
                    if graph.spec(task_id).kind != "model":
                        raise HTTPException(status_code=403, detail="task_not_ai_repairable")
                    task_state = state.tasks[task_id]
                    artifact = service.inspect_artifact(task_id)
                    if artifact is None:
                        raise HTTPException(status_code=403, detail="task_not_ai_repairable")
                    if task_state.current_artifact_revision != request.expected_revision:
                        raise BuildRevisionConflict(
                            "build_revision_conflict",
                            "artifact revision changed before AI repair started",
                            details={
                                "task_id": task_id,
                                "expected_revision": request.expected_revision,
                                "current_revision": task_state.current_artifact_revision,
                            },
                        )

                    base_task_state = task_state
                    if task_state.active_run_id:
                        raise HTTPException(status_code=409, detail={
                            "code": "build_run_conflict",
                            "message": "task already has an active Build Graph run",
                            "details": {"task_id": task_id, "run_id": task_state.active_run_id},
                            "diagnostics": [],
                        })
                    if task_state.status not in {"ready", "stale", "validation_failed", "completed"}:
                        raise HTTPException(status_code=409, detail={
                            "code": "build_run_conflict",
                            "message": "task is not in a state that can start AI repair",
                            "details": {"task_id": task_id, "status": task_state.status},
                            "diagnostics": [],
                        })
                    from packages.story_core.opening_build.runtime import enabled
                    if enabled(store):
                        from packages.story_core.opening_build.runtime import assert_sources_current
                        try:
                            assert_sources_current(store)
                        except ValueError as exc:
                            raise HTTPException(status_code=409, detail=str(exc)) from exc
                        repair_project_revision = _project_world_revision(store)
                    repair_request = _build_workbench_repair_prompt(
                        store, project, graph, service, task_id, task_state, artifact
                    )
                    project_model = repair_request["project_model"]
                    artifact = repair_request["artifact"]
                    diagnostics = repair_request["diagnostics"]
                    contract = repair_request["contract"]
                    repair_fields = repair_request["repair_fields"]
                    path_scope = repair_request["path_scope"]
                    prompt = repair_request["prompt"]
                    run = service.start_run(
                        task_id,
                        input_fingerprint=input_fingerprint(contract),
                        read_projection=run_read_projection(graph, task_id, contract),
                        allow_completed_with_artifact=True,
                    )
                except HTTPException:
                    raise
                except BuildRevisionConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildRunConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildTaskStateError as exc:
                    if exc.code in {"build_run_active", "build_task_not_runnable"}:
                        raise HTTPException(status_code=409, detail={
                            "code": "build_run_conflict",
                            "message": str(exc),
                            "details": exc.details,
                            "diagnostics": [],
                        }) from exc
                    raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
                except BuildGraphError as exc:
                    raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

        assert run is not None and base_task_state is not None and artifact is not None

        def fail_repair(failure: tuple[BuildDiagnostic, ...]) -> None:
            try:
                service.fail_run(run.run_id, failure, preserve_task_state=base_task_state)
            except BuildRunConflict as exc:
                raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
            raise HTTPException(status_code=422, detail={
                "passed": False,
                "diagnostics": [item.to_dict() for item in failure],
            })

        # Phase B: all network work and candidate processing happens without
        # either the global WorldBuild lock or the project persistence lock.
        if task_id == "power_system_paths" and path_scope is not None and not path_scope.has_mutations:
            fail_repair(diagnostics)

        response, call_id = _call_workbench_model(
            store, task_id, prompt, graph.spec(task_id).max_tokens, operation="repair"
        )
        if not getattr(response, "ok", False):
            fail_repair((_workbench_model_failure_diagnostic("repair", task_id, response),))
        if not call_id or not str(getattr(response, "provider", "") or "").strip() or not str(
            getattr(response, "resolved_model", "") or getattr(response, "model", "") or ""
        ).strip():
            fail_repair((BuildDiagnostic(
                "model.repair_provenance_missing", f"tasks.{task_id}",
                "AI repair response is missing required model provenance",
            ),))

        if path_scope is not None:
            patch_payload, parse_diagnostics = parse_power_path_repair_payload(getattr(response, "text", ""))
            if patch_payload is None:
                candidate, candidate_diagnostics = None, parse_diagnostics
            else:
                candidate, candidate_diagnostics = merge_power_path_repair(artifact.payload, patch_payload, path_scope)
        else:
            patch_payload, parse_diagnostics = parse_task_payload(getattr(response, "text", ""), graph.spec(task_id).output_fields)
            if patch_payload is None:
                candidate, candidate_diagnostics = None, parse_diagnostics
            else:
                candidate, candidate_diagnostics = merge_repair_patch(artifact.payload, patch_payload, repair_fields)

        if candidate is not None and not candidate_diagnostics:
            candidate = preserve_existing_non_power_values(project_model, task_id, candidate)
        if candidate is not None and not candidate_diagnostics:
            candidate_diagnostics = service.validate(task_id, candidate, requested_writes=task.owns).diagnostics
        if candidate is None or candidate_diagnostics:
            fail_repair(tuple(candidate_diagnostics) or (BuildDiagnostic(
                "task.repair_failed", f"tasks.{task_id}", "repair candidate could not be validated"
            ),))

        # Phase C: commit_run reacquires the project lock, verifies run ownership
        # plus artifact/dependency revisions, and invokes demotion only after its
        # final validation passes. No global job lock is needed: active_run_id
        # blocks a new WorldBuild job during Phase B.
        try:
            result = service.commit_run(
                run.run_id,
                candidate,
                requested_writes=task.owns,
                source="ai_repair",
                provider=str(getattr(response, "provider", "") or "") or None,
                model=str(getattr(response, "resolved_model", "") or getattr(response, "model", "") or "") or None,
                prompt_call_id=call_id,
                preserve_task_state_on_failure=base_task_state,
                before_commit=lambda: _workbench_before_commit(store, service, run, base_task_state, repair_project_revision),
            )
        except BuildRunConflict as exc:
            raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
        if result.artifact is None:
            raise HTTPException(status_code=422, detail={
                "passed": False,
                "diagnostics": [item.to_dict() for item in result.validation.diagnostics],
            })
        _publish_manual_chapter(store, service, task_id)
        final_state = service.inspect_graph()

        return {
            "task_id": task_id,
            "task": final_state.tasks[task_id].to_dict(),
            "artifact": result.artifact.to_dict() if result.artifact else None,
            "validation": result.validation.to_dict(),
            "disposition": result.disposition,
            "graph_revision": final_state.graph_revision,
            "pipeline_stage": store.project().get("pipeline_stage"),
            "materialization_status": _workbench_materialization_status(build_store, final_state, store),
            "preflight_report": dict(getattr(response, "preflight_report", {}) or {}),
        }

    @router.post("/file-projects/{project_id}/build-graph/tasks/{task_id}/preflight")
    def preflight_file_project_build_graph_task(
        project_id: str,
        task_id: str,
        request: BuildWorkbenchPreflightRequest,
    ) -> dict[str, Any]:
        """Preview the server-assembled task request without a provider call."""

        prompt = ""
        max_tokens = 0
        operation = request.operation
        preview_store = _store_for(project_id)
        with project_update_lock(preview_store.root):
            try:
                store, project, graph, _build_store, state, service = _build_workbench_context(project_id)
                task = graph.definition.tasks_by_id.get(task_id)
                if task is None:
                    raise HTTPException(status_code=404, detail="build_task_not_found")
                if graph.spec(task_id).kind != "model":
                    raise HTTPException(status_code=403, detail="build_task_not_rerunnable")
                task_state = state.tasks[task_id]
                if task_state.current_artifact_revision != request.expected_revision:
                    raise BuildRevisionConflict(
                        "build_revision_conflict",
                        "artifact revision changed before model preflight",
                        details={
                            "task_id": task_id,
                            "expected_revision": request.expected_revision,
                            "current_revision": task_state.current_artifact_revision,
                        },
                    )
                if task_state.active_run_id:
                    raise HTTPException(status_code=409, detail={
                        "code": "build_run_conflict",
                        "message": "task already has an active Build Graph run",
                        "details": {"task_id": task_id, "run_id": task_state.active_run_id},
                        "diagnostics": [],
                    })
                if task_state.status not in {"ready", "stale", "validation_failed", "completed"}:
                    raise HTTPException(status_code=409, detail={
                        "code": "build_run_conflict",
                        "message": "task is not in a state that can be previewed",
                        "details": {"task_id": task_id, "status": task_state.status},
                        "diagnostics": [],
                    })
                artifact = service.inspect_artifact(task_id)
                if artifact is None:
                    raise HTTPException(status_code=403, detail="build_task_not_rerunnable")
                if operation == "rerun":
                    _assert_workbench_planning_task_writable(store, task_id)
                    prompt, _contract = _build_workbench_rerun_prompt(
                        store, project, graph, service, task_id, require_existing=True
                    )
                else:
                    from packages.story_core.opening_build.runtime import enabled, assert_sources_current

                    if enabled(store):
                        try:
                            assert_sources_current(store)
                        except ValueError as exc:
                            raise HTTPException(status_code=409, detail=str(exc)) from exc
                    repair_request = _build_workbench_repair_prompt(
                        store, project, graph, service, task_id, task_state, artifact
                    )
                    if (
                        task_id == "power_system_paths"
                        and repair_request["path_scope"] is not None
                        and not repair_request["path_scope"].has_mutations
                    ):
                        return {
                            "task_id": task_id,
                            "operation": operation,
                            "preflight_report": {
                                "schema_version": "model-preflight/v1",
                                "status": "BLOCKED",
                                "reason": "repair_scope_unresolved",
                                "repair_actions": ["先修正或补充可定位到安全字段的诊断，再运行 AI 修复。"],
                            },
                        }
                    prompt = repair_request["prompt"]
                max_tokens = graph.spec(task_id).max_tokens
            except HTTPException:
                raise
            except BuildRevisionConflict as exc:
                raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
            except BuildRunConflict as exc:
                raise HTTPException(status_code=409, detail=exc.to_dict()) from exc
            except BuildGraphError as exc:
                raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

        try:
            plan = _preflight_workbench_model(
                task_id, prompt, max_tokens, operation=operation
            )
            report = dict(plan.report)
        except Exception as exc:
            report = {
                "schema_version": "model-preflight/v1",
                "status": "BLOCKED",
                "reason": "runtime_configuration_unavailable"
                if isinstance(exc, (RuntimeError, ValueError))
                else "preflight_unavailable",
                "repair_actions": ["检查运行配置后重新预检；此预览没有调用 provider。"],
            }
        return {"task_id": task_id, "operation": operation, "preflight_report": report}

    @router.post("/file-projects/{project_id}/world-build-jobs")
    def start_file_project_world_build_job(project_id: str) -> dict[str, object]:
        # Plan rule: starting a job while the legacy endpoint is mid-run
        # would also race.  Reuse the same cross-check helper so both
        # directions share one conflict guard.
        if _has_active_world_build_job(project_id):
            raise HTTPException(status_code=409, detail="world_build_in_progress")
        return _start_world_build_job(project_id)

    @router.get("/file-projects/{project_id}/world-build-jobs/current")
    def get_current_file_project_world_build_job(project_id: str) -> dict[str, object]:
        normalized_project_id = _strip_file_prefix(project_id)
        with _world_build_jobs_lock:
            job_id = _active_world_build_jobs.get(normalized_project_id)
            job = _world_build_jobs.get(job_id) if job_id else None
            if job is None:
                job = _load_world_build_job(_store_for(project_id))
            if job is None:
                raise HTTPException(status_code=404, detail="world_build_job_not_found")
            return _world_build_job_response(job)

    @router.get("/file-projects/{project_id}/world-build-jobs/{job_id}")
    def get_file_project_world_build_job(project_id: str, job_id: str) -> dict[str, object]:
        with _world_build_jobs_lock:
            job = _world_build_jobs.get(job_id)
            if job is None:
                job = _load_world_build_job(_store_for(project_id), job_id)
            if job is None or _strip_file_prefix(str(job.get("project_id", ""))) != _strip_file_prefix(project_id):
                raise HTTPException(status_code=404, detail="world_build_job_not_found")
            return _world_build_job_response(job)

    @router.get("/file-projects/{project_id}/foreshadowing")
    def get_file_project_foreshadowing(project_id: str) -> dict[str, Any]:
        store = _store_for(project_id)
        items = store.foreshadowing_ledger()
        return {
            "items": [item.model_dump() for item in items],
            "version": store.foreshadowing_version(items),
        }

    @router.put("/file-projects/{project_id}/foreshadowing")
    def update_file_project_foreshadowing(
        project_id: str,
        payload: ForeshadowingLedgerUpdateRequest,
    ) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            items = store.update_foreshadowing_ledger(
                [item.to_domain() for item in payload.items],
                expected_version=payload.base_version,
            )
        except ValueError as exc:
            if str(exc) == "foreshadowing_version_conflict":
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise
        return {
            "items": [item.model_dump() for item in items],
            "version": store.foreshadowing_version(items),
        }

    @router.get("/file-projects/{project_id}/characters")
    def get_file_project_characters(project_id: str) -> list[dict[str, Any]]:
        store = _store_for(project_id)
        return [item for item in store.state().get("characters", []) if isinstance(item, dict)]

    @router.put("/file-projects/{project_id}/characters/{character_name}")
    def update_file_project_character(project_id: str, character_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            return store.update_character(character_name, payload)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/file-projects/{project_id}/characters/{character_name}/complete-portrait")
    def complete_file_project_character_portrait(project_id: str, character_name: str) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            return store.complete_character_portrait(character_name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.put("/file-projects/{project_id}")
    def update_file_project(project_id: str, payload: FileProjectUpdateRequest) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            store.update_project(payload.model_dump(include=payload.model_fields_set))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _project_payload(store)

    @router.get("/file-projects/{project_id}/writing-packet")
    def get_file_project_writing_packet(project_id: str, chapter_number: int | None = None) -> dict[str, Any]:
        store = _store_for(project_id)
        return store.writing_packet(chapter_number)

    @router.post(
        "/file-projects/{project_id}/chapters/{chapter_number}/skill-reviews/commercial-shuangwen"
    )
    def run_file_project_shuangwen_review(
        project_id: str,
        chapter_number: int,
    ) -> dict[str, Any]:
        from packages.story_core.shuangwen_review import (
            ShuangwenReviewError,
            ShuangwenReviewPreconditionError,
        )

        store = _store_for(project_id)
        try:
            return store.run_shuangwen_review(
                chapter_number,
                model_gateway=shuangwen_model_gateway,
            )
        except FileNotFoundError as exc:
            if str(exc).startswith("chapter_not_found:"):
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ShuangwenReviewPreconditionError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            detail = str(exc)
            if detail == "commercial_shuangwen_skill_missing":
                raise HTTPException(status_code=404, detail=detail) from exc
            if detail.startswith("chapter_not_confirmed:") or detail in {
                "commercial_shuangwen_skill_disabled",
                "commercial_shuangwen_reviewer_disabled",
                "shuangwen_review_chapter_changed",
                "shuangwen_review_body_changed",
                "shuangwen_review_candidate_changed",
            }:
                raise HTTPException(status_code=409, detail=detail) from exc
            raise HTTPException(status_code=422, detail=detail) from exc
        except ShuangwenReviewError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @router.get("/file-projects/{project_id}/outline/rolling")
    def get_file_project_rolling_outline(project_id: str) -> dict[str, Any]:
        """Return the independent, upcoming chapter-outline window."""

        from packages.story_core.outline_manual_edit import author_rolling_chapter
        from packages.story_core.outline_rolling_store import RollingOutlineStore

        store = _store_for(project_id)
        outline = RollingOutlineStore(store.root).read_rolling_outline() or {
            "schema_version": "rolling-outline/v1",
            "chapters": [],
        }
        return {**outline, "chapters": [author_rolling_chapter(chapter) for chapter in outline["chapters"]]}

    @router.put("/file-projects/{project_id}/outline/rolling-chapter/{chapter_number}")
    def update_file_project_rolling_chapter(
        project_id: str,
        chapter_number: int,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Edit a rolling chapter and mark it as ``source="manual"``.

        The endpoint is the operator's (or the outline editor UI's) way
        to lock a chapter: after this call, ``RollingOutlineStore`` and
        ``RollingOutlinePlanner`` both skip the chapter, so subsequent
        rolling fills never overwrite the operator's edits (per plan
        rule "已存在或人工修改的细纲不会被覆盖").

        Errors:

        * 404 — project not found.
        * 422 — invalid ``chapter_number`` or no rolling outline on
          disk.
        """
        if chapter_number is None or int(chapter_number) < 1:
            raise HTTPException(
                status_code=422,
                detail="rolling_chapter_invalid_number",
            )
        from packages.story_core.outline_rolling_store import (
            RollingOutlineStore,
            RollingOutlineStoreError,
        )
        try:
            store = _store_for(project_id)
        except HTTPException:
            raise
        try:
            from packages.story_core.outline_manual_edit import author_rolling_chapter, edit_scene_outline
            def assert_scene_edit_allowed():
                _assert_file_project_lifecycle_mutation_allowed(store)
                from apps.api.services.ending_planning import ending_planning_jobs
                job = ending_planning_jobs.current(store)
                if job and job["status"] in {"queued", "running"}:
                    raise HTTPException(status_code=409, detail="project_generation_in_progress")
            updated = edit_scene_outline(store, int(chapter_number), dict(payload or {}),
                                         assert_allowed=assert_scene_edit_allowed)
        except (RollingOutlineStoreError, ValueError) as exc:
            raise HTTPException(status_code=409 if str(exc) == "rolling_chapter_changed" else 422, detail=str(exc)) from exc
        return {
            "schema_version": "file-project-rolling-chapter/v1",
            "project_id": project_id,
            "chapter": author_rolling_chapter(updated),
        }

    @router.get("/file-projects/{project_id}/prose-search")
    def search_file_project_prose(project_id: str, q: str = Query(min_length=1)) -> dict[str, Any]:
        from packages.story_core.context.prose_search import search_confirmed_prose
        store = _store_for(project_id)
        matches = search_confirmed_prose(
            store.chapter_store, q, through=max(store.chapter_numbers(), default=0),
            stale=set(store.continuity_store.get_stale_chapters()), limit=None, literal=True,
        )
        return {"matches": matches}

    @router.get("/file-projects/{project_id}/prompt-preview")
    def get_file_project_prompt_preview(project_id: str, chapter_number: int | None = None) -> dict[str, Any]:
        store = _store_for(project_id)
        return store.prompt_preview(chapter_number)

    @router.get("/file-projects/{project_id}/prompt-context")
    def get_file_project_prompt_context(project_id: str, chapter_number: int | None = None) -> dict[str, Any]:
        store = _store_for(project_id)
        return store.prompt_context(chapter_number)

    @router.get("/file-projects/{project_id}/prompt-templates")
    def get_file_project_prompt_templates(project_id: str) -> dict[str, Any]:
        store = _store_for(project_id)
        return {
            "schema_version": "project-prompt-templates/v1",
            "project_id": project_id,
            "templates": store.prompt_templates(),
        }

    @router.put("/file-projects/{project_id}/prompt-templates/{template_key}")
    def update_file_project_prompt_template(
        project_id: str,
        template_key: str,
        payload: PromptTemplateUpdateRequest,
    ) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            return store.set_prompt_template_override(
                template_key,
                payload.content,
                expected_version=payload.expected_version,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/file-projects/{project_id}/prompt-templates/{template_key}")
    def delete_file_project_prompt_template(
        project_id: str,
        template_key: str,
        expected_version: str | None = None,
    ) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            return store.delete_prompt_template_override(template_key, expected_version=expected_version)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/file-projects/{project_id}/prompt-calls")
    def list_file_project_prompt_calls(project_id: str, chapter_number: int | None = None) -> dict[str, Any]:
        store = _store_for(project_id)
        return {
            "schema_version": "prompt-call-list/v1",
            "project_id": project_id,
            "chapter_number": chapter_number,
            "calls": store.prompt_call_log().list(chapter_number=chapter_number),
        }

    @router.get("/file-projects/{project_id}/prompt-calls/{call_id}")
    def get_file_project_prompt_call(project_id: str, call_id: str) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            return store.prompt_call_log().get(call_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/file-projects/{project_id}/book-dissection/chapter")
    def dissect_file_project_chapter(project_id: str, payload: BookDissectionChapterRequest) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            chapter = dict(store.chapter(payload.chapter_number))
            body_snapshot_override = payload.body
            if body_snapshot_override is not None:
                chapter["body"] = body_snapshot_override
            return diagnose_project_chapter({"project": store.project(), "state": store.state()}, chapter)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/file-projects/{project_id}/generate-next")
    def generate_file_project_next(project_id: str, payload: FileProjectGenerateNextRequest | None = None) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            generated = store.generate_next_chapter(
                chapter_direction_id=payload.chapter_direction_id if payload else None
            )
        except ValueError as exc:
            _raise_file_project_error(exc)
        if generated.get("persisted"):
            _queue_chapter_window(store)
        return {
            "schema_version": "file-project-generate-next-response/v1",
            "project": _project_payload(store),
            "story": _story_payload(store),
            "generated": generated,
        }

    @router.post("/file-projects/{project_id}/regenerate-chapter")
    def regenerate_file_project_chapter(project_id: str, payload: FileProjectRegenerateRequest) -> dict[str, Any]:
        store = _store_for(project_id)
        try:
            generated = store.regenerate_chapter(payload.chapter_number, variant=payload.variant, guidance=payload.guidance)
        except ValueError as exc:
            _raise_file_project_error(exc)
        return {
            "schema_version": "file-project-regenerate-response/v1",
            "project": _project_payload(store),
            "story": _story_payload(store),
            "generated": generated,
        }

    @router.post("/file-projects/{project_id}/generation-jobs")
    def start_file_generation_job_route(
        project_id: str,
        payload: FileProjectGenerationJobRequest | None = None,
    ) -> dict[str, object]:
        return start_file_generation_job(project_id, payload)

    @router.post("/file-projects/{project_id}/continuous-generation-jobs")
    def start_continuous_generation_job_route(
        project_id: str,
        payload: FileProjectContinuousGenerationRequest,
    ) -> dict[str, object]:
        return start_continuous_generation_job(project_id, payload)

    @router.get("/file-projects/{project_id}/continuous-generation-jobs/current")
    def get_current_continuous_generation_job(
        project_id: str,
    ) -> dict[str, object]:
        return _continuous_generation_job_response(
            _load_continuous_generation_job_for_route(
                project_id,
                resume_safe=True,
            )
        )

    @router.get(
        "/file-projects/{project_id}/continuous-generation-jobs/{job_id}"
    )
    def get_continuous_generation_job(
        project_id: str,
        job_id: str,
    ) -> dict[str, object]:
        return _continuous_generation_job_response(
            _load_continuous_generation_job_for_route(
                project_id,
                job_id=job_id,
                resume_safe=True,
            )
        )

    @router.post(
        "/file-projects/{project_id}/continuous-generation-jobs/{job_id}/stop"
    )
    def stop_continuous_generation_job(
        project_id: str,
        job_id: str,
    ) -> dict[str, object]:
        store = _store_for(project_id)
        existing = _load_continuous_generation_job_for_route(
            project_id,
            job_id=job_id,
        )
        try:
            stopped = _continuous_job_store(store).request_stop(
                str(existing["job_id"])
            )
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=404,
                detail="continuous_generation_job_not_found",
            ) from exc
        return _continuous_generation_job_response(stopped)

    @router.get("/file-projects/{project_id}/generation-jobs")
    def list_file_generation_jobs(project_id: str, limit: int = 30) -> dict[str, object]:
        store = _store_for(project_id)
        items = []
        for job in _list_file_generation_jobs(store, limit=limit):
            items.append(
                {
                    "job_id": str(job.get("job_id", "")),
                    "story_id": str(job.get("story_id", "")),
                    "chapter_number": job.get("chapter_number") if isinstance(job.get("chapter_number"), int) else None,
                    "status": str(job.get("status", "")),
                    "progress": str(job.get("progress", "")),
                    "error": job.get("error"),
                    "created_at": str(job.get("created_at", "")),
                    "updated_at": str(job.get("updated_at", "")),
                }
            )
        return {"schema_version": "file-generation-job-history/v1", "items": items}

    @router.get("/file-projects/{project_id}/generation-jobs/current")
    def get_current_file_generation_job(project_id: str) -> dict[str, object]:
        requested_story_id = _strip_file_prefix(project_id)
        with _file_generation_jobs_lock:
            job: dict[str, object] | None = None
            active_job_id = _active_file_generation_jobs.get(requested_story_id) or _active_file_generation_jobs.get(
                _file_id(requested_story_id)
            )
            if active_job_id:
                job = _file_generation_jobs.get(active_job_id)
            if job is None:
                candidates = [
                    item
                    for item in _file_generation_jobs.values()
                    if _strip_file_prefix(str(item.get("story_id", ""))) == requested_story_id
                ]
                if candidates:
                    job = max(candidates, key=lambda item: str(item.get("updated_at", "")))
            if job is None:
                store = _store_for(project_id)
                job = _load_file_generation_job(store)
                if job is not None:
                    loaded_job_id = str(job.get("job_id", ""))
                    _file_generation_jobs[loaded_job_id] = job
                    if job.get("status") in {"queued", "running"}:
                        _active_file_generation_jobs[str(job.get("story_id", ""))] = loaded_job_id
            if job is None:
                raise HTTPException(status_code=404, detail="file_generation_job_not_found")
            _reconcile_file_generation_job_locked(job)
            return _file_generation_job_response(job)

    @router.get("/file-projects/{project_id}/generation-jobs/{job_id}")
    def get_file_generation_job(project_id: str, job_id: str) -> dict[str, object]:
        requested_story_id = _strip_file_prefix(project_id)
        with _file_generation_jobs_lock:
            job = _file_generation_jobs.get(job_id)
            if job is None:
                store = _store_for(project_id)
                job = _load_file_generation_job(store, job_id)
                if job is not None:
                    _file_generation_jobs[job_id] = job
            if job is None:
                raise HTTPException(status_code=404, detail="file_generation_job_not_found")
            if _strip_file_prefix(str(job.get("story_id", ""))) != requested_story_id:
                raise HTTPException(status_code=404, detail="file_generation_job_not_found")
            _reconcile_file_generation_job_locked(job)
            return _file_generation_job_response(job)

    @router.get("/file-projects/{project_id}/workflow-artifacts")
    def list_file_project_workflow_artifacts(
        project_id: str, job_id: str | None = None
    ) -> dict[str, object]:
        # Reject path-traversal payloads in the ``job_id`` query
        # parameter up front so the on-disk store never sees a
        # value that could escape ``.story-system/workflow/``.
        if job_id is not None:
            try:
                from packages.story_core.persistence.workflow_artifact_store import (
                    _validate_id,
                )

                _validate_id("job_id", job_id)
            except ValueError:
                raise HTTPException(
                    status_code=400, detail="workflow_artifact_invalid_job_id"
                )

        """List per-stage workflow artifacts the modular agent pipeline wrote.

        The new ``Director → Writer → FactExtractor`` pipeline
        stores one record per stage under
        ``.story-system/workflow/<job_id>/<stage_id>.json``.
        The workbench reads this list on page refresh to show
        the user what each agent saw and produced without
        re-running the model. The endpoint is intentionally
        read-only: a stage record is the agent's inspectable
        work product, not a control surface.
        """
        from packages.story_core.persistence.workflow_artifact_store import (
            WorkflowArtifactStore,
        )

        store = _store_for(project_id)
        workflow_store = WorkflowArtifactStore(store.root)
        if job_id is not None:
            job_dir = workflow_store.job_dir(job_id)
            job_ids = [job_id] if job_dir.is_dir() else []
        else:
            workflow_root = workflow_store.directory
            if not workflow_root.is_dir():
                job_ids = []
            else:
                job_ids = sorted(
                    path.name
                    for path in workflow_root.iterdir()
                    if path.is_dir()
                )
        items: list[dict[str, object]] = []
        for jid in job_ids:
            stages = workflow_store.list_stages(jid)
            items.append(
                {
                    "job_id": jid,
                    "stages": [
                        {
                            "stage_id": stage.stage_id,
                            "agent_id": stage.agent_id,
                            "status": stage.status,
                            "elapsed_ms": int(stage.elapsed_ms or 0),
                            "artifact_path": str(stage.artifact_path or ""),
                            "artifact_sha256": str(stage.artifact_sha256 or ""),
                            "reads": list(stage.reads or []),
                            "selected_entity_ids": list(
                                stage.selected_entity_ids or []
                            ),
                            "selected_module_ids": list(
                                stage.selected_module_ids or []
                            ),
                            "provider": str(stage.provider or ""),
                            "model": str(stage.model or ""),
                            "prompt_template_id": str(stage.prompt_template_id or ""),
                            "prompt_template_version": str(
                                stage.prompt_template_version or ""
                            ),
                            "output_summary": str(stage.output_summary or ""),
                            "error": str(stage.error or ""),
                            "started_at": str(stage.started_at or ""),
                            "finished_at": str(stage.finished_at or ""),
                        }
                        for stage in stages
                    ],
                }
            )
        return {
            "schema_version": "file-workflow-artifacts/v1",
            "project_id": project_id,
            "items": items,
        }

    @router.get(
        "/file-projects/{project_id}/workflow-artifacts/{job_id}/{stage_id}"
    )
    def get_file_project_workflow_artifact(
        project_id: str, job_id: str, stage_id: str
    ) -> dict[str, object]:
        # The URL path component already rejects ``..`` and ``/``,
        # but an explicit check protects against the rare case of
        # percent-encoded slashes or a misuse of the
        # ``workflow_artifact_invalid_*`` family of errors.
        try:
            from packages.story_core.persistence.workflow_artifact_store import (
                _validate_id,
            )

            _validate_id("job_id", job_id)
            _validate_id("stage_id", stage_id)
        except ValueError:
            raise HTTPException(
                status_code=400, detail="workflow_artifact_invalid_id"
            )

        """Read a single per-stage workflow artifact record.

        The workbench calls this when the user expands a
        stage row in the audit panel. The record carries the
        exact reads, the selected entity / module ids, the
        provider / model metadata, and the output summary —
        everything the workbench needs to render the
        "本步产物" / "模型调用" / "调用模块" sections
        without re-running the model.
        """
        from packages.story_core.persistence.workflow_artifact_store import (
            WorkflowArtifactStore,
        )

        store = _store_for(project_id)
        workflow_store = WorkflowArtifactStore(store.root)
        record = workflow_store.read_stage(job_id, stage_id)
        if record is None:
            raise HTTPException(
                status_code=404, detail="workflow_artifact_not_found"
            )
        return {
            "schema_version": "file-workflow-artifact/v1",
            "project_id": project_id,
            "job_id": job_id,
            "stage_id": stage_id,
            "stage": {
                "stage_id": record.stage_id,
                "agent_id": record.agent_id,
                "status": record.status,
                "elapsed_ms": int(record.elapsed_ms or 0),
                "artifact_path": str(record.artifact_path or ""),
                "artifact_sha256": str(record.artifact_sha256 or ""),
                "reads": list(record.reads or []),
                "selected_entity_ids": list(record.selected_entity_ids or []),
                "selected_module_ids": list(record.selected_module_ids or []),
                "provider": str(record.provider or ""),
                "model": str(record.model or ""),
                "prompt_template_id": str(record.prompt_template_id or ""),
                "prompt_template_version": str(
                    record.prompt_template_version or ""
                ),
                "output_summary": str(record.output_summary or ""),
                "error": str(record.error or ""),
                "started_at": str(record.started_at or ""),
                "finished_at": str(record.finished_at or ""),
            },
        }

    @router.get("/file-stories/{story_id}")
    def get_file_story(story_id: str) -> dict[str, Any]:
        wanted = _strip_file_prefix(story_id)
        for store in _stores():
            if _strip_file_prefix(_story_id_for(store)) == wanted:
                return _story_payload(store)
        raise HTTPException(status_code=404, detail="file_story_not_found")

    @router.get("/file-stories/{story_id}/overview")
    def get_file_story_overview(story_id: str) -> dict[str, Any]:
        return _story_overview_payload(_file_story_store(story_id))

    @router.get("/file-stories/{story_id}/chapters/{chapter_number}")
    def get_file_story_chapter(
        story_id: str,
        chapter_number: int = ApiPath(ge=1),
    ) -> dict[str, Any]:
        return _file_chapter_payload(_file_story_store(story_id), chapter_number)

    return router
