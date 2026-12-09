import json
import os
import inspect
import threading
from types import SimpleNamespace

import pytest

from packages.story_core.model_gateway import ModelResponse
from pydantic import ValidationError

import packages.story_core.opening_directions as opening_directions_module
import packages.story_core.file_project_store as file_project_store_module
from packages.story_core.file_project_store import FileProjectStore
from packages.story_core.models import NovelProject, NovelProjectSummary
from packages.story_core.novel_type_catalog import novel_type_prompt_context, runtime_novel_type
from packages.story_core.novel_type_library import NovelTypeRecord
from packages.story_core.opening_directions import (
    LLMOpeningDirectionGenerator,
    OpeningBrief,
    OpeningDirection,
    OpeningDirectionSet,
)
from packages.story_core.project_outline import normalize_project_outline
from packages.story_core.runtime_config import StageRuntimeSettings
from packages.story_core.story_core_card import story_core_from_direction


def test_generator_constructor_does_not_accept_legacy_strategy_resolver():
    assert "strategy_resolver" not in inspect.signature(LLMOpeningDirectionGenerator).parameters


def test_opening_direction_generation_is_blocked_by_the_shared_model_preflight(tmp_path):
    from packages.story_core.model_gateway import (
        ModelCapabilityResolver,
        ModelCapabilityStore,
        RuntimeModelGateway,
    )

    settings = StageRuntimeSettings(
        provider_id="openai",
        protocol="openai_compatible",
        model="opening-model",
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
    resolved_stages = []
    provider_calls = []
    gateway = RuntimeModelGateway(
        runtime_resolver=lambda stage: resolved_stages.append(stage) or settings,
        capability_resolver=ModelCapabilityResolver(
            store=ModelCapabilityStore(tmp_path / "capabilities.json")
        ),
        transport=lambda **call: provider_calls.append(call) or {},
    )

    with pytest.raises(ValueError, match="^opening_direction_generation_failed$"):
        LLMOpeningDirectionGenerator(model_gateway=gateway).generate(
            OpeningBrief(novel_type_id="urban", idea="A locked terminal shows a real-world name.")
        )

    assert resolved_stages == ["planner"]
    assert provider_calls == []


_AUTO_TROPE = object()


def _primary_trope_ids(novel_type_id: str) -> list[str]:
    return [
        str(item["id"])
        for item in novel_type_prompt_context(runtime_novel_type(novel_type_id))["genre_trope_templates"]
    ]


def direction(
    direction_id: str,
    *,
    title: str | None = None,
    primary_trope_id: object | str | None = _AUTO_TROPE,
) -> dict[str, object]:
    if primary_trope_id is _AUTO_TROPE:
        primary_trope_id = _primary_trope_ids("urban")[0]
    return {
        "id": direction_id,
        "title": title or f"Title {direction_id}",
        "hook": f"Hook {direction_id}",
        "logline": f"Logline {direction_id}",
        "protagonist_profile": f"Profile {direction_id}",
        "inciting_incident": f"Incident {direction_id}",
        "protagonist_goal": f"Goal {direction_id}",
        "main_conflict": f"Conflict {direction_id}",
        "failure_stakes": f"Stakes {direction_id}",
        "growth_path": f"Growth {direction_id}",
        "excitement_point": f"Excitement {direction_id}",
        "target_audience": f"Audience {direction_id}",
        "reader_promise": f"Reader promise {direction_id}",
        "ending_direction": f"Ending {direction_id}",
        "opening_promise": f"Promise {direction_id}",
        "core_advantage": {
            "name": f"Advantage {direction_id}",
            "type": "probability",
            "ability": "Improves rare outcomes.",
            "growth_rule": "Grows after verified milestones.",
            "limits": "Cannot create impossible drops.",
            "early_payoff": "Wins the first contested reward.",
        },
        "central_mystery": {
            "surface_anomaly": "Game attributes leave physical traces.",
            "hidden_truth": "The game is connected to a real world.",
            "reality_impact": "Abilities gradually manifest outside the game.",
            "reveal_path": ["personal anomaly", "shared evidence", "world convergence"],
        },
        "initial_drive": {
            "immediate_need": "Earn enough to solve an urgent problem.",
            "trigger": "The new server opens today.",
            "short_term_goal": "Secure the first reliable income.",
            "failure_stakes": "The immediate real-world problem worsens.",
            "long_term_transition": "Moves from earning money to investigating the anomaly.",
        },
        "primary_trope_id": primary_trope_id,
    }


def direction_set(*, selected_id: str = "") -> dict:
    trope_ids = _primary_trope_ids("urban")
    return {
        "schema_version": "opening-directions/v1",
        "directions": [
            direction("direction-1", primary_trope_id=trope_ids[0]),
            direction("direction-2", primary_trope_id=trope_ids[1]),
            direction("direction-3", primary_trope_id=trope_ids[2]),
        ],
        "selected_id": selected_id,
    }


class StaticDirectionGenerator:
    def __init__(self, payload=None):
        self.payload = payload if payload is not None else direction_set()

    def generate(self, brief, *, guidance=""):
        return self.payload


def make_opening_store(tmp_path) -> FileProjectStore:
    root = tmp_path / "opening-project"
    (root / ".story-system" / "chapters").mkdir(parents=True)
    (root / ".story-system" / "reviews").mkdir(parents=True)
    (root / ".webnovel").mkdir(parents=True)
    (root / "chapters").mkdir()
    project = {
        "project_id": "p-opening",
        "title": "Original title",
        "seed_outline": "",
        "world_summary": "",
        "current_focus": "",
        "author_constraints": [],
        "character_profiles": [],
        "relationship_graph": [],
        "enabled_skill_ids": [],
        "world_blueprint": {"genre_plugin_ids": ["urban"]},
        "current_chapter": 0,
        "status": "draft",
        "pipeline_stage": "idea_pending",
    }
    state = {
        "story_id": "file:p-opening",
        "outline": "",
        "genre": "Urban",
        "style": "Web novel",
        "current_chapter": 0,
        "world_facts": [],
        "characters": [],
        "enabled_skill_ids": ["SECRET_SKILL"],
    }
    brief = {
        "schema_version": "opening-brief/v1",
        "mode": "inspiration",
        "novel_type_id": "urban",
        "idea": "A courier receives tomorrow's missing-person report.",
        "working_title": "Tomorrow's Courier",
    }
    master = {"schema_version": "story-system-master-setting/v1", "project": project, "state": state}
    payloads = {
        root / ".story-system" / "MASTER_SETTING.json": master,
        root / ".webnovel" / "project.json": project,
        root / ".webnovel" / "state.json": state,
        root / ".webnovel" / "outline.json": normalize_project_outline({}),
        root / ".webnovel" / "opening_brief.json": brief,
    }
    for path, payload in payloads.items():
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (root / "chapters" / "0001-secret.md").write_text("SECRET_HISTORY_CHAPTER", encoding="utf-8")
    return FileProjectStore(root)


def test_selecting_direction_preserves_user_supplied_working_title(tmp_path):
    store = make_opening_store(tmp_path)
    store.generate_opening_directions(StaticDirectionGenerator())

    store.select_opening_direction("direction-2")

    assert store.project()["title"] == "Original title"


def test_selecting_direction_writes_story_core_into_overall_only(tmp_path):
    store = make_opening_store(tmp_path)
    store.generate_opening_directions(StaticDirectionGenerator())

    store.select_opening_direction("direction-2")

    outline = store.project_outline()
    assert outline["overall"]["story"] == "Logline direction-2"
    assert outline["overall"]["positioning"]["failure_stakes"] == "Stakes direction-2"
    assert outline["overall"]["positioning"]["reader_promise"] == "Reader promise direction-2"
    assert outline["overall"]["core_advantage"]["name"] == "Advantage direction-2"
    assert not (store.webnovel_dir / "story_core.json").exists()


def test_legacy_project_reads_story_core_without_creating_file(tmp_path):
    store = make_opening_store(tmp_path)
    outline = store.project_outline()
    outline.pop("source", None)
    outline["overall"]["story"] = "Legacy core story"
    store.update_project_outline(outline)

    core = store.story_core()

    assert core["schema_version"] == "story-core/v1"
    assert core["logline"] == "Legacy core story"
    assert not (store.webnovel_dir / "story_core.json").exists()


def test_updating_legacy_story_core_updates_overall_without_creating_file(tmp_path):
    store = make_opening_store(tmp_path)
    core = store.story_core()
    core["reader_promise"] = "Every arc pays off one visible promise."

    saved = store.update_story_core(core)

    assert saved["reader_promise"] == core["reader_promise"]
    assert store.project_outline()["overall"]["positioning"]["reader_promise"] == core["reader_promise"]
    assert not (store.webnovel_dir / "story_core.json").exists()


def test_planning_brief_uses_edited_story_core_instead_of_selected_direction(tmp_path):
    store = make_opening_store(tmp_path)
    store.generate_opening_directions(StaticDirectionGenerator())
    store.select_opening_direction("direction-2")
    core = store.story_core()
    core["logline"] = "Edited story core logline"
    core["reader_promise"] = "Edited story core promise"
    store.update_story_core(core)

    brief = store._planning_brief()

    assert brief.opening_direction.hook == "Edited story core logline"
    assert brief.opening_direction.opening_promise == "Edited story core promise"


def test_legacy_story_core_file_only_fills_empty_overall_fields(tmp_path):
    store = make_opening_store(tmp_path)
    outline = store.project_outline()
    outline.pop("source", None)
    outline["overall"]["story"] = "User-edited outline story"
    store.update_project_outline(outline)
    legacy = story_core_from_direction(direction("legacy-core")).model_dump(mode="json")
    legacy["reader_promise"] = "Legacy reader promise"
    (store.webnovel_dir / "story_core.json").write_text(
        json.dumps(legacy, ensure_ascii=False), encoding="utf-8"
    )

    migrated = store.story_core()

    assert migrated["logline"] == "User-edited outline story"
    assert migrated["reader_promise"] == "Legacy reader promise"
    assert store.project_outline()["overall"]["story"] == "User-edited outline story"
    assert store.project_outline()["overall"]["positioning"]["reader_promise"] == "Legacy reader promise"


def test_direction_set_requires_exactly_three_unique_candidates_and_forbids_extra_fields():
    with pytest.raises(ValidationError):
        OpeningDirectionSet.model_validate({"directions": [direction("a"), direction("b")]})
    with pytest.raises(ValidationError, match="duplicate_direction_id"):
        OpeningDirectionSet.model_validate(
            {"directions": [direction("a"), direction("a"), direction("c")]}
        )
    invalid = direction_set()
    invalid["directions"][0]["unknown_field"] = "not part of the candidate contract"
    with pytest.raises(ValidationError):
        OpeningDirectionSet.model_validate(invalid)


def test_generated_opening_direction_requires_complete_story_core_fields():
    invalid = direction_set()
    invalid["directions"][0].pop("failure_stakes")

    with pytest.raises(ValidationError):
        opening_directions_module.GeneratedOpeningDirectionSet.model_validate(invalid)

    invalid = direction_set()
    invalid["directions"][0].pop("core_advantage")
    with pytest.raises(ValidationError):
        opening_directions_module.GeneratedOpeningDirectionSet.model_validate(invalid)

    invalid = direction_set()
    invalid["directions"][0]["core_advantage"].pop("limits")
    with pytest.raises(ValidationError):
        opening_directions_module.GeneratedOpeningDirectionSet.model_validate(invalid)

    invalid = direction_set()
    invalid["directions"][0]["central_mystery"]["reveal_path"] = []
    with pytest.raises(ValidationError):
        opening_directions_module.GeneratedOpeningDirectionSet.model_validate(invalid)


def test_opening_brief_is_strict_and_trims_required_text():
    brief = OpeningBrief(
        mode="inspiration",
        novel_type_id="urban",
        idea="  a compact idea  ",
        working_title="  Working title  ",
    )
    assert brief.idea == "a compact idea"
    assert brief.working_title == "Working title"
    with pytest.raises(ValidationError):
        OpeningBrief.model_validate(
            {"mode": "inspiration", "novel_type_id": "urban", "idea": " ", "character": "secret"}
        )


def test_opening_direction_primary_trope_id_trims_strings_and_preserves_none():
    trimmed = OpeningDirection.model_validate(
        {**direction("direction-1"), "primary_trope_id": "  chosen-trope  "}
    )
    none_value = OpeningDirection.model_validate(
        {**direction("direction-1"), "primary_trope_id": None}
    )

    assert trimmed.primary_trope_id == "chosen-trope"
    assert none_value.primary_trope_id is None


@pytest.mark.parametrize("pipeline_stage", ["direction_ready", "outlining"])
def test_project_pipeline_types_accept_opening_stages(pipeline_stage):
    payload = {
        "project_id": "p-opening",
        "title": "Opening project",
        "pipeline_stage": pipeline_stage,
    }

    assert NovelProject.model_validate(payload).pipeline_stage == pipeline_stage
    assert NovelProjectSummary.model_validate(payload).pipeline_stage == pipeline_stage


def test_generator_prompt_contains_only_brief_genre_and_empty_guidance():
    captured = {}
    runtime_calls = []

    def fake_post(base_url, path, payload, api_key, **kwargs):
        captured.update(
            {"base_url": base_url, "path": path, "payload": payload, "api_key": api_key, "kwargs": kwargs}
        )
        return {
            "choices": [
                {"message": {"content": json.dumps({"directions": direction_set()["directions"]})}}
            ]
        }

    generator = LLMOpeningDirectionGenerator(
        post_json=fake_post,
        runtime_resolver=lambda name: runtime_calls.append(name) or StageRuntimeSettings(
            provider_id="codexcli",
            protocol="codex_cli",
            model="direction-test-model",
            base_url="http://runtime.test",
            codex_command="codex-test",
            temperature=0.31,
        ),
    )
    result = generator.generate(
        OpeningBrief(
            mode="inspiration",
            novel_type_id="urban",
            idea="SECRET_IDEA",
            working_title="SECRET_WORKING_TITLE",
        )
    )

    assert len(result.directions) == 3
    assert runtime_calls == ["planner"]
    assert captured["path"] == "/chat/completions"
    assert captured["payload"]["model"] == "direction-test-model"
    assert captured["payload"]["temperature"] == 0.31
    assert captured["payload"]["response_format"] == {"type": "json_object"}
    prompt_context = json.loads(captured["payload"]["messages"][1]["content"])
    assert set(prompt_context) == {
        "genre_label",
        "genre_description",
        "genre_core_promises",
        "genre_rulebook",
        "genre_quality_checks",
        "genre_trope_templates",
        "genre_power_system_template",
        "genre_outline_template",
        "genre_opening_core_reference",
        "title_strategy",
        "working_title",
        "idea",
        "regeneration_guidance",
        "creative_goals",
        "author_constraints",
    }
    assert prompt_context["idea"] == "SECRET_IDEA"
    assert prompt_context["working_title"] == "SECRET_WORKING_TITLE"
    assert prompt_context["regeneration_guidance"] == ""
    assert prompt_context["creative_goals"]["total_words"] is None
    assert prompt_context["creative_goals"]["chapter_words"] is None
    assert prompt_context["author_constraints"] == []
    assert prompt_context["genre_trope_templates"]
    assert prompt_context["genre_opening_core_reference"] == {}
    assert prompt_context["title_strategy"]["purpose"] == "book_title_candidates"
    assert prompt_context["genre_power_system_template"]["system_form"]
    assert prompt_context["genre_power_system_template"]["required_sections"]
    assert prompt_context["genre_power_system_template"]["minimum_path_count"] >= 1
    assert "genre_trope_templates" in captured["payload"]["messages"][1]["content"]
    system_prompt = captured["payload"]["messages"][0]["content"]
    assert "primary_trope_id" in system_prompt
    assert "core_advantage" in system_prompt
    assert "central_mystery" in system_prompt
    assert "initial_drive" in system_prompt
    assert "从给定候选中" in system_prompt
    assert "失败后果" in system_prompt
    assert "候选为空时才返回 null" in system_prompt
    assert "每个 direction.title 都必须是可直接使用的书名候选" in system_prompt
    assert "三个候选不能仅替换一个名词" in system_prompt
    assert "三个候选的卖点组合和表达结构都要有区别" in system_prompt
    assert "卖点组合或表达结构" not in system_prompt
    assert "如有示例，只参考结构，不得照抄" in system_prompt
    entire_prompt = json.dumps(captured["payload"]["messages"], ensure_ascii=False)
    assert "SECRET_CHARACTER_CARD" not in entire_prompt
    assert "SECRET_HISTORY_CHAPTER" not in entire_prompt
    assert "SECRET_SKILL" not in entire_prompt


@pytest.mark.parametrize(
    ("novel_type_id", "included_terms", "excluded_terms", "has_examples"),
    [
        ("game_webnovel", ("全服", "Boss"), ("宗门", "功法"), True),
        ("xuanhuan", ("宗门", "功法"), ("全服", "Boss"), False),
    ],
)
def test_generator_adds_genre_specific_book_title_strategy_to_prompt_context(
    novel_type_id,
    included_terms,
    excluded_terms,
    has_examples,
    monkeypatch,
):
    calls = []

    class Gateway:
        def complete_stage(self, stage, request):
            calls.append((stage, request))
            payload = {
                "directions": [
                    direction("direction-1", primary_trope_id=None),
                    direction("direction-2", primary_trope_id=None),
                    direction("direction-3", primary_trope_id=None),
                ]
            }
            return ModelResponse.success(request, text=json.dumps(payload))

    generator = LLMOpeningDirectionGenerator(model_gateway=Gateway())
    original_prompt_context = opening_directions_module.novel_type_prompt_context
    monkeypatch.setattr(
        opening_directions_module,
        "novel_type_prompt_context",
        lambda record: {
            **original_prompt_context(record),
            "genre_trope_templates": [],
        },
    )
    generator.generate(OpeningBrief(novel_type_id=novel_type_id, idea="An idea"))

    assert calls[0][0] == "planner"
    assert calls[0][1].operation == "opening_directions"
    prompt_context = json.loads(calls[0][1].prompt)
    title_strategy = prompt_context["title_strategy"]
    assert title_strategy["purpose"] == "book_title_candidates"
    assert all(term in title_strategy["guidance"] for term in included_terms)
    assert all(term not in title_strategy["guidance"] for term in excluded_terms)
    assert ("结构示例" in title_strategy["guidance"]) is has_examples


def test_generator_passes_runtime_novel_type_keywords_to_book_title_strategy(monkeypatch):
    calls = []
    genre = NovelTypeRecord(
        id="xuanhuan",
        name="玄幻",
        keywords=("剑骨", "天命炉"),
    )
    monkeypatch.setattr(opening_directions_module, "runtime_novel_type", lambda _: genre)
    monkeypatch.setattr(
        opening_directions_module,
        "novel_type_prompt_context",
        lambda _: {"genre_trope_templates": []},
    )
    monkeypatch.setattr(opening_directions_module, "opening_core_reference", lambda _: {})

    class Gateway:
        def complete_stage(self, stage, request):
            calls.append((stage, request))
            payload = {
                "directions": [
                    direction("direction-1", primary_trope_id=None),
                    direction("direction-2", primary_trope_id=None),
                    direction("direction-3", primary_trope_id=None),
                ]
            }
            return ModelResponse.success(request, text=json.dumps(payload))

    LLMOpeningDirectionGenerator(model_gateway=Gateway()).generate(
        OpeningBrief(novel_type_id="xuanhuan", idea="An idea")
    )

    prompt_context = json.loads(calls[0][1].prompt)
    guidance = prompt_context["title_strategy"]["guidance"]
    assert "剑骨" in guidance
    assert "天命炉" in guidance


def test_title_strategy_keyword_projection_has_stable_prompt_budget(monkeypatch):
    calls = []
    long_keyword = "长" * 40
    keywords = (
        "  前部关键词  ",
        "",
        long_keyword,
        "前部关键词",
        *(f"关键词-{index:02d}-" + "扩" * 20 for index in range(20)),
    )
    genre = NovelTypeRecord(id="xuanhuan", name="玄幻", keywords=keywords)
    monkeypatch.setattr(opening_directions_module, "runtime_novel_type", lambda _: genre)
    monkeypatch.setattr(
        opening_directions_module,
        "novel_type_prompt_context",
        lambda _: {"genre_trope_templates": []},
    )
    monkeypatch.setattr(opening_directions_module, "opening_core_reference", lambda _: {})

    class Gateway:
        def complete_stage(self, stage, request):
            calls.append((stage, request))
            payload = {
                "directions": [
                    direction("direction-1", primary_trope_id=None),
                    direction("direction-2", primary_trope_id=None),
                    direction("direction-3", primary_trope_id=None),
                ]
            }
            return ModelResponse.success(request, text=json.dumps(payload))

    LLMOpeningDirectionGenerator(model_gateway=Gateway()).generate(
        OpeningBrief(novel_type_id="xuanhuan", idea="An idea")
    )

    projected = opening_directions_module._project_title_keywords(keywords)
    assert projected[0] == "前部关键词"
    assert projected[1] == "长" * 24
    assert len(projected) <= 12
    assert all(0 < len(item) <= 24 for item in projected)
    assert sum(map(len, projected)) <= 160
    assert len(projected) == len(set(projected))

    guidance = json.loads(calls[0][1].prompt)["title_strategy"]["guidance"]
    baseline = opening_directions_module.build_book_title_guidance("xuanhuan")
    assert "前部关键词" in guidance
    assert "长" * 24 in guidance
    assert "长" * 25 not in guidance
    assert len(guidance) <= len(baseline) + 160 + 12


@pytest.mark.parametrize(("platform_id", "focus"), [
    ("fanqie", "打算先试哪一步"),
    ("qidian", "在什么条件下管用、在哪里会受限"),
    ("jjwxc", "开篇里的一次选择、隐瞒或让步"),
    ("qimao", "第一次争取的结果会落到谁身上"),
])
def test_generator_uses_planner_gateway_model_request(platform_id, focus):
    calls = []

    class Gateway:
        def complete_stage(self, stage, request):
            calls.append((stage, request))
            return ModelResponse.success(
                request,
                text=json.dumps({"directions": direction_set()["directions"]}),
            )

    result = LLMOpeningDirectionGenerator(model_gateway=Gateway()).generate(
        OpeningBrief(novel_type_id="urban", idea="An idea", publication_platform_id=platform_id, reader_channel_id="female")
    )

    assert len(result.directions) == 3
    assert calls[0][0] == "planner"
    assert calls[0][1].operation == "opening_directions"
    assert calls[0][1].json_mode is True
    # Three complete story cores plus reasoning exceed the 4096 default cap.
    assert calls[0][1].max_tokens == 8192
    schema = json.loads(calls[0][1].system_prompt.split("输出 JSON Schema：", 1)[1])
    assert schema["$defs"]["GeneratedOpeningDirection"]["properties"]["protagonist_profile"]["type"] == "string"
    prompt = json.loads(calls[0][1].prompt)
    assert prompt["idea"] == "An idea"
    assert prompt["genre_label"] == runtime_novel_type("urban").name
    assert prompt["publication_platform"]["id"] == platform_id
    assert prompt["publication_platform"]["reader_channel"] == "女频"
    assert prompt["publication_platform"]["reader_focus"]
    assert "example" not in prompt["publication_platform"]
    assert focus in prompt["publication_platform"]["guidance"]


def test_generator_normalizes_arrow_separated_mystery_reveal_path():
    payload = direction_set()
    for item in payload["directions"]:
        item["central_mystery"]["reveal_path"] = "first clue -> shared evidence -> hidden truth"

    class Gateway:
        def complete_stage(self, _stage, request):
            return ModelResponse.success(
                request,
                text=json.dumps({"directions": payload["directions"]}),
            )

    result = LLMOpeningDirectionGenerator(model_gateway=Gateway()).generate(
        OpeningBrief(novel_type_id="urban", idea="An idea")
    )

    assert result.directions[0].central_mystery.reveal_path == [
        "first clue",
        "shared evidence",
        "hidden truth",
    ]


def test_generator_adds_trimmed_one_time_guidance_to_prompt():
    captured = {}

    def fake_post(base_url, path, payload, api_key, **kwargs):
        captured["payload"] = payload
        return {
            "choices": [
                {"message": {"content": json.dumps({"directions": direction_set()["directions"]})}}
            ]
        }

    generator = LLMOpeningDirectionGenerator(
        post_json=fake_post,
        runtime_resolver=lambda _: StageRuntimeSettings(
            provider_id="codexcli",
            protocol="codex_cli",
            model="direction-test-model",
            base_url="http://runtime.test",
            codex_command="codex-test",
        ),
    )

    generator.generate(
        OpeningBrief(novel_type_id="urban", idea="Original idea"),
        guidance="  ONLY_FOR_THIS_REGENERATION  ",
    )

    prompt = json.loads(captured["payload"]["messages"][1]["content"])
    assert prompt["regeneration_guidance"] == "ONLY_FOR_THIS_REGENERATION"


def test_generator_rejects_guidance_longer_than_1000_after_trimming():
    runtime_calls = []
    generator = LLMOpeningDirectionGenerator(
        runtime_resolver=lambda name: runtime_calls.append(name),
    )

    with pytest.raises(ValueError, match="^regeneration_guidance_too_long$"):
        generator.generate(
            OpeningBrief(novel_type_id="urban", idea="Original idea"),
            guidance=f"  {'x' * 1001}  ",
        )

    assert runtime_calls == []


def test_generator_accepts_known_primary_trope_choices(monkeypatch):
    candidates = [{"id": "trope-a"}, {"id": "trope-b"}]
    monkeypatch.setattr(
        opening_directions_module,
        "runtime_novel_type",
        lambda _: SimpleNamespace(id="urban"),
    )
    monkeypatch.setattr(
        opening_directions_module,
        "novel_type_prompt_context",
        lambda _: {
            "genre_label": "Urban",
            "genre_description": "desc",
            "genre_core_promises": [],
            "genre_rulebook": {},
            "genre_quality_checks": [],
            "genre_trope_templates": candidates,
        },
    )
    generator = LLMOpeningDirectionGenerator(
        post_json=lambda *args, **kwargs: {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "directions": [
                                    direction("direction-1", primary_trope_id="trope-a"),
                                    direction("direction-2", primary_trope_id="trope-b"),
                                    direction("direction-3", primary_trope_id="trope-a"),
                                ]
                            }
                        )
                    }
                }
            ]
        },
        runtime_resolver=lambda _: StageRuntimeSettings(
            provider_id="codexcli",
            protocol="codex_cli",
            model="direction-test-model",
            base_url="http://runtime.test",
            codex_command="codex-test",
        ),
    )

    result = generator.generate(OpeningBrief(novel_type_id="urban", idea="Known trope"))

    assert [item.primary_trope_id for item in result.directions] == ["trope-a", "trope-b", "trope-a"]


@pytest.mark.parametrize("primary_trope_id", [None, "", "unknown-trope"])
def test_generator_rejects_missing_blank_or_unknown_primary_trope_when_candidates_exist(
    monkeypatch,
    primary_trope_id,
):
    monkeypatch.setattr(
        opening_directions_module,
        "runtime_novel_type",
        lambda _: SimpleNamespace(id="urban"),
    )
    monkeypatch.setattr(
        opening_directions_module,
        "novel_type_prompt_context",
        lambda _: {
            "genre_label": "Urban",
            "genre_description": "desc",
            "genre_core_promises": [],
            "genre_rulebook": {},
            "genre_quality_checks": [],
            "genre_trope_templates": [{"id": "trope-a"}],
        },
    )
    generator = LLMOpeningDirectionGenerator(
        post_json=lambda *args, **kwargs: {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "directions": [
                                    direction("direction-1", primary_trope_id=primary_trope_id),
                                    direction("direction-2", primary_trope_id="trope-a"),
                                    direction("direction-3", primary_trope_id="trope-a"),
                                ]
                            }
                        )
                    }
                }
            ]
        },
        runtime_resolver=lambda _: StageRuntimeSettings(
            provider_id="codexcli",
            protocol="codex_cli",
            model="direction-test-model",
            base_url="http://runtime.test",
            codex_command="codex-test",
        ),
    )

    with pytest.raises(ValueError, match="^opening_direction_generation_failed$"):
        generator.generate(OpeningBrief(novel_type_id="urban", idea="Unknown trope"))


def test_generator_allows_null_primary_trope_only_when_candidate_list_empty(monkeypatch):
    monkeypatch.setattr(
        opening_directions_module,
        "runtime_novel_type",
        lambda _: SimpleNamespace(id="urban"),
    )
    monkeypatch.setattr(
        opening_directions_module,
        "novel_type_prompt_context",
        lambda _: {
            "genre_label": "Urban",
            "genre_description": "desc",
            "genre_core_promises": [],
            "genre_rulebook": {},
            "genre_quality_checks": [],
            "genre_trope_templates": [],
        },
    )
    generator = LLMOpeningDirectionGenerator(
        post_json=lambda *args, **kwargs: {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "directions": [
                                    direction("direction-1", primary_trope_id=None),
                                    direction("direction-2", primary_trope_id=None),
                                    direction("direction-3", primary_trope_id=None),
                                ]
                            }
                        )
                    }
                }
            ]
        },
        runtime_resolver=lambda _: StageRuntimeSettings(
            provider_id="codexcli",
            protocol="codex_cli",
            model="direction-test-model",
            base_url="http://runtime.test",
            codex_command="codex-test",
        ),
    )

    result = generator.generate(OpeningBrief(novel_type_id="urban", idea="No trope choices"))

    assert [item.primary_trope_id for item in result.directions] == [None, None, None]


def test_store_passes_trimmed_guidance_without_persisting_it(tmp_path):
    store = make_opening_store(tmp_path)
    secret = "ONLY_FOR_THIS_REGENERATION"
    secret_bytes = secret.encode("utf-8")
    calls = []

    class RecordingGenerator:
        def generate(self, brief, *, guidance=""):
            calls.append(guidance)
            return direction_set()

    files_before = {path for path in store.root.rglob("*") if path.is_file()}
    assert all(secret_bytes not in path.read_bytes() for path in files_before)

    store.generate_opening_directions(RecordingGenerator(), guidance=f"  {secret}  ")

    assert calls == [secret]
    files_after = {path for path in store.root.rglob("*") if path.is_file()}
    assert store.webnovel_dir / "opening_directions.json" in files_after - files_before
    assert all(secret_bytes not in path.read_bytes() for path in files_after)


@pytest.mark.parametrize(
    "runtime,response",
    [
        (StageRuntimeSettings(provider_id="openai", protocol="openai_compatible", model="planner-model", api_key=""), None),
        (
            StageRuntimeSettings(provider_id="codexcli", protocol="codex_cli", model="planner-model", codex_command="codex"),
            {"choices": [{"message": {"content": json.dumps({"directions": [direction("only")]})}}]},
        ),
        (StageRuntimeSettings(provider_id="codexcli", protocol="codex_cli", model="planner-model", codex_command="codex"), {"choices": []}),
    ],
)
def test_generator_unifies_unavailable_runtime_and_invalid_output(runtime, response):
    def fake_post(*args, **kwargs):
        if response is None:
            raise AssertionError("unavailable runtime must not be called")
        return response

    generator = LLMOpeningDirectionGenerator(
        post_json=fake_post,
        runtime_resolver=lambda name: runtime,
    )

    with pytest.raises(ValueError, match="^opening_direction_generation_failed$"):
        generator.generate(OpeningBrief(novel_type_id="urban", idea="An idea"))


def test_generate_updates_project_and_candidates_in_one_transaction(tmp_path, monkeypatch):
    store = make_opening_store(tmp_path)
    directions_path = store.webnovel_dir / "opening_directions.json"
    directions_path.write_text(json.dumps(direction_set(), indent=2), encoding="utf-8")
    project_path = store.webnovel_dir / "project.json"
    before = {path: path.read_bytes() for path in (project_path, directions_path)}
    real_replace = os.replace
    calls = 0

    def fail_second_replace(source, target):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected replace failure")
        return real_replace(source, target)

    monkeypatch.setattr(file_project_store_module.os, "replace", fail_second_replace)

    with pytest.raises(OSError, match="injected replace failure"):
        store.generate_opening_directions(StaticDirectionGenerator())

    assert {path: path.read_bytes() for path in before} == before


def test_select_rolls_back_project_outline_and_directions_on_replace_failure(tmp_path, monkeypatch):
    store = make_opening_store(tmp_path)
    directions_path = store.webnovel_dir / "opening_directions.json"
    directions_path.write_text(json.dumps(direction_set(), indent=2), encoding="utf-8")
    paths = (
        store.webnovel_dir / "project.json",
        store.webnovel_dir / "outline.json",
        directions_path,
    )
    before = {path: path.read_bytes() for path in paths}
    real_replace = os.replace
    calls = 0

    def fail_second_replace(source, target):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected replace failure")
        return real_replace(source, target)

    monkeypatch.setattr(file_project_store_module.os, "replace", fail_second_replace)

    with pytest.raises(OSError, match="injected replace failure"):
        store.select_opening_direction("direction-2")

    assert {path: path.read_bytes() for path in paths} == before


def test_invalid_generated_payload_preserves_previous_candidates(tmp_path):
    store = make_opening_store(tmp_path)
    directions_path = store.webnovel_dir / "opening_directions.json"
    directions_path.write_text(json.dumps(direction_set(), indent=2), encoding="utf-8")
    before = directions_path.read_bytes()

    with pytest.raises(ValueError):
        store.generate_opening_directions(
            StaticDirectionGenerator({"directions": [direction("a"), direction("b")]})
        )

    assert directions_path.read_bytes() == before


def test_generate_opening_directions_uses_current_project_type_after_settings_update(tmp_path):
    store = make_opening_store(tmp_path)
    urban_ids = set(_primary_trope_ids("urban"))
    xuanhuan_only_trope_id = next(
        trope_id for trope_id in _primary_trope_ids("xuanhuan") if trope_id not in urban_ids
    )
    calls = []

    class RecordingGenerator:
        def generate(self, brief, *, guidance=""):
            calls.append(brief.novel_type_id)
            return {
                "schema_version": "opening-directions/v1",
                "directions": [
                    direction("direction-1", primary_trope_id=xuanhuan_only_trope_id),
                    direction("direction-2", primary_trope_id=xuanhuan_only_trope_id),
                    direction("direction-3", primary_trope_id=xuanhuan_only_trope_id),
                ],
                "selected_id": "",
            }

    store.update_project({"world_blueprint": {"genre_plugin_ids": ["xuanhuan"]}})

    store.generate_opening_directions(RecordingGenerator())

    saved = json.loads((store.webnovel_dir / "opening_directions.json").read_text(encoding="utf-8"))
    assert calls == ["xuanhuan"]
    assert [item["primary_trope_id"] for item in saved["directions"]] == [
        xuanhuan_only_trope_id,
        xuanhuan_only_trope_id,
        xuanhuan_only_trope_id,
    ]


def test_legacy_opening_directions_without_primary_trope_id_remain_selectable(tmp_path):
    store = make_opening_store(tmp_path)
    legacy_payload = {
        "schema_version": "opening-directions/v1",
        "directions": [
            {
                "id": "direction-1",
                "title": "Legacy 1",
                "hook": "Legacy hook 1",
                "protagonist_goal": "Legacy goal 1",
                "main_conflict": "Legacy conflict 1",
                "growth_path": "Legacy growth 1",
                "opening_promise": "Legacy promise 1",
            },
            {
                "id": "direction-2",
                "title": "Legacy 2",
                "hook": "Legacy hook 2",
                "protagonist_goal": "Legacy goal 2",
                "main_conflict": "Legacy conflict 2",
                "growth_path": "Legacy growth 2",
                "opening_promise": "Legacy promise 2",
            },
            {
                "id": "direction-3",
                "title": "Legacy 3",
                "hook": "Legacy hook 3",
                "protagonist_goal": "Legacy goal 3",
                "main_conflict": "Legacy conflict 3",
                "growth_path": "Legacy growth 3",
                "opening_promise": "Legacy promise 3",
            },
        ],
        "selected_id": "",
    }
    (store.webnovel_dir / "opening_directions.json").write_text(
        json.dumps(legacy_payload, ensure_ascii=False),
        encoding="utf-8",
    )

    loaded = store.opening_directions()
    selected = store.select_opening_direction("direction-2")
    outline = json.loads((store.webnovel_dir / "outline.json").read_text(encoding="utf-8"))

    assert [item["primary_trope_id"] for item in loaded["directions"]] == [None, None, None]
    assert selected["selected_id"] == "direction-2"
    assert outline["overall"]["primary_trope_id"] is None


def test_store_accepts_none_primary_trope_ids_when_current_candidate_list_is_empty(
    tmp_path,
    monkeypatch,
):
    store = make_opening_store(tmp_path)
    monkeypatch.setattr(
        file_project_store_module,
        "runtime_novel_type",
        lambda _: SimpleNamespace(id="urban"),
    )
    monkeypatch.setattr(
        file_project_store_module,
        "novel_type_prompt_context",
        lambda _: {
            "genre_label": "Urban",
            "genre_description": "desc",
            "genre_core_promises": [],
            "genre_rulebook": {},
            "genre_quality_checks": [],
            "genre_trope_templates": [],
        },
    )

    store.generate_opening_directions(
        StaticDirectionGenerator(
            {
                "schema_version": "opening-directions/v1",
                "directions": [
                    direction("direction-1", primary_trope_id=None),
                    direction("direction-2", primary_trope_id=None),
                    direction("direction-3", primary_trope_id=None),
                ],
                "selected_id": "",
            }
        )
    )

    saved = json.loads((store.webnovel_dir / "opening_directions.json").read_text(encoding="utf-8"))
    assert [item["primary_trope_id"] for item in saved["directions"]] == [None, None, None]


@pytest.mark.parametrize(
    "first_direction",
    [
        {
            "id": "direction-1",
            "title": "Title direction-1",
            "hook": "Hook direction-1",
            "protagonist_goal": "Goal direction-1",
            "main_conflict": "Conflict direction-1",
            "growth_path": "Growth direction-1",
            "opening_promise": "Promise direction-1",
        },
        direction("direction-1", primary_trope_id=None),
    ],
)
def test_store_rejects_missing_or_none_primary_trope_ids_when_candidates_exist(
    tmp_path,
    first_direction,
):
    store = make_opening_store(tmp_path)
    directions_path = store.webnovel_dir / "opening_directions.json"
    directions_path.write_text(json.dumps(direction_set(), indent=2), encoding="utf-8")
    before = directions_path.read_bytes()

    with pytest.raises(ValueError, match="^opening_direction_generation_failed$"):
        store.generate_opening_directions(
            StaticDirectionGenerator(
                {
                    "schema_version": "opening-directions/v1",
                    "directions": [
                        first_direction,
                        direction("direction-2"),
                        direction("direction-3"),
                    ],
                    "selected_id": "",
                }
            )
        )

    assert directions_path.read_bytes() == before


def test_store_rejects_explicit_invalid_current_project_type_without_writes(tmp_path):
    store = make_opening_store(tmp_path)
    project_path = store.webnovel_dir / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project["world_blueprint"] = {"genre_plugin_ids": ["not-a-real-type"]}
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    before = project_path.read_bytes()
    generated_path = store.webnovel_dir / "opening_directions.json"
    calls = []

    class RecordingGenerator:
        def generate(self, brief, *, guidance=""):
            calls.append(brief.novel_type_id)
            return direction_set()

    with pytest.raises(ValueError, match="^opening_direction_generation_failed$"):
        store.generate_opening_directions(RecordingGenerator())

    assert calls == []
    assert project_path.read_bytes() == before
    assert not generated_path.exists()


def test_store_rejects_fake_generator_with_unknown_primary_trope_without_overwriting_candidates(tmp_path):
    store = make_opening_store(tmp_path)
    directions_path = store.webnovel_dir / "opening_directions.json"
    directions_path.write_text(json.dumps(direction_set(), indent=2), encoding="utf-8")
    before = directions_path.read_bytes()

    with pytest.raises(ValueError, match="^opening_direction_generation_failed$"):
        store.generate_opening_directions(
            StaticDirectionGenerator(
                {
                    "schema_version": "opening-directions/v1",
                    "directions": [
                        direction("direction-1", primary_trope_id="not-a-real-trope"),
                        direction("direction-2"),
                        direction("direction-3"),
                    ],
                    "selected_id": "",
                }
            )
        )

    assert directions_path.read_bytes() == before


def test_generate_opening_directions_releases_lock_and_rejects_source_drift(tmp_path):
    store = make_opening_store(tmp_path)
    store.update_project({"world_blueprint": {"genre_plugin_ids": ["xuanhuan"]}})
    other_store = FileProjectStore(store.root)
    directions_path = store.webnovel_dir / "opening_directions.json"
    before = directions_path.read_bytes() if directions_path.exists() else None
    urban_ids = set(_primary_trope_ids("urban"))
    xuanhuan_only_trope_id = next(
        trope_id for trope_id in _primary_trope_ids("xuanhuan") if trope_id not in urban_ids
    )
    generator_started = threading.Event()
    release_generator = threading.Event()
    update_finished = threading.Event()
    errors: list[BaseException] = []
    calls = []

    class BlockingGenerator:
        def generate(self, brief, *, guidance=""):
            calls.append(brief.novel_type_id)
            generator_started.set()
            assert release_generator.wait(timeout=5), "generator was not released"
            return {
                "schema_version": "opening-directions/v1",
                "directions": [
                    direction("direction-1", primary_trope_id=xuanhuan_only_trope_id),
                    direction("direction-2", primary_trope_id=xuanhuan_only_trope_id),
                    direction("direction-3", primary_trope_id=xuanhuan_only_trope_id),
                ],
                "selected_id": "",
            }

    def run_generation():
        try:
            store.generate_opening_directions(BlockingGenerator())
        except BaseException as exc:
            errors.append(exc)

    def run_update():
        try:
            other_store.update_project({"world_blueprint": {"genre_plugin_ids": ["urban"]}})
            update_finished.set()
        except BaseException as exc:
            errors.append(exc)

    generation_thread = threading.Thread(target=run_generation)
    update_thread = threading.Thread(target=run_update)
    generation_thread.start()
    assert generator_started.wait(timeout=1), "generator never started"
    update_thread.start()

    assert update_finished.wait(timeout=2), "model call held the project lock"

    release_generator.set()
    generation_thread.join(timeout=2)
    update_thread.join(timeout=2)

    assert len(errors) == 1 and str(errors[0]) == "opening_direction_source_changed"
    project = store.project()
    assert calls == ["xuanhuan"]
    assert project["world_blueprint"]["genre_plugin_ids"] == ["urban"]
    assert (directions_path.read_bytes() if directions_path.exists() else None) == before


def test_select_opening_direction_is_atomic_across_store_instances(tmp_path):
    store_a = make_opening_store(tmp_path)
    store_b = FileProjectStore(store_a.root)
    directions_path = store_a.webnovel_dir / "opening_directions.json"
    directions_path.write_text(json.dumps(direction_set(), indent=2), encoding="utf-8")
    read_barrier = threading.Barrier(2)
    start_barrier = threading.Barrier(3)
    results: list[tuple[str, str]] = []
    errors: list[BaseException] = []

    def synchronize_opening_read(store):
        original = store.opening_directions

        def read_directions():
            payload = original()
            try:
                read_barrier.wait(timeout=0.25)
            except threading.BrokenBarrierError:
                pass
            return payload

        store.opening_directions = read_directions

    synchronize_opening_read(store_a)
    synchronize_opening_read(store_b)

    def select(store, direction_id):
        try:
            start_barrier.wait()
            store.select_opening_direction(direction_id)
            results.append(("ok", direction_id))
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=select, args=(store_a, "direction-1")),
        threading.Thread(target=select, args=(store_b, "direction-2")),
    ]
    for thread in threads:
        thread.start()
    start_barrier.wait()
    for thread in threads:
        thread.join()

    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ValueError)
    assert str(errors[0]) == "direction_already_selected"
    persisted = json.loads(directions_path.read_text(encoding="utf-8"))
    assert persisted["selected_id"] == results[0][1]


def test_store_wraps_candidate_resolution_failure_without_writes(tmp_path, monkeypatch):
    store = make_opening_store(tmp_path)
    project_path = store.webnovel_dir / "project.json"
    before = project_path.read_bytes()

    monkeypatch.setattr(
        file_project_store_module,
        "novel_type_prompt_context",
        lambda _: (_ for _ in ()).throw(RuntimeError("context unavailable")),
    )

    with pytest.raises(ValueError, match="^opening_direction_generation_failed$"):
        store.generate_opening_directions(StaticDirectionGenerator(direction_set()))

    assert project_path.read_bytes() == before
    assert not (store.webnovel_dir / "opening_directions.json").exists()
