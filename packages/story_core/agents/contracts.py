"""Pydantic contracts for the modular agent inputs and outputs.

The director, writer, consistency, and fact-extractor agents
share these shapes. The orchestrator and the workbench treat
them as the boundary protocol; any agent-specific implementation
detail (prompt strings, runtime choices, etc.) stays behind the
boundary.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field
from packages.story_core.skill_packs import ProjectSkill
from packages.story_core.chapter_length_policy import (
    acceptance_chars as default_acceptance_chars,
    target_chars as default_target_chars,
)
from packages.story_core.publication_platforms import PublicationPlatformId, ReaderChannelId


# --- Director ----------------------------------------------------------------


class SceneCharacterIntent(BaseModel):
    """Private planning direction for one character inside a scene.

    The writer uses these values to shape behaviour and subtext.  They are
    not public dialogue and must not be treated as confirmed canon merely
    because they appear in the director artifact.
    """

    name: str
    want: str = ""
    target: str = ""
    emotion: str = ""
    move: str = ""
    speech_strategy: str = ""
    withhold: str = ""
    reaction: str = ""
    dramatic_function: str = ""


class SceneBeat(BaseModel):
    """One ordered scene beat inside a director artifact.

    The legacy action/result pair remains required for backwards
    compatibility.  Optional scene-contract fields carry the richer conflict
    and character-intent layer used by the modular writer.
    """

    order: int
    location: str
    action: str
    result: str
    purpose: str = ""
    conflict: str = ""
    participants: list[str] = Field(default_factory=list)
    character_intents: list[SceneCharacterIntent] = Field(default_factory=list)
    emotional_turn: str = ""
    relationship_shift: str = ""
    ending_pressure: str = ""
    next_pressure: str = ""

    def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Keep legacy JSON shape compact while emitting populated extensions."""
        kwargs.setdefault("exclude_defaults", True)
        return super().model_dump(*args, **kwargs)


class EntityRequirement(BaseModel):
    """A canonical entity the director says must exist before writing.

    ``kind`` is one of the canonical entity kinds (character, item,
    equipment, technique, location, organization, quest, monster,
    rule). ``importance`` is the director's read of how much weight
    the entity carries in this chapter; ``inline_minor`` marks
    disposable unnamed roles that don't need a card.
    """

    kind: Literal[
        "character",
        "item",
        "equipment",
        "technique",
        "location",
        "organization",
        "quest",
        "monster",
        "rule",
    ]
    name: str
    importance: int = Field(default=5, ge=0, le=10)
    inline_minor: bool = False
    notes: str = ""


class OutlineExecutionContract(BaseModel):
    """Program-built execution contract distilled from the chapter outline.

    This is deliberately optional on :class:`DirectorArtifact`: older
    persisted artifacts and legacy projects can still cross the boundary
    without inventing outline data.  The runtime must never be trusted to
    author this contract; the Director boundary builds it from the typed
    context instead.
    """

    chapter_number: int
    core_conflict: str = ""
    gain: str = ""
    cost: str = ""
    emotional_change: str = ""
    state_delta: str = ""
    planned_hook: str = ""
    opening_carry: str = ""
    mid_feedback: str = ""
    planned_turn: str = ""
    payoff_contract: dict[str, str] = Field(default_factory=dict)
    must_include: list[str] = Field(default_factory=list)
    must_not_write: list[str] = Field(default_factory=list)


class DirectorArtifact(BaseModel):
    """The director's structured chapter plan.

    The director decides *what* happens. The writer decides *how*
    it is rendered. ``DirectorArtifact`` is the only contract
    between them; the writer never sees the raw prompt that
    produced it.
    """

    schema_version: Literal["director-artifact/v1"] = "director-artifact/v1"
    chapter_number: int
    # A dedicated title field is separate from ``chapter_goal`` so
    # the workbench can render a short headline and the writer
    # prompt can quote the goal as the dramatic intent without
    # collapsing the two. The plan rule in the prompt explicitly
    # forbids treating the outline summary as a title; the
    # runtime model has to invent one.
    chapter_title: str = ""
    chapter_goal: str
    opening_state: str
    scene_beats: list[SceneBeat]
    ending_state: str
    hook: str = ""
    entity_requirements: list[EntityRequirement] = Field(default_factory=list)
    outline_contract: OutlineExecutionContract | None = None


# --- Writer ------------------------------------------------------------------


class WriterRequest(BaseModel):
    """Everything the writer agent needs to render one chapter.

    The orchestrator hands the writer a fully approved director
    artifact plus a context view; the writer has no need to read
    anything else. ``director_artifact`` is the only thing the
    writer treats as execution steps. Its attached upstream outline contract
    remains authoritative when proposed tone or costs conflict with that plan.

    The slice fields are typed as ``list[Any]`` because the
    role-specific context builders emit heterogeneous payloads
    (plain strings for short rules, dicts for full cards). The
    writer prompt builder accepts either shape and renders
    what it gets.
    """

    chapter_number: int
    director_artifact: DirectorArtifact
    # Project-level metadata is generic — it travels through every
    # genre, world blueprint, and craft module. The writer prompt
    # uses ``project_title`` and ``genre`` to anchor voice and the
    # length ranges to keep prose on the hard production target.
    project_title: str = ""
    genre: str = ""
    publication_platform_id: PublicationPlatformId | None = None
    reader_channel_id: ReaderChannelId | None = None
    writing_style: str = ""
    writing_guidance: str = ""
    writing_reference: str = ""
    rewrite_guidance: str = ""
    revision_source_body: str = ""
    target_chars: dict[str, int] = Field(
        default_factory=default_target_chars
    )
    acceptance_chars: dict[str, int] = Field(
        default_factory=default_acceptance_chars
    )
    repair_length: bool = False
    draft_token_budget: dict = Field(default_factory=dict)
    previous_tail: str = ""
    chapter_brief: str = ""
    chapter_brief_id: str = ""
    continuity_facts: list[Any] = Field(default_factory=list)
    # Kept for compatibility with older direct WriterRequest callers. The
    # modular production path deliberately leaves this empty: Writer reads
    # final scene-level intents from ``director_artifact.scene_beats`` only.
    character_intents: list[SceneCharacterIntent] = Field(default_factory=list)
    character_cards: list[dict] = Field(default_factory=list)
    entity_cards: list[dict] = Field(default_factory=list)
    world_rules: list[Any] = Field(default_factory=list)
    craft_modules: list[dict] = Field(default_factory=list)
    project_skills: list[ProjectSkill] = Field(default_factory=list, exclude=True)
    enabled_skill_ids: list[str] = Field(default_factory=list)
    # None is a legacy pack-level selection; [] is an explicit module disable.
    enabled_skill_module_ids: list[str] | None = None


class WriterResult(BaseModel):
    """The writer's output for one chapter.

    The writer may only *propose* facts; confirmed canon is the
    orchestrator's job once the user accepts the candidate. The
    absence of a ``confirmed_facts`` field is itself a contract:
    the model can suggest, the orchestrator commits.
    """

    body: str
    proposed_facts: list[dict] = Field(default_factory=list)
    word_count: int = 0
    notes: str = ""
    revision_history: list[dict] = Field(default_factory=list)


__all__ = [
    "DirectorArtifact",
    "EntityRequirement",
    "OutlineExecutionContract",
    "SceneBeat",
    "SceneCharacterIntent",
    "WriterRequest",
    "WriterResult",
]
