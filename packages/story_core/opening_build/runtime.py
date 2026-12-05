"""Domain contracts, explicit migration and atomic opening materialization."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

from pydantic import ValidationError

from packages.story_core.build_graph.contracts import (
    BUILD_GRAPH_STATE_SCHEMA, BuildGraphState, BuildTaskState, BuildDiagnostic,
)
from packages.story_core.character_profiles import character_profile_roster_quality_issues, is_generic_character_content
from packages.story_core.models import NovelProject
from packages.story_core.persistence.project_locking import project_update_lock
from packages.story_core.world_build.definition import build_world_build_graph
from packages.story_core.world_build.validators import make_world_validators
from packages.story_core.world_build.tasks import bounded_json_projection
from packages.story_core.story_core_card import StoryCoreCard, story_core_projection, merge_story_core_into_overall
from packages.story_core.outline_planning import (
    required_planning_character_fields, validate_concrete_chapter_contract, validate_generated_opening_plan,
)
from packages.story_core.volume_outline import validate_volume_structure
from packages.story_core.agents.director.prompt import build_outline_execution_contract
from .contracts import output_model
from .definition import CHAPTER_COUNT, INITIAL_CHAPTER_COUNT, opening_graph


SETTINGS = "opening_build.json"
SOURCE_FILES = ("outline.json", "opening_brief.json", "opening_directions.json", "story_core.json")


def settings(store):
    return store.snapshot_store.read_json(store.webnovel_dir / SETTINGS, None)


def enabled(store):
    return hasattr(store, "webnovel_dir") and hasattr(store, "snapshot_store") and bool(settings(store))


def graph_for(store, project):
    from packages.story_core.world_build.definition import build_world_build_graph
    if not enabled(store):
        return build_world_build_graph(project)
    locked_project = definition_project(store, project)
    graph = opening_graph(locked_project, chapter_count=settings(store).get("chapter_count", CHAPTER_COUNT))
    if settings(store).get("topology") is None:
        state = store.build_graph_store().read_state()
        legacy = opening_graph(locked_project, bind_topology=False, chapter_count=settings(store).get("chapter_count", CHAPTER_COUNT))
        if state and state.definition_fingerprint == legacy.definition.definition_fingerprint:
            return legacy
    return graph


def topology(graph):
    return {"genre_plugin_ids": [graph.plugin_id], "power_progression_mode": graph.power_progression_mode}


def definition_project(store, project):
    """Use the activated topology for reads, even while author inputs differ."""
    config = settings(store)
    locked = config.get("topology")
    if locked is None:
        # Iteration-0 settings did not store topology. Recover it read-only
        # from the committed input, verifying against the persisted definition.
        root = store.build_graph_store().read_artifact("world_input")
        author = config["author_input"]
        ids = author.get("genre_plugin_ids", [])
        if root and root.payload.get("novel_type_id"):
            ids = [root.payload["novel_type_id"]]
        state = store.build_graph_store().read_state()
        preferred_mode = root.payload.get("power_progression_mode") if root else author.get("power_progression_mode")
        modes = [preferred_mode] if preferred_mode in {"custom", "traditional_class"} else ["custom", "traditional_class"]
        for mode in modes:
            historical = NovelProject.model_validate({**author, "project_id": project.project_id, "world_blueprint": {
                "genre_plugin_ids": ids, "power_progression_mode": mode,
            }})
            for bind_topology in (True, False):
                recovered = opening_graph(historical, bind_topology=bind_topology, chapter_count=config.get("chapter_count", CHAPTER_COUNT))
                if state and recovered.definition.definition_fingerprint == state.definition_fingerprint:
                    locked = topology(recovered)
                    break
            if locked is not None:
                break
        if locked is None:
            raise ValueError("opening_topology_snapshot_missing")
    candidate = project.model_copy(deep=True)
    candidate.world_blueprint.update(deepcopy(locked))
    return candidate


def source_revision(store, *, project=None, outline=None):
    project = project if project is not None else store.project()
    fields = {key: project.get(key) for key in (
        "title", "seed_outline", "world_summary", "current_focus", "author_constraints",
        "world_blueprint", "character_profiles", "relationship_graph",
    )}
    sources = {name: store.snapshot_store.read_json(store.webnovel_dir / name, None) for name in SOURCE_FILES}
    # Preserve legacy fingerprints when optional creation inputs are absent.
    fields.update({key: project[key] for key in ("target_words", "target_chapter_words", "publication_platform_id", "reader_channel_id")
                   if project.get(key) is not None})
    if outline is not None:
        sources["outline.json"] = outline
    sources["current_chapter"] = store.snapshot_store.read_json(store.webnovel_dir / "state.json", {}).get("current_chapter", 0)
    return hashlib.sha256(json.dumps([fields, sources], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def assert_sources_current(store):
    config = settings(store)
    if config:
        assert_unwritten(store)
    if config and (config.get("sync_pending") or config.get("source_revision") != source_revision(store)):
        raise ValueError("opening_source_changed_sync_required")


def assert_planning_sources_current(store):
    """Admit a future-only planning run against the last confirmed snapshot."""
    config = settings(store)
    if config and config.get("execution"):
        from .execution import source_fingerprint

        pending = config.get("pending_extension")
        if not pending or pending.get("source_fingerprint") != source_fingerprint(store):
            raise ValueError("opening_planning_source_conflict")
        if int(store.state().get("current_chapter") or 0) != pending["confirmed_through"]:
            raise ValueError("opening_planning_source_conflict")
        return
    assert_sources_current(store)


def assert_unwritten(store):
    if int(store.snapshot_store.read_json(store.webnovel_dir / "state.json", {}).get("current_chapter") or 0) > 0:
        raise ValueError("opening_requires_unwritten_project")


def reject_legacy_generation(store):
    if enabled(store):
        raise ValueError("opening_build_use_workbench")


def reject_legacy_downstream_edit(store, payload):
    if not enabled(store):
        return
    from packages.story_core.project_outline import outline_from_legacy_project
    current = store.snapshot_store.read_json(store.webnovel_dir / "outline.json", None)
    if current is None:
        current = outline_from_legacy_project(store.project())
    if any(payload.get(key, []) != current.get(key, []) for key in ("arcs", "chapters")):
        raise ValueError("opening_build_use_workbench")


def author_input(store):
    project = store.project()
    outline = store.snapshot_store.read_json(store.webnovel_dir / "outline.json", {})
    from packages.story_core.story_core_card import story_core_from_overall
    return {
        "title": project.get("title", ""), "seed_outline": project.get("seed_outline", ""),
        "author_constraints": project.get("author_constraints", []),
        **{key: project[key] for key in ("target_words", "target_chapter_words", "publication_platform_id", "reader_channel_id")
           if project.get(key) is not None},
        "current_focus": project.get("current_focus", ""),
        "genre_plugin_ids": (project.get("world_blueprint") or {}).get("genre_plugin_ids", []),
        "power_progression_mode": build_world_build_graph(NovelProject.model_validate(project)).power_progression_mode,
        "source_premise": (project.get("world_blueprint") or {}).get("source_premise") or (project.get("world_blueprint") or {}).get("imported_premise") or "",
        "story_core": story_core_from_overall(outline.get("overall", {}), title=project.get("title", "")).model_dump(mode="json"),
        "brief": store.snapshot_store.read_json(store.webnovel_dir / "opening_brief.json", {}),
        "chapter_count": ((settings(store) or {}).get("author_input") or {}).get("chapter_count", INITIAL_CHAPTER_COUNT),
    }


def activate(store, expected_graph_revision):
    """Sanctioned additive migration; only an explicit write action calls this."""
    with project_update_lock(store.root):
        assert_unwritten(store)
        if enabled(store):
            return
        project = NovelProject.model_validate(store.project())
        old_graph = build_world_build_graph(project)
        graph = opening_graph(project)
        old = store.build_graph_store().read_state()
        if (old.graph_revision if old else None) != expected_graph_revision:
            raise ValueError("build_graph_changed")
        if old and (
            old.schema_version != BUILD_GRAPH_STATE_SCHEMA
            or old.definition_fingerprint != old_graph.definition.definition_fingerprint
            or old.graph_id != old_graph.definition.graph_id
            or set(old.tasks) != set(old_graph.definition.ordered_task_ids)
        ):
            raise ValueError("build_graph_state_mismatch")
        if old and any(task.active_run_id for task in old.tasks.values()):
            raise ValueError("build_run_in_progress")
        tasks = {}
        for task_id in graph.definition.ordered_task_ids:
            previous = old.tasks.get(task_id) if old else None
            if previous and previous.current_artifact_revision is not None:
                tasks[task_id] = replace(previous, status="stale", validation_status="unknown", active_run_id=None)
            else:
                tasks[task_id] = BuildTaskState(task_id=task_id, status="blocked" if graph.spec(task_id).task.dependencies else "ready")
        state = BuildGraphState(
            schema_version=BUILD_GRAPH_STATE_SCHEMA, graph_id=graph.definition.graph_id,
            graph_revision=(old.graph_revision + 1 if old else 0), tasks=tasks,
            runs=old.runs if old else {}, definition_fingerprint=graph.definition.definition_fingerprint,
        )
        config = {"schema_version": "opening-build/v1", "chapter_count": INITIAL_CHAPTER_COUNT,
                  "source_revision": source_revision(store), "author_input": author_input(store),
                  "topology": topology(graph)}
        _prepared, payloads = store.update_project({"pipeline_stage": "world_ready"}, _commit=False)
        payloads[store.webnovel_dir / SETTINGS] = config
        payloads[store.build_graph_store().state_path] = state.to_dict()
        if old:
            payloads[store.webnovel_dir / "build_graph_archives" / ("opening-" + uuid4().hex) / "build_graph.json"] = old.to_dict()
        store.snapshot_store.replace_json_transaction(payloads)


def _artifact(store, task_id):
    item = store.build_graph_store().read_artifact(task_id)
    if item is None:
        raise ValueError(f"opening_dependency_missing:{task_id}")
    return deepcopy(item.payload)


def sync_input(store, expected_graph_revision):
    with project_update_lock(store.root):
        assert_unwritten(store)
        if not enabled(store):
            raise ValueError("opening_graph_not_enabled")
        config = dict(settings(store))
        project = NovelProject.model_validate(store.project())
        previous_graph = graph_for(store, project)
        graph = opening_graph(project, chapter_count=config.get("chapter_count", CHAPTER_COUNT))
        state = store.build_graph_store().read_state()
        if state is None:
            raise ValueError("build_graph_not_initialized")
        if state.graph_revision != expected_graph_revision:
            raise ValueError("build_graph_changed")
        if any(task.active_run_id for task in state.tasks.values()):
            raise ValueError("build_run_in_progress")
        # Verify the old definition before authorizing a sanctioned migration.
        store.build_graph_store().initialize(previous_graph.definition)
        current_input = author_input(store)
        _prepared, payloads = store.update_project({"pipeline_stage": "world_ready"}, _commit=False)
        config.update(topology=topology(graph), sync_pending=True)
        payloads[store.webnovel_dir / SETTINGS] = config
        if graph.definition.definition_fingerprint != state.definition_fingerprint:
            tasks = {}
            for task_id in graph.definition.ordered_task_ids:
                previous = state.tasks.get(task_id)
                if previous is None:
                    # A removed task can return on a later genre switch. Keep
                    # its revision high-water mark; never overwrite history.
                    history = store.build_graph_store().artifact_history(task_id)
                    previous = BuildTaskState(task_id=task_id, current_artifact_revision=history[-1].revision if history else None)
                tasks[task_id] = replace(previous, active_run_id=None, validation_status="unknown",
                    status="stale" if previous.current_artifact_revision is not None else "blocked" if graph.spec(task_id).task.dependencies else "ready")
            payloads[store.webnovel_dir / "build_graph_archives" / ("opening-" + uuid4().hex) / "build_graph.json"] = state.to_dict()
            state = replace(state, graph_revision=state.graph_revision + 1, tasks=tasks,
                            definition_fingerprint=graph.definition.definition_fingerprint)
            payloads[store.build_graph_store().state_path] = state.to_dict()
        # Publish definition/settings/readiness together. If the following core
        # commit fails, sync_pending keeps execution blocked and sync retryable.
        store.snapshot_store.replace_json_transaction(payloads)
        validators = validators_for(store, project)
        validators["opening.opening_input"] = lambda payload: payload == current_input
        service = store.build_graph_service(graph.definition, validators=validators)
        result = service.commit_candidate(
            "opening_input", current_input, source="imported",
            expected_revision=state.tasks["opening_input"].current_artifact_revision,
            requested_writes=graph.spec("opening_input").task.owns,
        )
        if result.artifact is None:
            raise ValueError("opening_input_invalid")
        config.update(author_input=current_input, source_revision=source_revision(store), sync_pending=False)
        # On interruption before this record, the previous source hash keeps
        # execution blocked until an explicit retry; no stale input can run.
        store.snapshot_store.replace_json_transaction({store.webnovel_dir / SETTINGS: config})


def assembled_plan(store, *, through=None):
    # Select every revision from one locked snapshot. Reading the complete graph
    # again for each chapter makes long-volume reads quadratic in chapter count.
    with project_update_lock(store.root):
        build_store = store.build_graph_store()
        state = build_store.read_state()

        def artifact(task_id):
            task = state.tasks.get(task_id) if state else None
            revision = task.current_artifact_revision if task else None
            item = build_store.read_artifact(task_id, revision) if revision is not None else None
            if item is None:
                raise ValueError(f"opening_dependency_missing:{task_id}")
            return deepcopy(item.payload)

        overall = artifact("book_outline")["overall"]
        core = StoryCoreCard.model_validate(artifact("story_core")["story_core"])
        overall = merge_story_core_into_overall(overall, core, overwrite=False)
        arcs = artifact("volume_plan")["arcs"]
        chains = {item["arc_id"]: item["nodes"] for item in artifact("event_chains")["event_chains"]}
        for arc in arcs:
            arc["story_nodes"] = chains[arc["id"]]
        return {
            "outline": {"schema_version": "project-outline/v1", "overall": overall, "arcs": arcs,
                        "chapters": [artifact(f"chapter_outline_{n}")["chapter"] for n in range(1, (through or settings(store).get("chapter_count", CHAPTER_COUNT)) + 1)]},
            "characters": artifact("detailed_characters")["characters"],
        }


def next_chapter_window(store):
    """Start a batch when the last published chapter has been confirmed."""
    config = settings(store) or {}
    execution = config.get("execution")
    if not execution or config.get("pending_extension"):
        return None
    current = execution["confirmed_through"]
    if current != config["chapter_count"]:
        return None
    start = current + 1
    outline = store.snapshot_store.read_json(store.webnovel_dir / "outline.json", {})
    arc = next((item for item in outline.get("arcs", []) if item["start_chapter"] <= start <= item["end_chapter"]), None)
    if arc is None:
        return None
    return {
        "start_chapter": start,
        "end_chapter": min(current + CHAPTER_COUNT, arc["end_chapter"]),
        "next_volume": start == arc["start_chapter"],
    }


def narrow_legacy_window(store, project, state):
    """Trim unbuilt legacy tasks after build admission checks under the project lock."""
    config = settings(store)
    if not config or config["chapter_count"] <= INITIAL_CHAPTER_COUNT:
        return False
    published = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", {})
    contracts = published.get("outline_execution_contract", [])
    pending = config.get("pending_extension")
    end = pending["start_chapter"] + CHAPTER_COUNT - 1 if pending else (contracts[-1]["chapter_number"] if contracts else INITIAL_CHAPTER_COUNT)
    if config["chapter_count"] <= end:
        return False
    for task_id, task in state.tasks.items():
        if task_id.startswith("chapter_outline_") and task.current_artifact_revision is not None:
            end = max(end, int(task_id.rsplit("_", 1)[1]))
    if config["chapter_count"] == end:
        return False
    graph = opening_graph(definition_project(store, project), chapter_count=end)
    tasks = {task_id: state.tasks[task_id] for task_id in graph.definition.ordered_task_ids}
    contract = tasks["outline_execution_contract"]
    if all(tasks[key].status == "completed" for key in graph.spec("outline_execution_contract").task.dependencies):
        tasks["outline_execution_contract"] = replace(contract, status="stale" if contract.current_artifact_revision else "ready", validation_status="unknown")
    updated = replace(state, tasks=tasks, graph_revision=state.graph_revision + 1,
                      definition_fingerprint=graph.definition.definition_fingerprint)
    config["chapter_count"] = end
    if pending:
        pending["end_chapter"] = end
    archive = store.webnovel_dir / "build_graph_archives" / ("opening-window-" + uuid4().hex)
    store.snapshot_store.replace_json_transaction({
        archive / "build_graph.json": state.to_dict(),
        store.webnovel_dir / SETTINGS: config,
        store.build_graph_store().state_path: updated.to_dict(),
    })
    return True


def extend_chapter_window(store, expected_graph_revision, *, next_volume_only=False):
    """Append at most three chapter tasks, preserving the published release."""
    from .execution import source_fingerprint

    with project_update_lock(store.root):
        config = dict(settings(store) or {})
        if not config:
            raise ValueError("opening_graph_not_enabled")
        state = store.build_graph_store().read_state()
        if state is None or state.graph_revision != expected_graph_revision:
            raise ValueError("build_graph_changed")
        execution = config.get("execution")
        if not execution:
            if next_volume_only:
                raise ValueError("opening_execution_not_started")
            return
        project = NovelProject.model_validate(store.project())
        previous = graph_for(store, project)
        store.build_graph_store().initialize(previous.definition)
        if any(task.active_run_id for task in state.tasks.values()):
            raise ValueError("build_run_in_progress")
        if config.get("pending_extension"):
            assert_planning_sources_current(store)
            return  # The transactional graph migration already happened.
        current = int(store.state().get("current_chapter") or 0)
        if execution.get("confirmed_through") != current or execution.get("graph_revision") != state.graph_revision:
            raise ValueError("opening_planning_source_conflict")
        fingerprint = source_fingerprint(store)
        if execution.get("source_fingerprint") != fingerprint:
            raise ValueError("opening_planning_source_conflict")
        window = next_chapter_window(store)
        if next_volume_only and (current != config["chapter_count"] or (window and not window["next_volume"])):
            raise ValueError("opening_volume_boundary_required")
        if window is None:
            if next_volume_only:
                raise ValueError("opening_next_volume_missing")
            return
        service = store.build_graph_service(previous.definition, validators=validators_for(store, project))
        if not service.build_readiness().ready or any(task.status != "completed" for task in state.tasks.values()):
            raise ValueError("opening_graph_not_ready")
        old_marker = store.build_graph_materialization()
        old_revisions = {key: task.current_artifact_revision for key, task in state.tasks.items()}
        if not old_marker or old_marker.get("artifact_revisions") != old_revisions:
            raise ValueError("opening_prose_materialization_required")
        old_handoff = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", None)
        if old_handoff != _artifact(store, "outline_execution_contract"):
            raise ValueError("opening_prose_handoff_conflict")
        old_outline = store.snapshot_store.read_json(store.webnovel_dir / "outline.json", None)
        target = window["end_chapter"]
        graph = opening_graph(definition_project(store, project), chapter_count=target)
        tasks = dict(state.tasks)
        for task_id in graph.definition.ordered_task_ids:
            if task_id not in tasks:
                ready = all(tasks[dep].status == "completed" for dep in graph.spec(task_id).task.dependencies)
                history = store.build_graph_store().artifact_history(task_id)
                tasks[task_id] = BuildTaskState(task_id=task_id, status="ready" if ready else "blocked",
                    current_artifact_revision=history[-1].revision if history else None)
        tasks["outline_execution_contract"] = replace(tasks["outline_execution_contract"], status="stale", validation_status="unknown")
        updated = replace(state, tasks=tasks, graph_revision=state.graph_revision + 1,
                          definition_fingerprint=graph.definition.definition_fingerprint)
        versions = list(config.get("plan_versions") or [])
        if not versions:
            versions.append({"version": 1, "start_chapter": 1, "end_chapter": current,
                "graph_revision": state.graph_revision, "artifact_revisions": old_revisions,
                "source_fingerprint": fingerprint})
        version = len(versions) + 1
        archive = store.webnovel_dir / "opening_plan_versions" / f"v{version - 1}"
        config.update(chapter_count=target, plan_versions=versions, pending_extension={
            "version": version, "start_chapter": current + 1, "end_chapter": target,
            "confirmed_through": current, "source_fingerprint": fingerprint,
            "base_artifact_revisions": old_revisions,
        })
        config.setdefault("incremental_from", current + 1)
        prepared = dict(store.project())
        prepared["pipeline_stage"] = "world_ready"
        NovelProject.model_validate(prepared)
        payloads = {store.webnovel_dir / "project.json": prepared}
        payloads.update({
            store.webnovel_dir / SETTINGS: config,
            store.build_graph_store().state_path: updated.to_dict(),
        })
        previous_release = {
            archive / "outline.json": old_outline,
            archive / "opening_execution_contracts.json": old_handoff,
            archive / "build_graph_materialization.json": old_marker,
            archive / "build_graph.json": state.to_dict(),
        }
        for path, evidence in previous_release.items():
            existing = store.snapshot_store.read_json(path, None)
            if existing is None:
                payloads[path] = evidence
            elif existing != evidence:
                raise ValueError("opening_previous_release_conflict")
        store.snapshot_store.replace_json_transaction(payloads)


def canonical_plan(store, *, through=None):
    end = through or settings(store).get("chapter_count", CHAPTER_COUNT)
    return validate_generated_opening_plan(
        assembled_plan(store, through=end), expected_chapter_numbers=list(range(1, end + 1)),
        require_chapter_contracts=True,
    )


def deterministic_candidate(store, task_id, project, graph):
    if task_id == "world_input":
        # Inputs come from the committed author root, not a previous legacy
        # materialization's generated premise or current task output.
        root = _artifact(store, "opening_input")
        candidate = {key: deepcopy(root[key]) for key in (
            "title", "seed_outline", "author_constraints", "current_focus", "genre_plugin_ids", "source_premise",
        )}
        candidate["novel_type_id"] = graph.plugin_id
        candidate["power_progression_mode"] = graph.power_progression_mode
        core = StoryCoreCard.model_validate(_artifact(store, "story_core")["story_core"])
        candidate["story_core"] = story_core_projection(core, "world")
        candidate["character_seeds"] = bounded_json_projection(_artifact(store, "character_seeds")["character_seeds"])
        return candidate
    if task_id == "outline_execution_contract":
        plan = canonical_plan(store)
        return execution_contracts(plan.outline.model_dump(mode="json")["chapters"])
    raise ValueError("build_deterministic_task_unknown")


def execution_contracts(chapters):
    return {"outline_execution_contract": [
        build_outline_execution_contract(SimpleNamespace(chapter_number=chapter["chapter_number"], nearby_outline=chapters)).model_dump(mode="json")
        for chapter in chapters
    ]}


def _opening_seed_diagnostics(cards):
    names = {card.name for card in cards}
    diagnostics = []
    for index, card in enumerate(cards):
        path = f"character_seeds.{index}"
        goal, motivation = card.immediate_goal.strip(), card.motivation.strip()
        if not goal or not motivation or goal == motivation or any(
            text in {"待查", "未知", "未明确"} or is_generic_character_content(text)
            for text in (goal, motivation)
        ):
            diagnostics.append(BuildDiagnostic(
                "opening.seed_goals", f"{path}.motivation", f"{card.name}需要填写不同的短期目标和动机。"
            ))
        if not any(note.target in names - {card.name} for note in card.relationship_notes):
            diagnostics.append(BuildDiagnostic(
                "opening.seed_relationship", f"{path}.relationship_notes", f"{card.name}至少需要一条与名单中另一人的具体关系。"
            ))
    return tuple(diagnostics)


def _opening_card_diagnostics(cards):
    roster_issues = character_profile_roster_quality_issues(cards, enforce_tier_status=True)
    labels = {"identity": "当前身份", "origin": "来历", "occupation": "职业", "goal": "短期目标", "stakes": "失败代价"}
    hints = {
        "motivation_duplicates_immediate_goal": "动机和短期目标需要分别说明原因和行动",
        "missing:dialogue_examples": "需要两句示例台词",
        "missing:relationship_notes": "缺少具体关系",
        "relationship_notes_missing_roster_link": "关系对象必须使用名单中的角色原名",
        "core_requires_ready": "核心角色需要完成详细角色卡",
        "opening_major_requires_ready": "开篇主要角色需要完成详细角色卡",
    }
    diagnostics = []
    for index, card in enumerate(cards):
        problems = roster_issues.get(card.name, [])
        if card.profile_status == "stub" and not problems:
            continue
        missing = [labels[field] for field, value in required_planning_character_fields(card).items() if not value.strip()]
        descriptions = [f"缺少{'、'.join(missing)}"] if missing else []
        descriptions.extend(hints[issue] for issue in problems if issue in hints)
        if missing or problems:
            reason = "。".join(descriptions) or "人物资料不够具体，请核对动机、行为和关系说明"
            diagnostics.append(BuildDiagnostic(
                "opening.character_card", f"characters.{index}", f"{card.name}的角色卡需要补齐。{reason}。",
                details={"issues": problems},
            ))
    return tuple(diagnostics)


def validators_for(store, project):
    from packages.story_core.world_build.validators import make_world_validators
    if enabled(store):
        project = definition_project(store, project)
    validators = make_world_validators(project)
    if not enabled(store):
        return validators
    graph = graph_for(store, project)

    def validate(task_id, payload):
        try:
            model = output_model(task_id)
            if model:
                parsed = model.model_validate(payload)
                if task_id == "story_core":
                    for field in ("logline", "protagonist_goal", "main_conflict", "failure_stakes", "ending_direction"):
                        if not getattr(parsed.story_core, field).strip():
                            raise ValueError(f"story_core_missing:{field}")
                elif task_id in {"character_seeds", "detailed_characters"}:
                    cards = parsed.character_seeds if task_id == "character_seeds" else parsed.characters
                    names = [card.name for card in cards]
                    if len(names) != len(set(names)):
                        raise ValueError("duplicate_character_name")
                    if not {"protagonist", "stage_antagonist", "long_term_antagonist"}.issubset({card.character_tier for card in cards}):
                        raise ValueError("missing_character_tier")
                    if task_id == "character_seeds":
                        return _opening_seed_diagnostics(cards)
                    if set(names) != {card["name"] for card in _artifact(store, "character_seeds")["character_seeds"]}:
                        raise ValueError("character_seed_roster_mismatch")
                    return _opening_card_diagnostics(cards)
                elif task_id == "relationships":
                    names = {card["name"] for card in _artifact(store, "detailed_characters")["characters"]}
                    if len({edge.id for edge in parsed.relationships}) != len(parsed.relationships):
                        raise ValueError("duplicate_relationship_id")
                    if any(edge.source not in names or edge.target not in names or edge.source == edge.target for edge in parsed.relationships):
                        raise ValueError("relationship_unknown_character")
                elif task_id == "volume_plan":
                    overall = _artifact(store, "book_outline")["overall"]
                    validate_volume_structure(parsed.arcs, core_ending_chapter=overall["core_ending_chapter"])
                    if overall.get("planned_arc_count") and len(parsed.arcs) != overall["planned_arc_count"]:
                        return (BuildDiagnostic("opening.volume_count", "arcs", f"请按全书大纲规划 {overall['planned_arc_count']} 卷。"),)
                    stage_names = [card["name"] for card in _artifact(store, "detailed_characters")["characters"]
                                   if card["character_tier"] == "stage_antagonist"]
                    if parsed.arcs[0].stage_antagonist not in stage_names:
                        return (BuildDiagnostic(
                            "opening.volume_antagonist", "arcs.0.stage_antagonist",
                            f"首卷阶段反派请填写角色卡原名。可用姓名为{'、'.join(stage_names)}。",
                        ),)
                    for index, arc in enumerate(parsed.arcs):
                        if not all((arc.emotional_curve.strip(), arc.hook_plan.strip(), arc.irreversible_change.strip())) or (
                            len(arc.key_results) != 3 or not all(item.strip() for item in arc.key_results)
                        ) or (index == 0 and not arc.long_term_antagonist_traces):
                            return (BuildDiagnostic(
                                "opening.volume_content", f"arcs.{index}",
                                f"第 {index + 1} 卷需要情绪曲线、钩子、不可逆变化和三个关键结果，首卷还需要长期反派痕迹。",
                            ),)
                elif task_id == "book_outline":
                    for field in ("story", "theme_statement", "foreground_story", "background_story", "book_objective", "ending_image", "protagonist_goal", "main_conflict", "growth_path", "ending_direction"):
                        if not getattr(parsed.overall, field).strip():
                            raise ValueError(f"missing_overall_field:{field}")
                    overall = parsed.overall
                    if not (CHAPTER_COUNT <= overall.core_ending_chapter <= overall.planned_length <= overall.extension_ceiling_chapter):
                        return (BuildDiagnostic(
                            "opening.book_extent", "overall.core_ending_chapter",
                            f"全书至少覆盖开局 {CHAPTER_COUNT} 章。预计章数须介于核心完结章和扩展上限之间。",
                        ),)
                    if overall.planned_arc_count < 1:
                        return (BuildDiagnostic("opening.book_extent", "overall.planned_arc_count", "请在全书大纲填写预计分卷数。"),)
                elif task_id == "event_chains":
                    arcs = _artifact(store, "volume_plan")["arcs"]
                    if {item.arc_id for item in parsed.event_chains} != {arc["id"] for arc in arcs} or len(parsed.event_chains) != len(arcs):
                        raise ValueError("event_chain_volume_mismatch")
                    for arc in arcs:
                        arc["story_nodes"] = next(item.model_dump(mode="json")["nodes"] for item in parsed.event_chains if item.arc_id == arc["id"])
                    validate_volume_structure(arcs, core_ending_chapter=_artifact(store, "book_outline")["overall"]["core_ending_chapter"])
                elif task_id.startswith("chapter_outline_"):
                    if parsed.chapter.chapter_number != int(task_id.rsplit("_", 1)[1]):
                        raise ValueError("chapter_number_mismatch")
                    validate_concrete_chapter_contract(parsed.chapter)
                    names = {card["name"] for card in _artifact(store, "detailed_characters")["characters"]}
                    unknown = [name[:80] for name in parsed.chapter.cast if name not in names][:5]
                    if unknown:
                        return (BuildDiagnostic(
                            "opening.chapter_cast", "chapter.cast",
                            f"{'、'.join(unknown)}没有对应的角色卡。请在出场名单使用已登记角色原名，匿名人物可写在行动里。",
                        ),)
            elif task_id == "opening_input":
                if payload != settings(store)["author_input"]:
                    raise ValueError("opening_input_must_match_author_snapshot")
            elif task_id == "outline_execution_contract":
                if payload != deterministic_candidate(store, task_id, project, graph):
                    raise ValueError("outline_contract_mismatch")
            return ()
        except ValidationError as exc:
            return tuple(BuildDiagnostic("opening.invalid", ".".join(map(str, error["loc"])), error["msg"]) for error in exc.errors(include_url=False))
        except (ValueError, KeyError) as exc:
            return (BuildDiagnostic("opening.invalid", task_id, str(exc)),)

    for task_id in graph.specs:
        if (graph.spec(task_id).task.validator_id or "").startswith("opening."):
            validators[f"opening.{task_id}"] = lambda payload, task_id=task_id: validate(task_id, payload)
    return validators


def publish(store, graph, service, expected_revision):
    """Publish all legacy consumers with the same artifact revision marker."""
    from packages.story_core.world_build.materialize import materialize_project, materialization_payload, materialization_path
    from packages.story_core.elastic_outline import validate_outline_for_project
    with project_update_lock(store.root):
        assert_unwritten(store)
        if source_revision(store) != expected_revision:
            raise ValueError("project_world_changed")
        if not service.build_readiness().ready or any(task.status != "completed" for task in service.inspect_graph().tasks.values()):
            raise ValueError("opening_graph_not_ready")
        plan = canonical_plan(store)
        outline = validate_outline_for_project(plan.outline.model_dump(mode="json"), current_chapter=0)
        world = build_world_build_graph(NovelProject.model_validate(store.project()))
        project = materialize_project(NovelProject.model_validate(store.project()), world, service)
        project.character_profiles = [card.model_dump(mode="json") for card in plan.characters]
        project.relationship_graph = _artifact(store, "relationships")["relationships"]
        patch = {key: getattr(project, key) for key in ("world_blueprint", "world_summary", "current_focus", "character_profiles", "relationship_graph")}
        patch["pipeline_stage"] = "environment_ready"
        prepared, payloads = store.update_project(patch, replace_world_blueprint=True, _commit=False)
        payloads[store.webnovel_dir / "outline.json"] = outline
        payloads[store.webnovel_dir / "opening_execution_contracts.json"] = _artifact(store, "outline_execution_contract")
        payloads[materialization_path(store)] = materialization_payload(graph, service, NovelProject.model_validate(prepared))
        config = dict(settings(store))
        config["source_revision"] = source_revision(store, project=prepared, outline=outline)
        payloads[store.webnovel_dir / SETTINGS] = config
        store.snapshot_store.replace_json_transaction(payloads)


def publish_ready_chapter(store, state):
    """Release the next confirmed chapter task while the rest of its batch is still building."""
    from .execution import source_fingerprint
    from packages.story_core.elastic_outline import validate_outline_for_project

    config = settings(store) or {}
    pending = config.get("pending_extension")
    if not pending:
        return None
    target = pending["confirmed_through"] + 1
    released = pending.get("published_through", pending["start_chapter"] - 1)
    task = state.tasks.get(f"chapter_outline_{target}")
    if released >= target or task is None or task.status != "completed":
        return None
    assert_planning_sources_current(store)
    plan = canonical_plan(store, through=target).outline
    outline = validate_outline_for_project(plan.model_dump(mode="json"), current_chapter=target - 1)
    handoff = execution_contracts(outline["chapters"])
    previous = store.snapshot_store.read_json(store.webnovel_dir / "outline.json", {})
    contracts = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", {})
    if previous.get("chapters") != outline["chapters"][:-1] or contracts.get("outline_execution_contract") != handoff["outline_execution_contract"][:-1]:
        raise ValueError("opening_consumed_outline_changed")
    fingerprint = source_fingerprint(store, outline=outline, handoff=handoff)
    config.setdefault("incremental_from", pending["start_chapter"])
    pending.update(published_through=target, published_revision=task.current_artifact_revision, source_fingerprint=fingerprint)
    config["execution"]["source_fingerprint"] = fingerprint
    store.snapshot_store.replace_json_transaction({
        store.webnovel_dir / SETTINGS: config,
        store.webnovel_dir / "outline.json": outline,
        store.webnovel_dir / "opening_execution_contracts.json": handoff,
    })
    return fingerprint


def publish_chapter_window(store, graph, service, expected_revision):
    """Atomically release only future detail and a new execution baseline."""
    from .execution import source_fingerprint
    from packages.story_core.world_build.materialize import materialization_payload, materialization_path
    from packages.story_core.elastic_outline import validate_outline_for_project

    with project_update_lock(store.root):
        config = dict(settings(store) or {})
        pending = config.get("pending_extension")
        if not pending or not config.get("execution"):
            raise ValueError("opening_planning_extension_missing")
        current_fingerprint = source_fingerprint(store)
        if current_fingerprint != expected_revision or current_fingerprint != pending["source_fingerprint"]:
            raise ValueError("opening_planning_source_conflict")
        current = int(store.state().get("current_chapter") or 0)
        if current != pending["confirmed_through"] or config["execution"]["confirmed_through"] != current:
            raise ValueError("opening_planning_source_conflict")
        state = service.inspect_graph()
        if state.definition_fingerprint != graph.definition.definition_fingerprint:
            raise ValueError("build_graph_state_mismatch")
        if not service.build_readiness().ready or any(task.status != "completed" for task in state.tasks.values()):
            raise ValueError("opening_graph_not_ready")
        for task_id, revision in pending["base_artifact_revisions"].items():
            if task_id != "outline_execution_contract" and state.tasks[task_id].current_artifact_revision != revision:
                raise ValueError("opening_consumed_artifact_changed")
        old_marker = store.build_graph_materialization()
        if not old_marker or old_marker.get("artifact_revisions") != pending["base_artifact_revisions"]:
            raise ValueError("opening_previous_marker_changed")
        plan = canonical_plan(store)
        outline = validate_outline_for_project(plan.outline.model_dump(mode="json"), current_chapter=current)
        previous_outline = store.snapshot_store.read_json(store.webnovel_dir / "outline.json", None)
        published_through = pending.get("published_through", pending["start_chapter"] - 1)
        if not previous_outline or previous_outline.get("chapters") != outline["chapters"][:published_through]:
            raise ValueError("opening_consumed_outline_changed")
        previous_handoff = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", None)
        handoff = _artifact(store, "outline_execution_contract")
        if not previous_handoff or handoff["outline_execution_contract"][:published_through] != previous_handoff.get("outline_execution_contract"):
            raise ValueError("opening_consumed_handoff_changed")
        prepared = dict(store.project())
        prepared["pipeline_stage"] = "environment_ready"
        NovelProject.model_validate(prepared)
        payloads = {store.webnovel_dir / "project.json": prepared}
        marker = materialization_payload(graph, service, NovelProject.model_validate(prepared))
        fingerprint = source_fingerprint(store, project=prepared,
            outline=outline, handoff=handoff)
        version = pending["version"]
        release = store.webnovel_dir / "opening_plan_versions" / f"v{version}"
        config["plan_versions"] = [*config["plan_versions"], {
            "version": version, "start_chapter": pending["start_chapter"],
            "end_chapter": pending["end_chapter"], "graph_revision": state.graph_revision,
            "artifact_revisions": marker["artifact_revisions"], "source_fingerprint": fingerprint,
        }]
        config["execution"] = {**config["execution"],
            "graph_revision": state.graph_revision, "source_fingerprint": fingerprint}
        config.pop("pending_extension")
        release_evidence = {
            release / "outline.json": outline,
            release / "opening_execution_contracts.json": handoff,
            release / "build_graph_materialization.json": marker,
            release / "build_graph.json": state.to_dict(),
        }
        for path, evidence in release_evidence.items():
            existing = store.snapshot_store.read_json(path, None)
            if existing is not None and existing != evidence:
                raise ValueError("opening_release_conflict")
        payloads.update({
            store.webnovel_dir / SETTINGS: config,
            store.webnovel_dir / "outline.json": outline,
            store.webnovel_dir / "opening_execution_contracts.json": handoff,
            materialization_path(store): marker,
        })
        payloads.update(release_evidence)
        store.snapshot_store.replace_json_transaction(payloads)
