"""Director prompt assembly for the modular agent.

The director prompt is built only from the typed
``DirectorContext`` (Task 3) — no project root, no orchestrator
state, no legacy ``StoryState`` reach-around. The renderer
covers the eight questions every chapter plan must answer:
chapter goal, opening state, ordered scene beats, cause and
effect, character decisions, information boundaries, ending
state, hook, and entity requirements.
"""

from __future__ import annotations

import json
from typing import Any

from ..contracts import (
    DirectorArtifact,
    EntityRequirement,
    OutlineExecutionContract,
    SceneBeat,
    SceneCharacterIntent,
)
from ...context.director_context import DirectorContext


def _parse_outline_chapter_number(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, str):
        try:
            number = int(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if number > 0 else None


def outline_chapter_number(entry: dict[str, Any]) -> int | None:
    number = _parse_outline_chapter_number(entry.get("number"))
    if number is not None:
        return number
    return _parse_outline_chapter_number(entry.get("chapter_number"))


def _outline_chapter_title(entry: dict[str, Any]) -> str:
    for key in ("title", "chapter_title"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def planned_chapter_title(context: DirectorContext) -> str:
    """Return the last valid title planned for the target chapter."""
    selected = ""
    for entry in context.nearby_outline:
        if not isinstance(entry, dict):
            continue
        if outline_chapter_number(entry) != context.chapter_number:
            continue
        title = _outline_chapter_title(entry)
        if title:
            selected = title
    return selected


def _outline_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _outline_text_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _outline_text_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): item.strip()
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, str) and item.strip()
    }


def build_outline_execution_contract(
    context: DirectorContext,
) -> OutlineExecutionContract | None:
    """Build the target chapter's contract from the trusted outline view.

    The last valid target entry wins, matching the title-lock behavior.  The
    runtime response is intentionally not involved: missing fields simply
    remain empty for old outlines.
    """

    selected: dict[str, Any] | None = None
    for entry in context.nearby_outline:
        if isinstance(entry, dict) and outline_chapter_number(entry) == context.chapter_number:
            selected = entry
    if selected is None:
        return None

    chapter_sop = selected.get("chapter_sop")
    if not isinstance(chapter_sop, dict):
        chapter_sop = {}
    return OutlineExecutionContract(
        chapter_number=context.chapter_number,
        core_conflict=_outline_text(selected.get("core_conflict"))
        or _outline_text(selected.get("obstacle")),
        gain=_outline_text(selected.get("gain")) or _outline_text(selected.get("payoff")),
        cost=_outline_text(selected.get("cost")),
        emotional_change=_outline_text(selected.get("emotional_change")),
        state_delta=_outline_text(selected.get("state_delta")),
        planned_hook=_outline_text(chapter_sop.get("ending_hook"))
        or _outline_text(selected.get("hook"))
        or _outline_text(selected.get("ending_hook")),
        opening_carry=_outline_text(chapter_sop.get("opening_carry"))
        or _outline_text(selected.get("opening_carry")),
        mid_feedback=_outline_text(chapter_sop.get("mid_feedback")),
        planned_turn=_outline_text(chapter_sop.get("turn")),
        payoff_contract=_outline_text_map(selected.get("payoff_contract")),
        must_include=_outline_text_list(selected.get("must_include")),
        must_not_write=_outline_text_list(selected.get("must_not_write")),
    )


def _render_volume(context: DirectorContext) -> str:
    if not context.volume:
        return ""
    return (
        f"## 当前卷\n"
        f"卷 {context.volume.get('id', '?')} · {context.volume.get('title', '?')}\n"
        f"章节范围：{context.volume.get('chapter_range', [])}\n"
        f"卷摘要：{context.volume.get('summary', '')}"
    )


def _render_nearby_outline(context: DirectorContext) -> str:
    if not context.nearby_outline:
        return ""
    boundary_lines: list[str] = []
    target_lines: list[str] = []
    for entry in context.nearby_outline:
        if not isinstance(entry, dict):
            continue
        number = outline_chapter_number(entry)
        if number is None:
            continue
        title = _outline_chapter_title(entry)
        summary = _outline_text(entry.get("summary")) or _outline_text(entry.get("chapter_goal"))
        goal = _outline_text(entry.get("goal")) or _outline_text(entry.get("chapter_goal"))
        obstacle = _outline_text(entry.get("obstacle"))
        action = _outline_text(entry.get("action"))
        line = f"- 第{number}章 {title}：{summary}"
        detail = " · ".join(
            part for part in (goal, obstacle, action) if isinstance(part, str) and part.strip()
        )
        if detail:
            line = f"{line}（{detail}）"
        if number == context.chapter_number:
            contract = build_outline_execution_contract(context)
            if contract is None:
                target_lines.append(line)
            else:
                target_lines.extend(
                    [
                        "## 本章上游细纲合同",
                        f"本章目标：{summary or goal}",
                        f"核心冲突：{contract.core_conflict}",
                        f"本章必须获得：{contract.gain}",
                        f"本章已确定的成本：{contract.cost or '无新增代价'}",
                        f"本章情绪方向：{contract.emotional_change or '依人物处境自然变化，不默认升级紧张'}",
                        f"目标状态变化：{contract.state_delta}",
                        f"开场承接：{contract.opening_carry}",
                        f"中段反馈：{contract.mid_feedback}",
                        f"计划转折：{contract.planned_turn}",
                        f"计划章末钩子：{contract.planned_hook}",
                        f"收益合同：{contract.payoff_contract}",
                        *(["本章必写，逐项落实到场景：" + "；".join(contract.must_include)] if contract.must_include else []),
                        f"禁止提前写：{'；'.join(contract.must_not_write)}",
                        "Director 只能把本合同展开为 2–5 个可执行 Scene Beats，不得重新决定剧情方向；"
                        "不得改变核心收益、代价、状态变化，也不得用无关钩子替换计划章末钩子。",
                        "区分已有伤势、正常时间或资源成本与新增危机；保留旧伤不等于伤势必须恶化。不得为教学、交接、休整或兑现成果擅加死亡威胁。场景可以缓和、建立信任或让成果落地。",
                        "这一边界同时约束 action、conflict、character_intents、emotional_turn 和 next_pressure。"
                        "不得把上游的耐心教学仅写进说明，却在这些执行字段里安排威吓、羞辱、强制服从或持续惊慌。"
                        "教学中的困难可来自不会操作、误判与复核，获得方法后应允许反应缓和。",
                    ]
                )
        else:
            compact: list[str] = []
            state_delta = _outline_text(entry.get("state_delta"))
            opening_carry = _outline_text(entry.get("opening_carry"))
            chapter_sop = entry.get("chapter_sop")
            chapter_sop = chapter_sop if isinstance(chapter_sop, dict) else {}
            if isinstance(chapter_sop, dict):
                opening_carry = _outline_text(chapter_sop.get("opening_carry")) or opening_carry
            ending_hook = _outline_text(entry.get("ending_hook"))
            hook = _outline_text(entry.get("hook"))
            for label, value in (
                ("状态变化", state_delta),
                ("承接", opening_carry),
                ("章末钩子", _outline_text(chapter_sop.get("ending_hook")) or ending_hook or hook),
            ):
                if value:
                    compact.append(f"{label}：{value}")
            if compact:
                line += "｜" + "；".join(compact)
            boundary_lines.append(line)
            adjacent_sop = entry.get("chapter_sop")
            adjacent_sop = adjacent_sop if isinstance(adjacent_sop, dict) else {}
            for key, label in (("opening_carry", "开场承接"), ("state_delta", "状态变化")):
                value = entry.get(key) or adjacent_sop.get(key)
                if value:
                    boundary_lines.append(f"  {label}：{value}")
            adjacent_hook = (
                adjacent_sop.get("ending_hook")
                or entry.get("hook")
                or entry.get("ending_hook")
            )
            if adjacent_hook:
                boundary_lines.append(f"  章末钩子：{adjacent_hook}")
    sections: list[str] = []
    if target_lines:
        target_contract = build_outline_execution_contract(context)
        target_section = [
            "## 本章细纲（正文内容必须展开为可执行场景计划，不得整段照抄）",
            *target_lines,
        ]
        if target_contract is not None:
            target_section.extend(
                [
                    "",
                    "## 本章上游执行合同（以此约束 Director 与 Writer）",
                    f"核心冲突：{target_contract.core_conflict or '（未提供）'}",
                    f"本章收益：{target_contract.gain or '（未提供）'}",
                    f"本章代价：{target_contract.cost or '（未提供）'}",
                    f"目标状态变化：{target_contract.state_delta or '（未提供）'}",
                    f"开场承接：{target_contract.opening_carry or '（未提供）'}",
                    f"中段反馈：{target_contract.mid_feedback or '（未提供）'}",
                    f"计划转折：{target_contract.planned_turn or '（未提供）'}",
                    f"计划章末钩子：{target_contract.planned_hook or '（未提供）'}",
                ]
            )
            if target_contract.payoff_contract:
                target_section.append(
                    "收益合同："
                    + "；".join(
                        f"{key}={value}"
                        for key, value in target_contract.payoff_contract.items()
                    )
                )
            if target_contract.must_not_write:
                target_section.append(
                    "禁止提前写：" + "；".join(target_contract.must_not_write)
                )
        sections.append("\n".join(target_section))
    if boundary_lines:
        sections.append("## 相邻章节边界\n" + "\n".join(boundary_lines))
    return "\n".join(sections)


def _render_previous_handoff(context: DirectorContext) -> str:
    if context.chapter_brief:
        return context.chapter_brief
    if (
        not context.previous_chapter_summary
        and not context.previous_chapter_tail
        and not context.continuity_ledger
    ):
        return ""
    sections: list[str] = []
    if context.previous_chapter_summary:
        sections.append(f"## 上章总结\n{context.previous_chapter_summary}")
    if context.previous_chapter_tail:
        sections.append(f"## 上章实际收尾\n{context.previous_chapter_tail}")
    if context.continuity_ledger:
        facts = "\n".join(
            f"- {fact.get('subject', '?')} · {fact.get('field', '?')}：{fact.get('value', '?')}"
            for fact in context.continuity_ledger
        )
        sections.append(f"## 连续性事实\n{facts}")
    return "\n".join(sections)


def _render_foreshadowing(context: DirectorContext) -> str:
    if not context.foreshadowing:
        return ""
    items = "\n".join(
        f"- {item.get('text', '?')}"
        + (f"（埋设于第{item.get('planted_chapter')}章）" if item.get("planted_chapter") else "")
        for item in context.foreshadowing
    )
    return f"## 待兑现伏笔\n{items}"


def _render_character_cards(context: DirectorContext) -> str:
    if not context.character_cards:
        return ""
    lines = ["## 候选角色（仅活动角色）"]
    for card in context.character_cards:
        name = card.get("name", "未命名")
        role = card.get("role", "")
        narrative_function = card.get("narrative_function", "")
        location = card.get("location", "")
        state = card.get("current_state", "")
        header = (
            f"- {name}（{role or '?'}"
            + (f" / {narrative_function}" if narrative_function else "")
            + f"）· 位置：{location or '?'} · 状态：{state or '?'}"
        )
        lines.append(header)
        for label, key, fallback_key in (
            ("驱动力", "story_drive", ""),
            ("人格反应", "personality", "personality_portrait"),
            ("表现方式", "performance", "performance_profile"),
            ("关系备注", "relationship_notes", ""),
            ("关系状态", "relationships", ""),
        ):
            value = card.get(key)
            if value in (None, "", [], {}) and fallback_key:
                value = card.get(fallback_key)
            if value not in (None, "", [], {}):
                lines.append(
                    f"  {label}：{json.dumps(value, ensure_ascii=False, separators=(',', ':'))}"
                )
    return "\n".join(lines)


def _render_character_intents(context: DirectorContext) -> str:
    if not context.character_intents:
        return ""
    lines = ["## 人物当前意图（候选压力；planning data，不是 confirmed canon）",
             "可以采用、延后、阻断或让它们互相冲突；不要求所有出场人物都有台词或动作。"]
    lines.append("以下是可取舍的行动提案，不是必须发生的事件。人物的当前目标可以保留，"
                 "但情绪、受阻反应和行动强度必须服从上游细纲的情绪与成本边界；"
                 "不能因提案写了喝止或威胁，就把耐心教学改成逼迫服从。")
    for intent in context.character_intents:
        lines.append(f"- {intent.get('name', '?')}：{intent}")
    lines.append("秘密和未公开信息只能影响角色决策，不能假设其他角色知道。")
    return "\n".join(lines)


def build_director_prompt(
    context: DirectorContext,
) -> str:
    """Render the director's request prompt from a context view.

    The output covers the eight questions every chapter plan
    must answer: chapter goal, opening state, ordered scene
    beats, cause and effect, character decisions, information
    boundaries, ending state, hook, and entity requirements.
    """
    sections: list[str] = [
        "你是小说导演。只能返回 JSON；不要输出任何额外文字。",
        "",
        _render_volume(context),
    ]
    nearby = _render_nearby_outline(context)
    if nearby:
        sections.append(nearby)
    handoff = _render_previous_handoff(context)
    if handoff:
        sections.append(handoff)
    foreshadowing = _render_foreshadowing(context)
    if foreshadowing:
        sections.append(foreshadowing)
    characters = _render_character_cards(context)
    if characters:
        sections.append(characters)
    character_intents = _render_character_intents(context)
    if character_intents:
        sections.append(character_intents)
    if context.rewrite_guidance.strip():
        sections.append(
            "## 本次写作指导（必须落实到场景计划）\n"
            + context.rewrite_guidance.strip()
        )
    locked_title = planned_chapter_title(context)
    if locked_title:
        title_instruction = (
            "## 章节标题（chapter_title）\n"
            "JSON schema 仍需包含 chapter_title。"
            "本章细纲标题已经锁定，原样复制，不得重命名："
            f"{locked_title}"
        )
        output_instruction = (
            "输出 chapter_title 字段、2 至 5 个有因果结果的 scene_beats；"
            "chapter_title 只能复制上述锁定值。"
        )
    else:
        title_instruction = (
            "## 章节标题（chapter_title）\n"
            "给一句不超过 20 字的章节标题，不得把整段细纲当标题；"
            "标题应与 scene_beats 共同表达这一章的关键变化。"
        )
        output_instruction = (
            "输出简短 chapter_title、2 至 5 个有因果结果的 scene_beats；"
            "不得把整段细纲作为 chapter_goal 或标题。"
        )
    sections.extend(
        [
            "## 必须回答的 9 个问题",
            "1. 本章目标（chapter_goal）",
            "2. 开场状态（opening_state）",
            "3. 顺序的场景节拍（scene_beats），每条包含 order/location/purpose/conflict/participants/action/result；可选 emotional_turn/relationship_shift/next_pressure",
            "4. 因果关系（scene_beats 之间的 result 链）",
            "5. 场景先确定 purpose、conflict、participants，再只为真正影响冲突的人生成 character_intents（name/want/target/emotion/move/speech_strategy/withhold/reaction/dramatic_function）",
            "6. 人物意图决定其选择和反应，不是逐条执行命令；允许采用、延后、冲突、失败、误判，也允许沉默、旁观、等待或不行动；不要轮流安排每个人发言。next_pressure可留空，下一步可以是兑现、交接、休息或期待，不要求每场升级危机",
            "7. 信息边界（角色之间不能相互知道的事，写入 scene 描述或备注）",
            "8. 收尾状态（ending_state）",
            "9. 章末钩子（hook）",
            "",
            "## 实体要求（entity_requirements）",
            "列出本章新出现或需要卡片支持的角色/物品/装备/技能/地点/组织/任务/怪物，"
            "kind 仅限：character / item / equipment / technique / location / organization / quest / monster / rule。",
            "每项都要填写 notes，用一两句写清本章身份、用途、已知效果或场景作用；不要只给名称。",
            "物件上的纹样、缺口、颜色等外观特征归入所属物件的 notes。仅在本书将其设定为可独立存在的实体时单列卡片。",
            "",
            title_instruction,
            output_instruction,
            "优先级必须严格保持：OutlineExecutionContract > Character Intent > Director staging。",
            "OutlineExecutionContract 决定本章必须发生的核心冲突、收益、代价、状态变化、兑现合同、禁止提前写入内容和计划章末钩子；Character Intent 只能提供人物压力、阻力、犹豫、误解、关系变化或沉默方式。",
            "Character Intent 是候选压力，不是 required event。可以采用、延后、阻断、让两个意图冲突，或让人物保持沉默；不得因为人物意图改写上游合同字段。",
            "Character proposals are pressures, not commands. A character may stay silent, fail, misread, withdraw, or be deferred to another chapter.",
            "Do not force a love interest to be jealous, an antagonist to attack, or a comic character to joke unless the current trigger makes that behaviour natural.",
            "Do not create round-robin group dialogue. Prefer collisions where two wants cannot both be satisfied.",
        ]
    )
    return "\n\n".join(section for section in sections if section)


def parse_director_response(payload: Any) -> DirectorArtifact:
    """Parse a structured director response into a ``DirectorArtifact``."""
    if not isinstance(payload, dict):
        raise ValueError("director_response_not_dict")
    chapter_number = int(payload.get("chapter_number", 0))
    if chapter_number < 1:
        raise ValueError(f"director_response_missing_chapter_number: {payload!r}")
    beats_in = payload.get("scene_beats") or []
    if not isinstance(beats_in, list) or not beats_in:
        raise ValueError("director_response_missing_scene_beats")
    beats: list[SceneBeat] = []
    for index, beat in enumerate(beats_in):
        if not isinstance(beat, dict):
            continue
        beats.append(
            SceneBeat(
                order=int(beat.get("order", index + 1)),
                location=str(beat.get("location") or ""),
                action=str(beat.get("action") or ""),
                result=str(beat.get("result") or ""),
                purpose=str(beat.get("purpose") or ""),
                conflict=str(beat.get("conflict") or ""),
                participants=[
                    str(item).strip()
                    for item in (beat.get("participants") or [])
                    if str(item).strip()
                ],
                character_intents=[
                    item
                    for item in (beat.get("character_intents") or [])
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                ],
                emotional_turn=str(beat.get("emotional_turn") or ""),
                relationship_shift=str(beat.get("relationship_shift") or ""),
                next_pressure=str(beat.get("next_pressure") or ""),
                ending_pressure=str(beat.get("ending_pressure") or ""),
            )
        )
    requirements_in = payload.get("entity_requirements") or []
    if not isinstance(requirements_in, list):
        requirements_in = []
    requirements: list[EntityRequirement] = []
    for requirement in requirements_in:
        if not isinstance(requirement, dict):
            continue
        kind = str(requirement.get("kind") or "")
        if kind not in {
            "character",
            "item",
            "equipment",
            "technique",
            "location",
            "organization",
            "quest",
            "monster",
            "rule",
        }:
            continue
        requirements.append(
            EntityRequirement(
                kind=kind,  # type: ignore[arg-type]
                name=str(requirement.get("name") or ""),
                importance=int(requirement.get("importance", 5) or 5),
                inline_minor=bool(requirement.get("inline_minor", False)),
                notes=str(requirement.get("notes") or ""),
            )
        )
    return DirectorArtifact(
        chapter_number=chapter_number,
        chapter_title=str(payload.get("chapter_title") or ""),
        chapter_goal=str(payload.get("chapter_goal") or ""),
        opening_state=str(payload.get("opening_state") or ""),
        scene_beats=beats,
        ending_state=str(payload.get("ending_state") or ""),
        hook=str(payload.get("hook") or ""),
        entity_requirements=requirements,
    )


__all__ = [
    "build_outline_execution_contract",
    "build_director_prompt",
    "build_outline_execution_contract",
    "outline_chapter_number",
    "parse_director_response",
    "planned_chapter_title",
]
