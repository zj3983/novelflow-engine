"""End-to-end test for the modular agent pipeline.

The user feedback after the 9-task review-rewrite plan called out
that the new Director / Writer / FactExtractor agents were never
actually wired into the orchestrator's main flow. Tasks 10-14
prepared the building blocks (FactExtractor, ContinuityDelta,
transactional confirmation, modular agents, pipeline boundary
tests) but the orchestrator kept calling
``resolve_chapter_plan`` / ``generate_chapter_body``.

This test is the proof-of-wiring the migration plan requires. It
drives the new :func:`run_modular_pipeline` through the
orchestrator's public entry point
(``StoryOrchestrator.generate_next_chapter_via_modular_pipeline``)
and asserts the three modules are each called exactly once on a
real on-disk project.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from packages.story_core.agents.pipeline import (
    ModularChapterBundle,
    _add_prepared_entities_to_context,
    _build_writer_request,
    _deterministic_prose_findings,
    _ensure_director_context,
    _ensure_canon_service,
    _ensure_writer_context,
    _preflight_entities,
    run_modular_pipeline,
    run_writer,
)
from packages.story_core.agents.contracts import (
    DirectorArtifact,
    EntityRequirement,
    OutlineExecutionContract,
    SceneBeat,
    WriterRequest,
)
from packages.story_core.agents.director import DirectorAgent
from packages.story_core.agents.writer.prompt import _render_director_artifact
from packages.story_core.canon.registry import CanonRegistry
from packages.story_core.continuity.delta import ContinuityDelta
from packages.story_core.context.writer_context import WriterContext
from packages.story_core.file_project_creation import FileProjectCreateSpec, create_file_project
from packages.story_core.generation_progress import generation_progress
from packages.story_core.orchestrator import StoryOrchestrator
from packages.story_core.models import CharacterState, StoryState
from packages.story_core.model_gateway.preflight import ModelPreflightBlockedError
from packages.story_core.persistence.workflow_artifact_store import WorkflowArtifactStore


# --- Fixtures ----------------------------------------------------------------


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _seed_legacy_project(root: Path, *, with_outline: bool = True) -> None:
    """Create a minimal ``.webnovel/`` project so the legacy adapter
    has real data to translate. The pipeline falls back to the
    legacy view when the canonical ``.story-system/`` artifacts are
    missing, so this exercises the production fallback path.

    ``with_outline=False`` omits the chapter outline for the target
    chapter so the director's outline-only shortcut is disabled and
    the test can prove the director runtime is actually called.
    """
    chapters: list[dict[str, Any]] = []
    if with_outline:
        chapters.append(
            {
                "chapter_number": 1,
                "title": "初章",
                "goal": "上山",
                "obstacle": "雨",
                "action": "行",
            }
        )
    _write_json(
        root / ".webnovel" / "outline.json",
        {
            "schema_version": "project-outline/v1",
            "chapters": chapters,
            "arcs": [
                {
                    "id": "vol-1",
                    "title": "第一卷",
                    "start_chapter": 1,
                    "end_chapter": 50,
                },
            ],
            "overall": {"story": "概述"},
        },
    )

    _write_json(
        root / ".webnovel" / "state.json",
        {
            "story_id": "s-e2e",
            "current_chapter": 1,
            "characters": [{"name": "林昭", "role": "protagonist"}],
            "world_facts": [],
            "chapter_summaries": [],
        },
    )
    _write_json(
        root / ".webnovel" / "project.json",
        {
            "title": "E2E 项目",
            "character_profiles": [{"name": "林昭", "role": "protagonist"}],
            "enabled_skill_ids": [],
        },
    )


def test_preflight_fills_missing_entity_notes_from_scene_beats(tmp_path: Path) -> None:
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_goal="find the letter",
        opening_state="office",
        scene_beats=[
            SceneBeat(
                order=1,
                location="archive",
                action="Chen opens the Red Letter and checks its seal",
                result="The Red Letter points him to tomorrow's hearing",
            )
        ],
        ending_state="new lead",
        entity_requirements=[
            EntityRequirement(kind="item", name="Red Letter", notes="")
        ],
    )
    registry = CanonRegistry.empty()
    canon = _ensure_canon_service(registry, tmp_path)

    summary, prepared = _preflight_entities(canon, artifact)
    context = _add_prepared_entities_to_context(
        WriterContext(chapter_number=1, director_artifact=artifact), prepared
    )

    assert summary["prepared"] == 1
    assert "tomorrow's hearing" in context.entity_cards[0]["summary"]
    assert registry.list_all() == []


def test_transient_character_card_does_not_use_internal_supporting_label(
    tmp_path: Path,
) -> None:
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_goal="meet witness",
        opening_state="hallway",
        scene_beats=[
            SceneBeat(
                order=1,
                location="hallway",
                action="Chen meets New Witness",
                result="New Witness agrees to talk",
            )
        ],
        ending_state="witness found",
        entity_requirements=[
            EntityRequirement(kind="character", name="New Witness")
        ],
    )
    canon = _ensure_canon_service(CanonRegistry.empty(), tmp_path)

    _, prepared = _preflight_entities(canon, artifact)
    context = _add_prepared_entities_to_context(
        WriterContext(chapter_number=1, director_artifact=artifact), prepared
    )

    assert context.character_cards[0]["role"] == "本章角色"


def test_partial_canonical_context_keeps_legacy_project_metadata(tmp_path: Path) -> None:
    root = tmp_path / "partial-project"
    _seed_legacy_project(root)
    project = json.loads((root / ".webnovel" / "project.json").read_text(encoding="utf-8"))
    project["genre"] = "game_webnovel"
    _write_json(root / ".webnovel" / "project.json", project)
    _write_json(root / ".story-system" / "project.json", {})

    artifact = DirectorArtifact(
        chapter_number=2,
        chapter_title="夜奔山腰",
        chapter_goal="上山",
        opening_state="天将暮",
        scene_beats=[],
        ending_state="夜宿山腰",
    )

    context = _ensure_writer_context(
        project_root=root,
        chapter_number=2,
        director_artifact=artifact,
    )

    assert context.project_title == "E2E 项目"
    assert context.genre == "game_webnovel"


def test_writer_request_uses_file_project_hard_length_max() -> None:
    """The writer and file-project confirmation must share one hard max."""
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_title="第一章",
        chapter_goal="落脚",
        opening_state="黄昏",
        scene_beats=[],
        ending_state="暂时落脚",
    )
    context = WriterContext(
        chapter_number=1,
        director_artifact=artifact,
    )

    request = _build_writer_request(
        context=context,
        director_artifact=artifact,
    )

    assert request.target_chars == {"min": 3000, "max": 4500}
    assert request.acceptance_chars == {"min": 3000, "max": 4500}
    assert request.repair_length is True


class _StubDirectorRuntime:
    """Record-and-replay director runtime for the e2e test.

    The runtime returns a canned director payload the
    ``parse_director_response`` helper understands, while
    recording every ``complete`` call so the test can assert the
    director ran exactly once. The chapter number is pulled from
    the request metadata so the artifact matches whatever
    chapter the test asked for.
    """

    def __init__(self) -> None:
        self.calls: list[Any] = []

    def complete(self, request: Any) -> dict[str, Any]:
        self.calls.append(request)
        metadata = getattr(request, "metadata", None) or {}
        chapter_number = int(metadata.get("chapter_number", 1) or 1)
        return {
            "chapter_number": chapter_number,
            "chapter_title": "夜奔山腰",
            "chapter_goal": "上山",
            "opening_state": "天将暮",
            "scene_beats": [
                {
                    "order": 1,
                    "location": "山脚",
                    "action": "林昭决定上山",
                    "result": "进入山路",
                },
                {
                    "order": 2,
                    "location": "山腰",
                    "action": "寻得避雨处",
                    "result": "夜宿山腰",
                },
            ],
            "ending_state": "夜宿山腰",
            "hook": "远处传来钟声",
            "entity_requirements": [
                {
                    "kind": "character",
                    "name": "林昭",
                    "importance": 7,
                    "inline_minor": False,
                    "notes": "主角",
                },
            ],
        }


class _StubWriterRuntime:
    """Record-and-replay writer runtime for the e2e test."""

    # The default body is long enough to clear the production
    # ``3800`` character hard gate. Tests that need a short body
    # (to exercise the deterministic length finding) pass
    # their own ``body`` argument.
    # Keep the body above the production length gate without creating one
    # punctuation-free sentence.  The latter makes deterministic fact
    # extraction rescan a 5k-character span for every known entity and turns
    # this synthetic fixture into an unbounded-looking regex workload.
    DEFAULT_BODY = "天色已晚，" + ("林昭提灯上山。" * 620)

    def __init__(self, body: str | None = None) -> None:
        self.body = body if body is not None else self.DEFAULT_BODY
        self.calls: list[Any] = []

    def complete(self, request: Any) -> Any:
        self.calls.append(request)

        class _Resp:
            def __init__(self, text: str) -> None:
                self.text = text
                self.raw: dict[str, Any] = {}

        return _Resp(self.body)


class _StubConsistencyRuntime:
    """Record-and-replay consistency runtime for the e2e test.

    Returns a canned contradiction payload the focused
    consistency agent understands. The test asserts the
    orchestrator actually invoked this runtime and surfaced the
    blocking finding on the bundle (the previous round
    hard-coded ``pass=True`` and the body was passing review
    silently).
    """

    def __init__(self) -> None:
        self.calls: list[Any] = []

    def complete(self, request: Any) -> dict[str, Any]:
        self.calls.append(request)
        payload = {
            "issues": [
                {
                    "code": "canon_violation",
                    "message": "铜牌不该出现在山腰草棚。",
                    "source": "consistency",
                    "blocking": True,
                }
            ]
        }
        if "## 拟提交变更\n" in request.prompt:
            proposals = json.loads(request.prompt.split("## 拟提交变更\n", 1)[1])
            payload.update(review_id=request.metadata["review_id"], decisions=[
                {"change_id": item["change_id"], "verdict": "supported", "reason_code": "actual_event"}
                for item in proposals])
        return payload


class _EmptyConsistencyRuntime:
    def complete(self, request: Any) -> list[Any]:
        return []


def _hook_artifact() -> DirectorArtifact:
    return DirectorArtifact(
        chapter_number=1,
        chapter_goal="拿到通行令",
        opening_state="林昭在妖林门口",
        scene_beats=[
            SceneBeat(
                order=1,
                location="妖林",
                action="林昭逼退守门人",
                result="守门人交出通行令",
            ),
            SceneBeat(
                order=2,
                location="妖林门口",
                action="林昭查看通行令",
                result="通行令背面浮出血字",
            ),
        ],
        ending_state="林昭拿到通行令",
        hook="通行令背面浮出血字",
        outline_contract=OutlineExecutionContract(
            chapter_number=1,
            planned_hook="通行令背面浮出血字",
        ),
    )


def test_run_writer_hard_fails_when_planned_hook_does_not_land(
    tmp_path: Path,
) -> None:
    _seed_legacy_project(tmp_path, with_outline=False)
    result = run_writer(
        project_root=tmp_path,
        chapter_number=1,
        director_artifact=_hook_artifact(),
        runtime=_StubWriterRuntime(body="林昭提灯上山，" * 900),
        consistency_runtime=_EmptyConsistencyRuntime(),
    )

    hook_findings = [
        finding
        for finding in result.consistency_findings
        if finding["code"] == "chapter.hook_not_landed"
    ]
    assert hook_findings
    assert hook_findings[0]["blocking"] is True


def test_run_writer_accepts_planned_hook_when_it_lands_in_final_quarter(
    tmp_path: Path,
) -> None:
    _seed_legacy_project(tmp_path, with_outline=False)
    body = "林昭提灯上山，" * 900 + "通行令背面浮出血字。"
    result = run_writer(
        project_root=tmp_path,
        chapter_number=1,
        director_artifact=_hook_artifact(),
        runtime=_StubWriterRuntime(body=body),
        consistency_runtime=_EmptyConsistencyRuntime(),
    )

    assert not any(
        finding["code"] == "chapter.hook_not_landed"
        for finding in result.consistency_findings
    )


@pytest.mark.parametrize(("platform_id", "platform_name", "focus"), [
    ("fanqie", "番茄小说", "开场先写主角遇到的麻烦和紧接着做的动作"),
    ("qidian", "起点中文网", "写出主角怎样验证、从哪一步发现限制"),
    ("jjwxc", "晋江文学城", "一句没说完的话、一次收回的手或主动交出的东西"),
    ("qimao", "七猫中文网", "那个人实际拿回了什么、接下来能做什么"),
])
def test_writer_reads_the_platform_saved_at_creation(tmp_path, platform_id, platform_name, focus):
    created = create_file_project(tmp_path, FileProjectCreateSpec(
        mode="blank", title="雨夜上山", novel_type_id="xianxia", publication_platform_id=platform_id,
        reader_channel_id="female",
    ))
    writer = _StubWriterRuntime(body="林昭提灯上山，" * 440 + "通行令背面浮出血字。")
    run_writer(
        project_root=created.root,
        chapter_number=1,
        director_artifact=_hook_artifact(),
        runtime=writer,
        consistency_runtime=_EmptyConsistencyRuntime(),
    )
    assert len(writer.calls) == 1
    assert f"目标发表平台：{platform_name}" in writer.calls[0].prompt
    assert "读者频道：女频" in writer.calls[0].prompt
    assert "开篇本章任务：" in writer.calls[0].prompt
    assert focus in writer.calls[0].prompt
    assert "通行令背面浮出血字" in writer.calls[0].prompt
    assert "林岚" not in writer.calls[0].prompt


def test_director_context_falls_back_to_legacy_when_story_system_is_partial(
    tmp_path: Path,
):
    """Runtime artifacts must not masquerade as a completed migration.

    Real legacy projects already have ``.story-system`` because candidate,
    workflow, and director records are written there.  Until canonical
    ``outline.json`` and ``volume.json`` exist, the director must still read
    the established ``.webnovel`` outline and character state.
    """
    _seed_legacy_project(tmp_path, with_outline=True)
    (tmp_path / ".story-system" / "workflow").mkdir(parents=True)
    state_path = tmp_path / ".webnovel" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["chapter_summaries"] = [
        {
            "chapter_number": 1,
            "summary": "主角进入游戏。",
            "facts": ["主角仍是一级。"],
        }
    ]
    _write_json(state_path, state)

    context = _ensure_director_context(project_root=tmp_path, chapter_number=2)

    assert context.book_outline_summary == "概述"
    assert context.nearby_outline[0]["number"] == 1
    assert context.character_cards[0]["role"] == "protagonist"
    assert context.continuity_ledger == [
        {"subject": "", "field": "fact", "value": "主角仍是一级。"}
    ]


def test_legacy_outline_prohibitions_reach_director_contract_and_writer(tmp_path: Path) -> None:
    _seed_legacy_project(tmp_path, with_outline=True)
    outline_path = tmp_path / ".webnovel" / "outline.json"
    outline = json.loads(outline_path.read_text(encoding="utf-8"))
    outline["chapters"][0].update(
        {
            "core_conflict": "暴雨封山",
            "gain": "拿到通行证",
            "cost": "暴露身份",
            "state_delta": "主角已持证",
            "hook": "通行证背面有血字",
            "chapter_sop": {"opening_carry": "接住上章雨夜"},
            "payoff_contract": {"required": "拿到通行证"},
            "must_not_write": ["不得提前揭开幕后人"],
        }
    )
    _write_json(outline_path, outline)
    (tmp_path / ".story-system" / "workflow").mkdir(parents=True)

    context = _ensure_director_context(project_root=tmp_path, chapter_number=1)
    runtime = _StubDirectorRuntime()
    artifact = DirectorAgent(runtime=runtime, project_root=tmp_path).plan(context)

    assert artifact.outline_contract is not None
    assert artifact.outline_contract.must_not_write == ["不得提前揭开幕后人"]
    assert artifact.outline_contract.core_conflict == "暴雨封山"
    assert artifact.outline_contract.gain == "拿到通行证"
    assert artifact.outline_contract.cost == "暴露身份"
    assert artifact.outline_contract.state_delta == "主角已持证"
    assert artifact.outline_contract.opening_carry == "接住上章雨夜"
    assert artifact.outline_contract.payoff_contract == {"required": "拿到通行证"}
    assert artifact.hook == "通行证背面有血字"
    assert "禁止提前写：不得提前揭开幕后人" in runtime.calls[0].prompt
    writer_view = _render_director_artifact(
        WriterRequest(chapter_number=1, director_artifact=artifact)
    )
    assert "禁止提前写：不得提前揭开幕后人" in writer_view


def test_writer_context_falls_back_to_legacy_when_story_system_is_partial(
    tmp_path: Path,
):
    _seed_legacy_project(tmp_path, with_outline=True)
    (tmp_path / ".story-system" / "workflow").mkdir(parents=True)
    state_path = tmp_path / ".webnovel" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["world_facts"] = ["鍔涢噺浣撶郴浜嬪疄"]
    state["progression_ledger"] = {
        "continuity_ledger": [
            {"subject": "主角", "field": "level", "value": 1}
        ]
    }
    _write_json(state_path, state)
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_goal="涓婂北",
        opening_state="",
        scene_beats=[],
        ending_state="",
        hook="",
        entity_requirements=[],
    )

    context = _ensure_writer_context(
        project_root=tmp_path,
        chapter_number=1,
        director_artifact=artifact,
    )

    assert context.character_cards[0]["role"] == "protagonist"
    assert context.world_rules == ["鍔涢噺浣撶郴浜嬪疄"]
    assert context.continuity_facts == [
        {"subject": "主角", "field": "level", "value": 1}
    ]


def test_legacy_writer_context_does_not_project_opening_or_outline_title_strategy(
    tmp_path: Path,
) -> None:
    _seed_legacy_project(tmp_path, with_outline=True)
    project_path = tmp_path / ".webnovel" / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project["title"] = "诸天薪火"
    project["enabled_skill_ids"] = ["dialogue-natural"]
    _write_json(project_path, project)

    outline_path = tmp_path / ".webnovel" / "outline.json"
    outline = json.loads(outline_path.read_text(encoding="utf-8"))
    outline["prompt_context"] = {
        "chapter_title_strategy": "章节标题必须对应本章事件",
        "example": "满级魔龙",
    }
    _write_json(outline_path, outline)
    _write_json(
        tmp_path / ".webnovel" / "opening_directions.json",
        {
            "title_strategy": {
                "purpose": "book_title_candidates",
                "guidance": "围绕核心卖点/能力生成三个候选",
            }
        },
    )
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_title="余烬照夜",
        chapter_goal="顾临救出守夜人",
        opening_state="钟楼起火",
        scene_beats=[],
        ending_state="两人脱险",
    )

    context = _ensure_writer_context(
        project_root=tmp_path,
        chapter_number=1,
        director_artifact=artifact,
    )

    assert context.project_title == "诸天薪火"
    assert context.director_artifact.chapter_title == "余烬照夜"
    assert context.craft_modules == [{"id": "dialogue-natural", "enabled": True}]
    projected = json.dumps(
        {"world_rules": context.world_rules, "craft_modules": context.craft_modules},
        ensure_ascii=False,
    )
    for planning_only_text in (
        "核心卖点/能力",
        "章节标题必须对应",
        "满级魔龙",
        "chapter_title_strategy",
        "book_title_candidates",
        "三个候选",
    ):
        assert planning_only_text not in projected


def test_canonical_writer_context_reads_only_writer_owned_rules_and_modules(
    tmp_path: Path,
) -> None:
    system_root = tmp_path / ".story-system"
    _write_json(
        system_root / "project.json",
        {
            "title": "诸天薪火",
            "opening_directions": {
                "title_strategy": {
                    "purpose": "book_title_candidates",
                    "guidance": "围绕核心卖点/能力生成三个候选",
                }
            },
        },
    )
    _write_json(
        system_root / "outline.json",
        {
            "prompt_context": {
                "chapter_title_strategy": "章节标题必须对应本章事件",
                "example": "满级魔龙",
            }
        },
    )
    _write_json(
        system_root / "world-rules.json",
        {"global": ["钟楼的铜门只能从内部开启。"]},
    )
    _write_json(
        system_root / "craft-modules" / "dialogue-natural.json",
        {
            "id": "dialogue-natural",
            "content": "对话先回应再表态。",
            "enabled_by_default": True,
            "stages": ["writer"],
        },
    )
    artifact = DirectorArtifact(
        chapter_number=12,
        chapter_title="余烬照夜",
        chapter_goal="顾临救出守夜人",
        opening_state="钟楼起火",
        scene_beats=[],
        ending_state="两人脱险",
    )

    context = _ensure_writer_context(
        project_root=tmp_path,
        chapter_number=12,
        director_artifact=artifact,
    )

    assert context.project_title == "诸天薪火"
    assert context.director_artifact.chapter_title == "余烬照夜"
    assert context.world_rules == ["钟楼的铜门只能从内部开启。"]
    assert [module["id"] for module in context.craft_modules] == ["dialogue-natural"]
    projected = json.dumps(
        {"world_rules": context.world_rules, "craft_modules": context.craft_modules},
        ensure_ascii=False,
    )
    for planning_only_text in (
        "核心卖点/能力",
        "章节标题必须对应",
        "满级魔龙",
        "chapter_title_strategy",
        "book_title_candidates",
        "三个候选",
    ):
        assert planning_only_text not in projected


# --- Tests -------------------------------------------------------------------


def test_double_character_failure_records_empty_source_and_director_continues(tmp_path: Path):
    _seed_legacy_project(tmp_path, with_outline=False)

    class BrokenRule:
        def propose_all(self, story):
            raise RuntimeError("rule unavailable")

    class BrokenCharacter:
        rule_provider = BrokenRule()

        def propose_all(self, story):
            raise RuntimeError("llm unavailable")

    class EmptyFacts:
        def extract(self, context):
            return ContinuityDelta(chapter_number=context.chapter_number)

    director = _StubDirectorRuntime()
    writer = _StubWriterRuntime()
    store = WorkflowArtifactStore(tmp_path)
    bundle = run_modular_pipeline(
        project_root=tmp_path,
        chapter_number=1,
        story=StoryState(
            story_id="test-double-failure", outline="上山", genre="玄幻", style="自然",
            characters=[CharacterState(name="林昭", role="protagonist")],
        ),
        character_agent=BrokenCharacter(),
        director_runtime=director,
        writer_runtime=writer,
        fact_extractor=EmptyFacts(),
        consistency_runtime=_EmptyConsistencyRuntime(),
        workflow_store=store,
        job_id="character-double-failure",
    )
    assert len(director.calls) == 1
    assert len(writer.calls) == 1
    assert bundle.director_artifact.chapter_number == 1
    record = store.read_stage("character-double-failure", "character-intent")
    assert record is not None
    assert record.result_source == "empty"
    assert "proposals=0" in record.output_summary


def test_consistency_preflight_block_stops_before_candidate_artifacts(
    tmp_path: Path,
) -> None:
    _seed_legacy_project(tmp_path, with_outline=False)

    class BlockedConsistencyRuntime:
        def complete(self, request: Any) -> Any:
            class Response:
                ok = False
                error = "model_preflight_blocked"
                preflight_report = {
                    "schema_version": "model-preflight/v1",
                    "status": "BLOCKED",
                    "reason": "required_capability_unsupported",
                    "repair_actions": [
                        "选择明确支持所需能力的模型，然后重新检查。"
                    ],
                }

            return Response()

    class CountExtract:
        calls = 0

        def extract(self, context: Any) -> ContinuityDelta:
            self.calls += 1
            return ContinuityDelta(chapter_number=context.chapter_number)

    extractor = CountExtract()
    workflow_store = WorkflowArtifactStore(tmp_path)
    with pytest.raises(ModelPreflightBlockedError) as blocked:
        run_modular_pipeline(
            project_root=tmp_path,
            chapter_number=1,
            director_runtime=_StubDirectorRuntime(),
            writer_runtime=_StubWriterRuntime(),
            fact_extractor=extractor,
            consistency_runtime=BlockedConsistencyRuntime(),
            workflow_store=workflow_store,
            job_id="preflight-blocked-consistency",
        )

    assert blocked.value.report["reason"] == "required_capability_unsupported"
    # Review now consumes the extracted delta; preflight rejection still
    # prevents candidate writes and completed Writer/FactExtractor artifacts.
    assert extractor.calls == 1
    assert workflow_store.read_stage("preflight-blocked-consistency", "writer") is None
    assert workflow_store.read_stage("preflight-blocked-consistency", "fact-extractor") is None
    assert not (tmp_path / ".story-system" / "candidates").exists()


def test_character_preflight_block_stops_pipeline_and_corrected_config_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from packages.story_core.character_agent import (
        CharacterAgent,
        OpenAICharacterProposalProvider,
    )
    from packages.story_core.model_gateway import (
        ModelCapabilityResolver,
        ModelCapabilityStore,
        RuntimeModelGateway,
    )
    from packages.story_core.runtime_config import StageRuntimeSettings

    _seed_legacy_project(tmp_path, with_outline=False)
    accepted_candidate = tmp_path / ".story-system" / "candidates" / "accepted.json"
    accepted_candidate.parent.mkdir(parents=True, exist_ok=True)
    accepted_bytes = b'{"accepted":true}'
    accepted_candidate.write_bytes(accepted_bytes)

    story = StoryState(
        story_id="character-preflight-retry",
        outline="林昭上山寻找避雨处。",
        genre="玄幻",
        style="克制自然",
        current_chapter=0,
        outline_context={"chapter": {"chapter_number": 1, "cast": ["林昭"]}},
        characters=[CharacterState(name="林昭", role="protagonist")],
    )
    settings = StageRuntimeSettings(
        provider_id="openai",
        protocol="openai_compatible",
        model="character-model",
        api_key="test-secret",
        base_url="https://api.example/v1",
        temperature=0,
        user_declared_capabilities={
            "capabilities": {"json_mode": "unsupported"},
            "limits": {
                "input_token_limit": 32_000,
                "context_window": 36_000,
                "max_output_tokens": 4_000,
            },
        },
    )
    provider_calls: list[dict[str, Any]] = []

    def transport(**call: Any) -> dict[str, Any]:
        provider_calls.append(call)
        return {
            "choices": [
                {
                    "message": {
                        "content": (
                            '{"proposals":[{"name":"林昭","goal":"找到避雨处",'
                            '"emotion":"警惕","action":"沿山道观察", "priority":4}]}'
                        )
                    }
                }
            ],
            "model": "character-model",
        }

    gateway = RuntimeModelGateway(
        runtime_resolver=lambda _stage: settings,
        capability_resolver=ModelCapabilityResolver(
            store=ModelCapabilityStore(tmp_path / "capabilities.json")
        ),
        transport=transport,
    )
    monkeypatch.setattr(
        "packages.story_core.agents._runtime_common._resolve_stage_settings",
        lambda _stage: settings,
    )

    class RuleSpy:
        calls = 0

        def propose_all(self, _story: StoryState) -> list[Any]:
            self.calls += 1
            return []

    class CountingFacts:
        calls = 0

        def extract(self, context: Any) -> ContinuityDelta:
            self.calls += 1
            return ContinuityDelta(chapter_number=context.chapter_number)

    rules = RuleSpy()
    director = _StubDirectorRuntime()
    writer = _StubWriterRuntime()
    facts = CountingFacts()
    workflow_store = WorkflowArtifactStore(tmp_path)
    character_agent = CharacterAgent(
        llm_provider=OpenAICharacterProposalProvider(model_gateway=gateway),
        rule_provider=rules,  # type: ignore[arg-type]
    )

    with pytest.raises(ModelPreflightBlockedError) as blocked:
        run_modular_pipeline(
            project_root=tmp_path,
            chapter_number=1,
            story=story,
            character_agent=character_agent,
            director_runtime=director,
            writer_runtime=writer,
            fact_extractor=facts,
            consistency_runtime=_EmptyConsistencyRuntime(),
            workflow_store=workflow_store,
            job_id="character-preflight-blocked",
        )

    assert blocked.value.report["reason"] == "required_capability_unsupported"
    assert provider_calls == []
    assert rules.calls == 0
    assert director.calls == []
    assert writer.calls == []
    assert facts.calls == 0
    assert workflow_store.read_stage("character-preflight-blocked", "character-intent") is None
    assert workflow_store.read_stage("character-preflight-blocked", "director") is None
    assert workflow_store.read_stage("character-preflight-blocked", "writer") is None
    assert workflow_store.read_stage("character-preflight-blocked", "fact-extractor") is None
    assert accepted_candidate.read_bytes() == accepted_bytes
    assert list(accepted_candidate.parent.iterdir()) == [accepted_candidate]

    settings.user_declared_capabilities["capabilities"]["json_mode"] = "supported"
    bundle = run_modular_pipeline(
        project_root=tmp_path,
        chapter_number=1,
        story=story,
        character_agent=character_agent,
        director_runtime=director,
        writer_runtime=writer,
        fact_extractor=facts,
        consistency_runtime=_EmptyConsistencyRuntime(),
        workflow_store=workflow_store,
        job_id="character-preflight-retried",
    )

    assert len(provider_calls) == 1
    assert rules.calls == 0
    assert len(director.calls) == 1
    assert len(writer.calls) == 1
    assert facts.calls == 1
    assert "人物当前意图" in director.calls[0].prompt
    assert "找到避雨处" in director.calls[0].prompt
    assert accepted_candidate.read_bytes() == accepted_bytes


def test_character_preflight_block_does_not_disable_explicit_rule_mode():
    from packages.story_core.character_agent import CharacterAgent
    from packages.story_core.models import CharacterProposal

    story = StoryState(
        story_id="explicit-character-rule-mode",
        outline="上山。",
        genre="玄幻",
        style="自然",
        characters=[CharacterState(name="林昭", role="protagonist")],
    )
    story.agent_settings.mode = "Rule-based"  # type: ignore[assignment]

    class NeverCallLLM:
        def propose_all(self, _story: StoryState) -> list[Any]:
            raise AssertionError("explicit rule mode must not call the model provider")

    class Rules:
        def propose_all(self, _story: StoryState) -> list[Any]:
            return [CharacterProposal(name="林昭", goal="观察山路")]

    agent = CharacterAgent(llm_provider=NeverCallLLM(), rule_provider=Rules())  # type: ignore[arg-type]

    proposals = agent.propose_all(story)

    assert [proposal.name for proposal in proposals] == ["林昭"]
    assert agent.last_result_source == "rule_fallback"


def test_orchestrator_wires_director_writer_and_fact_extractor(tmp_path: Path):
    """The orchestrator's modular entry point calls all three new agents.

    Asserts:

    * the director runtime is hit exactly once and its response
      is parsed into a :class:`DirectorArtifact`;
    * the writer runtime is hit exactly once and its body lands
      on the bundle;
    * the canon preflight runs (the :class:`CanonService` is asked
      to honour the director's entity requirements);
    * the :class:`FactExtractor` produces a
      :class:`ContinuityDelta` for the body.
    """
    project_root = tmp_path
    # ``with_outline=False`` disables the director's outline-only
    # shortcut so the director runtime is the only path the
    # artifact can come from. The test would otherwise observe
    # zero director calls even though the director agent itself
    # ran.
    _seed_legacy_project(project_root, with_outline=False)
    state_path = project_root / ".webnovel" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["current_chapter"] = 0
    state["progression_ledger"] = {
        "continuity_ledger": [
            {"subject": "林昭", "field": "location", "value": "山脚"}
        ]
    }
    _write_json(state_path, state)

    director_runtime = _StubDirectorRuntime()
    valid_body = "林昭提灯上山，夜宿山腰。" * 400
    writer_runtime = _StubWriterRuntime(body=valid_body)

    # The new pipeline accepts an optional canon registry so the
    # workbench (and the e2e test) can inspect preflight side
    # effects without writing to a real on-disk registry.
    canon_registry = CanonRegistry()

    class _CapturingFactExtractor:
        def __init__(self) -> None:
            self.contexts = []

        def extract(self, context):
            self.contexts.append(context)
            return ContinuityDelta(chapter_number=context.chapter_number)

    fact_extractor = _CapturingFactExtractor()

    orchestrator = StoryOrchestrator(use_modular_agents=True)
    progress_events: list[Any] = []
    with generation_progress(progress_events.append):
        bundle = orchestrator.generate_next_chapter_via_modular_pipeline(
            project_root=project_root,
            chapter_number=1,
            director_runtime=director_runtime,
            writer_runtime=writer_runtime,
            consistency_runtime=_EmptyConsistencyRuntime(),
            fact_extractor=fact_extractor,
            canon_registry=canon_registry,
        )

    # The director runtime ran exactly once and the artifact
    # carries the chapter goal we returned.
    assert len(director_runtime.calls) == 1
    assert isinstance(bundle, ModularChapterBundle)
    assert bundle.director_artifact.chapter_number == 1
    assert bundle.director_artifact.chapter_goal == "上山"
    # The artifact's entity requirements came through the parser.
    assert any(
        req.name == "林昭" for req in bundle.director_artifact.entity_requirements
    )

    # The writer runtime ran exactly once and the body matches.
    assert len(writer_runtime.calls) == 1
    assert bundle.body == valid_body

    # The canon preflight ran with the director's requirements.
    # Missing requirements become transient cards visible to the
    # writer, but the registry remains unchanged until confirmation.
    preflight = bundle.canon_preflight or {}
    assert preflight.get("requested", 0) >= 1
    assert preflight.get("prepared", 0) >= 1
    assert preflight.get("missing", 0) == 0
    assert canon_registry.list_all() == []
    assert "character" in writer_runtime.calls[0].prompt

    # The fact extractor produced a delta scoped to the chapter.
    assert bundle.continuity_delta is not None
    assert bundle.continuity_delta.chapter_number == 1
    assert len(fact_extractor.contexts) == 1
    fact_context = fact_extractor.contexts[0]
    assert fact_context.director_artifact is bundle.director_artifact
    assert any(f["subject"] == "林昭" and f["field"] == "location" and f["value"] == "山脚"
               for f in fact_context.continuity_facts)
    assert any(
        card.get("kind") == "character" and card.get("name") == "林昭"
        for card in fact_context.candidate_entities
    )

    # Per-stage trace ids are surfaced for the workbench.
    assert bundle.director_trace_id.startswith("director:")
    assert bundle.writer_trace_id.startswith("writer:")
    assert bundle.fact_extractor_trace_id.startswith("fact-extractor:")
    progress_stages = {
        event.get("stage")
        for event in progress_events
        if isinstance(event, dict)
    }
    assert {"director", "writer", "fact_extractor"} <= progress_stages


def test_modular_pipeline_threads_explicit_skill_module_ids_to_writer(tmp_path: Path):
    _seed_legacy_project(tmp_path, with_outline=False)
    project_path = tmp_path / ".webnovel" / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project.update(
        {
            "genre": "xuanhuan",
            "enabled_skill_ids": ["commercial-shuangwen"],
            "enabled_skill_module_ids": [
                "commercial-shuangwen::plot-engine",
                "commercial-shuangwen::chapter-sop",
                "commercial-shuangwen::writer-execution",
                "commercial-shuangwen::review-checklist",
                "commercial-shuangwen::genre-examples",
            ],
        }
    )
    _write_json(project_path, project)
    writer_runtime = _StubWriterRuntime()

    StoryOrchestrator(use_modular_agents=True).generate_next_chapter_via_modular_pipeline(
        project_root=tmp_path,
        chapter_number=1,
        director_runtime=_StubDirectorRuntime(),
        writer_runtime=writer_runtime,
        consistency_runtime=_EmptyConsistencyRuntime(),
    )

    writer_call = writer_runtime.calls[0]
    assert writer_call.metadata["loaded_skill_module_ids"] == [
        "commercial-shuangwen::genre-examples",
        "commercial-shuangwen::writer-execution",
    ]
    assert "写清施压者为什么误判" in writer_call.prompt
    assert "周执事押上长老担保" in writer_call.prompt
    assert "plot-engine" not in writer_call.prompt
    assert "review-checklist" not in writer_call.prompt


@pytest.mark.parametrize(
    ("module_selection", "expected_ids"),
    [
        (
            None,
            [
                "commercial-shuangwen::genre-examples",
                "commercial-shuangwen::writer-execution",
            ],
        ),
        ([], []),
    ],
)
def test_modular_pipeline_preserves_absent_vs_explicit_empty_module_selection(
    tmp_path: Path,
    module_selection,
    expected_ids,
) -> None:
    _seed_legacy_project(tmp_path, with_outline=False)
    project_path = tmp_path / ".webnovel" / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project.update(
        {
            "genre": "xuanhuan",
            "enabled_skill_ids": ["commercial-shuangwen"],
        }
    )
    if module_selection is None:
        project.pop("enabled_skill_module_ids", None)
    else:
        project["enabled_skill_module_ids"] = module_selection
    _write_json(project_path, project)
    writer_runtime = _StubWriterRuntime()

    StoryOrchestrator(use_modular_agents=True).generate_next_chapter_via_modular_pipeline(
        project_root=tmp_path,
        chapter_number=1,
        director_runtime=_StubDirectorRuntime(),
        writer_runtime=writer_runtime,
        consistency_runtime=_EmptyConsistencyRuntime(),
    )

    assert writer_runtime.calls[0].metadata["loaded_skill_module_ids"] == expected_ids


def test_orchestrator_modular_path_works_without_legacy_project(tmp_path: Path):
    """The modular pipeline still runs on an empty project.

    The pipeline falls back to an empty canonical view when no
    ``.webnovel/`` data exists. The director runtime is then
    responsible for the entire plan; the writer and fact
    extractor still run and produce a coherent bundle.
    """
    director_runtime = _StubDirectorRuntime()
    writer_runtime = _StubWriterRuntime()

    orchestrator = StoryOrchestrator(use_modular_agents=True)
    bundle = orchestrator.generate_next_chapter_via_modular_pipeline(
        project_root=tmp_path,
        chapter_number=2,
        director_runtime=director_runtime,
        writer_runtime=writer_runtime,
        consistency_runtime=_EmptyConsistencyRuntime(),
    )

    assert isinstance(bundle, ModularChapterBundle)
    assert bundle.chapter_number == 2
    assert bundle.director_artifact.chapter_number == 2
    assert bundle.body == writer_runtime.body
    assert bundle.continuity_delta is not None
    assert bundle.continuity_delta.chapter_number == 2


def test_orchestrator_legacy_path_unchanged_when_flag_off():
    """The legacy constructor still defaults to ``use_modular_agents=False``."""
    orchestrator = StoryOrchestrator()
    assert orchestrator.use_modular_agents is False


def test_orchestrator_writes_per_stage_artifacts_to_workflow_store(tmp_path: Path):
    """The orchestrator records every stage in the workflow store.

    The user feedback after Task 13 flagged that the
    :class:`WorkflowArtifactStore` was implemented and unit-tested
    but never actually called by the generation flow. This test
    drives the orchestrator's modular entry point with a real
    project and asserts all three stage artifacts land on disk
    under ``.story-system/workflow/{job_id}/``.

    The workbench reads these files on page refresh to show the
    operator what each agent saw and produced without re-running
    the pipeline.
    """
    project_root = tmp_path
    _seed_legacy_project(project_root, with_outline=False)

    director_runtime = _StubDirectorRuntime()
    writer_runtime = _StubWriterRuntime(body="林昭提灯上山，夜宿山腰。")

    orchestrator = StoryOrchestrator(use_modular_agents=True)
    job_id = "test-job-chapter-1"
    bundle = orchestrator.generate_next_chapter_via_modular_pipeline(
        project_root=project_root,
        chapter_number=1,
        director_runtime=director_runtime,
        writer_runtime=writer_runtime,
        consistency_runtime=_EmptyConsistencyRuntime(),
        job_id=job_id,
    )

    assert isinstance(bundle, ModularChapterBundle)

    # All three stage artifacts must be on disk under the job
    # directory the orchestrator picks.
    workflow_dir = project_root / ".story-system" / "workflow" / job_id
    assert workflow_dir.is_dir(), workflow_dir
    stage_files = sorted(path.name for path in workflow_dir.glob("*.json"))
    assert stage_files == ["director.json", "fact-extractor.json", "writer.json"]

    # The director record carries the artifact path so the
    # workbench can link to it.
    director_record = json.loads(
        (workflow_dir / "director.json").read_text(encoding="utf-8")
    )
    assert director_record["stage_id"] == "director"
    assert director_record["agent_id"] == "DirectorAgent"
    assert director_record["status"] == "done"
    # ``artifact_path`` uses native separators on Windows; the
    # workbench normalises to posix so we just check the tail.
    assert director_record["artifact_path"].replace("\\", "/").endswith(
        "director/0001.json"
    )
    assert director_record["output_summary"].startswith("chapter_goal='上山'")

    # The writer record carries the body sha256 so the
    # workbench can prove the prose is what the model produced.
    writer_record = json.loads(
        (workflow_dir / "writer.json").read_text(encoding="utf-8")
    )
    assert writer_record["stage_id"] == "writer"
    assert writer_record["agent_id"] == "WriterAgent"
    assert writer_record["artifact_sha256"] != ""
    assert writer_record["output_summary"].startswith("body_chars=")

    # The fact-extractor record is small but always lands.
    extractor_record = json.loads(
        (workflow_dir / "fact-extractor.json").read_text(encoding="utf-8")
    )
    assert extractor_record["stage_id"] == "fact-extractor"
    assert extractor_record["agent_id"] == "FactExtractor"
    assert extractor_record["status"] == "done"


def test_orchestrator_runs_focused_consistency_review(tmp_path: Path):
    """An unverified historical model finding stays visible but advisory."""
    project_root = tmp_path
    _seed_legacy_project(project_root, with_outline=False)

    director_runtime = _StubDirectorRuntime()
    # The default body is long enough to clear the 3800-character
    # hard gate so this test only sees the consistency model
    # finding.
    writer_runtime = _StubWriterRuntime()
    consistency_runtime = _StubConsistencyRuntime()

    orchestrator = StoryOrchestrator(use_modular_agents=True)
    bundle = orchestrator.generate_next_chapter_via_modular_pipeline(
        project_root=project_root,
        chapter_number=1,
        director_runtime=director_runtime,
        writer_runtime=writer_runtime,
        consistency_runtime=consistency_runtime,
    )

    # The consistency runtime was hit exactly once after extraction.
    # This project has already advanced but has no bounded chapter-0 state,
    # so the model cannot manufacture a blocking Canon finding.
    assert len(consistency_runtime.calls) == 1
    assert isinstance(bundle, ModularChapterBundle)
    assert len(bundle.consistency_findings) == 1
    finding = bundle.consistency_findings[0]
    assert finding["code"] == "canon_violation"
    assert finding["blocking"] is False

    # The bundle's writing_review reflects the advisory disposition instead of
    # turning an unavailable historical base into a hard failure.
    legacy_bundle = orchestrator._generate_next_chapter_bundle_via_modular_agents(
        _make_stub_story_state(current_chapter=0),
        project_root=project_root,
        director_runtime=director_runtime,
        writer_runtime=writer_runtime,
        consistency_runtime=consistency_runtime,
    )
    writing_review = legacy_bundle.quality_report["writing_review"]
    assert writing_review["pass"] is True
    assert "canon_violation" not in writing_review["issues"]


def test_run_writer_treats_unlanded_planned_hook_as_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_legacy_project(tmp_path, with_outline=False)
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_goal="查账",
        opening_state="夜里",
        scene_beats=[
            SceneBeat(order=1, location="账房", action="查账", result="发现线索"),
            SceneBeat(order=2, location="账房", action="离开", result="被人盯上"),
        ],
        ending_state="被人盯上",
        hook="作弊名单最后一个名字是主角",
        outline_contract=OutlineExecutionContract(
            chapter_number=1,
            planned_hook="作弊名单最后一个名字是主角",
        ),
    )

    monkeypatch.setattr(
        "packages.story_core.agents.pipeline._default_consistency_runtime",
        lambda _project: None,
    )
    result = run_writer(
        project_root=tmp_path,
        chapter_number=1,
        director_artifact=artifact,
        canon_registry=CanonRegistry.empty(),
        runtime=_StubWriterRuntime(),
    )

    hook_findings = [
        finding
        for finding in result.consistency_findings
        if finding["code"] == "chapter.hook_not_landed"
    ]
    assert len(hook_findings) == 1
    assert hook_findings[0]["blocking"] is True


def test_run_writer_accepts_planned_hook_landed_in_body_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_legacy_project(tmp_path, with_outline=False)
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_goal="查账",
        opening_state="夜里",
        scene_beats=[
            SceneBeat(order=1, location="账房", action="查账", result="发现线索"),
            SceneBeat(order=2, location="账房", action="离开", result="被人盯上"),
        ],
        ending_state="被人盯上",
        hook="作弊名单最后一个名字是主角",
        outline_contract=OutlineExecutionContract(
            chapter_number=1,
            planned_hook="作弊名单最后一个名字是主角",
        ),
    )

    monkeypatch.setattr(
        "packages.story_core.agents.pipeline._default_consistency_runtime",
        lambda _project: None,
    )
    body = "前文推进。" * 80 + "账册翻到最后一页，作弊名单最后一个名字是主角。"
    result = run_writer(
        project_root=tmp_path,
        chapter_number=1,
        director_artifact=artifact,
        canon_registry=CanonRegistry.empty(),
        runtime=_StubWriterRuntime(body=body),
    )

    assert not any(
        finding["code"] == "chapter.hook_not_landed"
        for finding in result.consistency_findings
    )


def test_run_writer_checks_contract_hook_even_when_artifact_hook_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_legacy_project(tmp_path, with_outline=False)
    artifact = DirectorArtifact(
        chapter_number=1,
        chapter_goal="查账",
        opening_state="夜里",
        scene_beats=[
            SceneBeat(order=1, location="账房", action="查账", result="发现线索"),
            SceneBeat(order=2, location="账房", action="离开", result="被人盯上"),
        ],
        ending_state="被人盯上",
        hook="旧的 artifact 钩子",
        outline_contract=OutlineExecutionContract(
            chapter_number=1,
            planned_hook="真正的幕后名单曝光",
        ),
    )

    monkeypatch.setattr(
        "packages.story_core.agents.pipeline._default_consistency_runtime",
        lambda _project: None,
    )
    body = "过渡段落。" * 900 + "旧的 artifact 钩子已经落地。"
    result = run_writer(
        project_root=tmp_path,
        chapter_number=1,
        director_artifact=artifact,
        canon_registry=CanonRegistry.empty(),
        runtime=_StubWriterRuntime(body=body),
    )

    hook_findings = [
        finding
        for finding in result.consistency_findings
        if finding["code"] == "chapter.hook_not_landed"
    ]
    assert len(hook_findings) == 1
    assert hook_findings[0]["blocking"] is True


def test_writer_consistency_uses_previous_chapter_canon_snapshot(tmp_path: Path):
    from packages.story_core.continuity.snapshot import ChapterSnapshot
    from packages.story_core.continuity.store import ContinuityStore

    project_root = tmp_path
    _seed_legacy_project(project_root, with_outline=False)

    ContinuityStore(project_root).write_snapshot(
        ChapterSnapshot(
            chapter_number=1,
            candidate_id="c1",
            operation="generate",
            confirmed_at="2026-09-19T00:00:00+00:00",
            body_sha256="sha-c1",
            body_chars=4000,
            state_after={
                "current_chapter": 1,
                "characters": [
                    {
                        "name": "林昭",
                        "role": "protagonist",
                        "current_state": {
                            "current": {"location": "山脚", "equipment": "旧木剑"}
                        },
                    }
                ],
                "world_facts": ["山门入夜后关闭"],
                "continuity_facts": [
                    {
                        "subject": "林昭",
                        "field": "装备",
                        "value": "旧木剑",
                        "chapter_number": 1,
                        "source_sentence": "林昭把旧木剑系回腰间。",
                    }
                ],
            },
        )
    )

    registry = CanonRegistry()
    registry.add_character(
        name="林昭",
        entity_id="char-lin",
        lifecycle="active",
        extensions={"location": "山脚"},
    )
    registry.add_character(
        name="苏婉",
        entity_id="char-su",
        lifecycle="active",
    )
    registry.add_relationship(
        subject_id="char-lin",
        predicate="trusts",
        object_id="char-su",
        polarity="added",
        chapter_number=1,
        source_sentence="林昭把旧木剑交给苏婉保管过。",
    )
    registry.add_timeline_marker(
        marker="第一夜",
        chapter_number=1,
        source_sentence="山门钟声响起。",
    )

    consistency_runtime = _StubConsistencyRuntime()
    bundle = StoryOrchestrator(
        use_modular_agents=True
    ).generate_next_chapter_via_modular_pipeline(
        project_root=project_root,
        chapter_number=2,
        director_runtime=_StubDirectorRuntime(),
        writer_runtime=_StubWriterRuntime(),
        consistency_runtime=consistency_runtime,
        canon_registry=registry,
    )

    assert len(consistency_runtime.calls) == 1
    prompt = consistency_runtime.calls[0].prompt
    assert "Canon 审稿快照（截至第 1 章）" in prompt
    assert "山门入夜后关闭" in prompt
    assert "旧木剑" in prompt
    assert "林昭把旧木剑交给苏婉保管过" in prompt
    assert "山门钟声响起" in prompt
    assert bundle.canon_review_snapshot["as_of_chapter"] == 1
    assert bundle.canon_review_snapshot["state_source"] == "continuity_snapshot"


def test_deterministic_prose_findings_report_dense_simile_stacking_as_advisory():
    body = "。".join(
        [
            "风仿佛一只手",
            "雷声如同重锤",
            "灰尘犹如潮水",
            "火光宛如星辰",
            "伤口就像裂缝",
            "黑云像是铁幕",
            "脚步仿佛鼓点",
            "冷意如同细针",
        ]
    )

    findings = _deterministic_prose_findings(body, [])

    assert any(
        finding.code == "style.simile_stacking" and not finding.blocking
        for finding in findings
    )


def test_deterministic_prose_findings_catch_protagonist_realm_drift():
    cards = [
        {
            "name": "陆沉舟",
            "role": "主角",
            "current_life_profile": {
                "resources_and_ability": "炼气一层，会基础吐纳。"
            },
        }
    ]
    body = "陆沉舟检查自身境界，发现自己依旧是炼气期三层。"

    findings = _deterministic_prose_findings(body, cards)

    assert any(
        finding.code == "canon.protagonist_realm_drift" and finding.blocking
        for finding in findings
    )


def test_deterministic_prose_findings_catch_partial_relief_becoming_full_recovery():
    findings = _deterministic_prose_findings(
        "那股力量散去以后，他右臂的经脉淤伤已经完全化解。",
        [],
        rewrite_guidance="异物只缓解一处经脉淤伤，不能直接治愈。",
    )

    assert any(
        finding.code == "canon.limited_effect_overstated" and finding.blocking
        for finding in findings
    )


def _make_stub_story_state(*, current_chapter: int) -> Any:
    """Build a minimal :class:`StoryState` the orchestrator accepts
    in the new ``_generate_next_chapter_bundle_via_modular_agents``
    path. The function only needs the field the orchestrator reads
    (current_chapter) so we can build a one-off via the model's
    validators.
    """
    from packages.story_core.models import (
        AgentRuntimeState,
        AgentSettings,
        StoryState,
    )

    return StoryState(
        story_id="s-test",
        title="测试",
        outline="",
        genre="",
        style="",
        current_chapter=current_chapter,
        characters=[],
        world_facts=[],
        agent_settings=AgentSettings(),
        agent_runtime=AgentRuntimeState(),
    )


def test_orchestrator_loads_canon_registry_from_project_root(tmp_path: Path):
    """The pipeline must see the on-disk canon registry.

    The user feedback after Round 4 flagged that the production
    flow was extracting facts against an empty canon, so
    long-running projects silently lost every entity the user
    had confirmed. This test seeds a registry file under
    ``.story-system/canon/registry.json`` and asserts the next
    chapter's pipeline sees it.
    """
    from packages.story_core.canon.registry import CanonRegistry
    from packages.story_core.orchestrator import _load_canon_registry_for_project_root

    project_root = tmp_path
    canon_dir = project_root / ".story-system" / "canon"
    canon_dir.mkdir(parents=True, exist_ok=True)
    seed_registry = CanonRegistry()
    seed_registry.add_character(name="林昭", aliases=["主角"])
    (canon_dir / "registry.json").write_text(
        json.dumps(
            {
                "schema_version": "canon-registry/v1",
                "by_id": {
                    entity.entity_id: {
                        "entity_id": entity.entity_id,
                        "kind": entity.kind,
                        "display_name": entity.display_name,
                        "aliases": list(entity.aliases),
                        "lifecycle": entity.lifecycle,
                        "extensions": dict(entity.extensions or {}),
                    }
                    for entity in seed_registry.list_all()
                },
                "relationships": [],
                "timeline": [],
                "foreshadowing": [],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    # The orchestrator's loader surfaces the seeded entity.
    loaded = _load_canon_registry_for_project_root(project_root)
    assert loaded.resolve("林昭", "character") is not None
    assert loaded.resolve("主角", "character") is not None

    # And a brand-new project (no registry file) returns an
    # empty registry, never raises.
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    empty = _load_canon_registry_for_project_root(fresh)
    assert empty.list_all("character") == []


def test_modular_orchestrator_carries_continuity_delta_onto_legacy_bundle(
    tmp_path: Path,
) -> None:
    """The legacy ``ChapterBundle`` produced by the modular
    orchestrator must carry the new pipeline's ``ContinuityDelta``
    so ``_save_candidate_from_bundle`` can skip the parallel
    re-extract against an empty canon.

    The user feedback after Round 5 flagged that the delta was
    silently dropped at the conversion boundary — the candidate
    then re-extracted against the same empty canon the modular
    pipeline just produced findings for, and the new agents'
    findings never made it into the snapshot or the
    confirmation transaction.
    """
    from packages.story_core.engine import ChapterBundle

    project_root = tmp_path
    _seed_legacy_project(project_root, with_outline=False)

    director_runtime = _StubDirectorRuntime()
    writer_runtime = _StubWriterRuntime(body="林昭提灯上山。")

    orchestrator = StoryOrchestrator(use_modular_agents=True)
    legacy_bundle = orchestrator._generate_next_chapter_bundle_via_modular_agents(
        _make_stub_story_state(current_chapter=0),
        project_root=project_root,
        director_runtime=director_runtime,
        writer_runtime=writer_runtime,
        consistency_runtime=_EmptyConsistencyRuntime(),
    )
    assert isinstance(legacy_bundle, ChapterBundle)
    # The new ``continuity_delta`` field is set; legacy code that
    # checks ``getattr(bundle, "continuity_delta", None)`` will
    # pick it up instead of re-extracting.
    assert legacy_bundle.continuity_delta is not None
    assert legacy_bundle.continuity_delta.chapter_number == 1
    # The fact-extractor's chapter number is also surfaced on the
    # quality_report so the workbench renders the new trace id.
    modular_meta = legacy_bundle.quality_report["modular_pipeline"]
    assert modular_meta["fact_extractor_chapter"] == 1
