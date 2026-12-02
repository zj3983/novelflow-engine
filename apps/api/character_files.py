"""Readable character files for the workbench's folder view."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from typing import Any

from packages.story_core.character_profiles import merge_character_alias_cards, merge_character_profile
from packages.story_core.file_project_store import FileProjectStore
from packages.story_core.outline_markdown_sync import _write_text_atomic


DIRECTORY = Path("设定集", "人物卡")
FOLDERS = json.loads(
    (Path(__file__).resolve().parents[1] / "web/lib/character-folders.json").read_text(encoding="utf-8")
)
_MARKER = "<!-- NovelFlow character "


def sync_character_files(store: FileProjectStore) -> dict[str, Any]:
    project = store.project()
    profiles = project.get("character_profiles", [])
    cards = {entry["name"]: entry for entry in profiles if entry.get("name")}
    saved_state = {card["name"]: card for card in store.persisted_state().get("characters") or []
                   if isinstance(card, dict) and card.get("name")}
    for state in store.state().get("characters", []):
        name = store._canonical_character_name(state["name"], profiles)
        card = merge_character_profile(saved_state.get(state["name"], {}), cards.get(name, {}))
        # The workbench can suggest a full portrait for an empty card. Only
        # project its runtime state and classification into the author's files.
        for key in ("importance", "narrative_function", "first_appearance_chapter", "latest_chapter",
                    "current_state", "real_state", "game_state", "game_id"):
            if state.get(key):
                card[key] = state[key]
        cards[name] = {**card, "name": name}

    directory = store.root / DIRECTORY
    preserved: list[str] = []
    count = 0
    for card in merge_character_alias_cards(cards.values()):
        folder = _folder_title(card)
        body = _character_markdown(card, folder, project.get("relationship_graph", []))
        if _sync_card(directory, folder, card["name"], body, preserved):
            count += 1
    return {"directory": DIRECTORY.as_posix(), "count": count, "preserved": preserved}


def _folder_title(card: dict) -> str:
    narrative, importance = card.get("narrative_function"), card.get("importance")
    legacy = ""
    if narrative in (None, "other") and importance in (None, "supporting"):
        legacy = re.sub(r"[-\s]+", "_", str(card.get("character_tier") or card.get("role") or "").strip().lower())
    for folder in FOLDERS:
        if narrative in folder["matches"] or importance in folder["matches"] or legacy in folder.get("legacy", []):
            return folder["title"]
    return FOLDERS[-1]["title"]


def _sync_card(directory: Path, folder: str, name: str, body: str, preserved: list[str]) -> bool:
    filename = _filename(name)
    target = directory / folder / filename
    owner = _MARKER + sha256(name.encode()).hexdigest() + " "
    text = owner + sha256(body.encode()).hexdigest() + " -->\n" + body
    existing = _managed_content(target, owner)
    if existing is None:
        preserved.append(target.relative_to(directory).as_posix())
        return False
    if existing != text.encode():
        _write_text_atomic(target, text)
    for entry in FOLDERS:
        previous = directory / entry["title"] / filename
        if previous == target or not previous.is_file():
            continue
        if _managed_content(previous, owner) is None:
            preserved.append(previous.relative_to(directory).as_posix())
        else:
            previous.unlink()
    return True


def _managed_content(path: Path, owner: str) -> bytes | None:
    """Return empty bytes for a new file, or None for a file the author controls."""
    if path.resolve() != path:
        return None
    if not path.exists():
        return b""
    if not path.is_file():
        return None
    data = path.read_bytes().replace(b"\r\n", b"\n")
    header, _, body = data.partition(b"\n")
    expected = f"{owner}{sha256(body).hexdigest()} -->".encode()
    return data if header == expected else None


def _filename(name: str) -> str:
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:60]
    if PureWindowsPath(stem).is_reserved():
        stem = "_" + stem
    if stem != name or not stem:
        stem = f"{stem or '人物'}-{sha256(name.encode()).hexdigest()[:10]}"
    return f"{stem}.md"


def _character_markdown(card: dict, folder: str, graph: list[dict]) -> str:
    name = card["name"]
    identity = card.get("identity_profile") or {}
    drive = card.get("story_drive") or {}
    performance = card.get("performance_profile") or {}
    life = card.get("current_life_profile") or {}
    appearance = card.get("first_appearance_chapter") or card.get("first_appearance")
    last_seen = card.get("latest_chapter") or card.get("last_appearance_chapter")
    portrait = card.get("personality_portrait") or {}
    role = card.get("role") or ""
    role_labels = {"protagonist": "主角", "supporting": "配角", "major_supporting": "重要配角",
                   "early_antagonist": "前期反派", "stage_antagonist": "阶段反派", "long_term_antagonist": "长期反派"}
    lines = [f"# {name}", "", f"归档文件夹：{folder}"]
    sections = {
        "基本身份": {
            "身份": identity.get("current_identity") or role_labels.get(role, role), "别名": identity.get("aliases"),
            "年龄": identity.get("age"), "性别": identity.get("gender"), "出身": identity.get("origin"),
            "职业": identity.get("occupation"), "所属势力": identity.get("affiliation"), "游戏名": card.get("game_id"),
            "首次出场": f"第 {appearance} 章" if appearance else "", "最近出场": f"第 {last_seen} 章" if last_seen else "",
        },
        "性格与动机": {
            "性格": portrait.get("temperament", {}).get("core_traits"), "软肋": portrait.get("psychology", {}).get("fear"),
            "长期目标": drive.get("long_term_goal"), "核心动机": drive.get("motivation") or card.get("core_motivation"),
            "主要冲突": drive.get("main_conflict_reason"), "隐藏信息": drive.get("hidden_matters"),
            "失败代价": drive.get("failure_stakes"), "说话方式": performance.get("speech_style"),
            "行动方式": performance.get("action_style"), "对白示例": card.get("dialogue_examples"),
        },
        "当前状态": {
            "当前目标": drive.get("immediate_goal") or card.get("goals"), "眼前麻烦": life.get("immediate_problem"),
            "所在位置": card.get("location") or card.get("current_location") or life.get("residence"),
            "能力与资源": life.get("resources_and_ability"), "权限范围": life.get("authority_scope"),
            "剧情作用": card.get("story_function"), "状态记录": card.get("current_state"),
            "现实状态": card.get("real_state"), "游戏状态": card.get("game_state"),
        },
        "人物关系": {
            "关系": [" · ".join(filter(None, (
                edge["target"] if edge.get("source") == name else edge["source"],
                edge.get("relation_type"), edge.get("current_state"), edge.get("history"), edge.get("shared_interest_or_conflict"),
            ))) for edge in graph if name in (edge.get("source"), edge.get("target"))],
        },
    }
    for heading, fields in sections.items():
        rows = []
        for label, value in fields.items():
            if isinstance(value, list):
                items = [text for item in value if (text := _field_text(item))]
                if items:
                    rows.append(f"- {label}")
                    rows.extend(f"  - {text}" for text in items)
            elif rendered := _field_text(value):
                rows.append(f"- {label}：{rendered}")
        if rows:
            lines.extend(["", f"## {heading}", "", *rows])
    return "\n".join(lines) + "\n"


def _field_text(value: Any) -> str:
    if isinstance(value, dict):
        labels = {
            "current": "当前", "summary": "摘要", "recent_changes": "近期变化", "chapter": "章节",
            "last_appearance_chapter": "最近出场章节", "fact": "记录", "realm": "修为境界",
            "location": "位置", "emotion": "情绪", "level": "等级", "game_id": "游戏名",
        }
        return "；".join(f"{labels.get(key, key)}：{text}" for key, item in value.items() if (text := _field_text(item)))
    if isinstance(value, list):
        return "、".join(text for item in value if (text := _field_text(item)))
    return "" if value is None else str(value).strip()
