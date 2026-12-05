"""Source passages and the common memory section for one chapter's agents."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from packages.story_core.memory import rank_memory_entries
from packages.story_core.models import MemoryIndexEntry
from packages.story_core.persistence.chapter_store import ChapterStore
from packages.story_core.context.chapter_scope import scope_chapter_memory
from packages.story_core.context.prose_search import matching_passage, search_confirmed_prose, search_terms


def prepare_chapter_reading(root: Path, snapshot: dict, state: dict, stale: set[int], query: str, reference: str) -> None:
    store = ChapterStore(root)
    as_of = snapshot["as_of_chapter"]
    reading = {"previous_chapter": as_of, "tail": "", "summary": "", "related": []}
    snapshot["reading"] = reading
    if as_of > 0 and as_of not in stale:
        previous = store.read_chapter(as_of, default={})
        saved = previous.get("chapter_summary") or next(
            (entry for entry in state.get("chapter_summaries", []) if entry.get("chapter_number") == as_of), {})
        reading["summary"] = str(saved.get("summary") or previous.get("summary") or "") if isinstance(saved, dict) else str(saved)
        body = previous.get("body") or previous.get("tail") or ""
        reading["tail"] = _closing_passage(body)
    focus = scope_chapter_memory(snapshot, query, reading["tail"], stale, reference)
    if as_of < 2 or not focus:
        return
    hits = search_confirmed_prose(store, focus, through=as_of - 1, stale=stale)
    reading["related"] = hits
    if len(hits) >= 4:
        return
    excluded = {row["chapter_number"] for row in hits} | stale
    rows = {row["chapter_number"]: row for row in [
        *(state.get("chapter_summaries") or []), *(state.get("memory_index") or [])
    ] if isinstance(row, dict) and isinstance(row.get("chapter_number"), int)
        and 0 < row["chapter_number"] < as_of and row["chapter_number"] not in excluded}
    entries = [MemoryIndexEntry.model_validate(row) for row in rows.values()]
    for entry in rank_memory_entries(entries, focus, limit=4 - len(hits), related_only=True):
        body = store.read_chapter_body(entry.chapter_number) or ""
        excerpt = matching_passage(body, search_terms(focus))
        reading["related"].append({
            "chapter_number": entry.chapter_number, "title": entry.chapter_title,
            "source": "chapter_body" if excerpt else "memory_index",
            "text": excerpt or (entry.summary or "；".join(entry.facts))[:500],
        })


def _closing_passage(body: str, limit: int = 1600) -> str:
    scene = re.split(r"(?m)^\s*(?:\*{3,}|-{3,}|＊{3,})\s*$", body.strip())[-1].strip()
    if len(scene) <= limit:
        return scene
    start = len(scene) - limit
    boundary = re.search(r"[\n。！？!?][”’」』]?", scene[start:])
    return scene[start + boundary.end():].lstrip() if boundary and boundary.end() < limit else scene[-limit:]


def seal_chapter_brief(snapshot: dict[str, Any], plan: dict, requirements: list[str]) -> None:
    reading = snapshot["reading"]
    as_of = snapshot["as_of_chapter"]
    lines = [f"## 第{as_of + 1}章章前资料（截至第{as_of}章定稿）"]
    if snapshot["stale_base_state"] or (snapshot["historical_rewrite"] and not snapshot["bounded_state_available"]):
        lines.append("章前状态有缺口，缺证据的状态留待核实。")
    if reading["tail"]:
        lines.append(f"上章末尾 · 第{as_of}章原文\n{reading['tail']}")
    if reading["summary"]:
        lines.append(f"第{as_of}章摘要（索引参考）\n{reading['summary']}")
    for item in reading["related"]:
        label = "原文" if item["source"] == "chapter_body" else "索引参考，缺少对应原文"
        lines.append(f"相关旧事 · 第{item['chapter_number']}章《{item['title']}》 · {label}\n{item['text']}")
    for fact in snapshot["facts"]:
        label = "已确认" if fact.get("authority") == "confirmed" else "上下文参考"
        source = fact.get("chapter_number")
        origin = f"第{source}章" if source is not None else fact["source"]
        lines.append(f"[{label} · {origin}] {fact['subject']} {fact['field']} · {fact['value']}"
                     + (f"\n原句　{fact['evidence']}" if fact.get("evidence") else ""))
    for label, values in (("世界规则", snapshot["world_rules"]), ("章前关系", snapshot["relationships"]),
                          ("时间线", snapshot["timeline"]), ("伏笔", snapshot["foreshadowing"])):
        if values:
            lines.append(label + "\n" + json.dumps(values, ensure_ascii=False, separators=(",", ":")))
    if snapshot.get("item_features"):
        lines.append("物件及其特征\n" + "\n".join(
            f"{owner}：{'、'.join(names)}" for owner, names in snapshot["item_features"].items()))
    if plan:
        lines.append("本章已采用的细纲（待写）\n" + json.dumps(plan, ensure_ascii=False, separators=(",", ":")))
    if requirements:
        lines.append("作者要求\n" + "\n".join(requirements))
    snapshot["author_requirements"] = requirements
    snapshot["chapter_brief"] = "\n\n".join(lines)
    fingerprint = json.dumps({k: snapshot[k] for k in ("chapter_brief", "characters", "entities", "scene_rules", "state_source")},
                             ensure_ascii=False, sort_keys=True)
    snapshot["chapter_brief_id"] = hashlib.sha256(fingerprint.encode()).hexdigest()[:16]
