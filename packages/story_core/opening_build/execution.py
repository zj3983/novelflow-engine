"""Bind prose candidates to the materialized opening plan and confirmed state."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

from packages.story_core.models import NovelProject
from packages.story_core.persistence.project_locking import project_update_lock
from . import runtime


def source_fingerprint(store, *, project=None, outline=None, handoff=None):
    values = {
        "source_revision": runtime.source_revision(store, project=project, outline=outline),
        "state": store.snapshot_store.read_json(store.webnovel_dir / "state.json", {}),
        "rolling": store.snapshot_store.read_json(store.story_system_dir / "outline-generation" / "rolling_outline.json", None),
        "canonical_outline": store.snapshot_store.read_json(store.story_system_dir / "outline.json", None),
        "canonical_volume": store.snapshot_store.read_json(store.story_system_dir / "volume.json", None),
        "handoff": handoff if handoff is not None else store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", None),
    }
    for directory in (store.story_system_dir / "canon", store.chapters_dir):
        if directory.exists():
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    values[str(path.relative_to(store.root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def planning_projection(store, chapter_number):
    """Project only committed Opening artifacts, never canonical/rolling overrides."""
    from packages.story_core.agents.director.prompt import build_outline_execution_contract
    incremental = chapter_number >= (runtime.settings(store).get("incremental_from") or chapter_number + 1)
    plan = runtime.canonical_plan(store, through=chapter_number if incremental else None).outline.model_dump(mode="json")
    handoff = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", {})
    expected = next((item for item in handoff.get("outline_execution_contract", [])
                     if item["chapter_number"] == chapter_number), None)
    contract = build_outline_execution_contract(SimpleNamespace(
        chapter_number=chapter_number, nearby_outline=plan["chapters"]))
    if expected is None or contract is None or contract.model_dump(mode="json") != expected:
        raise ValueError("opening_prose_planning_contract_conflict")
    chapter = next(item for item in plan["chapters"] if item["chapter_number"] == chapter_number)
    volume = next(item for item in plan["arcs"] if item["start_chapter"] <= chapter_number <= item["end_chapter"])
    return plan, chapter, volume, deepcopy(expected)


def bind_story_planning(store, story):
    with project_update_lock(store.root):
        plan, chapter, volume, contract = planning_projection(store, story.current_chapter + 1)
        return story.model_copy(update={"outline_context": {
            "overall": plan["overall"], "arc": volume,
            "chapter": {**chapter, "execution_contract": contract},
        }}, deep=True)


def bind_director_planning(project_root, context):
    from packages.story_core.file_project_store import FileProjectStore
    store = FileProjectStore(project_root)
    if not runtime.enabled(store):
        return context
    with project_update_lock(store.root):
        authority = capture(store)
        if authority["chapter_number"] != context.chapter_number:
            raise ValueError("opening_prose_revision_conflict")
        plan, _chapter, volume, _contract = planning_projection(store, context.chapter_number)
        return context.model_copy(update={
            "nearby_outline": [item for item in plan["chapters"] if abs(item["chapter_number"] - context.chapter_number) <= 2],
            "volume": {**volume, "chapter_range": [volume["start_chapter"], volume["end_chapter"]]},
            "book_outline_summary": str(plan["overall"].get("story") or ""),
        }, deep=True)


def verify_writer_planning(project_root, artifact):
    """Reject a Director handoff that differs from the committed Opening contract."""
    from packages.story_core.file_project_store import FileProjectStore
    store = FileProjectStore(project_root)
    if not runtime.enabled(store):
        return
    with project_update_lock(store.root):
        authority = capture(store)
        if artifact.chapter_number != authority["chapter_number"]:
            raise ValueError("opening_prose_revision_conflict")
        _plan, _chapter, _volume, expected = planning_projection(store, artifact.chapter_number)
        if artifact.outline_contract is None or artifact.outline_contract.model_dump(mode="json") != expected or artifact.hook != expected["planned_hook"]:
            raise ValueError("opening_prose_planning_contract_conflict")


def capture(store):
    """Short admission lock. Model work must happen after this returns."""
    with project_update_lock(store.root):
        config = runtime.settings(store)
        if not config or config.get("sync_pending"):
            raise ValueError("opening_prose_not_ready")
        state_data = store.snapshot_store.read_json(store.webnovel_dir / "state.json", {})
        target = int(state_data.get("current_chapter") or 0) + 1
        project = NovelProject.model_validate(store.project())
        graph = runtime.graph_for(store, project)
        state = store.build_graph_store().read_state()
        if state is None or state.definition_fingerprint != graph.definition.definition_fingerprint:
            raise ValueError("opening_prose_graph_conflict")
        pending = config.get("pending_extension")
        if pending and target > pending.get("published_through", pending["start_chapter"] - 1):
            raise ValueError("opening_prose_not_ready")
        marker = store.build_graph_materialization()
        handoff = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", {})
        revisions = {key: task.current_artifact_revision for key, task in state.tasks.items()}
        if pending:
            base = pending["base_artifact_revisions"]
            if not marker or marker.get("artifact_revisions") != base or any(
                revisions.get(key) != revision or state.tasks[key].status != "completed"
                for key, revision in base.items() if key != "outline_execution_contract"
            ):
                raise ValueError("opening_prose_materialization_required")
            task = state.tasks[f"chapter_outline_{target}"]
            if task.status != "completed" or task.current_artifact_revision != pending["published_revision"]:
                raise ValueError("opening_prose_graph_not_clean")
        else:
            if any(task.status != "completed" or task.active_run_id for task in state.tasks.values()):
                raise ValueError("opening_prose_graph_not_clean")
            if not marker or marker.get("artifact_revisions") != revisions:
                raise ValueError("opening_prose_materialization_required")
            artifact = store.build_graph_store().read_artifact("outline_execution_contract")
            if artifact is None or handoff != artifact.payload:
                raise ValueError("opening_prose_handoff_conflict")
        if not any(item.get("chapter_number") == target for item in handoff.get("outline_execution_contract", [])):
            raise ValueError("opening_prose_chapter_not_planned")
        versions = config.get("plan_versions") or []
        version = pending or (versions[-1] if versions else {"version": 1, "start_chapter": 1, "end_chapter": config.get("chapter_count", 3)})
        if not version["start_chapter"] <= target <= version["end_chapter"]:
            raise ValueError("opening_prose_chapter_not_planned")
        planning_projection(store, target)
        store.require_volume_detail_for_prose(target)
        fingerprint = source_fingerprint(store)
        execution = config.get("execution")
        if execution:
            if execution.get("source_fingerprint") != fingerprint or (not pending and execution.get("graph_revision") != state.graph_revision):
                raise ValueError("opening_prose_source_conflict")
        else:
            runtime.assert_sources_current(store)
            if target != 1 or project.pipeline_stage != "environment_ready":
                raise ValueError("opening_prose_not_ready")
        if target >= (config.get("incremental_from") or target + 1):
            # Later chapters may publish during this model call or candidate review.
            # Bind the candidate to the exact published prefix and the latest Canon.
            outline = store.snapshot_store.read_json(store.webnovel_dir / "outline.json", {})
            prefix = {**outline, "chapters": outline["chapters"][:target]}
            contracts = {"outline_execution_contract": handoff["outline_execution_contract"][:target]}
            selected = {key: revision for key, revision in revisions.items()
                        if key != "outline_execution_contract" and
                        (not key.startswith("chapter_outline_") or int(key.rsplit("_", 1)[1]) <= target)}
            return {"schema_version": "opening-prose-authority/v2", "chapter_number": target,
                    "plan_version": version["version"], "artifact_revisions": selected,
                    "source_fingerprint": source_fingerprint(store, outline=prefix, handoff=contracts)}
        return {
            "schema_version": "opening-prose-authority/v1",
            "chapter_number": target, "graph_revision": state.graph_revision,
            "definition_fingerprint": state.definition_fingerprint,
            "artifact_revisions": revisions, "source_fingerprint": fingerprint,
            "plan_version": version["version"],
        }


def verify(store, authority):
    if not isinstance(authority, dict) or authority != capture(store):
        raise ValueError("opening_prose_revision_conflict")


def record_confirmation(store, candidate):
    """Called inside the existing chapter+Canon confirmation transaction."""
    if not runtime.enabled(store):
        return
    authority = candidate.submission_payload.get("opening_authority")
    if not isinstance(authority, dict):
        raise ValueError("opening_prose_authority_missing")
    config = dict(runtime.settings(store))
    config["execution"] = {
        "graph_revision": config["execution"]["graph_revision"] if config.get("execution") else authority["graph_revision"],
        "confirmed_through": candidate.chapter_number,
        "source_fingerprint": source_fingerprint(store),
    }
    pending = config.get("pending_extension")
    if pending:
        pending.update(confirmed_through=candidate.chapter_number, source_fingerprint=config["execution"]["source_fingerprint"])
    receipt = {
        "schema_version": "opening-prose-receipt/v1", "candidate_id": candidate.candidate_id,
        "chapter_number": candidate.chapter_number, "authority": deepcopy(authority),
        "plan_version": authority["plan_version"],
        "context_trace_ids": list(candidate.context_trace_ids),
    }
    store.snapshot_store.replace_json_transaction({
        store.webnovel_dir / runtime.SETTINGS: config,
        store.webnovel_dir / "opening_execution_receipts" / f"{candidate.chapter_number}.json": receipt,
    })
