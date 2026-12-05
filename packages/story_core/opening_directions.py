from __future__ import annotations

import json
import re
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from packages.story_core.agent_base import parse_json_message_content
from packages.story_core.http_retry import post_json_with_retry
from packages.story_core.model_gateway import ModelRequest, RuntimeModelGateway
from packages.story_core.novel_type_catalog import novel_type_prompt_context, runtime_novel_type
from packages.story_core.opening_core_templates import opening_core_reference
from packages.story_core.publication_platforms import PublicationPlatformId, ReaderChannelId, publication_platform_context
from packages.story_core.runtime_config import (
    StageRuntimeSettings,
    resolve_stage_runtime,
)
from packages.story_core.story_core_card import CentralMystery, CoreAdvantage, InitialDrive
from packages.story_core.title_strategy import build_book_title_guidance


_TITLE_KEYWORD_MAX_ITEMS = 12
_TITLE_KEYWORD_MAX_CHARS = 24
_TITLE_KEYWORD_TOTAL_CHARS = 160


def _project_title_keywords(keywords: Any) -> tuple[str, ...]:
    if isinstance(keywords, str):
        raw_keywords = (keywords,)
    else:
        try:
            raw_keywords = iter(keywords or ())
        except TypeError:
            raw_keywords = iter((keywords,))

    projected: list[str] = []
    seen: set[str] = set()
    total_chars = 0
    for raw_keyword in raw_keywords:
        keyword = str(raw_keyword or "").strip()[:_TITLE_KEYWORD_MAX_CHARS]
        if not keyword or keyword in seen:
            continue
        remaining_chars = _TITLE_KEYWORD_TOTAL_CHARS - total_chars
        if remaining_chars <= 0:
            break
        keyword = keyword[:remaining_chars]
        if keyword in seen:
            continue
        projected.append(keyword)
        seen.add(keyword)
        total_chars += len(keyword)
        if (
            len(projected) == _TITLE_KEYWORD_MAX_ITEMS
            or total_chars == _TITLE_KEYWORD_TOTAL_CHARS
        ):
            break
    return tuple(projected)


def _runtime_gateway_for_legacy_injection(
    post_json: Callable[..., dict[str, Any]],
    runtime_resolver: Callable[[str], StageRuntimeSettings],
) -> RuntimeModelGateway:
    if post_json is post_json_with_retry:
        return RuntimeModelGateway(runtime_resolver=runtime_resolver)
    active: dict[str, Any] = {}

    def compatible_runtime(stage: str) -> StageRuntimeSettings:
        runtime = runtime_resolver(stage)
        active["runtime"] = runtime
        provider = str(getattr(runtime, "provider_id", getattr(runtime, "provider", "")))
        protocol = getattr(runtime, "protocol", "openai_compatible")
        if str(protocol).endswith("_cli") or provider in {"codexcli", "antigravity"}:
            provider, protocol = "custom_openai", "openai_compatible"
        return StageRuntimeSettings(
            provider_id=provider,
            protocol=protocol,
            model=runtime.model,
            api_key=runtime.api_key or ("legacy-injected" if provider == "custom_openai" else ""),
            base_url=runtime.base_url or "http://legacy-injected.invalid",
            codex_command=runtime.codex_command,
            temperature=runtime.temperature,
            user_declared_capabilities=dict(
                getattr(runtime, "user_declared_capabilities", {}) or {}
            ),
        )

    def transport(*, url: str, payload: dict[str, Any], headers: dict[str, str], config: Any) -> dict[str, Any]:
        runtime = active["runtime"]
        base_url = str(runtime.base_url).rstrip("/")
        path = url[len(base_url) :] if url.startswith(base_url) else url
        return post_json(base_url, path, payload, runtime.api_key, provider=runtime.provider, codex_command=runtime.codex_command)

    return RuntimeModelGateway(runtime_resolver=compatible_runtime, transport=transport)


class _StrictOpeningModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class OpeningBrief(_StrictOpeningModel):
    schema_version: Literal["opening-brief/v1"] = "opening-brief/v1"
    mode: Literal["blank", "inspiration"] = "inspiration"
    novel_type_id: str = Field(min_length=1, max_length=100)
    publication_platform_id: PublicationPlatformId | None = Field(default=None, exclude_if=lambda value: value is None)
    reader_channel_id: ReaderChannelId | None = Field(default=None, exclude_if=lambda value: value is None)
    idea: str = Field(min_length=1, max_length=1000)
    working_title: str = Field(default="", max_length=120)
    target_words: int | None = Field(default=None, ge=1000, le=10000000)
    target_chapter_words: int | None = Field(default=None, ge=500, le=20000)
    author_constraints: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("novel_type_id", "idea", "working_title", mode="before")
    @classmethod
    def trim_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class OpeningDirection(_StrictOpeningModel):
    id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=120)
    hook: str = Field(min_length=1, max_length=500)
    logline: str = Field(default="", max_length=1000)
    protagonist_profile: str = Field(default="", max_length=1000)
    inciting_incident: str = Field(default="", max_length=1000)
    protagonist_goal: str = Field(min_length=1, max_length=500)
    main_conflict: str = Field(min_length=1, max_length=500)
    failure_stakes: str = Field(default="", max_length=1000)
    growth_path: str = Field(min_length=1, max_length=500)
    excitement_point: str = Field(default="", max_length=1000)
    target_audience: str = Field(default="", max_length=1000)
    reader_promise: str = Field(default="", max_length=1000)
    ending_direction: str = Field(default="", max_length=1000)
    core_advantage: CoreAdvantage = Field(default_factory=CoreAdvantage)
    central_mystery: CentralMystery = Field(default_factory=CentralMystery)
    initial_drive: InitialDrive = Field(default_factory=InitialDrive)
    opening_promise: str = Field(min_length=1, max_length=500)
    primary_trope_id: str | None = Field(default=None, max_length=120)

    @field_validator(
        "id",
        "title",
        "hook",
        "logline",
        "protagonist_profile",
        "inciting_incident",
        "protagonist_goal",
        "main_conflict",
        "failure_stakes",
        "growth_path",
        "excitement_point",
        "target_audience",
        "reader_promise",
        "ending_direction",
        "opening_promise",
        "primary_trope_id",
        mode="before",
    )
    @classmethod
    def trim_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class GeneratedCoreAdvantage(_StrictOpeningModel):
    name: str = Field(min_length=1, max_length=500)
    type: str = Field(min_length=1, max_length=500)
    ability: str = Field(min_length=1, max_length=1000)
    growth_rule: str = Field(min_length=1, max_length=1000)
    limits: str = Field(min_length=1, max_length=1000)
    early_payoff: str = Field(min_length=1, max_length=1000)


class GeneratedCentralMystery(_StrictOpeningModel):
    surface_anomaly: str = Field(min_length=1, max_length=1000)
    hidden_truth: str = Field(min_length=1, max_length=2000)
    reality_impact: str = Field(min_length=1, max_length=1000)
    reveal_path: list[str] = Field(min_length=1, max_length=20)

    @field_validator("reveal_path", mode="before")
    @classmethod
    def normalize_reveal_path(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return [
            part
            for part in re.split(r"\s*(?:->|=>|→|➡)\s*", value.strip())
            if part
        ]


class GeneratedInitialDrive(_StrictOpeningModel):
    immediate_need: str = Field(min_length=1, max_length=1000)
    trigger: str = Field(min_length=1, max_length=1000)
    short_term_goal: str = Field(min_length=1, max_length=1000)
    failure_stakes: str = Field(min_length=1, max_length=1000)
    long_term_transition: str = Field(min_length=1, max_length=1000)


class GeneratedOpeningDirection(OpeningDirection):
    logline: str = Field(min_length=1, max_length=1000)
    protagonist_profile: str = Field(min_length=1, max_length=1000)
    inciting_incident: str = Field(min_length=1, max_length=1000)
    failure_stakes: str = Field(min_length=1, max_length=1000)
    excitement_point: str = Field(min_length=1, max_length=1000)
    target_audience: str = Field(min_length=1, max_length=1000)
    reader_promise: str = Field(min_length=1, max_length=1000)
    ending_direction: str = Field(min_length=1, max_length=1000)
    core_advantage: GeneratedCoreAdvantage = Field()
    central_mystery: GeneratedCentralMystery = Field()
    initial_drive: GeneratedInitialDrive = Field()


class OpeningDirectionSet(_StrictOpeningModel):
    schema_version: Literal["opening-directions/v1"] = "opening-directions/v1"
    directions: list[OpeningDirection] = Field(min_length=3, max_length=3)
    selected_id: str = Field(default="", max_length=120)

    @field_validator("selected_id", mode="before")
    @classmethod
    def trim_selected_id(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_direction_ids(self) -> "OpeningDirectionSet":
        ids = [direction.id for direction in self.directions]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_direction_id")
        if self.selected_id and self.selected_id not in ids:
            raise ValueError("selected_direction_not_found")
        return self


class GeneratedOpeningDirectionSet(_StrictOpeningModel):
    schema_version: Literal["opening-directions/v1"] = "opening-directions/v1"
    directions: list[GeneratedOpeningDirection] = Field(min_length=3, max_length=3)
    selected_id: str = Field(default="", max_length=120)

    @field_validator("selected_id", mode="before")
    @classmethod
    def trim_selected_id(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_direction_ids(self) -> "GeneratedOpeningDirectionSet":
        ids = [direction.id for direction in self.directions]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate_direction_id")
        if self.selected_id and self.selected_id not in ids:
            raise ValueError("selected_direction_not_found")
        return self


def validate_opening_direction_set_primary_tropes(
    directions: OpeningDirectionSet | GeneratedOpeningDirectionSet,
    trope_candidates: Any,
) -> OpeningDirectionSet | GeneratedOpeningDirectionSet:
    candidate_ids = {
        str(item.get("id") or "").strip()
        for item in (trope_candidates if isinstance(trope_candidates, list) else [])
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    for direction in directions.directions:
        if candidate_ids:
            if direction.primary_trope_id not in candidate_ids:
                raise ValueError(f"invalid_primary_trope_id:{direction.id}")
            continue
        if direction.primary_trope_id is not None:
            raise ValueError(f"invalid_primary_trope_id:{direction.id}")
    return directions


class LLMOpeningDirectionGenerator:
    def __init__(
        self,
        *,
        post_json: Callable[..., dict[str, Any]] = post_json_with_retry,
        runtime_resolver: Callable[[str], StageRuntimeSettings] = resolve_stage_runtime,
        model_gateway: RuntimeModelGateway | None = None,
    ) -> None:
        self._model_gateway = model_gateway or _runtime_gateway_for_legacy_injection(
            post_json, runtime_resolver
        )

    def generate(self, brief: OpeningBrief, *, guidance: str = "") -> GeneratedOpeningDirectionSet:
        validated_brief = OpeningBrief.model_validate(brief)
        genre = runtime_novel_type(validated_brief.novel_type_id)
        if genre is None:
            raise ValueError("invalid_novel_type")
        normalized_guidance = guidance.strip()
        if len(normalized_guidance) > 1000:
            raise ValueError("regeneration_guidance_too_long")

        try:
            prompt_context = {
                **novel_type_prompt_context(genre),
                "genre_opening_core_reference": opening_core_reference(genre.id),
                "title_strategy": {
                    "purpose": "book_title_candidates",
                    "guidance": build_book_title_guidance(
                        genre.id,
                        extra_terms=_project_title_keywords(
                            getattr(genre, "keywords", ())
                        ),
                    ),
                },
                "working_title": validated_brief.working_title,
                "idea": validated_brief.idea,
                "author_constraints": list(validated_brief.author_constraints),
                "creative_goals": {"total_words": validated_brief.target_words,
                                   "chapter_words": validated_brief.target_chapter_words,
                                   "meaning": "创作篇幅目标，不是单次输出上限"},
                "regeneration_guidance": normalized_guidance,
            }
            platform = publication_platform_context(
                validated_brief.publication_platform_id, "opening", reader_channel_id=validated_brief.reader_channel_id,
            )
            if platform:
                prompt_context["publication_platform"] = platform
            trope_candidates = prompt_context.get("genre_trope_templates", [])
            system_prompt = (
                "根据给定灵感生成三个明显不同的中文网文故事核心，只返回包含 directions 的 JSON。"
                "每项只能包含 id、title、hook、logline、protagonist_profile、inciting_incident、"
                "protagonist_goal、main_conflict、failure_stakes、growth_path、excitement_point、"
                "target_audience、reader_promise、ending_direction、core_advantage、central_mystery、"
                "initial_drive、opening_promise、primary_trope_id。"
                "logline 必须同时写清主角特点或缺陷、契机、目标和失败后果。"
                "core_advantage 必须填写 name、type、ability、growth_rule、limits、early_payoff；"
                "central_mystery 必须填写 surface_anomaly、hidden_truth、reality_impact、reveal_path；"
                "initial_drive 必须填写 immediate_need、trigger、short_term_goal、failure_stakes、long_term_transition。"
                "题材参考只用于启发，不能照抄成所有项目的固定设定。"
                "每个 direction.title 都必须是可直接使用的书名候选。"
                "三个候选不能仅替换一个名词；三个候选的卖点组合和表达结构都要有区别。"
                "如有示例，只参考结构，不得照抄。"
                "从给定候选中为每项选择一个 primary_trope_id；候选为空时才返回 null。"
            )
            if platform:
                system_prompt += (
                    "按所选平台和读者频道安排开篇。target_audience 写这本书吸引谁，"
                    "reader_promise 写读者会持续看到的行动和结果，opening_promise 写首章用哪件事兑现其中一部分。"
                    "保持所选题材、作者想写的关系和已给出的创作约束。"
                )
            system_prompt += (
                "字段类型必须遵循输出格式；protagonist_profile 必须是文本，不能是对象。"
                "每个候选简洁表达，避免重复背景说明。输出 JSON Schema："
                + json.dumps(GeneratedOpeningDirectionSet.model_json_schema(), ensure_ascii=False)
            )
            response = self._model_gateway.complete_stage(
                "planner",
                ModelRequest(
                    prompt=json.dumps(prompt_context, ensure_ascii=False),
                    system_prompt=system_prompt,
                    provider="",
                    model="",
                    operation="opening_directions",
                    json_mode=True,
                    # Three full story cores share the budget with reasoning.
                    max_tokens=8192,
                ),
            )
            if not response.ok:
                raise ValueError(response.error or "model_call_failed")
            parsed = parse_json_message_content(
                {"choices": [{"message": {"content": response.text}}]}
            )
            if parsed is None:
                raise ValueError("invalid_json")
            directions = GeneratedOpeningDirectionSet.model_validate(parsed)
            return validate_opening_direction_set_primary_tropes(directions, trope_candidates)
        except Exception as exc:
            if isinstance(exc, ValueError) and str(exc) == "opening_direction_generation_failed":
                raise
            raise ValueError("opening_direction_generation_failed") from exc
