"""High-level pipeline that drives the new modular agents.

The orchestrator's main flow still calls the legacy
``resolve_chapter_plan`` / ``generate_chapter_body`` helpers. This
module is the single bridge that lets the orchestrator delegate to
the new Director / Writer agents *and* the CanonService entity
preflight — without forcing every real project to migrate to the
new ``.story-system/`` layout first.

The bridge handles two real-world gaps the modular agents alone do
not cover:

* **Legacy project layout.** Real projects keep their state under
  ``.webnovel/`` (``outline.json``, ``state.json``,
  ``project.json``). The bridge reads through
  ``context.legacy_adapter`` and synthesises the canonical view
  the agents expect (``outline.json``, ``volume.json``,
  ``characters/*.json``).
* **Outline shortcut.** The director agent's
  ``_outline_artifact`` shortcut looks for a target chapter
  keyed ``number`` in ``context.nearby_outline``. The bridge
  performs the same lookup against the legacy ``chapter_number``
  key so projects with no canonical outline still get the
  short-circuit.

The pipeline exposes three high-level entry points the orchestrator
calls:

* :func:`plan_director_artifact` — runs the director context
  builder and the director agent and returns a
  ``DirectorArtifact``.
* :func:`run_writer` — runs the writer context builder, the
  canon entity preflight, the writer agent, and the focused
  consistency check. Returns a ``WriterPipelineResult`` with the
  prose and the per-stage traces.
* :func:`run_fact_extractor` — extracts a ``ContinuityDelta``
  from the body so the candidate can carry the user's proposed
  facts into confirmation.

These three entry points are exercised end-to-end by
``tests/story_core/test_modular_pipeline_e2e.py``.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from packages.story_core.agents.contracts import (
    DirectorArtifact,
    EntityRequirement,
    SceneCharacterIntent,
    WriterRequest,
    WriterResult,
)
from packages.story_core.agents.director.agent import DirectorAgent
from packages.story_core.agents.director.prompt import build_outline_execution_contract, outline_chapter_number
from packages.story_core.agents.director.runtime import (
    DirectorRuntime,
    GatewayDirectorRuntime,
)
from packages.story_core.agents.fact_extractor import (
    FactExtractor,
    FactExtractorContext,
)
from packages.story_core.agents.writer.agent import WriterAgent
from packages.story_core.agents.writer.runtime import (
    GatewayWriterRuntime,
    WriterRuntime,
)
from packages.story_core.agents.consistency import (
    ConsistencyFinding,
    ConsistencyRuntime,
    GatewayConsistencyRuntime,
    focused_consistency_review,
)
# Canon classes are imported lazily inside the two callers that
# actually construct them (``_ensure_canon_service`` and
# ``_RequirementEntityDesigner.design``).  Importing them at module
# scope creates a circular import with
# ``packages.story_core.canon`` — the canon package itself loads
# ``agents.contracts`` (via ``entity_designer``), and
# ``agents/__init__.py`` eagerly re-exports this pipeline module.
from packages.story_core.character_agent import CharacterAgent
from packages.story_core.chapter_length_policy import (
    CHAPTER_HARD_MAX_CHARS,
    CHAPTER_HARD_MIN_CHARS,
    acceptance_chars,
    target_chars,
)
from packages.story_core.chapter_hook import parse_chapter_end_hook, review_chapter_hook
from packages.story_core.book_style import BOOK_WRITING_FIELDS, book_writing_preferences
from packages.story_core.generation_progress import report_generation_progress
from packages.story_core.context.director_context import (
    DirectorContext,
    _concise_character_card,
    build_director_context,
)
from packages.story_core.context.legacy_adapter import (
    legacy_active_characters,
    legacy_outline_view,
    legacy_project_view,
    legacy_previous_chapter,
    legacy_state_view,
    legacy_volume_view,
)
from packages.story_core.context.writer_context import (
    WriterContext,
    build_writer_context,
)
from packages.story_core.continuity.delta import ContinuityDelta
from packages.story_core.model_gateway.preflight import ModelPreflightBlockedError
from packages.story_core.skill_packs import resolve_enabled_skill_ids, resolve_enabled_skill_module_ids
from packages.story_core.models import CharacterState, StoryState


# --- Result envelopes ---------------------------------------------------------


@dataclass
class DirectorPipelineResult:
    """Output of :func:`plan_director_artifact`."""

    artifact: DirectorArtifact
    context: DirectorContext
    trace_id: str = ""


@dataclass
class WriterPipelineResult:
    """Output of :func:`run_writer`."""

    body: str
    context: WriterContext
    director_artifact: DirectorArtifact
    canon_preflight: dict[str, Any] = field(default_factory=dict)
    canon_review_snapshot: dict[str, Any] = field(default_factory=dict)
    consistency_findings: list[dict[str, Any]] = field(default_factory=list)
    trace_id: str = ""
    contextual_review: dict[str, Any] = field(default_factory=dict)
    automatic_revision: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class ModularChapterBundle:
    """The full output of :func:`run_modular_pipeline`.

    Bundles the director's :class:`DirectorArtifact`, the writer's
    body, and the :class:`ContinuityDelta` produced by the
    fact-extractor into a single envelope. The orchestrator exposes
    this envelope as the workbench's "what each agent did" record;
    tests use it to assert the three modules were each called
    exactly once.
    """

    chapter_number: int
    director_artifact: DirectorArtifact
    director_trace_id: str
    body: str
    writer_context: WriterContext
    canon_preflight: dict[str, Any] = field(default_factory=dict)
    canon_review_snapshot: dict[str, Any] = field(default_factory=dict)
    writer_trace_id: str = ""
    consistency_findings: list[dict[str, Any]] = field(default_factory=list)
    continuity_delta: ContinuityDelta | None = None
    fact_extractor_trace_id: str = ""
    contextual_review: dict[str, Any] = field(default_factory=dict)
    automatic_revision: list[dict[str, Any]] = field(default_factory=list)
    candidate_semantic_review: dict[str, Any] = field(default_factory=dict)


# --- Helpers ------------------------------------------------------------------


def _ensure_director_context(
    *,
    project_root: Any,
    chapter_number: int,
) -> DirectorContext:
    """Build a director context, falling back to the legacy adapter
    when the canonical ``.story-system/`` artifacts are missing.
    """
    system_root = _system_root(project_root)
    legacy = _legacy_director_context(
        system_root=system_root, project_root=project_root, chapter_number=chapter_number
    )
    canonical: DirectorContext | None = None
    try:
        canonical = build_director_context(
            project=project_root, chapter_number=chapter_number, native_chapters=legacy.nearby_outline
        )
    except (FileNotFoundError, ValueError):
        pass
    from packages.story_core.opening_build.execution import bind_director_planning
    if canonical is None:
        return bind_director_planning(project_root, legacy)
    combined = canonical.model_copy(
        update={
            "volume": canonical.volume or legacy.volume,
            "book_outline_summary": (
                canonical.book_outline_summary or legacy.book_outline_summary
            ),
            "nearby_outline": canonical.nearby_outline or legacy.nearby_outline,
            "previous_chapter_summary": (
                canonical.previous_chapter_summary
                or legacy.previous_chapter_summary
            ),
            "previous_chapter_tail": (
                canonical.previous_chapter_tail or legacy.previous_chapter_tail
            ),
            "continuity_ledger": (
                canonical.continuity_ledger or legacy.continuity_ledger
            ),
            "foreshadowing": canonical.foreshadowing or legacy.foreshadowing,
            "character_cards": canonical.character_cards or legacy.character_cards,
            "inventory": canonical.inventory or legacy.inventory,
            "active_entity_names": (
                canonical.active_entity_names or legacy.active_entity_names
            ),
        }
    )
    return bind_director_planning(project_root, combined)


def prepare_chapter_inputs(
    project_root: Path, chapter_number: int, registry: Any, *, story: StoryState | None = None,
    context: DirectorContext | None = None, rewrite_guidance: str = "", reference_text: str = "",
) -> tuple[DirectorContext, dict[str, Any]]:
    """Freeze the chapter's sources before Director can propose new events or entities."""
    from packages.story_core.canon.review_snapshot import build_canon_review_snapshot
    from packages.story_core.canon.schemas import item_feature_names
    from packages.story_core.context.chapter_reading import seal_chapter_brief
    from packages.story_core.context.prose_search import text_values
    from packages.story_core.context.project_reader import ProjectContextReader
    from packages.story_core.context.writer_context import _resolve_world_rules

    root = Path(project_root)
    system = _system_root(root)
    context = context or _ensure_director_context(project_root=root, chapter_number=chapter_number)
    contract = build_outline_execution_contract(context)
    plan = contract.model_dump(mode="json", exclude_defaults=True) if contract else {}
    entry = next((row for row in reversed(context.nearby_outline)
                  if outline_chapter_number(row) == chapter_number), {})
    if not entry and story is not None and story.current_chapter == chapter_number - 1:
        entry = (story.outline_context or {}).get("chapter") or {}
    if chapter_goal := entry.get("chapter_goal") or entry.get("goal"):
        plan["chapter_goal"] = chapter_goal
    if volume_goal := (context.volume or {}).get("goal"):
        plan["volume_goal"] = volume_goal
    query = " ".join((text_values(entry), rewrite_guidance)).strip()
    project = legacy_project_view(system) or {}
    state = legacy_state_view(system) or {}
    rules, entities = {}, []
    if system.is_dir():
        reader = ProjectContextReader(system)
        rules = reader.try_read_json("world-rules.json", kind="world-rules") or {}
        for path in sorted((system / "entities").glob("*.json")):
            card = reader.try_read_json(f"entities/{path.name}", kind="entity")
            if card and card.get("lifecycle") == "active":
                entities.append(card)
    facts = [*context.continuity_ledger, *((state.get("progression_ledger") or {}).get("continuity_ledger") or [])]
    scene_rules = rules.get("by_scene") or {}
    world_rules = _resolve_world_rules(rules, {name for name in scene_rules if name in query})
    snapshot = build_canon_review_snapshot(
        project_root=root, chapter_number=chapter_number, registry=registry,
        character_cards=legacy_active_characters(system) or context.character_cards,
        entity_cards=entities, continuity_facts=facts, world_rules=world_rules,
        reading_query=query, active_threads=context.foreshadowing, reading_reference=reference_text,
    )
    # Bind an existing identity to its chapter-bounded card without copying later attributes.
    if registry is not None:
        for card in snapshot["characters"]:
            entity = registry.resolve(card["name"], "character")
            if entity is not None:
                card["entity_id"] = entity.entity_id
    by_name = {card["name"]: card for card in snapshot["characters"]}
    for entity in snapshot["entities"]:
        card = by_name.get(entity["name"])
        if card is None or entity["kind"] != "character":
            continue
        attributes = entity["attributes"]
        if attributes.get("last_moved_chapter") and attributes.get("location"):
            card["location"] = attributes["location"]
        if attributes.get("inventory"):
            card["inventory"] = attributes["inventory"]
    unsafe = snapshot["diagnostics"]["unsafe_live_state_omitted"]
    snapshot["scene_rules"] = {} if unsafe else scene_rules
    requirements = list(project.get("author_constraints") or (state.get("author_constraints") if not unsafe else []) or [])
    if story is not None and story.current_chapter == chapter_number - 1:
        requirements.extend(story.author_constraints)
    if contract:
        requirements.extend(contract.must_not_write)
    if rewrite_guidance.strip():
        requirements.append(rewrite_guidance.strip())
    item_features = {e["name"]: names for e in snapshot["entities"]
                     if (names := item_feature_names(e["kind"], e["attributes"]))}
    snapshot["item_features"] = item_features
    seal_chapter_brief(snapshot, plan, list(dict.fromkeys(requirements)))
    cards = _active_chapter_cards(snapshot)
    context = context.model_copy(update={
        "previous_chapter_summary": snapshot["reading"]["summary"],
        "previous_chapter_tail": snapshot["reading"]["tail"], "continuity_ledger": snapshot["facts"],
        "chapter_brief": snapshot["chapter_brief"], "chapter_brief_id": snapshot["chapter_brief_id"],
        "character_cards": [_concise_character_card(c) for c in cards],
        "active_entity_names": [c["name"] for c in cards], "item_features": item_features,
        "foreshadowing": [t for t in snapshot["foreshadowing"] if t.get("status") not in {"resolved", "expired"}
                          and t.get("action") != "resolved"],
        "inventory": [] if unsafe else context.inventory,
    })
    return context, snapshot


def _active_chapter_cards(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    return [card for card in snapshot["characters"]
            if (card.get("lifecycle") or card.get("lifecycle_state") or "active") == "active"]


def chapter_registry(registry, snapshot):
    if not snapshot["diagnostics"]["unsafe_live_state_omitted"]:
        return registry
    from packages.story_core.canon.registry import CanonRegistry
    bounded = CanonRegistry()
    for card in _active_chapter_cards(snapshot):
        if card.get("entity_id"):
            bounded.add_character(name=card["name"], entity_id=card["entity_id"],
                                  lifecycle="active", aliases=card.get("aliases") or [])
    return bounded


def writer_context_from_brief(project_root: Path, artifact: DirectorArtifact, snapshot: dict[str, Any]) -> WriterContext:
    context = _ensure_writer_context(project_root=project_root, chapter_number=artifact.chapter_number,
                                     director_artifact=artifact, include_memory=False)
    scene_rules = [rule for beat in artifact.scene_beats for rule in snapshot["scene_rules"].get(beat.location, [])]
    names = {r.name for r in artifact.entity_requirements} | {beat.location for beat in artifact.scene_beats}
    entities = [{**entry["attributes"], "id": entry["entity_id"], "kind": entry["kind"],
                 "name": entry["name"], "aliases": entry["aliases"], "lifecycle": entry["lifecycle"]}
                for entry in snapshot["entities"]
                if entry["name"] in names and entry["lifecycle"] != "retired"]
    return context.model_copy(update={
        "previous_tail": snapshot["reading"]["tail"], "continuity_facts": snapshot["facts"],
        "chapter_brief": snapshot["chapter_brief"], "chapter_brief_id": snapshot["chapter_brief_id"],
        "character_cards": _active_chapter_cards(snapshot),
        "entity_cards": entities, "world_rules": list(dict.fromkeys([*snapshot["world_rules"], *scene_rules])),
    })


def _chapter_cast_names(
    story: StoryState,
    context: DirectorContext,
    chapter_number: int,
) -> list[str]:
    """Return a bounded cast seed without forcing every role into the chapter."""

    ordered: list[str] = []

    def add(value: Any) -> None:
        name = str(value or "").strip()
        if name and name not in ordered:
            ordered.append(name)

    outline_context = story.outline_context if isinstance(story.outline_context, dict) else {}
    chapter = outline_context.get("chapter") if isinstance(outline_context.get("chapter"), dict) else {}
    try:
        planned_number = int(chapter.get("chapter_number") or 0)
    except (TypeError, ValueError):
        planned_number = 0
    if planned_number == chapter_number:
        for name in chapter.get("cast") or []:
            add(name)

    target_entry: dict[str, Any] = {}
    for entry in context.nearby_outline:
        if not isinstance(entry, dict):
            continue
        try:
            number = int(entry.get("number") or entry.get("chapter_number") or 0)
        except (TypeError, ValueError):
            number = 0
        if number == chapter_number:
            target_entry = entry
            for name in entry.get("cast") or []:
                add(name)
            break

    for character in story.characters:
        if (
            str(character.narrative_function or "") == "protagonist"
            or str(character.role or "").strip().lower() in {"protagonist", "主角"}
        ):
            add(character.name)
            break

    target_text = " ".join(
        str(target_entry.get(key) or "")
        for key in (
            "title",
            "summary",
            "goal",
            "obstacle",
            "action",
            "turn",
            "payoff",
            "ending_hook",
            "core_conflict",
            "gain",
            "cost",
            "state_delta",
            "planned_hook",
            "hook",
            "opening_carry",
        )
    )
    chapter_sop = target_entry.get("chapter_sop")
    if isinstance(chapter_sop, dict):
        target_text += " " + " ".join(str(value or "") for value in chapter_sop.values())
    target_text += " " + context.previous_chapter_tail
    for character in story.characters:
        if character.name and character.name in target_text:
            add(character.name)

    return ordered[:6]


def _character_intents_for_context(
    story: StoryState,
    context: DirectorContext,
    chapter_number: int,
    *,
    agent: CharacterAgent | None = None,
    result_source_out: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Run one bounded character-intent pass for the director.

    Failure is advisory: the director can still plan from the existing
    character cards when the character runtime is unavailable.
    """

    cast_names = _chapter_cast_names(story, context, chapter_number)
    by_name = {
        character.name: character
        for character in story.characters
        if character.name
        and not character.frozen
        and character.lifecycle_state == "active"
    }
    selected = [by_name[name] for name in cast_names if name in by_name]
    if not selected:
        if result_source_out is not None:
            result_source_out["result_source"] = "empty"
        return []

    outline_context = dict(story.outline_context or {})
    if context.chapter_brief_id:
        outline_context.update(chapter_brief_id=context.chapter_brief_id,
                               previous_chapter_summary=context.previous_chapter_summary)
    selected_story = story.model_copy(update={"characters": selected, "outline_context": outline_context}, deep=True)
    # Give the character stage the same program-built contract the Director
    # will receive.  This keeps intent inside the current chapter boundary and
    # avoids making the character model infer a second plot plan from old
    # goal/obstacle fields.
    execution_contract = build_outline_execution_contract(context)
    if execution_contract is not None:
        chapter_context = dict(
            outline_context.get("chapter")
            if isinstance(outline_context.get("chapter"), dict)
            else {}
        )
        chapter_context.update(execution_contract.model_dump(mode="json"))
        chapter_context["execution_contract"] = execution_contract.model_dump(
            mode="json"
        )
        for entry in context.nearby_outline:
            if not isinstance(entry, dict):
                continue
            try:
                entry_number = int(entry.get("number") or entry.get("chapter_number") or 0)
            except (TypeError, ValueError):
                entry_number = 0
            if entry_number == chapter_number:
                if isinstance(entry.get("chapter_sop"), dict):
                    chapter_context["chapter_sop"] = deepcopy(entry["chapter_sop"])
                break
        chapter_context["cast"] = list(cast_names)
        outline_context["chapter"] = chapter_context
        selected_story = selected_story.model_copy(
            update={"outline_context": outline_context}, deep=True
        )
    planner = agent or CharacterAgent()
    fallback_source = ""
    try:
        proposals = planner.propose_all(selected_story)
    except ModelPreflightBlockedError:
        raise
    except Exception:
        try:
            proposals = planner.rule_provider.propose_all(selected_story)
            fallback_source = "rule_fallback"
        except Exception:
            proposals = []
            fallback_source = "empty"
    selected_names = {character.name for character in selected}
    # A provider may return malformed or out-of-scope names.  The modular
    # boundary keeps only the bounded cast; a character stage failure remains
    # advisory and cannot introduce a new actor or executable plot event.
    intents = [
        proposal.model_dump(mode="json")
        for proposal in proposals
        if proposal.name in selected_names
    ][:6]
    if result_source_out is not None:
        result_source_out["result_source"] = (
            (fallback_source or getattr(planner, "last_result_source", ""))
            if intents else "empty"
        )
    return intents


def _ensure_writer_context(
    *,
    project_root: Any,
    chapter_number: int,
    director_artifact: DirectorArtifact,
    include_memory: bool = True,
) -> WriterContext:
    """Build a writer context, falling back to the legacy adapter
    when the canonical ``.story-system/`` artifacts are missing.
    """
    canonical: WriterContext | None = None
    try:
        canonical = build_writer_context(
            project=project_root,
            chapter_number=chapter_number,
            director_artifact=director_artifact,
            include_memory=include_memory,
        )
    except (FileNotFoundError, ValueError):
        pass
    system_root = _system_root(project_root)
    legacy = _legacy_writer_context(
        system_root=system_root,
        project_root=project_root,
        chapter_number=chapter_number,
        director_artifact=director_artifact,
        include_memory=include_memory,
    )
    if canonical is None:
        return legacy
    # Settings are edited in .webnovel even while canonical artifacts coexist.
    # Current values (including explicit clears) must win over an older snapshot.
    project_payload = legacy_project_view(system_root) or {}
    blueprint = project_payload.get("world_blueprint") or {}
    has_current_voice = isinstance(blueprint, dict) and any(
        field in blueprint for field in BOOK_WRITING_FIELDS
    )
    voice_context = legacy if has_current_voice or not any(
        getattr(canonical, field) for field in BOOK_WRITING_FIELDS
    ) else canonical
    if "enabled_skill_ids" in project_payload or "enabled_skill_module_ids" in project_payload:
        skill_ids, module_ids = legacy.enabled_skill_ids, legacy.enabled_skill_module_ids
    else:
        skill_ids = canonical.enabled_skill_ids or legacy.enabled_skill_ids
        module_ids = canonical.enabled_skill_module_ids
        if module_ids is None:
            module_ids = legacy.enabled_skill_module_ids
    return canonical.model_copy(
        update={
            "project_title": canonical.project_title or legacy.project_title,
            "genre": canonical.genre or legacy.genre,
            "publication_platform_id": project_payload.get(
                "publication_platform_id", canonical.publication_platform_id
            ),
            "reader_channel_id": project_payload.get("reader_channel_id", canonical.reader_channel_id),
            **{field: getattr(voice_context, field) for field in BOOK_WRITING_FIELDS},
            "target_chapter_words": legacy.target_chapter_words or canonical.target_chapter_words,
            "rewrite_guidance": "\n".join(dict.fromkeys(filter(None,
                (canonical.rewrite_guidance, legacy.rewrite_guidance)))),
            "previous_tail": canonical.previous_tail or legacy.previous_tail,
            "continuity_facts": (
                canonical.continuity_facts or legacy.continuity_facts
            ),
            "character_cards": canonical.character_cards or legacy.character_cards,
            "entity_cards": canonical.entity_cards or legacy.entity_cards,
            "world_rules": canonical.world_rules or legacy.world_rules,
            "craft_modules": canonical.craft_modules or legacy.craft_modules,
            "project_skills": legacy.project_skills if "project_skills" in project_payload else canonical.project_skills,
            "enabled_skill_ids": skill_ids,
            "enabled_skill_module_ids": module_ids,
            "book_outline": canonical.book_outline or legacy.book_outline,
        }
    )


def _system_root(project_root: Any):
    from pathlib import Path

    return Path(project_root) / ".story-system"


def _character_card_for_director(character: CharacterState) -> dict[str, Any]:
    """Project a character into a decision-oriented director slice."""
    return _concise_character_card(character.model_dump(mode="json"))


def _chapter_signal_text(story: StoryState) -> str:
    # ``outline`` is normally book-level context. Prefer the selected chapter
    # slice so a name appearing in a long-range arc does not activate a cast
    # member in every chapter. Tiny fixtures and legacy callers may not have a
    # chapter slice, so the plain outline is only a fallback.
    parts: list[str] = []
    outline_context = story.outline_context if isinstance(story.outline_context, dict) else {}
    chapter_context = outline_context.get("chapter")
    if isinstance(chapter_context, dict):
        for key in (
            "summary",
            "goal",
            "chapter_goal",
            "obstacle",
            "action",
            "turn",
            "payoff",
            "ending_hook",
            "cast",
            "participants",
        ):
            value = chapter_context.get(key)
            if value is not None:
                parts.append(str(value))
        scene_chain = chapter_context.get("scene_chain")
        if isinstance(scene_chain, list):
            parts.extend(
                str(value)
                for scene in scene_chain
                if isinstance(scene, dict)
                for value in scene.values()
                if value not in (None, "", [], {})
            )
    else:
        parts.append(story.outline)
    ledger = story.progression_ledger or {}
    for key in (
        "chapter_direction",
        "chapter_goal",
        "goal",
        "obstacle",
        "action",
        "summary",
    ):
        value = ledger.get(key)
        if value is not None:
            parts.append(str(value))
    for summary in story.chapter_summaries[-2:]:
        parts.extend(
            [summary.summary, summary.next_focus, *summary.unresolved_threads]
        )
    return "\n".join(parts)


def _explicit_cast_names(story: StoryState) -> set[str]:
    names: set[str] = set()
    outline_context = story.outline_context if isinstance(story.outline_context, dict) else {}
    chapter_context = outline_context.get("chapter")
    payloads: list[Any] = [story.progression_ledger]
    payloads.append(chapter_context if isinstance(chapter_context, dict) else outline_context)

    def add_name(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("name", "character", "character_name"):
                text = str(value.get(key) or "").strip()
                if text:
                    names.add(text)
            return
        text = str(value).strip()
        if text:
            names.add(text)

    def visit(payload: Any) -> None:
        if isinstance(payload, dict):
            for key, value in payload.items():
                if key in {"cast", "key_characters", "participants", "character_names"}:
                    if isinstance(value, list):
                        for item in value:
                            add_name(item)
                    elif isinstance(value, str) and value.strip():
                        add_name(value)
                    elif isinstance(value, dict):
                        add_name(value)
                visit(value)
        elif isinstance(payload, list):
            for item in payload:
                visit(item)

    for payload in payloads:
        visit(payload)
    return names


def _select_relevant_cast(story: StoryState, *, limit: int = 6) -> list[CharacterState]:
    """Select a bounded cast without activating role labels by themselves."""
    signal = _chapter_signal_text(story)
    explicit = _explicit_cast_names(story)
    latest_threads = " ".join(
        [story.chapter_summaries[-1].next_focus]
        + list(story.chapter_summaries[-1].unresolved_threads)
        if story.chapter_summaries
        else []
    )
    active = [
        character
        for character in story.characters
        if not character.frozen and character.lifecycle_state == "active"
    ]
    ranked: list[tuple[int, CharacterState]] = []
    selected_names: set[str] = set()
    for character in active:
        name = character.name
        score = 0
        if name in explicit:
            score += 100
        role_text = character.role.strip().casefold()
        tier_text = character.character_tier.strip().casefold()
        if (
            role_text in {"protagonist", "主角"}
            or tier_text in {"protagonist", "主角"}
            or "主角" in character.role
        ):
            score += 80
        if name and name in signal:
            score += 60
        if name and name in latest_threads:
            score += 50
        if character.chapter_role.strip():
            score += 40
        if score:
            ranked.append((score, character))
    ranked.sort(key=lambda item: (-item[0], item[1].name))
    chosen = [character for _, character in ranked[:limit]]
    selected_names.update(character.name for character in chosen)

    # A named relationship can only expand the cast when the chapter signal
    # already touches the relationship; this prevents recurring labels from
    # forcing a love interest or comic role into every chapter.
    if len(chosen) < limit:
        relationship_candidates: list[tuple[tuple[float, float], CharacterState]] = []
        for character in active:
            if character.name in selected_names:
                continue
            strongest = max(
                (
                    (relationship.tension, relationship.trust)
                    for relationship in character.relationships.values()
                    if relationship.target in selected_names
                    and (relationship.tension >= 0.5 or relationship.trust >= 0.75)
                ),
                default=None,
            )
            if strongest is not None and character.name in signal:
                relationship_candidates.append((strongest, character))
        for _, character in sorted(
            relationship_candidates,
            key=lambda item: (-item[0][0], -item[0][1], item[1].name),
        ):
            chosen.append(character)
            selected_names.add(character.name)
            if len(chosen) >= limit:
                break
    return chosen


def _attach_character_intents(
    context: DirectorContext, story: StoryState | None
) -> DirectorContext:
    if story is None:
        return context
    selected = _select_relevant_cast(story)
    selected_story = story.model_copy(update={"characters": selected}, deep=True)
    try:
        proposals = CharacterAgent().propose_all(selected_story)
    except Exception:
        proposals = []
    return context.model_copy(
        update={
            "character_cards": [_character_card_for_director(character) for character in selected],
            "character_intents": [proposal.model_dump(mode="json") for proposal in proposals],
        }
    )


def _normalize_legacy_facts(items: Any) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items or []:
        if isinstance(item, dict):
            normalized.append(dict(item))
            continue
        text = str(item or "").strip()
        if text:
            normalized.append({"subject": "", "field": "fact", "value": text})
    return normalized


def _legacy_director_context(
    *,
    system_root: Any,
    project_root: Any,
    chapter_number: int,
) -> DirectorContext:
    """Synthesise a director context from the legacy ``.webnovel/`` shape."""
    from pathlib import Path

    system_root_path = Path(system_root)
    outline = legacy_outline_view(system_root_path) or {}
    volume = legacy_volume_view(system_root_path, chapter_number) or {}
    # The director context reads ``number`` per chapter; the
    # adapter already translates this for us.
    nearby = [entry for entry in outline.get("chapters") or [] if abs(entry["number"] - chapter_number) <= 2]
    previous_summary = ""
    previous_tail = ""
    continuity_ledger: list[dict[str, Any]] = []
    foreshadowing: list[dict[str, Any]] = []
    state = legacy_state_view(system_root_path) or {}
    if state:
        # Pull the most recent chapter summary so the director sees
        # the story so far.
        for entry in reversed(list(state.get("chapter_summaries") or [])):
            if isinstance(entry, dict) and entry.get("chapter_number") == chapter_number - 1:
                previous_summary = str(entry.get("summary") or "")
                continuity_ledger = _normalize_legacy_facts(entry.get("facts"))
                break
        foreshadowing = list(state.get("foreshadowing") or [])
    character_cards = legacy_active_characters(system_root_path)
    return DirectorContext(
        chapter_number=chapter_number,
        volume=volume or {"chapter_range": [max(chapter_number - 2, 1), chapter_number + 2]},
        book_outline_summary=str((outline.get("overall") or {}).get("story") or ""),
        nearby_outline=nearby,
        previous_chapter_summary=previous_summary,
        previous_chapter_tail=previous_tail,
        continuity_ledger=continuity_ledger,
        foreshadowing=foreshadowing,
        character_cards=character_cards,
        active_entity_names=[str(card.get("name") or "") for card in character_cards if card.get("name")],
    )


def _legacy_writer_context(
    *,
    system_root: Any,
    project_root: Any,
    chapter_number: int,
    director_artifact: DirectorArtifact,
    include_memory: bool = True,
) -> WriterContext:
    """Synthesise a writer context from the legacy ``.webnovel/`` shape."""
    from pathlib import Path

    system_root_path = Path(system_root)
    previous = (legacy_previous_chapter(system_root_path, chapter_number) or {}) if include_memory else {}
    character_cards = legacy_active_characters(system_root_path) if include_memory else []
    state = legacy_state_view(system_root_path) or {}
    world_facts = list(state.get("world_facts") or []) if include_memory else []
    progression_ledger = state.get("progression_ledger") if include_memory else None
    continuity_facts = (
        _normalize_legacy_facts(progression_ledger.get("continuity_ledger"))
        if isinstance(progression_ledger, dict)
        else []
    )
    if not continuity_facts:
        # Fall back to the previous chapter's ``facts`` so the
        # writer sees what just happened.
        continuity_facts = _normalize_legacy_facts(previous.get("facts"))
    project_payload = legacy_project_view(system_root_path) or {}
    enabled_skill_ids = resolve_enabled_skill_ids(project_payload, state)
    enabled_skill_module_ids = resolve_enabled_skill_module_ids(
        project_payload,
        state,
    )
    project_title = ""
    genre = ""
    if isinstance(project_payload, dict):
        project_title = str(project_payload.get("title") or "").strip()
        genre_id = project_payload.get("genre_plugin_id") or project_payload.get("genre")
        if isinstance(genre_id, str) and genre_id.strip():
            genre = genre_id.strip()
    author_guidance = [str(item) for item in project_payload.get("author_constraints", []) if str(item).strip()]
    if project_payload.get("current_focus"):
        author_guidance.append(f"后续创作方向（尚未发生，不得当作既定事实）：{project_payload['current_focus']}")
    if project_payload.get("target_words"):
        author_guidance.append(f"全书创作目标约 {project_payload['target_words']} 字。")
    if project_payload.get("target_chapter_words"):
        author_guidance.append(f"每章创作目标约 {project_payload['target_chapter_words']} 字；这是篇幅目标，不是输出硬上限。")
    return WriterContext(
        chapter_number=chapter_number,
        director_artifact=director_artifact,
        project_title=project_title,
        genre=genre,
        publication_platform_id=project_payload.get("publication_platform_id"),
        reader_channel_id=project_payload.get("reader_channel_id"),
        **book_writing_preferences(project_payload, state),
        rewrite_guidance="\n".join(author_guidance),
        target_chapter_words=project_payload.get("target_chapter_words"),
        previous_tail=str(previous.get("tail") or ""),
        continuity_facts=continuity_facts,
        character_cards=character_cards,
        entity_cards=character_cards,  # characters double as entity cards in legacy shape
        world_rules=world_facts,
        craft_modules=[{"id": skill_id, "enabled": True} for skill_id in enabled_skill_ids],
        project_skills=project_payload.get("project_skills", []),
        enabled_skill_ids=enabled_skill_ids,
        enabled_skill_module_ids=enabled_skill_module_ids,
    )


# --- Director pipeline --------------------------------------------------------


def plan_director_artifact(
    *,
    project_root: Any,
    chapter_number: int,
    runtime: DirectorRuntime | None = None,
    story: StoryState | None = None,
    rewrite_guidance: str = "",
    context: DirectorContext | None = None,
) -> DirectorPipelineResult:
    """Run the new director pipeline for ``chapter_number``.

    The pipeline builds a ``DirectorContext`` (legacy-aware),
    delegates to ``DirectorAgent.plan``, and persists the
    resulting artifact under ``.story-system/director/NNNN.json``.
    The returned :class:`DirectorPipelineResult` carries the
    context so the writer pipeline can reuse it without a second
    read pass.

    The agent is told the *real* provider / model from the
    stage settings so the persisted
    ``.story-system/director/NNNN.json`` envelope no longer
    reports the placeholder ``"gateway"`` / ``"runtime/director"``
    pair. The workbench's stage evidence column reads this
    field directly, so the operator sees which runtime
    answered the director call.
    """
    if context is None or not context.chapter_brief_id:
        context, snapshot = prepare_chapter_inputs(project_root, chapter_number, None, story=story,
                                                   context=context, rewrite_guidance=rewrite_guidance)
        if story is not None and story.current_chapter == chapter_number - 1:
            context = context.model_copy(update={"character_intents": _character_intents_for_context(story, context, chapter_number)})
    if rewrite_guidance.strip():
        context = context.model_copy(
            update={"rewrite_guidance": "\n".join(filter(None, (context.rewrite_guidance, rewrite_guidance.strip())))}
        )
    runtime = runtime or _default_director_runtime(project_root)
    provider, model = _resolved_stage_provider_model("director")
    agent = DirectorAgent(
        runtime=runtime,
        project_root=project_root,
        provider=provider,
        model=model,
    )
    artifact = agent.plan(context)
    return DirectorPipelineResult(
        artifact=artifact,
        context=context,
        trace_id=f"director:{chapter_number}",
    )


# --- Writer pipeline ----------------------------------------------------------


_SIMILE_MARKERS = ("仿佛", "如同", "犹如", "宛如", "就像", "像是")
_REALM_PATTERN = re.compile(
    r"(炼气|筑基|结丹|金丹|元婴|化神|洞天|登天)(?:期)?"
    r"([一二三四五六七八九十百两\d]+)层"
)


def _plain_card(card: Any) -> dict[str, Any]:
    if isinstance(card, dict):
        return card
    model_dump = getattr(card, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(mode="json")
        return dumped if isinstance(dumped, dict) else {}
    return {}


def _protagonist_card(cards: list[Any]) -> dict[str, Any] | None:
    for raw_card in cards:
        card = _plain_card(raw_card)
        role_text = " ".join(
            str(card.get(key) or "")
            for key in ("role", "character_tier", "story_role")
        )
        if "主角" in role_text or "protagonist" in role_text.lower():
            return card
    return None


def _realm_mentions(text: str) -> list[tuple[str, str]]:
    return [(match.group(1), match.group(2)) for match in _REALM_PATTERN.finditer(text)]


def _deterministic_prose_findings(
    body: str,
    character_cards: list[Any],
    *,
    rewrite_guidance: str = "",
) -> list[ConsistencyFinding]:
    """Catch a few objective draft defects without another model call."""
    findings: list[ConsistencyFinding] = []
    simile_count = sum(body.count(marker) for marker in _SIMILE_MARKERS)
    if simile_count >= 8:
        findings.append(
            ConsistencyFinding(
                code="style.simile_stacking",
                message=f"正文使用了{simile_count}处显式比喻，密度过高，需要改成直接叙述。",
                source="deterministic",
                blocking=False,
            )
        )

    limited_relief_required = "只缓解" in rewrite_guidance or "仅缓解" in rewrite_guidance
    full_recovery_claimed = bool(
        re.search(r"(?:完全|彻底)(?:化解|治愈|恢复)", body)
    )
    if limited_relief_required and full_recovery_claimed:
        findings.append(
            ConsistencyFinding(
                code="canon.limited_effect_overstated",
                message="本章要求效果仅为缓解，正文却写成完全恢复。",
                source="deterministic",
                blocking=True,
            )
        )

    protagonist = _protagonist_card(character_cards)
    if protagonist is None:
        return findings
    profile = protagonist.get("current_life_profile") or {}
    current_state = protagonist.get("current_state") or {}
    expected_text = " ".join(
        str(value or "")
        for value in (
            profile.get("resources_and_ability") if isinstance(profile, dict) else "",
            current_state.get("summary") if isinstance(current_state, dict) else current_state,
        )
    )
    expected = _realm_mentions(expected_text)
    if not expected:
        return findings
    expected_realm, expected_layer = expected[-1]
    for actual_realm, actual_layer in _realm_mentions(body):
        if actual_realm == expected_realm and actual_layer != expected_layer:
            findings.append(
                ConsistencyFinding(
                    code="canon.protagonist_realm_drift",
                    message=(
                        f"主角角色卡为{expected_realm}{expected_layer}层，"
                        f"正文却写成{actual_realm}{actual_layer}层。"
                    ),
                    source="deterministic",
                    blocking=True,
                )
            )
            break
    return findings


def run_writer(
    *,
    project_root: Any,
    chapter_number: int,
    director_artifact: DirectorArtifact,
    canon_registry: Any | None = None,
    runtime: WriterRuntime | None = None,
    consistency_runtime: ConsistencyRuntime | None = None,
    rewrite_guidance: str = "",
    character_intents: list[SceneCharacterIntent] | None = None,
    defer_consistency_review: bool = False,
    chapter_snapshot: dict[str, Any] | None = None,
) -> WriterPipelineResult:
    """Run the new writer pipeline for ``chapter_number``.

    The pipeline:
      1. Builds a ``WriterContext`` (legacy-aware);
      2. Calls :func:`canon_service.ensure_requirements` to
         preflight or promote the entities the director requires;
      3. Calls :func:`WriterAgent.run` to render the prose;
      4. Calls the focused consistency agent to surface any
         contradiction the deterministic hard gate should review.

    Managed generation measures/resizes and reviews/revises here before
    consistency checks or fact extraction. Injected runtimes keep control
    over their model calls. Confirmed prose is never written by this path.
    ``character_intents`` remains an accepted compatibility argument for
    older direct callers.  The modular production path leaves it unset, and
    this argument is intentionally ignored: Writer consumes only the final
    scene-level intents in ``director_artifact.scene_beats``.
    """
    from packages.story_core.opening_build.execution import verify_writer_planning
    verify_writer_planning(project_root, director_artifact)
    managed_generation = runtime is None and consistency_runtime is None
    if chapter_snapshot is None:
        _, chapter_snapshot = prepare_chapter_inputs(project_root, chapter_number, canon_registry,
                                                    rewrite_guidance=rewrite_guidance,
                                                    reference_text=director_artifact.model_dump_json())
        canon_registry = chapter_registry(canon_registry, chapter_snapshot)
    context = writer_context_from_brief(project_root, director_artifact, chapter_snapshot)
    if rewrite_guidance.strip():
        context = context.model_copy(
            update={"rewrite_guidance": "\n".join(filter(None, (context.rewrite_guidance, rewrite_guidance.strip())))}
        )
    canon = _ensure_canon_service(canon_registry, project_root)
    canon_review_snapshot = {**chapter_snapshot, "world_rules": context.world_rules}
    if director_artifact.outline_contract:
        canon_review_snapshot["author_requirements"] = list(dict.fromkeys(
            [*chapter_snapshot["author_requirements"], *director_artifact.outline_contract.must_not_write]))

    preflight, prepared_entities = _preflight_entities(canon, director_artifact)
    context = _add_prepared_entities_to_context(context, prepared_entities)
    runtime = runtime or _default_writer_runtime(project_root)
    request = _build_writer_request(
        context=context,
        director_artifact=director_artifact,
    )
    agent = WriterAgent(runtime=runtime, allow_automatic_repair=managed_generation,
                        repair_style_signals=not managed_generation)
    result = agent.run(request)
    contextual_review: dict[str, Any] = {}
    automatic_revision: list[dict[str, Any]] = []
    if managed_generation:
        from packages.story_core.automatic_prose_revision import revise_contextually
        from packages.story_core.contextual_prose_review import chapter_review_plan, project_review_skills
        from packages.story_core.publication_platforms import publication_platform_context

        platform = publication_platform_context(
            request.publication_platform_id, "prose",
            reader_channel_id=request.reader_channel_id, chapter_number=chapter_number,
        )

        upstream_plan = chapter_review_plan(project_root, chapter_number)
        if director_artifact.outline_contract is not None:
            upstream_plan["must_include"] = director_artifact.outline_contract.must_include
        result, contextual_review, automatic_revision = revise_contextually(agent, request, result, {
            "chapter_brief": context.chapter_brief,
            "chapter_brief_id": context.chapter_brief_id,
            "upstream_chapter_plan": upstream_plan,
            **project_review_skills(request.project_skills),
            "chapter_number": chapter_number, "genre": context.genre,
            **({
                "publication_platform": platform,
                "writing_preferences": {
                    "writing_style": request.writing_style,
                    "writing_guidance": request.writing_guidance,
                    "writing_reference": request.writing_reference,
                    "rewrite_guidance": request.rewrite_guidance,
                },
            } if platform else {}),
            "character_cards": context.character_cards,
            "director_artifact": director_artifact.model_dump(mode="json"),
        })
    # Deterministic pre-candidate length gate. The bounded flow
    # used to surface a 3800-character failure only at the
    # confirmation step, by which time the workbench had already
    # shown "通过" on the candidate. We add a blocking finding
    # here so the candidate quality report shows the same
    # failure the confirmation will reject.
    consistency_findings: list[ConsistencyFinding] = []
    planned_hook = (
        director_artifact.outline_contract.planned_hook
        if director_artifact.outline_contract is not None
        else ""
    )
    hook_review = review_chapter_hook(
        result.body,
        parse_chapter_end_hook(planned_hook),
        None,
    )
    # ``review_chapter_hook`` only emits ``hook_landed`` when the HARD
    # check fails; a successful review has no false-valued score entry.
    if planned_hook and "hook_landed" in hook_review.get("scores", {}):
        consistency_findings.append(
            ConsistencyFinding(
                code="chapter.hook_not_landed",
                message="；".join(
                    hook_review.get("issues") or ["计划章末钩子未在正文末段落地。"]
                ),
                source="chapter_hook",
                blocking=True,
            )
        )
    consistency_findings.extend(
        _deterministic_prose_findings(
            result.body,
            list(context.character_cards or []),
            rewrite_guidance=rewrite_guidance,
        )
    )
    if result.notes.startswith("rewrite_guidance_violation:"):
        detail = result.notes.partition(":")[2].replace(",", "、")
        consistency_findings.append(
            ConsistencyFinding(
                code="guidance.explicit_prohibition_violated",
                message=f"正文仍包含本次写作指导明确禁止的细节：{detail}",
                source="rewrite_guidance",
                blocking=True,
            )
        )
    elif result.notes.startswith("document_transcription:"):
        detail = result.notes.partition(":")[2].replace(",", "、")
        consistency_findings.append(
            ConsistencyFinding(
                code="style.document_transcription",
                message=f"文书或面板字段照抄过多：{detail}",
                source="writer",
                blocking=False,
            )
        )
    body_chars = len("".join(result.body.split()))
    if body_chars < int(
        request.acceptance_chars.get("min", CHAPTER_HARD_MIN_CHARS)
    ):
        consistency_findings.append(
            ConsistencyFinding(
                code="chapter.length_too_short",
                message=(
                    f"正文约{body_chars}字，低于"
                    f"{request.acceptance_chars.get('min', CHAPTER_HARD_MIN_CHARS)}字。"
                ),
                source="deterministic",
                blocking=True,
            )
        )
    elif body_chars > int(
        request.acceptance_chars.get("max", CHAPTER_HARD_MAX_CHARS)
    ):
        consistency_findings.append(
            ConsistencyFinding(
                code="chapter.length_too_long",
                message=(
                    f"正文约{body_chars}字，超过"
                    f"{request.acceptance_chars.get('max', CHAPTER_HARD_MAX_CHARS)}字。"
                ),
                source="deterministic",
                blocking=True,
            )
        )
    # The focused consistency review surfaces deterministic
    # contradictions (e.g. world facts the writer violated, the
    # director's plan the writer diverged from). A failure here
    # must propagate through the bundle so the orchestrator's
    # ``writing_review.pass`` reflects the actual finding set,
    # not a hard-coded True. The agent itself is best-effort:
    # if the runtime is missing or the model call raises we
    # still return the writer's body and just record no
    # findings — the user's confirmation gate is the final
    # safety net for the legacy editor surface.
    if consistency_runtime is None and not defer_consistency_review:
        try:
            consistency_runtime = _default_consistency_runtime(project_root)
        except Exception:
            consistency_runtime = None
    if consistency_runtime is not None and not defer_consistency_review:
        try:
            model_findings = focused_consistency_review(
                result.body,
                director_artifact=director_artifact,
                active_facts=list(canon_review_snapshot.get("facts") or []),
                runtime=consistency_runtime,
                character_states=list(
                    canon_review_snapshot.get("characters") or []
                ),
                canon_snapshot=canon_review_snapshot,
            )
            consistency_findings.extend(model_findings)
        except ModelPreflightBlockedError:
            raise
        except Exception:
            # Defensive double-belt: a runtime failure must remain visible as
            # an unverified advisory finding even if it escapes the focused
            # agent boundary. It is not evidence of a canon contradiction.
            consistency_findings.append(
                ConsistencyFinding(
                    code="consistency.unavailable",
                    message="事实审稿 pipeline 异常；本次未完成核验。",
                    source="consistency",
                    blocking=False,
                )
            )
    elif not defer_consistency_review:
        consistency_findings.append(ConsistencyFinding(code="consistency.unavailable",
            message="事实检查暂时不可用，请配置模型后重新检查。", source="consistency", blocking=False))
    return WriterPipelineResult(
        body=result.body,
        context=context,
        director_artifact=director_artifact,
        canon_preflight=preflight,
        canon_review_snapshot=dict(canon_review_snapshot),
        consistency_findings=[
            {
                "code": finding.code,
                "message": finding.message,
                "source": finding.source,
                "blocking": finding.blocking,
                "quote": finding.quote,
                "evidence_chapter": finding.evidence_chapter,
            }
            for finding in consistency_findings
        ],
        trace_id=f"writer:{chapter_number}",
        contextual_review=contextual_review,
        automatic_revision=automatic_revision,
    )


# --- Fact extraction ----------------------------------------------------------


def run_fact_extractor(
    *,
    project_root: Any,
    chapter_number: int,
    body: str,
    canon_registry: Any | None = None,
) -> ContinuityDelta:
    """Run the fact extractor over a confirmed body.

    The orchestrator wires this in *after* the writer pipeline so
    the candidate carries a ``ContinuityDelta`` shaped per the
    candidate draft v2 contract.
    """
    canon = _ensure_canon_service(canon_registry, project_root)
    canon_view = _canon_view_for(canon)
    context = FactExtractorContext(
        body=body,
        chapter_number=chapter_number,
        canon_view=canon_view,
    )
    extractor = FactExtractor()
    return extractor.extract(context)


def _fact_extractor_director_view(artifact: DirectorArtifact) -> DirectorArtifact:
    """Strip private planning intent before evidence extraction."""
    return DirectorArtifact(
        schema_version=artifact.schema_version,
        chapter_number=artifact.chapter_number,
        chapter_title=artifact.chapter_title,
        chapter_goal=artifact.chapter_goal,
        opening_state=artifact.opening_state,
        scene_beats=[
            {
                "order": beat.order,
                "location": beat.location,
                "action": beat.action,
                "result": beat.result,
            }
            for beat in artifact.scene_beats
        ],
        ending_state=artifact.ending_state,
        hook=artifact.hook,
        entity_requirements=artifact.entity_requirements,
    )


# --- Internal helpers ---------------------------------------------------------


def _default_director_runtime(project_root: Any) -> DirectorRuntime:
    """Return a director runtime backed by the model gateway.

    The gateway reuses the ``planner`` provider binding (which is
    what ``resolve_stage_runtime("director")`` returns).
    """
    from packages.story_core.model_gateway import RuntimeModelGateway

    gateway = RuntimeModelGateway()
    return GatewayDirectorRuntime(gateway)


def _default_writer_runtime(project_root: Any) -> WriterRuntime:
    """Return a writer runtime backed by the model gateway."""
    from packages.story_core.model_gateway import RuntimeModelGateway

    gateway = RuntimeModelGateway()
    return GatewayWriterRuntime(gateway)


def _default_consistency_runtime(project_root: Any) -> ConsistencyRuntime:
    """Return a consistency runtime backed by the model gateway.

    The focus-consistency agent uses the same model gateway as
    the writer so the user does not have to configure a second
    provider binding just to enable a deterministic
    contradiction check. The dedicated
    :class:`GatewayConsistencyRuntime` routes the call through
    ``complete_stage("consistency", ...)`` — the previous
    round reused ``GatewayDirectorRuntime`` and the
    workbench's stage evidence column ended up listing two
    ``director`` rows per chapter run.
    """
    from packages.story_core.model_gateway import RuntimeModelGateway

    gateway = RuntimeModelGateway()
    return GatewayConsistencyRuntime(gateway)


def _resolved_stage_provider_model(stage: str) -> tuple[str, str]:
    """Return the ``(provider, model)`` the gateway will see
    for ``stage``.

    The pipeline passes these to
    :class:`DirectorAgent` (so the persisted
    ``.story-system/director/NNNN.json`` envelope reports
    the real provider / model) and to the workflow artifact
    record writers (so the workbench's stage evidence column
    shows the same model the user would see in the prompt
    call log). When the runtime configuration is missing or
    unparseable the function falls back to empty strings —
    the agent and the record writer both treat an empty
    provider as "unknown" rather than crashing.
    """
    try:
        from packages.story_core.runtime_config import resolve_stage_runtime
    except Exception:
        return "", ""
    try:
        settings = resolve_stage_runtime("planner" if stage == "character" else stage)
    except Exception:
        return "", ""
    if settings is None:
        return "", ""
    provider = str(
        getattr(settings, "provider_id", "") or getattr(settings, "provider", "")
    )
    model = str(getattr(settings, "model", "") or "")
    return provider, model


def _ensure_canon_service(
    canon_registry: Any | None,
    project_root: Any,
) -> CanonService:
    """Return a CanonService that owns the given registry.

    A real project can pass a live ``CanonRegistry``. Tests pass
    ``None`` to opt into a fresh, in-process registry. The
    preflight path calls the non-mutating
    :meth:`CanonService.prepare_requirements` variant. Missing entities
    become transient proposed cards for the writer, while the registry
    stays unchanged until chapter confirmation.
    """
    if canon_registry is not None:
        registry = canon_registry
    else:
        from packages.story_core.canon.registry import CanonRegistry

        registry = CanonRegistry()
    # Lazy import to break the canon ↔ agents circular import: this
    # module is loaded as part of ``agents/__init__.py`` and a top-level
    # import of ``canon.service`` would re-enter ``canon`` while it is
    # still being initialised.  See the test
    # ``test_canon_service_imports_in_a_fresh_process_without_agent_cycle``
    # for the regression this comment guards.
    from packages.story_core.canon.service import CanonService

    return CanonService(registry=registry, designer=_RequirementEntityDesigner())


class _RequirementEntityDesigner:
    """Build a small, genre-neutral proposed card from director output."""

    def design(self, requirement: EntityRequirement, registry: Any) -> CanonEntity:
        # Lazy import to break the canon ↔ agents circular import
        # (see ``_ensure_canon_service`` above for the full reason).
        from packages.story_core.canon.registry import CanonEntity

        digest = hashlib.sha1(
            f"{requirement.kind}:{requirement.name}".encode("utf-8")
        ).hexdigest()[:10]
        notes = requirement.notes.strip()
        if requirement.kind == "character":
            extensions: dict[str, Any] = {
                "identity": notes,
                "origin": "",
                "age_or_age_range": "",
                "occupation_or_role": "",
                "present_goal": notes,
                "fear_or_weakness": "",
                "behavioral_habits": "",
                "speech_tendency": "",
                "relationships": [],
                "knowledge_boundary": [],
                "current_state": notes,
                "change_arc": "",
            }
        elif requirement.kind in {"equipment", "technique"}:
            extensions = {
                "effect": notes,
                "limitation": "",
                "cost": "",
                "owner": "",
                "provenance": "",
                "plot_function": notes,
            }
        else:
            extensions = {"summary": notes}
        return CanonEntity(
            entity_id=f"{requirement.kind}-{digest}",
            kind=requirement.kind,
            display_name=requirement.name,
            lifecycle="proposed",
            extensions=extensions,
        )


def _canon_view_for(canon: CanonService) -> dict[str, Any]:
    """Project a CanonService into the ``canon_view`` dict the
    FactExtractor expects.
    """
    registry = canon.registry
    by_id = {
        entity.entity_id: _entity_to_dict(entity) for entity in registry.list_all()
    }
    by_kind: dict[str, list[str]] = {}
    by_alias: dict[str, list[str]] = {}
    for entity_id, record in by_id.items():
        kind = str(record.get("kind") or "")
        by_kind.setdefault(kind, []).append(entity_id)
        canonical = str(record.get("canonical_name") or "")
        if canonical:
            by_alias.setdefault(canonical, []).append(entity_id)
        for alias in record.get("aliases") or []:
            by_alias.setdefault(str(alias), []).append(entity_id)
    return {"by_id": by_id, "by_kind": by_kind, "by_alias": by_alias}


def _entity_to_dict(entity: CanonEntity) -> dict[str, Any]:
    return {
        "kind": entity.kind,
        "canonical_name": entity.display_name,
        "aliases": list(entity.aliases),
        "lifecycle": entity.lifecycle,
        "attributes": dict(entity.extensions),
    }


def _preflight_entities(
    canon: CanonService,
    director_artifact: DirectorArtifact,
) -> tuple[dict[str, Any], list[CanonEntity]]:
    """Prepare transient cards and return a workbench summary.

    Designed cards are passed to the writer but are not persisted.
    Confirmation remains the only path that can change canon.
    """
    requirements = list(director_artifact.entity_requirements or [])
    if not requirements:
        return (
            {
                "requested": 0,
                "existing": 0,
                "prepared": 0,
                "missing": 0,
                "skipped": 0,
            },
            [],
        )
    existing = 0
    skipped = 0
    for req in requirements:
        if req.inline_minor:
            skipped += 1
            continue
        if canon.registry.resolve(req.name, req.kind) is not None:
            existing += 1
    contextual_requirements = [
        _requirement_with_scene_context(req, director_artifact)
        for req in requirements
    ]
    prepared_entities = canon.prepare_requirements(contextual_requirements)
    prepared = len(prepared_entities) - existing
    return (
        {
            "requested": len(requirements),
            "existing": existing,
            "prepared": prepared,
            "missing": 0,
            "skipped": skipped,
        },
        prepared_entities,
    )


def _requirement_with_scene_context(
    requirement: EntityRequirement,
    artifact: DirectorArtifact,
) -> EntityRequirement:
    """Fill an omitted entity note from the beats that mention it."""
    if requirement.notes.strip() or requirement.inline_minor:
        return requirement
    snippets: list[str] = []
    for beat in artifact.scene_beats:
        fields = (beat.location, beat.action, beat.result)
        if requirement.name not in " ".join(fields):
            continue
        for value in (beat.action, beat.result):
            text = str(value).strip()
            if text and text not in snippets:
                snippets.append(text)
    if not snippets:
        kind_label = {
            "character": "角色",
            "item": "物品",
            "equipment": "装备",
            "technique": "技能或功法",
            "location": "地点",
            "organization": "组织",
            "quest": "任务",
            "monster": "怪物",
            "rule": "规则",
        }.get(requirement.kind, "实体")
        snippets.append(f"本章场景中出现的{kind_label}。")
    notes = "；".join(snippets)[:220]
    return requirement.model_copy(update={"notes": notes})


def _add_prepared_entities_to_context(
    context: WriterContext,
    entities: list[CanonEntity],
) -> WriterContext:
    """Merge transient entity cards into the writer-only context."""
    characters = list(context.character_cards)
    entity_cards = list(context.entity_cards)
    known_characters = {
        str(card.get("name") or "").strip() for card in characters
    }
    known_entities = {
        (str(card.get("kind") or ""), str(card.get("name") or "").strip())
        for card in entity_cards
    }
    for entity in entities:
        extensions = dict(entity.extensions or {})
        name = entity.display_name
        if entity.kind == "character":
            if name in known_characters:
                continue
            characters.append(
                {
                    "id": entity.entity_id,
                    "name": name,
                    "role": extensions.get("occupation_or_role") or "本章角色",
                    "lifecycle": entity.lifecycle,
                    "identity_profile": {
                        "current_identity": extensions.get("identity") or "",
                        "occupation": extensions.get("occupation_or_role") or "",
                    },
                    "performance_profile": {
                        "speech_style": extensions.get("speech_tendency") or "",
                    },
                    "knowledge_boundary": list(
                        extensions.get("knowledge_boundary") or []
                    ),
                    "current_state": extensions.get("current_state") or "",
                }
            )
            known_characters.add(name)
            continue
        key = (entity.kind, name)
        if key in known_entities:
            continue
        summary = str(
            extensions.get("summary")
            or extensions.get("plot_function")
            or extensions.get("effect")
            or ""
        )
        entity_cards.append(
            {
                "id": entity.entity_id,
                "kind": entity.kind,
                "name": name,
                "summary": summary,
                "lifecycle": entity.lifecycle,
            }
        )
        known_entities.add(key)
    return context.model_copy(
        update={"character_cards": characters, "entity_cards": entity_cards}
    )


def _build_writer_request(
    *,
    context: WriterContext,
    director_artifact: DirectorArtifact,
    character_intents: list[SceneCharacterIntent] | None = None,
) -> WriterRequest:
    """Project a context into ``WriterRequest`` without bypassing Director.

    ``character_intents`` is retained for old callers but deliberately not
    copied into the request.  Final scene-level intents are rendered from the
    Director artifact instead.
    """
    return WriterRequest(
        chapter_number=context.chapter_number,
        director_artifact=director_artifact,
        project_title=context.project_title,
        genre=context.genre,
        publication_platform_id=context.publication_platform_id,
        reader_channel_id=context.reader_channel_id,
        writing_style=context.writing_style,
        writing_guidance=context.writing_guidance,
        writing_reference=context.writing_reference,
        rewrite_guidance=context.rewrite_guidance,
        # Managed generation resizes with measured patches before review.
        target_chars=target_chars(context.target_chapter_words),
        acceptance_chars=acceptance_chars(context.target_chapter_words),
        repair_length=True,
        previous_tail=context.previous_tail,
        chapter_brief=context.chapter_brief,
        chapter_brief_id=context.chapter_brief_id,
        continuity_facts=list(context.continuity_facts),
        character_cards=list(context.character_cards),
        entity_cards=list(context.entity_cards),
        world_rules=list(context.world_rules),
        craft_modules=list(context.craft_modules),
        project_skills=context.project_skills,
        enabled_skill_ids=list(context.enabled_skill_ids),
        enabled_skill_module_ids=(
            list(context.enabled_skill_module_ids)
            if context.enabled_skill_module_ids is not None
            else None
        ),
    )


# --- High-level entry point ---------------------------------------------------


def run_modular_pipeline(
    *,
    project_root: Any,
    chapter_number: int,
    story: StoryState | None = None,
    character_agent: CharacterAgent | None = None,
    director_runtime: DirectorRuntime | None = None,
    writer_runtime: WriterRuntime | None = None,
    fact_extractor: FactExtractor | None = None,
    consistency_runtime: ConsistencyRuntime | None = None,
    canon_registry: Any | None = None,
    workflow_store: Any | None = None,
    job_id: str | None = None,
    rewrite_guidance: str = "",
) -> ModularChapterBundle:
    """Run Director -> CanonService -> Writer -> FactExtractor end-to-end.

    This is the single entry point the orchestrator exposes for the
    modular pipeline. The legacy ``generate_next_chapter_bundle``
    still calls ``resolve_chapter_plan`` / ``generate_chapter_body``
    for backward compatibility, but production callers can opt in
    to this path by setting ``StoryOrchestrator(use_modular_agents=True)``.

    The pipeline:

    1. Builds a :class:`DirectorContext` (canonical-first, legacy
       fallback) and runs the new :class:`DirectorAgent`.
    2. Builds a :class:`WriterContext`, prepares transient canon cards
       without mutating the registry, then runs the new
       :class:`WriterAgent` to render the prose.
    3. Runs the deterministic :class:`FactExtractor` over the body
       so the candidate can carry a :class:`ContinuityDelta` into
       confirmation.

    When ``workflow_store`` is supplied, each stage records an
    on-disk artifact under
    ``.story-system/workflow/{job_id}/{stage_id}.json`` so the
    workbench can re-render what the agent saw and produced.
    ``job_id`` defaults to ``chapter-{N}`` when the caller does
    not pass one; the orchestrator typically passes a timestamped
    id so parallel runs of the same chapter do not collide.

    Returns a :class:`ModularChapterBundle` so the workbench can
    display each agent's output and the e2e test can assert each
    stage was called exactly once.
    """
    import time as _time

    from .pipeline_artifacts import (
        record_character_intent_stage,
        record_director_stage,
        record_fact_extractor_stage,
        record_writer_stage,
    )

    director_context, chapter_snapshot = prepare_chapter_inputs(project_root, chapter_number, canon_registry,
                                                               story=story, rewrite_guidance=rewrite_guidance)
    canon_registry = chapter_registry(canon_registry, chapter_snapshot)
    if (chapter_snapshot["diagnostics"]["unsafe_live_state_omitted"] and story is not None
            and story.current_chapter != chapter_number - 1):
        story = None
    character_intents: list[dict[str, Any]] = []
    character_started: float | None = None
    if story is not None:
        character_started = _time.monotonic()
        report_generation_progress(
            {
                "message": "角色正在形成各自的本章意图",
                "stage": "character_intent",
                "source": "modular-pipeline",
                "artifact": {
                    "reason": "stage_started",
                    "inputs": {"chapter_number": chapter_number},
                    "used_modules": ["chapter_cast", "character_cards", "relationships"],
                },
            }
        )
        character_result_source: dict[str, str] = {}
        character_intents = _character_intents_for_context(
            story,
            director_context,
            chapter_number,
            agent=character_agent,
            result_source_out=character_result_source,
        )
        director_context = director_context.model_copy(
            update={"character_intents": character_intents}
        )
        report_generation_progress(
            {
                "message": "角色意图已生成",
                "status": "done",
                "stage": "character_intent",
                "source": "modular-pipeline",
                "artifact": {
                    "reason": "stage_completed",
                    "outputs": {"proposals": len(character_intents)},
                },
            }
        )

    report_generation_progress(
        {
            "message": "导演正在读取大纲、连续性和角色卡",
            "stage": "director",
            "source": "modular-pipeline",
            "artifact": {
                "reason": "stage_started",
                "inputs": {"chapter_number": chapter_number},
                "used_modules": ["outline", "continuity", "character_cards"],
            },
        }
    )
    director_started = _time.monotonic()
    director_result = plan_director_artifact(
        project_root=project_root,
        chapter_number=chapter_number,
        story=story,
        runtime=director_runtime,
        rewrite_guidance=rewrite_guidance,
        context=director_context,
    )
    report_generation_progress(
        {
            "message": "导演已产出章节节拍和实体要求",
            "status": "done",
            "stage": "director",
            "source": "modular-pipeline",
            "artifact": {
                "reason": "stage_completed",
                "outputs": {
                    "scene_beats": len(director_result.artifact.scene_beats),
                    "entity_requirements": len(
                        director_result.artifact.entity_requirements
                    ),
                },
            },
        }
    )
    report_generation_progress(
        {
            "message": "写手正在准备实体卡并组装写作上下文",
            "stage": "writer",
            "source": "modular-pipeline",
            "artifact": {
                "reason": "stage_started",
                "used_modules": [
                    "director_artifact",
                    "character_cards",
                    "entity_preflight",
                    "world_rules",
                ],
            },
        }
    )
    writer_started = _time.monotonic()
    writer_result = run_writer(
        project_root=project_root,
        chapter_number=chapter_number,
        director_artifact=director_result.artifact,
        canon_registry=canon_registry,
        runtime=writer_runtime,
        consistency_runtime=consistency_runtime,
        rewrite_guidance=rewrite_guidance,
        # Managed generation records its chapter-brief review before extraction.
        # An injected reviewer checks prose and proposed changes together below.
        defer_consistency_review=writer_runtime is not None or consistency_runtime is not None,
        chapter_snapshot=chapter_snapshot,
    )
    report_generation_progress(
        {
            "message": "写手已产出正文",
            "status": "done",
            "stage": "writer",
            "source": "modular-pipeline",
            "artifact": {
                "reason": "stage_completed",
                "outputs": {
                    "body_chars": len("".join(writer_result.body.split())),
                    "canon_preflight": dict(writer_result.canon_preflight or {}),
                },
            },
        }
    )
    report_generation_progress(
        {
            "message": "事实审稿正在提取正文中的状态变化",
            "stage": "fact_extractor",
            "source": "modular-pipeline",
            "artifact": {
                "reason": "stage_started",
                "used_modules": ["chapter_body", "canon_view"],
            },
        }
    )
    extractor_started = _time.monotonic()
    if fact_extractor is None:
        feature_runtime = consistency_runtime
        if feature_runtime is None and writer_runtime is None:
            feature_runtime = _default_consistency_runtime(project_root)
        fact_extractor = FactExtractor(feature_runtime=feature_runtime)
    delta = fact_extractor.extract(
        FactExtractorContext(
            body=writer_result.body,
            chapter_number=chapter_number,
            chapter_brief_id=chapter_snapshot["chapter_brief_id"],
            director_artifact=director_result.artifact,
            fact_artifact=_fact_extractor_director_view(director_result.artifact),
            canon_view=_canon_view_for(
                _ensure_canon_service(canon_registry, project_root)
            ),
            continuity_facts=list(writer_result.context.continuity_facts or []),
            candidate_entities=[
                {**dict(card), "kind": "character"}
                for card in (writer_result.context.character_cards or [])
                if isinstance(card, dict)
            ]
            + [
                dict(card)
                for card in (writer_result.context.entity_cards or [])
                if isinstance(card, dict)
            ],
        )
    )
    report_generation_progress(
        {
            "message": "事实审稿已产出连续性变更",
            "status": "done",
            "stage": "fact_extractor",
            "source": "modular-pipeline",
            "artifact": {
                "reason": "stage_completed",
                "outputs": {
                    "chapter_number": delta.chapter_number,
                    "entity_additions": len(delta.entity_additions),
                    "entity_updates": len(delta.entity_updates),
                },
            },
        }
    )

    # Review the extracted proposals with the final prose in the same model
    # call. The standalone Writer entry keeps its body-only review contract.
    from packages.story_core.candidate_semantics import review_candidate_semantics

    try:
        findings, semantic_review = review_candidate_semantics(
            body=writer_result.body, chapter_number=chapter_number,
            director=director_result.artifact, snapshot=writer_result.canon_review_snapshot,
            delta=delta, runtime=consistency_runtime or _default_consistency_runtime(project_root),
        )
    except ModelPreflightBlockedError:
        raise
    except ValueError:
        semantic_review = {"status": "unavailable"}
        findings = [ConsistencyFinding(code="candidate.semantic_unverified",
            message="拟提交的状态变化尚未完成语义核验，请重新检查候选稿。",
            source="delta_semantics", blocking=True)]
    writer_result.consistency_findings.extend(asdict(finding) for finding in findings)

    if workflow_store is not None:
        effective_job_id = job_id or f"chapter-{chapter_number}"
        from pathlib import Path

        director_path = (
            Path(project_root) / ".story-system" / "director" / f"{chapter_number:04d}.json"
        )
        try:
            director_content = (
                director_path.read_bytes() if director_path.is_file() else None
            )
        except OSError:
            director_content = None
        artifact_meta: dict[str, str] = {}
        if director_content is not None:
            import hashlib as _hashlib

            artifact_meta = {
                "path": str(director_path),
                "sha256": _hashlib.sha256(director_content).hexdigest(),
            }
        # Resolve the actual provider / model for each stage
        # so the workbench's stage evidence column shows the
        # same metadata the user would see in the prompt call
        # log. The placeholder ``"gateway"`` / ``"runtime/director"``
        # pair is gone — the resolved values come from
        # :func:`resolve_stage_runtime` exactly the way the
        # gateway itself reads them internally.
        director_provider, director_model = _resolved_stage_provider_model("director")
        writer_provider, writer_model = _resolved_stage_provider_model("writer")
        if story is not None and character_started is not None:
            character_provider, character_model = _resolved_stage_provider_model("character")
            record_character_intent_stage(
                store=workflow_store,
                job_id=effective_job_id,
                intents=character_intents,
                context=director_result.context,
                started_monotonic=character_started,
                provider=character_provider,
                model=character_model,
                result_source=character_result_source.get("result_source", ""),
            )
        record_director_stage(
            store=workflow_store,
            job_id=effective_job_id,
            artifact=director_result.artifact,
            context=director_result.context,
            started_monotonic=director_started,
            artifact_paths=(director_path,),
            artifact_reader=lambda p, _content=director_content: _content
            if _content is not None
            else (p.read_bytes() if p.is_file() else None),
            provider=director_provider,
            model=director_model,
        )
        record_writer_stage(
            store=workflow_store,
            job_id=effective_job_id,
            result=writer_result,
            context=writer_result.context,
            started_monotonic=writer_started,
            provider=writer_provider,
            model=writer_model,
            # The blocking findings surface on the workbench's
            # stage evidence column so the operator sees the
            # same contradiction / length failure the candidate
            # card shows before the user clicks confirm.
            consistency_findings=list(writer_result.consistency_findings or []),
        )
        record_fact_extractor_stage(
            store=workflow_store,
            job_id=effective_job_id,
            delta=delta,
            started_monotonic=extractor_started,
            # The fact-extractor stage is a deterministic
            # algorithm, not a model call, so it carries no
            # provider / model. The prompt_call_log records the
            # consistency model call separately under the
            # ``consistency`` stage.
        )

    return ModularChapterBundle(
        chapter_number=chapter_number,
        director_artifact=director_result.artifact,
        director_trace_id=director_result.trace_id,
        body=writer_result.body,
        writer_context=writer_result.context,
        canon_preflight=dict(writer_result.canon_preflight or {}),
        canon_review_snapshot=dict(writer_result.canon_review_snapshot or {}),
        writer_trace_id=writer_result.trace_id,
        consistency_findings=list(writer_result.consistency_findings or []),
        contextual_review=writer_result.contextual_review,
        automatic_revision=writer_result.automatic_revision,
        candidate_semantic_review=semantic_review,
        continuity_delta=delta,
        fact_extractor_trace_id=f"fact-extractor:{chapter_number}",
    )


__all__ = [
    "DirectorPipelineResult",
    "ModularChapterBundle",
    "WriterPipelineResult",
    "plan_director_artifact",
    "run_fact_extractor",
    "run_modular_pipeline",
    "run_writer",
]
