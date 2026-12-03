from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StringConstraints
from typing import Annotated

from packages.story_core.candidate_draft import CandidateDraft
from packages.story_core.candidate_editing import candidate_authority, save_edit
from packages.story_core.candidate_semantics import proposals_for
from packages.story_core.file_project_store import FileProjectStore
from packages.story_core.opening_build.execution import source_fingerprint
from packages.story_core.persistence.project_locking import project_update_lock
from packages.story_core.persistence.candidate_store import CandidateSummary
from packages.story_core.simplified_review import build_simplified_review
from packages.story_core.review.prose_checks import run_prose_checks, with_prose_annotation_evidence


def _strip_file_prefix(value: str) -> str:
    return value[len("file:") :] if value.startswith("file:") else value


def _file_id(value: str) -> str:
    return value if value.startswith("file:") else f"file:{value}"


def _candidate_project_ids(
    store: FileProjectStore,
    requested_project_id: str,
) -> set[str]:
    project = store.project()
    state = store.persisted_state()
    raw_ids = {
        str(project.get("project_id") or "").strip(),
        str(project.get("active_story_id") or "").strip(),
        str(state.get("story_id") or "").strip(),
        str(store.root.name).strip(),
        str(requested_project_id or "").strip(),
    }
    accepted: set[str] = set()
    for raw_id in raw_ids:
        if not raw_id:
            continue
        plain_id = _strip_file_prefix(raw_id)
        accepted.update({raw_id, plain_id, _file_id(plain_id)})
    return accepted


def _candidate_payload(candidate: Any) -> dict[str, Any]:
    payload = dict(candidate.to_dict())
    quality = dict(payload.get("quality_report") or {})
    # Older modular candidates skipped these checks. Backfill the read view
    # only, keeping candidate files and accepted historical reviews intact.
    if (
        payload.get("status") == "pending"
        and "modular_pipeline" in quality
        and (quality.get("review_result") or {}).get("schema_version") != "review-result/v2"
        and any(not isinstance(quality.get(key), dict) for key in ("ai_flavor_review", "prose_style_review"))
    ):
        for key, report in run_prose_checks(str(payload.get("body") or "")).items():
            if not isinstance(quality.get(key), dict):
                quality[key] = report
        quality["prose_checks_backfilled_on_read"] = True
    quality = with_prose_annotation_evidence(str(payload.get("body") or ""), quality)
    quality["simplified_review"] = build_simplified_review(quality)
    payload["quality_report"] = quality
    return payload


def _candidate_list_item_payload(candidate: Any) -> dict[str, Any]:
    payload = _candidate_payload(candidate)
    payload.pop("submission_payload", None)
    payload.pop("continuity_delta", None)
    payload.pop("context_trace_ids", None)
    return payload


def latest_pending_candidate(store: FileProjectStore, project_id: str, current_chapter: int) -> CandidateSummary | None:
    accepted_ids = _candidate_project_ids(store, project_id)
    summaries = [item for item in store.candidate_store.summaries() if item["project_id"] in accepted_ids]
    confirmed_at: dict[int, str] = {}
    for item in summaries:
        if item["status"] == "confirmed":
            number = item["chapter_number"]
            confirmed_at[number] = max(confirmed_at.get(number, ""), item["confirmed_at"] or item["created_at"])
    last_confirmation = max(confirmed_at.values(), default="")
    for item in sorted(summaries, key=lambda row: row["created_at"], reverse=True):
        number = item["chapter_number"]
        if item["status"] != "pending" or (number in confirmed_at and item["created_at"] <= confirmed_at[number]):
            continue
        if item["operation"] == "generate" and number == current_chapter + 1:
            return item
        # A historical draft predating a later confirmation remains in its
        # chapter's history; it no longer represents the author's current task.
        if number > current_chapter or item["created_at"] <= last_confirmation:
            continue
        if item["operation"] == "regenerate":
            return item
        if item["historical_repair"] and item["review_source"] == source_fingerprint(store):
            return item
    return None


def _candidate_workflow(store: FileProjectStore, candidate: CandidateDraft) -> dict[str, Any]:
    next_chapter = int(store.persisted_state().get("current_chapter") or 0) + 1
    pending = candidate.status == "pending"
    editable = pending and candidate.operation == "generate" and candidate.chapter_number == next_chapter and bool(
        candidate.submission_payload.get("director_artifact")
    )
    binding = candidate.review_binding
    repair = candidate.quality_report.get("review_repair")
    recheckable = editable or (pending and (
        binding.get("kind") == "legacy-review-repair/v1" or (
            isinstance(repair, dict) and bool(repair.get("edits"))
        )
    ))
    source = source_fingerprint(store) if pending and (editable or binding.get("state") == "checked") else None
    review_state = binding.get("state", "legacy")
    if pending and review_state == "checked" and binding.get("source") != source:
        review_state = "stale"
    semantic_review = candidate.quality_report.get("candidate_semantic_review") or {}
    verdicts = {item["change_id"]: item["verdict"] for item in semantic_review.get("decisions", [])}
    changes = None if candidate.continuity_delta is None else [
        {**item, "verdict": verdicts.get(item["change_id"])}
        for item in proposals_for(candidate.continuity_delta)
    ]
    return {
        "revision": candidate_authority(candidate),
        "source_revision": source,
        "can_edit": editable,
        "can_recheck": recheckable,
        "review_state": review_state,
        "changes": changes,
    }


class EditCandidateRequest(BaseModel):
    expected: str
    expected_source: str
    body: str


class RecheckCandidateRequest(BaseModel):
    expected: str


def _raise_candidate_error(exc: ValueError) -> None:
    detail = str(exc)
    if detail in {"candidate_revision_conflict", "candidate_source_changed", "candidate_review_source_changed"} or detail.startswith(
        (
            "chapter_frozen:",
            "next_volume_required:",
            "volume_detail_required:",
            "volume_detail_incomplete:",
        )
    ):
        raise HTTPException(status_code=409, detail=detail) from exc
    raise HTTPException(status_code=400, detail=detail) from exc


SceneText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class TrialSceneRequest(BaseModel):
    goal: SceneText
    obstacle: SceneText
    payoff: SceneText


class FutureIntentRequest(BaseModel):
    text: str
    expected_source: str


def register_file_project_candidate_routes(
    router: APIRouter,
    *,
    store_for: Callable[[str], FileProjectStore],
    assert_mutation_allowed: Callable[[FileProjectStore], None],
    project_payload: Callable[[FileProjectStore], dict[str, Any]],
    story_payload: Callable[[FileProjectStore], dict[str, Any]],
    overview_payload: Callable[[FileProjectStore], dict[str, Any]],
    chapter_payload: Callable[[FileProjectStore, int], dict[str, Any]],
    start_review_job: Callable[..., dict[str, object]],
) -> None:
    @router.get("/file-projects/{project_id}/opening-trial")
    def get_opening_trial(project_id: str):
        store = store_for(project_id)
        outline = store.project_outline()
        chapter = next((c for c in outline["chapters"] if c["chapter_number"] == 1), {})
        return {key: chapter.get(key, "") for key in ("goal", "obstacle", "payoff")}

    @router.put("/file-projects/{project_id}/opening-trial")
    def save_opening_trial(project_id: str, payload: TrialSceneRequest):
        from packages.story_core.opening_setup_store import prepare_opening_trial
        store = store_for(project_id)
        assert_mutation_allowed(store)
        try:
            return prepare_opening_trial(store, **payload.model_dump())
        except ValueError as exc:
            raise HTTPException(409, detail=str(exc)) from exc

    @router.get("/file-projects/{project_id}/future-intent")
    def get_future_intent(project_id: str):
        from packages.story_core.longform_lifecycle import author_future_intent
        store = store_for(project_id)
        with project_update_lock(store.root):
            return {"text": author_future_intent(store), "source": source_fingerprint(store),
                    "from_chapter": int(store.persisted_state().get("current_chapter") or 0) + 1}

    @router.put("/file-projects/{project_id}/future-intent")
    def update_future_intent(project_id: str, payload: FutureIntentRequest):
        from packages.story_core.longform_lifecycle import save_future_intent
        store = store_for(project_id)
        assert_mutation_allowed(store)
        try:
            save_future_intent(store, payload.text, expected_source=payload.expected_source)
        except ValueError as exc:
            _raise_candidate_error(exc)
        return get_future_intent(project_id)

    @router.get("/file-projects/{project_id}/candidates")
    def list_file_project_candidates(
        project_id: str,
        chapter_number: int | None = None,
    ) -> dict[str, Any]:
        store = store_for(project_id)
        accepted_project_ids = _candidate_project_ids(store, project_id)
        items = [
            item
            for item in store.candidate_store.list(chapter_number=chapter_number)
            if item.project_id in accepted_project_ids
        ]
        return {
            "schema_version": "file-project-candidate-list/v1",
            "items": [_candidate_list_item_payload(item) for item in items],
        }

    @router.get("/file-projects/{project_id}/candidates/{candidate_id}")
    def get_file_project_candidate(
        project_id: str,
        candidate_id: str,
    ) -> dict[str, Any]:
        store = store_for(project_id)
        candidate = store.candidate_store.get(candidate_id)
        if (
            candidate is None
            or candidate.project_id not in _candidate_project_ids(store, project_id)
        ):
            raise HTTPException(status_code=404, detail="candidate_not_found")
        return {
            "schema_version": "file-project-candidate/v1",
            "candidate": _candidate_payload(candidate),
            "workflow": _candidate_workflow(store, candidate),
        }

    @router.post("/file-projects/{project_id}/candidates/{candidate_id}/edit")
    def edit_file_project_candidate(
        project_id: str, candidate_id: str, payload: EditCandidateRequest,
    ) -> dict[str, Any]:
        store = store_for(project_id)
        assert_mutation_allowed(store)
        try:
            candidate = save_edit(store, candidate_id, body=payload.body,
                                  expected=payload.expected, expected_source=payload.expected_source)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            _raise_candidate_error(exc)
        return {
            "schema_version": "file-project-candidate/v1",
            "candidate": _candidate_payload(candidate),
            "workflow": _candidate_workflow(store, candidate),
        }

    @router.post("/file-projects/{project_id}/candidates/{candidate_id}/recheck")
    def recheck_file_project_candidate(
        project_id: str, candidate_id: str, payload: RecheckCandidateRequest,
    ) -> dict[str, object]:
        try:
            return start_review_job(project_id, candidate_id, expected=payload.expected)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            _raise_candidate_error(exc)

    @router.post("/file-projects/{project_id}/candidates/{candidate_id}/discard")
    def discard_file_project_candidate(
        project_id: str,
        candidate_id: str,
    ) -> dict[str, Any]:
        store = store_for(project_id)
        assert_mutation_allowed(store)
        with project_update_lock(store.root):
            candidate = store.candidate_store.get(candidate_id)
            if (
                candidate is None
                or candidate.project_id not in _candidate_project_ids(store, project_id)
            ):
                raise HTTPException(status_code=404, detail="candidate_not_found")
            try:
                candidate.discard()
            except ValueError as exc:
                _raise_candidate_error(exc)
            store.candidate_store.save(candidate)
        return {
            "schema_version": "file-project-candidate-discard/v1",
            "candidate": candidate.to_dict(),
        }

    @router.post("/file-projects/{project_id}/candidates/{candidate_id}/confirm")
    def confirm_file_project_candidate(
        project_id: str,
        candidate_id: str,
        force: bool = False,
        expected: str | None = None,
        compact: bool = False,
    ) -> dict[str, Any]:
        store = store_for(project_id)
        assert_mutation_allowed(store)
        try:
            with project_update_lock(store.root):
                if expected is not None:
                    candidate = store.candidate_store.get(candidate_id)
                    if candidate is None or candidate.project_id not in _candidate_project_ids(store, project_id):
                        raise FileNotFoundError("candidate_not_found")
                    if candidate.status == "pending" and candidate_authority(candidate) != expected:
                        raise ValueError("candidate_revision_conflict")
                confirmed = store.confirm_candidate(candidate_id, accept_quality_warnings=force)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            _raise_candidate_error(exc)
        result = {**confirmed, "project": project_payload(store)}
        if compact:
            number = confirmed["candidate"]["chapter_number"]
            return {**result, "overview": overview_payload(store), "chapter": chapter_payload(store, number)}
        return {**result, "story": story_payload(store)}
