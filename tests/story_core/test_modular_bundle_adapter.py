from __future__ import annotations

from types import SimpleNamespace

from packages.story_core.agents.contracts import DirectorArtifact
from packages.story_core.continuity.delta import ContinuityDelta, TimelineAdvance
from packages.story_core.engine import ChapterBundle
from packages.story_core.models import StoryState
from packages.story_core.modular_bundle_adapter import adapt_modular_bundle_to_legacy


def test_adapt_modular_bundle_to_legacy_preserves_workbench_contract(monkeypatch) -> None:
    story = StoryState.model_validate(
        {
            "story_id": "adapter-test",
            "outline": "A traveler enters the mountain.",
            "genre": "fantasy",
            "style": "concise",
            "current_chapter": 1,
            "chapter_summaries": [
                {"chapter_number": 1, "summary": "The journey begins."},
            ],
            "timeline": [
                {
                    "chapter_number": 1,
                    "summary": "The journey begins.",
                    "impact": "The mountain is ahead.",
                }
            ],
        }
    )
    director_artifact = DirectorArtifact.model_validate(
        {
            "chapter_number": 2,
            "chapter_title": "The Bell at Dusk",
            "chapter_goal": "Reach the abandoned shrine.",
            "opening_state": "Rain closes in.",
            "scene_beats": [
                {
                    "order": 1,
                    "location": "mountain path",
                    "action": "climb through the rain",
                    "result": "the shrine comes into view",
                },
                {
                    "order": 2,
                    "location": "shrine gate",
                    "action": "push open the gate",
                    "result": "a hidden bell rings",
                },
            ],
            "ending_state": "The gate stands open.",
            "hook": "Footsteps answer the bell.",
            "entity_requirements": [
                {
                    "kind": "character",
                    "name": "the traveler",
                    "importance": 8,
                }
            ],
        }
    )
    continuity_delta = ContinuityDelta(chapter_number=2, timeline_advances=[
        TimelineAdvance(chapter_number=2, marker="bell", source_sentence="the old bell rang.")
    ])
    modular_bundle = SimpleNamespace(
        director_artifact=director_artifact,
        body="The traveler climbed until the old bell rang.",
        writer_context=SimpleNamespace(
            character_cards=[
                {"name": "the traveler", "role": "protagonist"},
                {"name": "the future rival", "role": "antagonist"},
            ]
        ),
        consistency_findings=[],
        canon_preflight={"ok": True},
        continuity_delta=continuity_delta,
    )

    result = adapt_modular_bundle_to_legacy(
        story=story,
        modular_bundle=modular_bundle,
        chapter_number=2,
    )

    assert isinstance(result, ChapterBundle)
    assert result.chapter_title == "The Bell at Dusk"
    assert result.body == modular_bundle.body
    assert result.chapter_summary["facts"] == ["the old bell rang."]
    assert result.chapter_summary["next_focus"] == ""
    assert result.next_outline == "Footsteps answer the bell."
    assert result.updated_story.current_chapter == 2
    assert [item.chapter_number for item in result.updated_story.chapter_summaries] == [1, 2]
    assert result.updated_story.timeline[-1].impact == result.chapter_summary["summary"]
    assert "Footsteps" not in result.updated_story.timeline[-1].impact
    assert result.continuity_delta is continuity_delta
    assert result.character_cards == [
        {"name": "the traveler", "role": "protagonist"},
    ]

    # The real modular path must run the existing deterministic prose checks.
    modular_bundle.body = "不是胆怯，而是谨慎。他推开门。不是退让，而是等待。他握住刀。"
    reviewed = adapt_modular_bundle_to_legacy(story=story, modular_bundle=modular_bundle, chapter_number=2)
    assert reviewed.body == modular_bundle.body
    assert reviewed.quality_report["ai_flavor_review"]["issues"] == []
    assert reviewed.quality_report["ai_flavor_review"]["rule_signals"]
    assert reviewed.quality_report["ai_flavor_review"]["metrics"]["formula_count"] == 2
    assert "prose_style_review" in reviewed.quality_report

    from packages.story_core.orchestrator import StoryOrchestrator
    from packages.story_core import contextual_prose_review
    calls = []
    def contextual_review(body, context):
        calls.append((body, context))
        return {"executed": True, "status": "completed", "issues": [], "annotations": [], "pass": True}
    monkeypatch.setattr(contextual_prose_review, "review_contextual_prose", contextual_review)
    orchestrator = StoryOrchestrator(use_modular_agents=True)
    monkeypatch.setattr(orchestrator, "generate_next_chapter_via_modular_pipeline", lambda **kwargs: modular_bundle)
    automatic = orchestrator._generate_next_chapter_bundle_via_modular_agents(story, project_root="unused")
    assert len(calls) == 1
    assert calls[0][1]["chapter_number"] == 2
    assert calls[0][1]["character_cards"] == reviewed.character_cards
    assert automatic.quality_report["contextual_prose_review"]["status"] == "completed"
