"""Tests for the rolling-outline read/edit API endpoints.

* ``GET /file-projects/{id}/outline/rolling``
  — return the rolling chapter detail rows produced by the volume
  detail workflow.
* ``PUT /file-projects/{id}/outline/rolling-chapter/{n}``
  — manually edit one detail row, stamping ``source="manual"``.

The chapter-window endpoint fills missing nearby plans. The full-volume
workflow is also available.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app
from apps.api.routes import stories as story_routes
from packages.story_core.file_project_store import FileProjectStore


@pytest.fixture
def rolling_api(tmp_path: Path, monkeypatch):
    export_root = tmp_path / "exported-projects"
    monkeypatch.setenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR", str(export_root))
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, export_root


def _seed_minimal_file_project(export_root: Path) -> str:
    """Create a minimal file project on disk and return its project_id."""
    project_dir = export_root / "p-rolling-test"
    project_dir.mkdir(parents=True)
    (project_dir / ".story-system" / "chapters").mkdir(parents=True)
    (project_dir / ".story-system" / "reviews").mkdir(parents=True)
    (project_dir / ".webnovel").mkdir(parents=True)
    (project_dir / "chapters").mkdir()
    project = {
        "project_id": "p-rolling-test",
        "title": "断香炉",
        "active_story_id": "s-file",
        "world_blueprint": {"genre_plugin_ids": ["xuanhuan"]},
        "character_profiles": [],
    }
    state = {
        "story_id": "s-file",
        "current_chapter": 0,
        "world_facts": [],
        "characters": [],
    }
    (project_dir / ".webnovel" / "project.json").write_text(
        json.dumps(project, ensure_ascii=False), encoding="utf-8"
    )
    (project_dir / ".webnovel" / "state.json").write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8"
    )
    (project_dir / ".story-system" / "MASTER_SETTING.json").write_text(
        json.dumps(
            {
                "schema_version": "story-system-master-setting/v1",
                "project": project,
                "state": state,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return "file:p-rolling-test"


def _write_rolling_outline(store: FileProjectStore, numbers: list[int]) -> None:
    """Write saved chapter plans in the rolling format."""
    rolling_path = (
        store.root / ".story-system" / "outline-generation" / "rolling_outline.json"
    )
    rolling_path.parent.mkdir(parents=True, exist_ok=True)
    rolling_path.write_text(
        json.dumps(
            {
                "schema_version": "rolling-outline/v1",
                "chapters": [_outline_row(number) for number in numbers],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _outline_row(number: int) -> dict:
    return {
        "chapter_number": number,
        "title": f"第{number}章",
        "chapter_goal": "林修追查香炉裂纹的来源",
        "core_conflict": "修复香炉会暴露林修的位置",
        "cast": [{"name": "林修", "role": "protagonist", "this_chapter_role": "追查"}],
        "scenes": [
            {"location": "旧宅", "action": "检查香炉", "result": "发现暗纹"},
            {"location": "后巷", "action": "追踪暗纹", "result": "找到线索"},
        ],
        "gain": "获得线索",
        "cost": "暴露行踪",
        "foreshadowing": [],
        "hook": "门外有人敲门",
        "state_delta": "林修掌握新的暗纹位置",
    }


def _save_first_volume(store: FileProjectStore) -> None:
    outline = store.project_outline()
    outline["arcs"] = [{
        "id": "v1", "title": "裂纹", "start_chapter": 1, "end_chapter": 50,
        "goal": "林修查清香炉的来历。",
    }]
    store.update_project_outline(outline)


def test_get_rolling_outline_returns_saved_chapter_details(rolling_api) -> None:
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    _write_rolling_outline(store, [1])

    response = client.get(f"/file-projects/{project_id}/outline/rolling")

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["schema_version"] == "rolling-outline/v1"
    assert payload["chapters"][0]["chapter_number"] == 1
    assert payload["chapters"][0]["chapter_goal"] == "林修追查香炉裂纹的来源"


def test_get_rolling_outline_returns_empty_window_before_first_fill(rolling_api) -> None:
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)

    response = client.get(f"/file-projects/{project_id}/outline/rolling")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "schema_version": "rolling-outline/v1",
        "chapters": [],
    }


def test_start_body_generation_rejects_before_creating_job_when_outline_missing(rolling_api) -> None:
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    _save_first_volume(FileProjectStore(export_root / "p-rolling-test"))

    response = client.post(f"/file-projects/{project_id}/generation-jobs", json={})

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "chapter_outline_required:1"
    jobs_dir = export_root / "p-rolling-test" / ".story-system" / "generation-jobs"
    assert not jobs_dir.exists() or not list(jobs_dir.glob("fgj-*.json"))


def test_legacy_generate_next_rejects_before_body_generation_when_outline_missing(rolling_api) -> None:
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    _save_first_volume(FileProjectStore(export_root / "p-rolling-test"))

    response = client.post(f"/file-projects/{project_id}/generate-next", json={})

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "chapter_outline_required:1"
    candidates_dir = export_root / "p-rolling-test" / ".story-system" / "candidates"
    assert not candidates_dir.exists() or not list(candidates_dir.glob("*.json"))


def test_old_chapter_synopsis_opens_writing_with_three_unplanned_chapters(rolling_api) -> None:
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    _save_first_volume(store)
    summary = "林修发现香灰里有一枚私印。他决定去旧宅找保管人核对。"
    store._write_json(store.story_system_dir / "outline.json", {"chapters": [
        {"number": 1, "title": "灰里的印", "summary": summary},
        {"number": 2, "title": "敲门", "summary": "敲门"},
    ]})
    store._write_json(store.story_system_dir / "outline-generation" / "rolling_fill_log.json", {
        "last_status": "failed", "last_chapter_numbers": [2, 3, 4], "last_error": "planner unavailable",
    })
    root = f"/file-projects/{project_id}"
    outline = client.get(f"{root}/outline").json()
    assert [(row["chapter_number"], row["goal"]) for row in outline["chapters"]] == [(1, summary)]
    workflow = client.get(f"{root}/outline/volume-workflow", params={"target_chapter": 1}).json()
    assert workflow["next_action"] == "generate_prose"
    assert workflow["window_missing_chapters"] == [2, 3, 4]
    packet = store.writing_packet(chapter_number=1)
    assert packet["rolling_fill"]["status"] == "legacy"
    assert packet["next_chapter_outline"]["goal"] == summary
    assert store.rolling_fill_status(2)["status"] == "failed"


def test_put_rolling_chapter_marks_source_manual(rolling_api) -> None:
    """Round 8 Task 8: manual-edit protection.

    After PUT marks chapter 1 as ``source="manual"`` with a custom
    title, the disk file reflects the manual source.
    """
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    _write_rolling_outline(store, [1])
    # Edit chapter 1 (mark as manual with a custom title)
    update = client.put(
        f"/file-projects/{project_id}/outline/rolling-chapter/1",
        json={"title": "OPERATOR 定制章名"},
    )
    assert update.status_code == 200, update.text
    chapter = update.json()["chapter"]
    assert chapter["source"] == "manual"
    assert chapter["title"] == "OPERATOR 定制章名"
    # The disk file reflects the manual source.
    rolling_path = export_root / "p-rolling-test" / ".story-system" / "outline-generation" / "rolling_outline.json"
    on_disk = json.loads(rolling_path.read_text(encoding="utf-8"))
    by_number = {c["chapter_number"]: c for c in on_disk["chapters"]}
    assert by_number[1]["source"] == "manual"
    assert by_number[1]["title"] == "OPERATOR 定制章名"


def test_put_rolling_chapter_returns_422_when_no_rolling_outline(rolling_api) -> None:
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    response = client.put(
        f"/file-projects/{project_id}/outline/rolling-chapter/1",
        json={"title": "no outline yet"},
    )
    assert response.status_code == 422


def test_edit_old_chapter_summary_preserves_contract_without_requiring_scenes(rolling_api) -> None:
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    _save_first_volume(store)
    payoff = {"need": "找到镜芯", "pressure": "掌柜傍晚关门。"}
    path = store.story_system_dir / "outline-generation" / "rolling_outline.json"
    store._write_json(path, {"chapters": [{"chapter_number": 1, "title": "旧镜", "payoff_contract": payoff}]})
    root = f"/file-projects/{project_id}/outline"
    old = client.get(f"{root}/rolling").json()["chapters"][0]
    assert old["has_plot_detail"] and old["scenes"] == []
    renamed = client.put(f"{root}/rolling-chapter/1", json={"title": "镜芯", "base_version": old["edit_version"]})
    assert renamed.status_code == 200, renamed.text
    plot = "林修赶在打烊前翻开镜匣。他认出镜芯上的私印。"
    edited = client.put(f"{root}/rolling-chapter/1", json={"chapter_goal": plot, "base_version": renamed.json()["chapter"]["edit_version"]})
    assert edited.status_code == 200, edited.text
    assert edited.json()["chapter"]["payoff_contract"] == payoff
    assert client.get(f"{root}/rolling").json()["chapters"][0]["chapter_goal"] == plot
    assert store.require_volume_detail_for_prose(1)["next_action"] == "generate_prose"
    assert store.writing_packet(chapter_number=1)["next_chapter_outline"]["chapter_goal"] == plot


def test_put_rolling_chapter_returns_404_for_missing_project(rolling_api) -> None:
    client, _ = rolling_api
    response = client.put(
        "/file-projects/file:does-not-exist/outline/rolling-chapter/1",
        json={"title": "x"},
    )
    assert response.status_code == 404


def test_scene_edit_syncs_all_views_and_rejects_stale_or_invalid_save(rolling_api):
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    _write_rolling_outline(store, [1, 2])
    old_outline = store.project_outline()
    old_outline["chapters"] = [{
        "chapter_number": 1, "title": "旧细纲",
        "must_not_write": ["旧伤不能凭空治愈"],
        "scene_chain": [
            {"location": "旧宅", "action": "检查香炉", "change": "发现暗纹"},
            {"location": "后巷", "action": "追踪暗纹", "change": "找到线索"},
            {"location": "界外", "action": "接下一张维修单", "change": "开启新篇"},
        ],
    }]
    store.update_project_outline(old_outline)
    state_before = (store.webnovel_dir / "state.json").read_bytes()
    first = client.get(f"/file-projects/{project_id}/outline/rolling").json()["chapters"][0]
    scenes = [{"location": "街边", "action": "检查炉子", "result": "找到裂缝"}, {"location": "灶间", "action": "补缝", "result": "火焰稳定"}]
    result = client.put(f"/file-projects/{project_id}/outline/rolling-chapter/1", json={"title": "补炉", "scenes": scenes, "foreshadowing": [], "base_version": first["edit_version"]})
    assert result.status_code == 200, result.text
    rolling = client.get(f"/file-projects/{project_id}/outline/rolling").json()["chapters"]
    assert rolling[0]["scenes"] == scenes and rolling[0]["foreshadowing"] == []
    assert rolling[1]["title"] == "第2章"
    legacy = store.project_outline()["chapters"][0]
    assert legacy["title"] == "补炉" and "检查炉子" in legacy["action"]
    expected_chain = [
        {"location": scene["location"], "action": scene["action"], "change": scene["result"]}
        for scene in scenes
    ]
    assert [
        {key: scene[key] for key in ("location", "action", "change")}
        for scene in legacy["scene_chain"]
    ] == expected_chain
    assert legacy["must_not_write"] == ["旧伤不能凭空治愈"]
    canonical = json.loads((store.story_system_dir / "outline.json").read_text(encoding="utf-8"))
    assert canonical["chapters"][0]["scenes"] == scenes
    assert canonical["chapters"][0]["scene_chain"] == legacy["scene_chain"]
    stale = client.put(f"/file-projects/{project_id}/outline/rolling-chapter/1", json={"title": "覆盖", "base_version": first["edit_version"]})
    assert stale.status_code == 409
    invalid = client.put(f"/file-projects/{project_id}/outline/rolling-chapter/1", json={"scenes": [{"location": "", "action": "", "result": ""}]})
    assert invalid.status_code == 422
    assert store.project_outline()["chapters"][0]["title"] == "补炉"
    assert (store.webnovel_dir / "state.json").read_bytes() == state_before


@pytest.mark.parametrize("submit_all_fields", [False, True], ids=["title-only", "unchanged-scenes"])
def test_title_edit_preserves_emotional_change_and_scene_metadata(rolling_api, submit_all_fields):
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    _write_rolling_outline(store, [1])
    row = _outline_row(1)
    outline = store.project_outline()
    outline["chapters"] = [{
        "chapter_number": 1, "title": row["title"], "emotional_change": "从戒备到信任",
        "scene_chain": [{
            "location": scene["location"], "action": scene["action"], "change": scene["result"],
            "pov": "林修", "goal": "查明裂纹", "obstacle": "旧伤限制行动",
            "next": "与同伴交流线索", "state_delta": {"injury": "旧伤仍在"},
        } for scene in row["scenes"]],
    }]
    store.update_project_outline(outline)
    previous = store.project_outline()["chapters"][0]
    payload = {**row, "title": "新章名"} if submit_all_fields else {"title": "新章名"}
    response = client.put(f"/file-projects/{project_id}/outline/rolling-chapter/1", json=payload)
    assert response.status_code == 200, response.text
    updated = store.project_outline()["chapters"][0]
    assert updated["title"] == "新章名"
    assert updated["emotional_change"] == previous["emotional_change"]
    assert updated["scene_chain"] == previous["scene_chain"]
    canonical = json.loads((store.story_system_dir / "outline.json").read_text(encoding="utf-8"))
    assert canonical["chapters"][0]["emotional_change"] == previous["emotional_change"]
    assert canonical["chapters"][0]["scene_chain"] == previous["scene_chain"]


def test_scene_edit_rolls_back_all_views_on_failure(rolling_api, monkeypatch):
    from packages.story_core.outline_manual_edit import edit_scene_outline
    from packages.story_core.persistence.snapshot_store import SnapshotStore
    client, export_root = rolling_api
    _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    _write_rolling_outline(store, [1])
    edit_scene_outline(store, 1, {"title": "首次"})
    paths = [store.webnovel_dir / "outline.json", store.story_system_dir / "outline.json", store.story_system_dir / "outline-generation/rolling_outline.json"]
    before = {path: path.read_bytes() for path in paths}
    replace = SnapshotStore._replace_file
    failed = False
    def fail_once(source, target):
        nonlocal failed
        if Path(target) == paths[1] and not failed:
            failed = True
            raise OSError("simulated disk failure")
        replace(source, target)
    monkeypatch.setattr(SnapshotStore, "_replace_file", staticmethod(fail_once))
    with pytest.raises(OSError):
        edit_scene_outline(store, 1, {"title": "不能半保存"})
    assert {path: path.read_bytes() for path in paths} == before


def test_completion_checks_require_evidence_and_invalidate_after_prose_changes(rolling_api):
    client, export_root = rolling_api
    project_id = _seed_minimal_file_project(export_root)
    store = FileProjectStore(export_root / "p-rolling-test")
    state = store.state()
    state["current_chapter"] = 1
    store._write_json_atomic(store.webnovel_dir / "state.json", state)
    body_path = store.root / "chapters/0001.md"
    body_path.write_text("原来的正文。", encoding="utf-8")
    store._write_json_atomic(store.story_system_dir / "chapters/0001.json", {"chapter_number": 1, "chapter_title": "已有章", "body_path": "chapters/0001.md"})
    outline = store.project_outline()
    outline["overall"]["protagonist_goal"] = "修好旧炉"
    store.update_project_outline(outline)
    route = f"/file-projects/{project_id}/outline/ending-audit"
    audit = client.get(route).json()
    row = next(item for item in audit["items"] if item["title"] == "主角长期目标")
    payload = {"base_version": audit["version"], "item": {**row, "disposition": "resolved", "note": "炉子已修好。"}}
    assert client.put(route, json=payload).status_code == 422
    payload["item"]["chapter"] = 1
    state_before = (store.webnovel_dir / "state.json").read_bytes()
    saved = client.put(route, json=payload)
    assert saved.status_code == 200, saved.text
    assert next(item for item in saved.json()["items"] if item["id"] == row["id"])["disposition"] == "resolved"
    assert client.put(route, json=payload).status_code == 409
    body_path.write_text("正文已被修订。", encoding="utf-8")
    fresh = client.get(route).json()
    assert next(item for item in fresh["items"] if item["id"] == row["id"])["disposition"] == "pending"
    assert (store.webnovel_dir / "state.json").read_bytes() == state_before
    assert body_path.read_text(encoding="utf-8") == "正文已被修订。"
