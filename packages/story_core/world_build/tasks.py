"""Bounded input/output contracts for WorldBuild model tasks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
import hashlib
import json
from typing import Any

from packages.story_core.agent_base import parse_json_message_content
from packages.story_core.build_graph.contracts import BuildDiagnostic
from packages.story_core.models import NovelProject
from packages.story_core.skill_packs import skill_pack_prompt_context
from packages.story_core.novel_type_catalog import normalize_novel_type_ids
from packages.story_core.publication_platforms import publication_platform_context

from .definition import WorldBuildGraph, WorldBuildTaskSpec
from .power_contract import select_power_progression_mode


def bounded_json_projection(value: Any, *, chars: int = 360, items: int = 12, depth: int = 4) -> Any:
    """Create a JSON-safe, bounded projection for prompts and run metadata."""

    if isinstance(value, str):
        return value.strip()[: max(1, chars)]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth <= 0:
        return ""
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key, raw_value in list(value.items())[: max(1, items)]:
            key = str(raw_key).strip()[:80]
            if key:
                result[key] = bounded_json_projection(
                    raw_value,
                    chars=chars,
                    items=items,
                    depth=depth - 1,
                )
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [
            bounded_json_projection(item, chars=chars, items=items, depth=depth - 1)
            for item in list(value)[: max(1, items)]
        ]
    return str(value)[: max(1, chars)]


def _json_text(value: Any) -> str:
    return json.dumps(
        bounded_json_projection(value, chars=480, items=16, depth=5),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _nonempty(value: Any) -> bool:
    return value not in (None, "", [], {})


def _persisted_world_root_payload(
    project: NovelProject,
    *,
    store: Any | None = None,
) -> dict[str, Any]:
    """Read persisted author/root inputs without consulting Build Graph state."""

    blueprint = project.world_blueprint if isinstance(project.world_blueprint, Mapping) else {}
    story_core: Mapping[str, Any] = {}
    if store is not None and hasattr(store, "story_core_context"):
        try:
            candidate = store.story_core_context("world")
            if isinstance(candidate, Mapping):
                story_core = candidate
        except Exception:
            story_core = {}
    if not story_core and isinstance(project.story_core_context, Mapping):
        story_core = project.story_core_context

    genre_ids = normalize_novel_type_ids(blueprint.get("genre_plugin_ids"))
    explicit_source_premise = blueprint.get("source_premise") or blueprint.get("imported_premise")
    return {
        "title": str(project.title or "").strip(),
        "seed_outline": str(project.seed_outline or "").strip(),
        "source_premise": str(explicit_source_premise or "").strip(),
        "story_core": deepcopy(dict(story_core)),
        "author_constraints": list(project.author_constraints or [])[:16],
        "current_focus": str(project.current_focus or "").strip(),
        "genre_plugin_ids": genre_ids,
        "novel_type_id": genre_ids[0] if genre_ids else "generic_webnovel",
        "power_progression_mode": str(blueprint.get("power_progression_mode") or "").strip(),
    }


def canonical_world_input(
    project: NovelProject,
    *,
    store: Any | None = None,
    previous: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return only bounded author/setup inputs, never generated graph output."""

    return bounded_json_projection(
        world_input_revision_payload(project, store=store, previous=previous),
        chars=720,
        items=20,
        depth=5,
    )


def world_input_revision_payload(
    project: NovelProject,
    *,
    store: Any | None = None,
    previous: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the shared root-input definition used for graph and job revisions.

    This intentionally returns the pre-projection payload.  Callers that put
    it into a model prompt should use :func:`canonical_world_input`; callers
    computing a project revision may canonicalize the same payload without
    maintaining a second field list.
    """

    payload = _persisted_world_root_payload(project, store=store)
    blueprint = project.world_blueprint if isinstance(project.world_blueprint, Mapping) else {}
    previous_payload = dict(previous or {})
    explicit_source_premise = blueprint.get("source_premise") or blueprint.get("imported_premise")
    current_premise = blueprint.get("premise") or ""
    previous_source_premise = previous_payload.get("source_premise")
    generated_premise = ""
    if store is not None and hasattr(store, "build_artifact"):
        try:
            core_artifact = store.build_artifact("world_core_rules")
            core_payload = core_artifact.get("payload") if isinstance(core_artifact, Mapping) else None
            if isinstance(core_payload, Mapping):
                generated_premise = str(core_payload.get("premise") or "").strip()
        except Exception:
            generated_premise = ""
    if _nonempty(explicit_source_premise):
        # An explicit imported/source field is always an author/setup input,
        # including when it changes after the graph was materialized.
        source_premise = explicit_source_premise
    elif previous_payload:
        # A generated core-rules premise must not become a new root input on
        # every resume.  Conversely, if the persisted project premise no
        # longer matches the root snapshot, treat that difference as an
        # author edit instead of silently reusing the old input revision.
        baseline_premise = str(previous_source_premise or generated_premise or "").strip()
        if _nonempty(current_premise) and str(current_premise).strip() != baseline_premise:
            source_premise = current_premise
        else:
            source_premise = previous_source_premise
    elif not previous_payload:
        # On first bootstrap an existing premise may be author input.  Once a
        # graph exists, an empty root snapshot stays empty while the generated
        # core-rules premise remains a downstream artifact.
        source_premise = current_premise
    else:
        source_premise = ""

    current_focus = payload["current_focus"]
    if (
        previous_payload
        and "current_focus" in previous_payload
        and current_focus
        and current_focus == str(blueprint.get("current_arc") or "").strip()
    ):
        # ``_merge_enrichment`` may derive current_focus from the generated
        # story-engine compatibility artifact.  Keep that derived value from
        # looking like a new author input on the next resume.
        current_focus = str(previous_payload.get("current_focus") or "").strip()

    payload["source_premise"] = str(source_premise or "").strip()
    payload["current_focus"] = current_focus
    payload["power_progression_mode"] = select_power_progression_mode(
        project,
        locked_mode=previous_payload.get("power_progression_mode"),
        locked_novel_type_id=previous_payload.get("novel_type_id"),
    )
    return payload


def world_job_revision_payload(
    project: NovelProject,
    *,
    store: Any | None = None,
) -> dict[str, Any]:
    """Return the graph-independent root inputs used by job conflict checks.

    Unlike ``canonical_world_input``, this deliberately does not infer an
    implicit source premise from the current generated ``premise`` field and
    never reads a previous ``world_input`` artifact.  Build Graph migration
    and task execution are internal job mutations, not author edits.
    """

    return bounded_json_projection(
        _persisted_world_root_payload(project, store=store),
        chars=720,
        items=20,
        depth=5,
    )


def task_payload_from_project(project: NovelProject, task_id: str) -> dict[str, Any]:
    """Extract only fields that a task is allowed to import from the project."""

    blueprint = project.world_blueprint if isinstance(project.world_blueprint, Mapping) else {}
    if task_id == "world_input":
        return {}
    if task_id == "world_core_rules":
        values = {
            "premise": blueprint.get("premise") or project.world_summary,
            "world_rules": blueprint.get("world_rules"),
            "constraints": blueprint.get("constraints"),
        }
        return {key: deepcopy(value) for key, value in values.items() if _nonempty(value)}
    if task_id == "power_system_foundation":
        spec = blueprint.get("power_system_spec") if isinstance(blueprint.get("power_system_spec"), Mapping) else {}
        return {key: deepcopy(spec[key]) for key in ("name", "origin") if _nonempty(spec.get(key))}
    if task_id == "power_system_attributes":
        spec = blueprint.get("power_system_spec") if isinstance(blueprint.get("power_system_spec"), Mapping) else {}
        return {"attributes": deepcopy(spec.get("attributes"))} if _nonempty(spec.get("attributes")) else {}
    if task_id == "power_system_paths":
        spec = blueprint.get("power_system_spec") if isinstance(blueprint.get("power_system_spec"), Mapping) else {}
        return {"paths": deepcopy(spec.get("paths"))} if _nonempty(spec.get("paths")) else {}
    if task_id == "power_system_stages":
        spec = blueprint.get("power_system_spec") if isinstance(blueprint.get("power_system_spec"), Mapping) else {}
        return {"stages": deepcopy(spec.get("stages"))} if _nonempty(spec.get("stages")) else {}
    if task_id == "power_system_resources":
        spec = blueprint.get("power_system_spec") if isinstance(blueprint.get("power_system_spec"), Mapping) else {}
        fields = ("skills", "equipment", "resources", "advancement")
        return {key: deepcopy(spec[key]) for key in fields if _nonempty(spec.get(key))}
    if task_id == "power_system_constraints":
        spec = blueprint.get("power_system_spec") if isinstance(blueprint.get("power_system_spec"), Mapping) else {}
        fields = (
            "costs",
            "counters",
            "boundaries",
            "social_impact",
            "visibility",
            "continuity_ledger",
            "attribute_allocation",
            "class_advancement_tiers",
        )
        return {key: deepcopy(spec[key]) for key in fields if _nonempty(spec.get(key))}
    if task_id == "power_system_final":
        spec = blueprint.get("power_system_spec")
        if not isinstance(spec, Mapping):
            return {}
        return {
            "power_system_spec": deepcopy(dict(spec)),
            "power_system": deepcopy(blueprint.get("power_system") or []),
        }

    task_fields = {
        "world_economy": ("economy_rules",),
        "world_locations": ("locations",),
        "world_factions": ("factions",),
        "world_society": ("world_systems", "living_world", "faction_rules"),
        "game_ecology": ("quest_rules", "panel_rules", "npc_system", "quest_network", "server_runtime", "map_ecology"),
        "story_engine_compat": (
            "current_arc",
            "progression_rules",
            "chapter_formula",
            "forbidden_breaks",
            "opening_arc",
            "volume_plan",
            "longform_framework",
            "progression_ledger",
        ),
    }
    fields = task_fields.get(task_id, ())
    return {key: deepcopy(blueprint[key]) for key in fields if _nonempty(blueprint.get(key))}


def build_input_contract(
    project: NovelProject,
    graph: WorldBuildGraph,
    service: Any,
    task_id: str,
) -> dict[str, Any]:
    spec = graph.spec(task_id)
    ancestors: list[str] = []

    def visit(candidate_id: str) -> None:
        for dependency in graph.spec(candidate_id).task.dependencies:
            if dependency not in ancestors:
                ancestors.append(dependency)
                visit(dependency)

    visit(task_id)
    # The full ancestor revision map is deliberately retained for provenance
    # and race detection.  It is not the model context: model input is built
    # strictly from the task's declared read paths below.
    revisions: dict[str, int] = {}
    for dependency in ancestors:
        artifact = service.inspect_artifact(dependency)
        if artifact is None:
            continue
        revisions[dependency] = artifact.revision

    def owner_for_read(path: str) -> tuple[str, str] | None:
        candidates: list[tuple[int, str, str]] = []
        for owner_id in graph.definition.ordered_task_ids:
            owner = graph.spec(owner_id)
            for owned_path in owner.task.owns:
                if path == owned_path or path.startswith(f"{owned_path}."):
                    candidates.append((len(owned_path), owner_id, owned_path))
        if not candidates:
            return None
        _, owner_id, owned_path = max(candidates)
        return owner_id, owned_path

    def read_value(payload: Any, owned_path: str, read_path: str) -> Any:
        if not isinstance(payload, Mapping):
            return None
        # Domain-owned tasks often own several dotted paths but return a
        # flat task payload.  Prefer the leaf field for an exact read so a
        # declared world_systems read cannot leak living_world/faction_rules.
        leaf = owned_path.rsplit(".", 1)[-1]
        value: Any = payload.get(leaf, payload)
        suffix = read_path[len(owned_path):].lstrip(".")
        if suffix:
            for token in suffix.split("."):
                if not isinstance(value, Mapping):
                    return None
                value = value.get(token)
        return value

    reads: list[dict[str, Any]] = []
    declared_values: dict[str, Any] = {}
    read_revisions: dict[str, int] = {}
    for read_path in spec.task.reads:
        owner_info = owner_for_read(read_path)
        if owner_info is None:
            continue
        owner_id, owned_path = owner_info
        artifact = service.inspect_artifact(owner_id)
        if artifact is None:
            continue
        value = bounded_json_projection(
            read_value(artifact.payload, owned_path, read_path),
            chars=1000 if str(spec.task.validator_id).startswith("opening.") else 480,
            items=24 if str(spec.task.validator_id).startswith("opening.") else 16,
            depth=9 if str(spec.task.validator_id).startswith("opening.") else 5,
        )
        reads.append(
            {
                "path": read_path,
                "task_id": owner_id,
                "revision": artifact.revision,
                "value": value,
            }
        )
        declared_values[read_path] = value
        read_revisions[read_path] = artifact.revision
    plugin_template: Any = None
    if graph.structured_power and task_id.startswith("power_system_"):
        plugin = graph.plugin_id
        plugin_template = {"novel_type_id": plugin}
    contract = {
        "schema_version": "world-build-input/v1",
        "task_id": task_id,
        "read_paths": list(spec.task.reads),
        "write_paths": list(spec.task.owns),
        "forbidden_writes": list(spec.task.forbidden_writes),
        "reads": reads,
        # Keep this compatibility-shaped field bounded and declared-read
        # only.  Older callers can still inspect ``dependencies`` without
        # receiving the ancestor closure.
        "dependencies": declared_values,
        "read_revisions": read_revisions,
        "dependency_revisions": revisions,
        "existing_candidate": bounded_json_projection(
            task_payload_from_project(project, task_id),
            chars=480,
            items=16,
            depth=5,
        ),
        "novel_type": plugin_template,
        "power_progression_mode": next(
            (
                value.get("power_progression_mode")
                for value in declared_values.values()
                if isinstance(value, Mapping) and value.get("power_progression_mode") in {"custom", "traditional_class"}
            ),
            graph.power_progression_mode,
        ),
        "output_schema": deepcopy(dict(spec.output_schema or {})),
    }
    if str(spec.task.validator_id).startswith("opening."):
        contract["schema_version"] = "opening-build-input/v1"
        contract.pop("existing_candidate", None)
        chapter_number = (
            int(task_id.removeprefix("chapter_outline_")) if task_id.startswith("chapter_outline_") else None
        )
        if chapter_number is not None or task_id in {"book_outline", "volume_plan", "event_chains"}:
            purpose = "chapter_plan" if chapter_number is not None else "outline"
            selected = skill_pack_prompt_context(
                project.enabled_skill_ids, enabled_module_ids=project.enabled_skill_module_ids,
                project_skills=project.project_skills, purpose=purpose, genre_id=graph.plugin_id,
                include_examples=True, compact=True, max_serialized_chars=2200,
            )
            if selected:
                contract["skill_context"] = {purpose: selected}
        if chapter_number is not None or task_id in {"story_core", "longform_story_engine", "book_outline", "volume_plan", "event_chains"}:
            platform = publication_platform_context(
                project.publication_platform_id, "planning",
                reader_channel_id=project.reader_channel_id, chapter_number=chapter_number,
            )
            if platform:
                contract["publication_platform"] = platform
        if len(json.dumps(contract, ensure_ascii=False)) > 160_000:
            raise ValueError("opening_input_budget_exceeded")
        return contract
    return bounded_json_projection(contract, chars=720, items=20, depth=6)


def input_fingerprint(contract: Mapping[str, Any]) -> str:
    if contract.get("schema_version") == "opening-build-input/v1":
        return hashlib.sha256(json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return hashlib.sha256(_json_text(contract).encode("utf-8")).hexdigest()


def run_read_projection(graph: WorldBuildGraph, task_id: str, contract: Mapping[str, Any]) -> dict[str, Any]:
    spec = graph.spec(task_id)
    projection = {
        "schema_version": "world-build-read-projection/v1",
        "task_id": task_id,
        "read_paths": list(spec.task.reads),
        "reads": deepcopy(contract.get("reads") or []),
        "read_revisions": dict(contract.get("read_revisions") or {}),
        "dependency_revisions": dict(contract.get("dependency_revisions") or {}),
    }
    if "confirmed_state" in contract:
        projection["confirmed_through"] = contract["confirmed_through"]
        projection["confirmed_state"] = deepcopy(contract["confirmed_state"])
        projection["confirmed_canon"] = deepcopy(contract.get("confirmed_canon"))
    return projection


def repair_fields_for_diagnostics(
    spec: WorldBuildTaskSpec,
    diagnostics: Sequence[BuildDiagnostic],
) -> tuple[str, ...] | None:
    """Map repair diagnostics to the task's owned top-level output fields.

    ``None`` deliberately means "use the existing full-task repair".  A
    field-scoped patch is safe only when every diagnostic path can be mapped
    to one declared output field; silently guessing for an unscoped parser or
    transport failure would risk discarding a valid first candidate.
    """

    output_fields = tuple(spec.output_fields)
    if not diagnostics or not output_fields:
        return None

    affected: set[str] = set()
    for diagnostic in diagnostics:
        path = str(diagnostic.path or "").strip()
        for prefix in ("world_blueprint.", "payload."):
            if path.startswith(prefix):
                path = path[len(prefix) :]
                break
        root = path.split(".", 1)[0].split("[", 1)[0]
        if root not in output_fields and diagnostic.code.startswith("power.final."):
            final_code = diagnostic.code.removeprefix("power.final.")
            final_field = _power_final_field_for_diagnostic(final_code)
            if final_field in output_fields:
                root = final_field
        if root not in output_fields:
            return None
        affected.add(root)

    fields = tuple(field for field in output_fields if field in affected)
    return fields or None


def merge_repair_patch(
    base_candidate: Mapping[str, Any] | None,
    repair_patch: Mapping[str, Any],
    repair_fields: Sequence[str] | None,
) -> tuple[dict[str, Any] | None, tuple[BuildDiagnostic, ...]]:
    """Merge a focused repair response and reject writes outside its scope."""

    if repair_fields is None:
        return deepcopy(dict(repair_patch)), ()
    allowed = set(repair_fields)
    unexpected = sorted(set(repair_patch).difference(allowed))
    if unexpected:
        return None, (BuildDiagnostic(
            "task.repair_out_of_scope", "payload",
            "repair response contains fields outside the requested repair scope: " + ", ".join(unexpected),
        ),)
    missing = sorted(allowed.difference(repair_patch))
    if missing:
        return None, (BuildDiagnostic(
            "task.repair_incomplete", "payload",
            "repair response omitted required field(s): " + ", ".join(missing),
        ),)
    if not isinstance(base_candidate, Mapping):
        return None, (BuildDiagnostic(
            "task.repair_base_missing", "payload",
            "field-scoped repair requires the original candidate payload",
        ),)
    merged = deepcopy(dict(base_candidate))
    merged.update(deepcopy(dict(repair_patch)))
    return merged, ()


def preserve_existing_non_power_values(
    project: NovelProject,
    task_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Retain authoritative existing non-power values during task repair."""

    if task_id.startswith("power_system_"):
        return dict(payload)
    merged = dict(payload)
    for key, value in task_payload_from_project(project, task_id).items():
        if value not in (None, "", [], {}):
            merged[key] = deepcopy(value)
    return merged


def _power_final_field_for_diagnostic(code: str) -> str:
    """Map a routed final diagnostic to its owning section field."""

    missing_sections = {
        "missing_name": "name",
        "missing_origin": "origin",
        "missing_attributes": "attributes",
        "missing_skills": "skills",
        "missing_equipment": "equipment",
        "missing_resources": "resources",
        "missing_advancement": "advancement",
        "missing_costs": "costs",
        "missing_counters": "counters",
        "missing_boundaries": "boundaries",
        "missing_social_impact": "social_impact",
        "missing_visibility": "visibility",
        "missing_continuity_ledger": "continuity_ledger",
        "missing_attribute_allocation": "attribute_allocation",
        "missing_class_advancement_tiers": "class_advancement_tiers",
    }
    if code in missing_sections:
        return missing_sections[code]
    if code.startswith("continuity_ledger."):
        return "continuity_ledger"
    if code.startswith("game.class_advancement") or code in {
        "game.invalid_class_advancement_tiers",
        "game.incomplete_class_advancement_tier",
    }:
        return "class_advancement_tiers"
    return ""


def build_task_prompt(
    graph: WorldBuildGraph,
    task_id: str,
    contract: Mapping[str, Any],
    *,
    repair_candidate: Any | None = None,
    diagnostics: Sequence[BuildDiagnostic] = (),
    repair_fields: Sequence[str] | None = None,
) -> str:
    spec = graph.spec(task_id)
    output_schema = dict(spec.output_schema or {})
    opening_task = str(spec.task.validator_id).startswith("opening.")
    render = (lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True)) if opening_task else _json_text
    if repair_fields and not opening_task:
        output_schema = {
            field: output_schema.get(field, "JSON value")
            for field in repair_fields
        }
    lines = [
        "你是 NovelFlow 的受 ownership 约束的世界构建任务执行器。只返回 JSON，不要 Markdown，不要小说正文。",
        f"当前任务：{task_id} / {spec.task.title}",
        f"任务职责：{spec.instructions}",
        f"只允许写入：{', '.join(spec.task.owns)}",
        f"禁止写入：{', '.join(spec.task.forbidden_writes) or '无'}",
        f"输出契约：{render(output_schema)}",
        (
            "剧情以作者约束和已提交的依赖为准。按平台和频道安排叙事重点。"
            "规划前三章时，让目标、主角行动、兑现与章末问题体现在现有大纲字段里。只填写本任务负责的部分。"
            if "publication_platform" in contract
            else "输入只来自下面列出的已提交依赖 artifact；不得臆造未提供的事实。"
        ),
        f"bounded input contract: {render(contract)}",
    ]
    if task_id.startswith("power_system_"):
        lines.append(
            "锁定的 power_progression_mode："
            + str(contract.get("power_progression_mode") or graph.power_progression_mode)
            + "。本次 world_input revision 内不得升级或降级该合同。"
        )
    if repair_candidate is not None or diagnostics:
        lines.append("这是唯一一次 focused repair。只修复当前任务的结构化诊断，不重写其他任务，不补全整个项目。")
        if repair_fields:
            excluded = tuple(field for field in spec.output_fields if field not in repair_fields)
            lines.extend(
                [
                    f"REPAIR FIELDS: {', '.join(repair_fields)}",
                    "只返回上述 repair fields；不要返回 "
                    + (", ".join(excluded) if excluded else "其他字段")
                    + "。",
                ]
            )
        lines.extend(
            [
                f"当前候选：{render(repair_candidate)}",
                "诊断：" + _json_text([item.to_dict() for item in diagnostics]),
            ]
        )
    return "\n".join(lines)


def build_power_path_repair_prompt(
    graph: WorldBuildGraph,
    task_id: str,
    contract: Mapping[str, Any],
    *,
    repair_candidate: Mapping[str, Any],
    diagnostics: Sequence[BuildDiagnostic],
    scope: Any,
) -> str:
    """Build the item-scoped patch contract for residual path repairs."""

    from .power_repairs import POWER_PATH_REPAIR_SCHEMA

    spec = graph.spec(task_id)
    lines = [
        "你是 NovelFlow 的受 ownership 约束的世界构建修复器。只返回 JSON，不要 Markdown，不要小说正文。",
        f"当前任务：{task_id} / {spec.task.title}",
        "修复协议：power-path-repair/v1",
        "只允许对当前候选中的指定 paths[index] 字段做更新，或按允许数量 append 新路线；禁止删除路线、重排路线或修改未授权字段。",
        f"任务只允许写入：{', '.join(spec.task.owns)}",
        f"输出契约：{_json_text(POWER_PATH_REPAIR_SCHEMA)}",
        f"允许修复范围：{_json_text(scope.as_prompt_payload())}",
        f"当前候选：{_json_text(repair_candidate)}",
        "诊断：" + _json_text([item.to_dict() for item in diagnostics]),
        "输入只来自下面列出的已提交依赖 artifact；不得臆造未提供的事实。",
        f"bounded input contract: {_json_text(contract)}",
        "updates 中每项必须使用允许的 index，并且 fields 只能包含该 index 被授权的字段。append 必须严格匹配允许数量。",
        "replace_indices 中的目标必须用 fields 提交完整 replacement object；其他 index 只能更新被授权字段。",
    ]
    return "\n".join(lines)


def parse_task_payload(text: str, allowed_fields: Sequence[str]) -> tuple[dict[str, Any] | None, tuple[BuildDiagnostic, ...]]:
    try:
        parsed = parse_json_message_content(
            {"choices": [{"message": {"content": str(text or "")}}]}
        )
    except Exception:
        parsed = None
    if isinstance(parsed, Mapping) and isinstance(parsed.get("world_blueprint"), Mapping):
        # Keep all fields inside a legacy wrapper so the task validator can
        # report an ownership violation.  Silently filtering an out-of-scope
        # field would make a model response look compliant when it was not.
        parsed = dict(parsed["world_blueprint"])
    if not isinstance(parsed, Mapping):
        return None, (
            BuildDiagnostic(
                "task.invalid_json",
                "payload",
                "model response was not a JSON object",
                "blocking",
            ),
        )
    return deepcopy(dict(parsed)), ()


def parse_power_path_repair_payload(text: str) -> tuple[dict[str, Any] | None, tuple[BuildDiagnostic, ...]]:
    """Parse the dedicated path patch envelope without silently filtering it."""

    try:
        parsed = parse_json_message_content(
            {"choices": [{"message": {"content": str(text or "")}}]}
        )
    except Exception:
        parsed = None
    if not isinstance(parsed, Mapping):
        return None, (
            BuildDiagnostic(
                "task.invalid_json",
                "payload",
                "model response was not a JSON object",
                "blocking",
            ),
        )
    return deepcopy(dict(parsed)), ()


__all__ = [
    "bounded_json_projection",
    "build_input_contract",
    "build_task_prompt",
    "canonical_world_input",
    "input_fingerprint",
    "merge_repair_patch",
    "parse_task_payload",
    "parse_power_path_repair_payload",
    "preserve_existing_non_power_values",
    "repair_fields_for_diagnostics",
    "run_read_projection",
    "task_payload_from_project",
]
