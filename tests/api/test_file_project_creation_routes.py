import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app
from apps.api.routes import file_projects as file_project_routes
from apps.api.routes import stories as story_routes
from packages.story_core.chapter_seed import build_chapter_seed
from packages.story_core import file_project_creation
from packages.story_core.file_project_store import FileProjectStore
from packages.story_core.models import NovelProject, StoryState
from packages.story_core.novel_type_library import NovelTypeLibrary
from packages.story_core.novel_type_catalog import novel_type_prompt_context, runtime_novel_type
from packages.story_core.opening_directions import LLMOpeningDirectionGenerator
from packages.story_core.runtime_config import StageRuntimeSettings
from packages.story_core.skill_packs import get_skill_pack, skill_module_key


@pytest.fixture
def creation_api(tmp_path: Path, monkeypatch):
    export_root = tmp_path / "exported-projects"
    legacy_create = Mock(side_effect=AssertionError("legacy SQLite project creation called"))
    monkeypatch.setenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR", str(export_root))
    monkeypatch.setattr(story_routes.store, "create_project", legacy_create)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, export_root, legacy_create


def test_blank_file_project_creation_returns_201_and_is_readable(creation_api):
    client, export_root, legacy_create = creation_api

    response = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Blank Route Project", "novel_type_id": "urban"},
    )

    assert response.status_code == 201
    project = response.json()
    assert project["project_id"].startswith("file:p-")
    assert project["storage_source"] == "file"
    assert project["publication_platform"] is None
    assert project["next_path"] == f"/projects/{quote(project['project_id'], safe='')}/setup"
    assert Path(project["source_path"]).parent == export_root
    assert client.get(f"/file-projects/{project['project_id']}").json() == {
        key: value for key, value in project.items() if key != "next_path"
    }
    legacy_create.assert_not_called()


@pytest.mark.parametrize(("mode", "platform_id", "platform_name", "channel_id", "channel_name"), [
    ("inspiration", "jjwxc", "晋江文学城", "female", "女频"),
    ("blank", "qidian", "起点中文网", "male", "男频"),
])
def test_creation_saves_platform_channel_and_chapter_length(creation_api, mode, platform_id, platform_name, channel_id, channel_name):
    client, _, _ = creation_api
    catalog = client.get("/publication-platforms").json()
    assert {platform["id"] for platform in catalog} == {"fanqie", "qidian", "jjwxc", "qimao"}
    assert len({platform["example"] for platform in catalog if platform["example"].strip()}) == 4
    assert all(len(platform["opening_chapters"]) == 3 for platform in catalog)
    assert all(platform["reader_focus"]["male"] != platform["reader_focus"]["female"] for platform in catalog)

    created = client.post("/file-projects", json={
        "mode": mode,
        "title": "平台定位测试",
        "novel_type_id": "urban",
        "publication_platform_id": platform_id,
        "reader_channel_id": channel_id,
        "target_chapter_words": 2200,
        "idea": "接线员收到明天的求救" if mode == "inspiration" else "",
    })
    assert created.status_code == 201, created.text
    url = f"/file-projects/{created.json()['project_id']}"
    project = client.get(url).json()
    assert project["publication_platform"]["name"] == platform_name
    assert project["publication_platform_id"] == platform_id
    assert project["reader_channel"] == {"id": channel_id, "name": channel_name}
    assert project["target_chapter_words"] == 2200
    assert project["world_blueprint"]["genre_plugin_ids"] == ["urban"]
    assert client.get(f"{url}/opening-directions").json()["brief"]["publication_platform_id"] == platform_id

    webnovel_dir = Path(project["source_path"]) / ".webnovel"
    for filename in ("project.json", "opening_brief.json"):
        data = json.loads((webnovel_dir / filename).read_text(encoding="utf-8"))
        assert data["publication_platform_id"] == platform_id
        assert data["reader_channel_id"] == channel_id
        assert data["target_chapter_words"] == 2200


@pytest.mark.parametrize("field", ["publication_platform_id", "reader_channel_id"])
def test_creation_rejects_unknown_publication_target(creation_api, field):
    client, export_root, _ = creation_api
    response = client.post("/file-projects", json={
        "mode": "blank",
        "title": "平台定位测试",
        "novel_type_id": "urban",
        field: "unknown",
    })
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    assert not export_root.exists() or not any(export_root.iterdir())


def test_file_project_creation_accepts_narrative_enhancement_request(creation_api):
    client, _, legacy_create = creation_api

    response = client.post(
        "/file-projects",
        json={
            "mode": "blank",
            "title": "Commercial Route Project",
            "novel_type_id": "urban",
            "narrative_enhancement_ids": ["commercial-shuangwen"],
        },
    )

    assert response.status_code == 201, response.text
    project = response.json()
    pack = get_skill_pack("commercial-shuangwen")
    assert pack is not None
    expected_module_ids = [skill_module_key(pack.skill_id, module.module_id) for module in pack.modules]
    assert project["enabled_skill_ids"] == ["commercial-shuangwen"]
    assert project["enabled_skill_module_ids"] == expected_module_ids
    state = FileProjectStore(Path(project["source_path"])).state()
    assert state["enabled_skill_ids"] == ["commercial-shuangwen"]
    assert state["enabled_skill_module_ids"] == expected_module_ids
    legacy_create.assert_not_called()


def test_file_project_creation_rejects_unknown_narrative_enhancement(creation_api):
    client, export_root, legacy_create = creation_api

    response = client.post(
        "/file-projects",
        json={
            "mode": "blank",
            "title": "Unknown Enhancement",
            "novel_type_id": "urban",
            "narrative_enhancement_ids": ["unknown-method"],
        },
    )

    assert response.status_code == 422
    assert "unknown_narrative_enhancement_id:unknown-method" in response.text
    assert not export_root.exists() or list(export_root.iterdir()) == []
    legacy_create.assert_not_called()


def test_file_project_creation_rejects_incomplete_narrative_enhancement(
    creation_api,
    monkeypatch,
):
    client, export_root, legacy_create = creation_api
    incomplete_pack = SimpleNamespace(
        skill_id="commercial-shuangwen",
        modules=[SimpleNamespace(module_id="plot-engine")],
    )
    monkeypatch.setattr(
        file_project_creation,
        "get_skill_pack",
        lambda _skill_id: incomplete_pack,
    )

    response = client.post(
        "/file-projects",
        json={
            "mode": "blank",
            "title": "Incomplete Enhancement",
            "novel_type_id": "urban",
            "narrative_enhancement_ids": ["commercial-shuangwen"],
        },
    )

    assert response.status_code == 422
    assert (
        "narrative_enhancement_incomplete:commercial-shuangwen:missing_modules:"
        in response.text
    )
    assert not export_root.exists() or list(export_root.iterdir()) == []
    legacy_create.assert_not_called()


def test_file_project_creation_rejects_narrative_enhancement_purpose_mismatch(
    creation_api,
    monkeypatch,
):
    client, export_root, legacy_create = creation_api
    purposes = {
        "plot-engine": ["outline"],
        "chapter-sop": ["chapter_plan"],
        "writer-execution": ["writer", "reviewer"],
        "review-checklist": ["reviewer"],
        "genre-examples": ["outline", "chapter_plan", "writer"],
    }
    mismatched_pack = SimpleNamespace(
        skill_id="commercial-shuangwen",
        modules=[
            SimpleNamespace(module_id=module_id, purposes=module_purposes)
            for module_id, module_purposes in purposes.items()
        ],
    )
    monkeypatch.setattr(
        file_project_creation,
        "get_skill_pack",
        lambda _skill_id: mismatched_pack,
    )

    response = client.post(
        "/file-projects",
        json={
            "mode": "blank",
            "title": "Purpose Mismatch",
            "novel_type_id": "urban",
            "narrative_enhancement_ids": ["commercial-shuangwen"],
        },
    )

    assert response.status_code == 422
    assert (
        "narrative_enhancement_incomplete:commercial-shuangwen:"
        "invalid_module_purposes:writer-execution:unexpected=reviewer"
        in response.text
    )
    assert not export_root.exists() or list(export_root.iterdir()) == []
    legacy_create.assert_not_called()


def test_file_project_response_exposes_sanitized_continuation_boundary(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "续写项目", "novel_type_id": "xuanhuan"},
    ).json()
    root = Path(created["source_path"])
    project_path = root / ".webnovel" / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project["continuation"] = {
        "start_after_chapter": 141,
        "source_path": "C:/private/original.txt",
        "session_id": "private-session",
    }
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    response = client.get(f"/file-projects/{created['project_id']}")

    assert response.status_code == 200
    assert response.json()["continuation"] == {"start_after_chapter": 141}


def test_file_project_world_enrichment_completes_opening_environment(creation_api, monkeypatch):
    """HR2 (Round 11): the legacy ``/enrich-world`` route now delegates
    to the world-build job entry point and returns the job envelope,
    not the synchronous project payload.  A client that wants the
    ``pipeline_stage == "environment_ready"`` state has to wait for the
    job to finish, then re-read the project.  The semantic the
    pre-existing test was checking (synchronous world_summary write)
    is still correct, only the path is now async.
    """
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "开书流程测试", "novel_type_id": "urban"},
    ).json()

    captured: dict[str, object] = {}

    def fake_enrich(project: NovelProject, progress_callback=None) -> NovelProject:
        assert project.title == "开书流程测试"
        if progress_callback is not None:
            progress_callback({
                "module_id": "core_rules",
                "title": "核心规则",
                "status": "completed",
            })
            progress_callback({
                "module_id": "core_rules",
                "title": "核心规则",
                "status": "completed",
                "artifact": {
                    "module_id": "core_rules",
                    "title": "核心规则",
                    "status": "completed",
                    "fields": ["world_rules"],
                    "output": {"world_rules": ["模块生成规则"]},
                },
            })
        enriched = project.model_copy(
            update={
                "world_summary": "一座所有承诺都会留下公开记录的现代城市。",
                "world_blueprint": {
                    **project.world_blueprint,
                    "premise": "承诺记录可以被追查，但不能被删除。",
                    "current_arc": "主角收到一条迟到了三年的回复。",
                },
            }
        )
        captured["enriched"] = enriched
        return enriched

    monkeypatch.setattr(file_project_routes, "enrich_project_world", fake_enrich)

    # Stub the job's _start to also expose the ``progress_callback``
    # we want the background loop to call; the route itself only
    # enqueues and returns the job envelope.
    started_jobs: list[str] = []

    def fake_start(project_id: str) -> dict[str, object]:
        from apps.api.routes import file_projects as fp

        job_id = "wbg-stub-from-enrich"
        started_jobs.append(job_id)
        with fp._world_build_jobs_lock:
            fp._world_build_jobs[job_id] = {
                "schema_version": "world-build-job/v1",
                "job_id": job_id,
                "project_id": project_id,
                "status": "queued",
                "progress": "等待构建核心规则",
                "active_module_id": "core_rules",
                "active_module_title": "核心规则",
                "active_module_status": "queued",
                "error": "",
                "created_at": "2025-01-01T00:00:00+00:00",
                "updated_at": "2025-01-01T00:00:00+00:00",
                "project_revision": "",
                "_project_root": str(
                    Path(created["source_path"])
                ),
            }
            fp._active_world_build_jobs[
                project_id.replace("file:", "")
            ] = job_id
        # Run the job loop inline so the test can synchronously observe
        # the final state without a real executor.
        fp._run_world_build_job(job_id, project_id)
        with fp._world_build_jobs_lock:
            return fp._world_build_job_response(fp._world_build_jobs[job_id])

    monkeypatch.setattr(file_project_routes, "_start_world_build_job", fake_start)

    response = client.post(f"/file-projects/{created['project_id']}/enrich-world")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed"
    assert body["job_id"] == "wbg-stub-from-enrich"
    # The job's "completed" status means the world_blueprint has been
    # written; the client re-reads the project to see the new fields.
    persisted = FileProjectStore(Path(created["source_path"])).project()
    assert persisted["pipeline_stage"] == "environment_ready"
    assert persisted["world_summary"].startswith("一座")
    assert persisted["world_blueprint"]["premise"].startswith("承诺记录")
    # And the model's enriched payload really was applied — captured
    # through the patched ``enrich_project_world`` stub.
    assert "enriched" in captured


def test_file_project_world_enrichment_reports_runtime_failure(creation_api, monkeypatch):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "World failure", "novel_type_id": "urban"},
    ).json()

    def fail_enrich(_project: NovelProject, progress_callback=None) -> NovelProject:
        raise TimeoutError("planner timed out")

    monkeypatch.setattr(file_project_routes, "enrich_project_world", fail_enrich)

    def fake_start(project_id: str) -> dict[str, object]:
        from apps.api.routes import file_projects as fp

        job_id = "wbg-stub-failure"
        with fp._world_build_jobs_lock:
            fp._world_build_jobs[job_id] = {
                "schema_version": "world-build-job/v1",
                "job_id": job_id,
                "project_id": project_id,
                "status": "queued",
                "progress": "等待构建核心规则",
                "active_module_id": "core_rules",
                "active_module_title": "核心规则",
                "active_module_status": "queued",
                "error": "",
                "created_at": "2025-01-01T00:00:00+00:00",
                "updated_at": "2025-01-01T00:00:00+00:00",
                "project_revision": "",
                "_project_root": str(Path(created["source_path"])),
            }
            fp._active_world_build_jobs[project_id.replace("file:", "")] = job_id
        # Run the job loop inline so the test observes the terminal failure
        # without a real executor.
        fp._run_world_build_job(job_id, project_id)
        with fp._world_build_jobs_lock:
            return fp._world_build_job_response(fp._world_build_jobs[job_id])

    monkeypatch.setattr(file_project_routes, "_start_world_build_job", fake_start)

    response = client.post(f"/file-projects/{created['project_id']}/enrich-world")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "failed"
    assert body["job_id"] == "wbg-stub-failure"
    assert body["error"]


def _write_lazy_story_chapters(store: FileProjectStore) -> None:
    chapters_dir = store.story_system_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)
    chapters = [
        {
            "chapter_number": 1,
            "chapter_title": "First signal",
            "body": "alpha beta",
            "chapter_summary": {
                "summary": "The signal arrives.",
                "next_focus": "Trace its source.",
            },
            "quality_report": {"ok": True, "issues": []},
            "simulation_status": {"status": "complete"},
        },
        {
            "chapter_number": 2,
            "chapter_title": "Hidden relay",
            "body": "gamma delta epsilon",
            "chapter_summary": {
                "summary": "The relay is exposed.",
                "next_focus": "Confront its operator.",
            },
            "quality_report": {
                "ok": False,
                "issues": ["The ending lacks a hook."],
                "writing_review": {
                    "pass": False,
                    "summary": "Strengthen the final beat.",
                },
            },
        },
    ]
    for chapter in chapters:
        number = int(chapter["chapter_number"])
        (chapters_dir / f"{number:04d}.json").write_text(
            json.dumps(chapter, ensure_ascii=False),
            encoding="utf-8",
        )


def test_file_story_overview_returns_lightweight_chapter_index_without_hydration(
    creation_api,
    monkeypatch,
):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Lazy overview", "novel_type_id": "urban"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    project_path = store.webnovel_dir / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project["seed_outline"] = "A buried transmitter wakes beneath the city."
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    state_path = store.webnovel_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["world_snapshot"] = {"current_arc": "The transmitter is active."}
    state["continuity_facts"] = [
        {
            "id": "fact-transmitter",
            "text": "The transmitter sent one pulse.",
            "source_chapter": 2,
            "status": "active",
        }
    ]
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    _write_lazy_story_chapters(store)
    chapter_reads = []
    original_read_json = FileProjectStore._read_json

    def record_chapter_reads(current_store, path, default=None):
        if Path(path).parent == current_store.story_system_dir / "chapters":
            chapter_reads.append(Path(path).name)
        return original_read_json(current_store, path, default)

    def fail_if_hydrated(*args, **kwargs):
        raise AssertionError("overview must not hydrate chapters")

    monkeypatch.setattr(FileProjectStore, "_read_json", record_chapter_reads)
    monkeypatch.setattr(FileProjectStore, "chapter", fail_if_hydrated)

    response = client.get(f"/file-stories/{created['active_story_id']}/overview")

    assert response.status_code == 200
    story = response.json()
    assert story["story_id"] == created["active_story_id"]
    assert story["outline"] == "A buried transmitter wakes beneath the city."
    assert story["storage_source"] == "file"
    assert story["chapter_count"] == 2
    assert story["total_body_chars"] == len("alphabeta") + len("gammadeltaepsilon")
    assert story["current_chapter"] == 2
    assert story["world_snapshot"] == {"current_arc": "The transmitter is active."}
    assert story["continuity_facts"][0]["text"] == "The transmitter sent one pulse."
    assert [chapter["chapter_number"] for chapter in story["chapters"]] == [1, 2]
    assert story["chapters"][1]["has_quality_report"] is True
    assert all("body" not in chapter for chapter in story["chapters"])
    assert all("quality_report" not in chapter for chapter in story["chapters"])
    assert chapter_reads == ["0001.json", "0002.json"]


def test_file_story_overview_immediately_reflects_newly_written_chapter(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Live lazy overview", "novel_type_id": "urban"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    _write_lazy_story_chapters(store)
    second_chapter_path = store.story_system_dir / "chapters" / "0002.json"
    second_chapter = json.loads(second_chapter_path.read_text(encoding="utf-8"))
    second_chapter_path.unlink()

    initial = client.get(f"/file-stories/{created['active_story_id']}/overview")
    assert initial.status_code == 200
    assert initial.json()["chapter_count"] == 1
    assert initial.json()["total_body_chars"] == len("alphabeta")

    second_chapter_path.write_text(
        json.dumps(second_chapter, ensure_ascii=False),
        encoding="utf-8",
    )
    refreshed = client.get(f"/file-stories/{created['active_story_id']}/overview")

    assert refreshed.status_code == 200
    payload = refreshed.json()
    assert payload["chapter_count"] == 2
    assert payload["current_chapter"] == 2
    assert payload["total_body_chars"] == len("alphabeta") + len("gammadeltaepsilon")
    assert payload["chapters"][-1]["chapter_number"] == 2
    assert payload["chapters"][-1]["body_chars"] == len("gammadeltaepsilon")


def test_file_story_chapter_hydrates_only_requested_chapter_and_adds_simplified_review(
    creation_api,
    monkeypatch,
):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Lazy detail", "novel_type_id": "urban"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    _write_lazy_story_chapters(store)
    calls = []
    original_chapter = FileProjectStore.chapter

    def record_chapter(current_store, chapter_number=None):
        calls.append(chapter_number)
        return original_chapter(current_store, chapter_number)

    monkeypatch.setattr(FileProjectStore, "chapter", record_chapter)

    response = client.get(f"/file-stories/{created['active_story_id']}/chapters/2")

    assert response.status_code == 200
    chapter = response.json()
    assert chapter["chapter_number"] == 2
    assert chapter["body"] == "gamma delta epsilon"
    assert chapter["quality_report"]["issues"] == ["The ending lacks a hook."]
    assert chapter["quality_report"]["simplified_review"]
    assert calls == [2]


@pytest.mark.parametrize("chapter_number", [0, -1])
def test_file_story_chapter_rejects_non_positive_chapter_numbers(
    creation_api,
    monkeypatch,
    chapter_number,
):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Invalid chapter", "novel_type_id": "urban"},
    ).json()

    def fail_if_hydrated(*args, **kwargs):
        raise AssertionError("invalid chapter number must not hydrate a chapter")

    monkeypatch.setattr(FileProjectStore, "chapter", fail_if_hydrated)

    response = client.get(
        f"/file-stories/{created['active_story_id']}/chapters/{chapter_number}"
    )

    assert response.status_code == 422


def test_lazy_file_story_routes_return_canonical_not_found_details(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Missing chapter", "novel_type_id": "urban"},
    ).json()

    missing_story = client.get("/file-stories/file:p-does-not-exist/overview")
    missing_chapter = client.get(
        f"/file-stories/{created['active_story_id']}/chapters/999"
    )

    assert missing_story.status_code == 404
    assert missing_story.json()["detail"] == "file_story_not_found"
    assert missing_chapter.status_code == 404
    assert missing_chapter.json()["detail"] == "chapter_not_found:999"


def test_file_story_overview_rejects_store_with_mismatched_story_id(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Mismatched story", "novel_type_id": "urban"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    project_path = store.webnovel_dir / "project.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    project["project_id"] = "p-a-different-story"
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")

    response = client.get(f"/file-stories/{created['active_story_id']}/overview")

    assert response.status_code == 404
    assert response.json()["detail"] == "file_story_not_found"


def test_file_project_character_put_persists_normalized_dual_state_to_both_cards(
    creation_api, monkeypatch
):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Dual state route", "novel_type_id": "game_webnovel"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    project_path = store.webnovel_dir / "project.json"
    state_path = store.webnovel_dir / "state.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    card = {
        "name": "苏叶",
        "role": "protagonist",
        "real_state": {"current": {"identity": "author confirmed"}},
        "game_panel": {"game_id": "夜烬", "level": 1, "legacy_extension": "keep"},
    }
    project["character_profiles"] = [card]
    state["characters"] = [card]
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    transactions = []
    original_transaction = FileProjectStore._replace_json_transaction

    def record_transaction(store, payloads):
        transactions.append(set(payloads))
        return original_transaction(store, payloads)

    monkeypatch.setattr(FileProjectStore, "_replace_json_transaction", record_transaction)

    response = client.put(
        f"/file-projects/{created['project_id']}/characters/苏叶",
        json={
            "real_state": {
                "current": {"income": "兼职"},
                "recent_changes": [{"chapter": 2, "fact": "开始兼职"}],
            },
            "game_state": {
                "current": {
                    "game_id": "夜烬",
                    "level": 3,
                    "class_path": "元素法师",
                    "exp": "120/300",
                    "hp": "80/100",
                    "mp": "40/60",
                    "attributes": {"智力": 12},
                    "skills": ["火球术"],
                    "equipment": {"武器": "新手法杖"},
                    "inventory": {"灰狼毒腺": 8},
                    "currency": "30铜币",
                    "quests": {"主线": "调查灰狼坡"},
                    "risk": {"失败代价": "掉经验"},
                },
                "recent_changes": [{"chapter": 3, "fact": "升到三级"}],
            },
        },
    )

    assert response.status_code == 200
    returned = response.json()
    assert returned["real_state"] == {
        "current": {"identity": "author confirmed", "income": "兼职"},
        "recent_changes": [{"chapter": 2, "fact": "开始兼职"}],
    }
    game_current = returned["game_state"]["current"]
    game_panel = returned["game_panel"]
    for field in (
        "game_id",
        "level",
        "class_path",
        "exp",
        "hp",
        "mp",
        "attributes",
        "skills",
        "equipment",
        "inventory",
        "currency",
        "quests",
        "risk",
    ):
        assert game_panel[field] == game_current[field]
    assert returned["game_state"]["recent_changes"] == [
        {"chapter": 3, "fact": "升到三级"}
    ]
    assert game_panel["legacy_extension"] == "keep"

    persisted_project = json.loads(project_path.read_text(encoding="utf-8"))
    persisted_state = json.loads(state_path.read_text(encoding="utf-8"))
    for payload in (persisted_project, persisted_state):
        persisted_card = payload["character_profiles"][0] if "character_profiles" in payload else payload["characters"][0]
        assert persisted_card["real_state"] == returned["real_state"]
        assert persisted_card["game_state"] == returned["game_state"]
        assert persisted_card["game_panel"] == returned["game_panel"]
    assert transactions == [
        {store.webnovel_dir / "project.json", store.webnovel_dir / "state.json"}
    ]


def test_non_game_file_project_persistence_migrates_to_generic_current_state(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Reality route", "novel_type_id": "xianxia"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    project_path = store.webnovel_dir / "project.json"
    state_path = store.webnovel_dir / "state.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    card = {"name": "林照", "role": "protagonist", "real_state": {"current": {"occupation": "抄书"}}}
    project["character_profiles"] = [card]
    state["characters"] = [card]
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    response = client.put(
        f"/file-projects/{created['project_id']}/characters/林照",
        json={"real_state": {"current": {"residence": "旧城"}}},
    )

    assert response.status_code == 200
    returned = response.json()
    assert returned["current_state"]["current"] == {"occupation": "抄书", "residence": "旧城"}
    assert "real_state" not in returned
    assert "game_state" not in returned
    persisted_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted_state["characters"][0]["current_state"] == returned["current_state"]
    assert "real_state" not in persisted_state["characters"][0]
    assert "game_state" not in persisted_state["characters"][0]


def test_legacy_game_character_api_reads_and_saves_both_state_namespaces(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Legacy dual state API", "novel_type_id": "game_webnovel"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    project_path = store.webnovel_dir / "project.json"
    state_path = store.webnovel_dir / "state.json"
    project = json.loads(project_path.read_text(encoding="utf-8"))
    state = json.loads(state_path.read_text(encoding="utf-8"))
    old_card = {
        "name": "苏叶",
        "role": "protagonist",
        "identity_profile": {
            "age": 24,
            "current_identity": "待业青年",
            "occupation": "临时工",
            "origin": "小城出身",
        },
        "current_life_profile": {"residence": "城中村出租屋"},
        "game_panel": {"game_id": "夜烬", "level": 1, "currency": "0铜币"},
    }
    project["character_profiles"] = [old_card]
    state["characters"] = [old_card]
    project_path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    read_response = client.get(f"/file-projects/{created['project_id']}/characters")
    assert read_response.status_code == 200
    read_card = read_response.json()[0]
    assert read_card["real_state"]["current"]["identity_profile"]["occupation"] == "临时工"
    assert read_card["real_state"]["current"]["current_life_profile"]["residence"] == "城中村出租屋"
    assert read_card["game_state"]["current"]["game_id"] == "夜烬"
    assert read_card["game_state"]["current"]["level"] == 1
    assert read_card["game_state"]["current"]["currency"] == "0铜币"

    save_response = client.put(
        f"/file-projects/{created['project_id']}/characters/苏叶",
        json={
            "real_state": {"current": {"balance": "27.60元"}},
            "game_state": {
                "current": {
                    "game_id": "夜烬",
                    "level": 2,
                    "currency": "30铜币",
                    "inventory": {"灰狼毒腺": 2},
                }
            },
        },
    )
    assert save_response.status_code == 200
    saved_card = save_response.json()
    assert saved_card["real_state"]["current"]["identity_profile"]["occupation"] == "临时工"
    assert saved_card["real_state"]["current"]["balance"] == "27.60元"
    assert saved_card["game_state"]["current"]["level"] == 2
    assert saved_card["game_state"]["current"]["currency"] == "30铜币"
    assert saved_card["game_state"]["current"]["inventory"] == {"灰狼毒腺": 2}

    reread_response = client.get(f"/file-projects/{created['project_id']}/characters")
    assert reread_response.status_code == 200
    reread_card = reread_response.json()[0]
    assert reread_card["real_state"] == saved_card["real_state"]
    assert reread_card["game_state"] == saved_card["game_state"]

    persisted_project = json.loads(project_path.read_text(encoding="utf-8"))
    persisted_state = json.loads(state_path.read_text(encoding="utf-8"))
    persisted_project_card = persisted_project["character_profiles"][0]
    persisted_state_card = persisted_state["characters"][0]
    for persisted_card in (persisted_project_card, persisted_state_card):
        assert persisted_card["real_state"] == saved_card["real_state"]
        assert persisted_card["game_state"] == saved_card["game_state"]


def test_file_project_update_normalizes_equipment_cards(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Equipment API", "novel_type_id": "game_webnovel"},
    ).json()

    response = client.put(
        f"/file-projects/{created['project_id']}",
        json={
            "world_blueprint": {
                "equipment_cards": [
                    {
                        "name": "Dusk Verdict",
                        "equipment_type": "weapon",
                        "rarity": "epic",
                        "lore": "Forged for the last watch of Ashen Hall.",
                        "lore_status": "rumor",
                    }
                ]
            }
        },
    )

    assert response.status_code == 200, response.text
    card = response.json()["world_blueprint"]["equipment_cards"][0]
    assert card["id"].startswith("equipment-")
    assert card["name"] == "Dusk Verdict"
    assert card["lore_status"] == "rumor"


@pytest.mark.parametrize(
    "equipment_cards",
    [
        [{"equipment_type": "weapon"}],
        [{"name": "Dusk Verdict"}],
        [{"name": "Ash Ore", "equipment_type": "material"}],
        {"name": "Dusk Verdict", "equipment_type": "weapon"},
    ],
)
def test_file_project_update_rejects_invalid_equipment_cards_atomically(
    creation_api,
    equipment_cards,
):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Equipment Atomic", "novel_type_id": "game_webnovel"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    before = store.project()

    response = client.put(
        f"/file-projects/{created['project_id']}",
        json={"world_blueprint": {"equipment_cards": equipment_cards}},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "invalid_equipment_cards"
    assert store.project() == before


def test_file_project_settings_update_syncs_runtime_genre_id_to_state(
    creation_api,
    monkeypatch,
    tmp_path,
):
    client, _, _ = creation_api
    monkeypatch.setenv(
        "NOVEL_AUTOGROWTH_NOVEL_TYPES_PATH",
        str(tmp_path / "settings-novel-types.json"),
    )
    NovelTypeLibrary().create(
        {
            "id": "sports",
            "name": "竞技体育",
            "core_promises": ["设置页竞技承诺"],
            "rulebook": {"chapter_formula": ["设置页竞技规则"]},
        }
    )
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Settings Type Switch", "novel_type_id": "xuanhuan"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    state_path = store.webnovel_dir / "state.json"
    initial_state = store.state()
    initial_state["world_facts"] = [
        "保留事实：联赛周末开场。",
        "  小说类型：东方玄幻",
        "小说类型:xianxia",
        "小说类型：角色口中的分类并不可靠",
    ]
    state_path.write_text(json.dumps(initial_state, ensure_ascii=False), encoding="utf-8")

    response = client.put(
        f"/file-projects/{created['project_id']}",
        json={"world_blueprint": {"genre_plugin_ids": [" SPORTS "]}},
    )

    assert response.status_code == 200
    project = store.project()
    state = store.state()
    story = StoryState.model_validate(
        store._story_state_payload_for_direction(state, project, 1)
    )
    seed = build_chapter_seed(story, 1)
    assert project["world_blueprint"]["genre_plugin_ids"] == ["sports"]
    assert state["genre_plugin_ids"] == ["sports"]
    assert state["world_facts"] == [
        "保留事实：联赛周末开场。",
        "小说类型：角色口中的分类并不可靠",
        "小说类型：sports",
    ]
    assert seed["genre_plugins"] == ["generic_webnovel", "sports"]
    assert "设置页竞技承诺" in seed["core_promises"]
    assert "设置页竞技规则" in seed["rulebook"]["chapter_formula"]

    cleared = client.put(
        f"/file-projects/{created['project_id']}",
        json={"world_blueprint": {"genre_plugin_ids": []}},
    )
    assert cleared.status_code == 200
    cleared_project = store.project()
    cleared_state = store.state()
    cleared_story = StoryState.model_validate(
        store._story_state_payload_for_direction(cleared_state, cleared_project, 1)
    )
    cleared_seed = build_chapter_seed(cleared_story, 1)
    assert cleared_state["genre_plugin_ids"] == []
    assert cleared_state["world_facts"] == [
        "保留事实：联赛周末开场。",
        "小说类型：角色口中的分类并不可靠",
    ]
    assert cleared_seed["genre_plugins"] == ["generic_webnovel"]
    assert "xuanhuan" not in cleared_seed["genre_plugins"]
    assert "eastern_fantasy" not in cleared_seed["genre_plugins"]


@pytest.mark.parametrize(
    "genre_plugin_ids",
    [["unknown-runtime-type"], ["xuanhuan", "unknown-runtime-type"]],
)
def test_file_project_settings_reject_invalid_genre_ids_atomically(
    creation_api,
    genre_plugin_ids,
):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Atomic Settings", "novel_type_id": "xuanhuan"},
    ).json()
    store = FileProjectStore(Path(created["source_path"]))
    project_path = store.webnovel_dir / "project.json"
    state_path = store.webnovel_dir / "state.json"
    before = (project_path.read_bytes(), state_path.read_bytes())

    response = client.put(
        f"/file-projects/{created['project_id']}",
        json={
            "title": "Must Not Persist",
            "world_blueprint": {"genre_plugin_ids": genre_plugin_ids},
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "invalid_novel_type"
    assert (project_path.read_bytes(), state_path.read_bytes()) == before


def test_file_project_list_ignores_in_progress_dot_directories(creation_api):
    client, _, _ = creation_api
    response = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Hidden Temp", "novel_type_id": "urban"},
    )
    assert response.status_code == 201

    root = Path(response.json()["source_path"])
    root.rename(root.with_name(f".{root.name}.tmp-in-progress"))

    assert client.get("/file-projects").json() == []


def test_file_project_archive_trash_restore_and_permanent_delete(creation_api):
    client, export_root, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "可回收的小说", "novel_type_id": "urban"},
    ).json()
    project_id = created["project_id"]
    original_root = Path(created["source_path"])

    archived = client.post(f"/file-projects/{project_id}/archive")
    assert archived.status_code == 200
    assert archived.json()["project_lifecycle"] == "archived"
    assert client.get("/file-projects").json() == []
    assert [item["project_id"] for item in client.get("/file-projects?lifecycle=archived").json()] == [project_id]

    restored = client.post(f"/file-projects/{project_id}/restore")
    assert restored.status_code == 200
    assert restored.json()["project_lifecycle"] == "active"

    trashed = client.post(f"/file-projects/{project_id}/trash")
    assert trashed.status_code == 200
    trash_root = export_root / ".trash" / original_root.name
    assert not original_root.exists()
    assert trash_root.is_dir()
    assert client.get(f"/file-projects/{project_id}").status_code == 404
    assert [item["project_id"] for item in client.get("/file-projects?lifecycle=trashed").json()] == [project_id]

    wrong_title = client.delete(f"/file-projects/{project_id}", params={"confirm_title": "错误书名"})
    assert wrong_title.status_code == 422
    deleted = client.delete(f"/file-projects/{project_id}", params={"confirm_title": "可回收的小说"})
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert not trash_root.exists()


def test_file_project_restore_returns_conflict_when_original_path_is_occupied(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "路径冲突测试", "novel_type_id": "urban"},
    ).json()
    project_id = created["project_id"]
    original_root = Path(created["source_path"])
    assert client.post(f"/file-projects/{project_id}/trash").status_code == 200
    original_root.mkdir(parents=True)

    response = client.post(f"/file-projects/{project_id}/restore")

    assert response.status_code == 409
    assert response.json()["detail"] == "file_project_restore_path_conflict"


def test_file_project_lifecycle_change_is_blocked_while_generation_is_active(creation_api):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "生成中的文件项目", "novel_type_id": "urban"},
    ).json()
    story_id = created["active_story_id"]
    with file_project_routes._file_generation_jobs_lock:
        file_project_routes._file_generation_jobs["job-busy"] = {
            "job_id": "job-busy",
            "story_id": story_id,
            "status": "running",
        }
        file_project_routes._active_file_generation_jobs[story_id] = "job-busy"
    try:
        response = client.post(f"/file-projects/{created['project_id']}/trash")
    finally:
        with file_project_routes._file_generation_jobs_lock:
            file_project_routes._file_generation_jobs.clear()
            file_project_routes._active_file_generation_jobs.clear()

    assert response.status_code == 409
    assert response.json()["detail"] == "project_generation_in_progress"


def test_file_project_trash_move_failure_rolls_back_lifecycle(creation_api, monkeypatch):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "移动失败回滚", "novel_type_id": "urban"},
    ).json()
    project_root = Path(created["source_path"])

    def fail_move(_source, _destination):
        raise OSError("disk move failed")

    monkeypatch.setattr(file_project_routes.shutil, "move", fail_move)
    response = client.post(f"/file-projects/{created['project_id']}/trash")

    assert response.status_code == 500
    assert project_root.is_dir()
    assert not (project_root / "trash.json").exists()
    reread = client.get(f"/file-projects/{created['project_id']}")
    assert reread.status_code == 200
    assert reread.json()["project_lifecycle"] == "active"


def test_inspiration_file_project_creation_returns_setup_path_and_opening_brief(creation_api):
    client, _, legacy_create = creation_api

    response = client.post(
        "/file-projects",
        json={
            "mode": "inspiration",
            "novel_type_id": "xianxia",
            "idea": "A courier discovers every sealed letter predicts tomorrow.",
        },
    )

    assert response.status_code == 201
    project = response.json()
    assert project["project_id"].startswith("file:p-")
    assert project["storage_source"] == "file"
    assert project["next_path"] == f"/projects/{quote(project['project_id'], safe='')}/setup"
    opening_brief = json.loads(
        (Path(project["source_path"]) / ".webnovel" / "opening_brief.json").read_text(encoding="utf-8")
    )
    assert opening_brief["idea"] == "A courier discovers every sealed letter predicts tomorrow."
    assert opening_brief["novel_type_id"] == "xianxia"
    legacy_create.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "blank", "title": "", "novel_type_id": "urban"},
        {"mode": "inspiration", "novel_type_id": "urban", "idea": ""},
        {"mode": "blank", "title": "Unknown Type", "novel_type_id": "not-a-type"},
    ],
)
def test_invalid_file_project_creation_returns_422_without_leaving_a_project(creation_api, payload):
    client, export_root, legacy_create = creation_api

    response = client.post("/file-projects", json=payload)

    assert response.status_code == 422
    assert not export_root.exists() or list(export_root.iterdir()) == []
    legacy_create.assert_not_called()


def test_file_project_creation_rejects_extra_fields(creation_api):
    client, export_root, legacy_create = creation_api

    response = client.post(
        "/file-projects",
        json={
            "mode": "blank",
            "title": "Strict Contract",
            "novel_type_id": "urban",
            "source_path": "ignored-by-contract",
        },
    )

    assert response.status_code == 422
    assert not export_root.exists() or list(export_root.iterdir()) == []
    legacy_create.assert_not_called()


def test_file_project_creation_maps_file_conflict_to_422(creation_api, monkeypatch):
    client, export_root, legacy_create = creation_api

    def raise_conflict(*args, **kwargs):
        raise FileExistsError("project_id_conflict")

    monkeypatch.setattr(file_project_routes, "create_file_project", raise_conflict, raising=False)
    response = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Conflict", "novel_type_id": "urban"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "project_id_conflict"
    assert not export_root.exists() or list(export_root.iterdir()) == []
    legacy_create.assert_not_called()


def test_file_project_creation_leaves_unexpected_disk_errors_as_500(creation_api, monkeypatch):
    client, export_root, legacy_create = creation_api

    def raise_disk_error(*args, **kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr(file_project_routes, "create_file_project", raise_disk_error, raising=False)
    response = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Disk Failure", "novel_type_id": "urban"},
    )

    assert response.status_code == 500
    assert not export_root.exists() or list(export_root.iterdir()) == []
    assert client.get("/file-projects").json() == []
    legacy_create.assert_not_called()


def _urban_primary_trope_ids() -> list[str]:
    return [
        str(item["id"])
        for item in novel_type_prompt_context(runtime_novel_type("urban"))["genre_trope_templates"]
    ]


def _opening_direction(direction_id: str, title: str, *, primary_trope_id: str) -> dict[str, object]:
    return {
        "id": direction_id,
        "title": title,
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
        "core_advantage": {
            "name": f"Advantage {direction_id}",
            "type": "information",
            "ability": "Provides a measurable edge.",
            "growth_rule": "Grows after verified progress.",
            "limits": "Cannot bypass established costs.",
            "early_payoff": "Secures the first useful result.",
        },
        "central_mystery": {
            "surface_anomaly": "One rule behaves differently.",
            "hidden_truth": "A hidden actor is changing the rules.",
            "reality_impact": "The anomaly changes an external relationship.",
            "reveal_path": ["verify the anomaly", "trace the actor"],
        },
        "initial_drive": {
            "immediate_need": "Resolve the immediate pressure.",
            "trigger": "The opening incident makes delay impossible.",
            "short_term_goal": "Secure the first concrete result.",
            "failure_stakes": "The protagonist loses the current opportunity.",
            "long_term_transition": "The immediate goal becomes a larger investigation.",
        },
        "opening_promise": f"Promise {direction_id}",
        "primary_trope_id": primary_trope_id,
    }


def _opening_direction_payload() -> dict:
    trope_ids = _urban_primary_trope_ids()
    return {
        "schema_version": "opening-directions/v1",
        "directions": [
            _opening_direction("direction-1", "First direction", primary_trope_id=trope_ids[0]),
            _opening_direction("direction-2", "Second direction", primary_trope_id=trope_ids[1]),
            _opening_direction("direction-3", "Third direction", primary_trope_id=trope_ids[2]),
        ],
        "selected_id": "",
    }


def _outline_plan_with_trope(trope_id: str, trope_beat: str) -> dict:
    characters = [
        ("Lead", "protagonist"),
        ("Rival", "stage_antagonist"),
        ("Witness", "supporting"),
        ("Sponsor", "long_term_antagonist"),
        ("Clerk", "supporting"),
        ("Archivist", "supporting"),
        ("Gatekeeper", "supporting"),
        ("Reporter", "supporting"),
        ("Mediator", "supporting"),
        ("Courier", "supporting"),
    ]
    return {
        "outline": {
            "overall": {
                "story": "The lead investigates a sealed record.",
                "theme_statement": "Verified facts matter more than inherited authority.",
                "foreground_story": "The lead investigates the sealed record and earns archive access.",
                "background_story": "The sponsor altered the archive to preserve political control.",
                "book_objective": "Expose the altered record and remove the sponsor's control.",
                "ending_image": "The restored record is opened to the public.",
                "protagonist_goal": "Open the record.",
                "main_conflict": "The rival controls access.",
                "growth_path": "Earn authority through verified results.",
                "ending_direction": "Expose the sponsor.",
                "primary_trope_id": trope_id,
                "core_ending_chapter": 30,
                "extension_ceiling_chapter": 30,
            },
            "arcs": [{
                "id": "opening",
                "title": "The sealed record",
                "start_chapter": 1,
                "end_chapter": 30,
                "is_final_arc": True,
                "story_nodes": [
                    {
                        "start_chapter": start,
                        "end_chapter": min(start + 14, 30),
                        "objective": "Obtain the first record.",
                        "pressure": "The rival blocks the archive.",
                        "turn": "A second record contradicts the first.",
                        "payoff": "One fact is verified.",
                        "next_effect": "The dispute becomes official.",
                    }
                    for start in range(1, 31, 15)
                ],
                "goal": "Obtain the first record.",
                "obstacle": "The rival blocks the archive.",
                "payoff": "The record becomes public.",
                "emotional_curve": "The lead moves from exclusion to public proof.",
                "key_results": [
                    "Obtain archive access.",
                    "Verify the altered index.",
                    "Make the first record public.",
                ],
                "hook_plan": "The changed index points to the sponsor.",
                "irreversible_change": "The investigation becomes an official dispute.",
                "trope_id": trope_id,
                "end_state": "The investigation is official.",
                "stage_antagonist": "Rival",
                "long_term_antagonist_traces": ["The sponsor changed the index."],
            }],
            "chapters": [{
                "chapter_number": number,
                "title": f"Record {number}",
                "goal": "Verify one fact.",
                "obstacle": "Access remains restricted.",
                "action": "The lead checks the archive.",
                "turn": "A second record contradicts the first.",
                "payoff": "One fact is verified.",
                "ending_hook": "A witness requests a meeting.",
                "trope_beat": trope_beat if number == 1 else None,
                "cast": ["Lead", "Rival"],
            } for number in range(1, 11)],
        },
        "characters": [{
            "name": name,
            "role": tier,
            "character_tier": tier,
            "first_appearance": 0 if tier == "long_term_antagonist" else 1,
            "identity_profile": {
                "age": 30,
                "origin": "River City",
                "current_identity": tier,
                "occupation": "archive officer",
            },
            "background_profile": {},
            "current_life_profile": {},
            "story_drive": {
                "immediate_goal": "Control the public record.",
                "failure_stakes": "Lose official standing.",
            },
            "performance_profile": {},
            "dialogue_examples": ["Show the record.", "Verify the timestamp."],
            "relationship_notes": [],
        } for name, tier in characters],
    }


class _FakeOpeningDirectionGenerator:
    def __init__(self, payload=None):
        self.payload = payload if payload is not None else _opening_direction_payload()
        self.calls = 0
        self.guidance_calls = []

    def generate(self, brief, *, guidance=""):
        self.calls += 1
        self.guidance_calls.append(guidance)
        return self.payload


def _create_inspiration_project(client) -> tuple[dict, Path]:
    response = client.post(
        "/file-projects",
        json={
            "mode": "inspiration",
            "novel_type_id": "urban",
            "idea": "A night-shift courier receives tomorrow's missing-person report.",
            "title": "Working title",
        },
    )
    assert response.status_code == 201
    project = response.json()
    return project, Path(project["source_path"])


def _file_snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_get_opening_directions_has_no_generation_or_file_side_effects(creation_api, monkeypatch):
    client, _, _ = creation_api
    project, root = _create_inspiration_project(client)
    generator = _FakeOpeningDirectionGenerator()
    monkeypatch.setattr(file_project_routes, "opening_direction_generator", generator)
    before = _file_snapshot(root)

    response = client.get(f"/file-projects/{project['project_id']}/opening-directions")

    assert response.status_code == 200
    assert response.json()["brief"]["idea"].startswith("A night-shift courier")
    assert response.json()["directions"] == []
    assert response.json()["selected_id"] == ""
    assert response.json()["pipeline_stage"] == "idea_pending"
    assert response.json()["next_path"].endswith("/setup")
    assert generator.calls == 0
    assert _file_snapshot(root) == before


def test_generate_and_select_direction_only_updates_allowed_fields(creation_api, monkeypatch):
    client, _, _ = creation_api
    project_response, root = _create_inspiration_project(client)
    project_path = root / ".webnovel" / "project.json"
    outline_path = root / ".webnovel" / "outline.json"
    state_path = root / ".webnovel" / "state.json"
    master_path = root / ".story-system" / "MASTER_SETTING.json"
    original_project = json.loads(project_path.read_text(encoding="utf-8"))
    original_state = state_path.read_bytes()
    original_master = master_path.read_bytes()
    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        _FakeOpeningDirectionGenerator(),
    )

    generated = client.post(f"/file-projects/{project_response['project_id']}/opening-directions")

    assert generated.status_code == 200
    assert len(generated.json()["directions"]) == 3
    generated_project = json.loads(project_path.read_text(encoding="utf-8"))
    assert generated_project == {**original_project, "pipeline_stage": "direction_ready"}
    selected = client.post(
        f"/file-projects/{project_response['project_id']}/opening-directions/direction-2/select"
    )

    assert selected.status_code == 200
    assert selected.json()["selected_id"] == "direction-2"
    assert selected.json()["next_path"].endswith("/build")
    persisted_project = json.loads(project_path.read_text(encoding="utf-8"))
    assert persisted_project == {
        **original_project,
        "pipeline_stage": "outlining",
    }
    outline = json.loads(outline_path.read_text(encoding="utf-8"))
    assert outline == {
        "schema_version": "project-outline/v1",
        "overall": {
            "story": "Logline direction-2",
            "theme_statement": "",
            "foreground_story": "Logline direction-2",
            "background_story": "",
            "book_objective": "Goal direction-2",
            "ending_image": "Ending direction-2",
            "protagonist_goal": "Goal direction-2",
            "main_conflict": "Conflict direction-2",
            "growth_path": "Growth direction-2",
            "ending_direction": "Ending direction-2",
            "primary_trope_id": _urban_primary_trope_ids()[1],
            "core_ending_chapter": 1,
            "extension_ceiling_chapter": 1,
            "current_strategy": "observe",
            "ending_contract": "Ending direction-2",
            "core_selling_point": "Excitement direction-2",
            "long_term_lines": [],
            "planned_arc_count": 0,
            "planned_length": 1,
                "expansion_route": "",
                "closing_route": "Ending direction-2",
                "positioning": {
                    "protagonist_profile": "Profile direction-2",
                    "inciting_incident": "Incident direction-2",
                    "failure_stakes": "Stakes direction-2",
                    "excitement_point": "Excitement direction-2",
                    "target_audience": "Audience direction-2",
                    "reader_promise": "Reader promise direction-2",
                },
                "protagonist_drive": {
                    "immediate_need": "Resolve the immediate pressure.",
                    "trigger": "The opening incident makes delay impossible.",
                    "short_term_goal": "Secure the first concrete result.",
                    "failure_stakes": "The protagonist loses the current opportunity.",
                    "long_term_transition": "The immediate goal becomes a larger investigation.",
                },
                "core_advantage": {
                    "name": "Advantage direction-2",
                    "type": "information",
                    "ability": "Provides a measurable edge.",
                    "growth_rule": "Grows after verified progress.",
                    "limits": "Cannot bypass established costs.",
                    "early_payoff": "Secures the first useful result.",
                },
                "central_mystery": {
                    "surface_anomaly": "One rule behaves differently.",
                    "hidden_truth": "A hidden actor is changing the rules.",
                    "reality_impact": "The anomaly changes an external relationship.",
                    "reveal_path": ["verify the anomaly", "trace the actor"],
                },
        },
        "arcs": [],
        "chapters": [],
    }
    directions = json.loads(
        (root / ".webnovel" / "opening_directions.json").read_text(encoding="utf-8")
    )
    assert directions["selected_id"] == "direction-2"
    assert persisted_project["world_summary"] == ""
    assert persisted_project["character_profiles"] == []
    assert state_path.read_bytes() == original_state
    assert master_path.read_bytes() == original_master
    persisted_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert persisted_state["characters"] == []
    assert persisted_state["world_facts"] == []


def test_story_core_api_reads_and_updates_selected_core(creation_api, monkeypatch):
    client, _, _ = creation_api
    project, _ = _create_inspiration_project(client)
    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        _FakeOpeningDirectionGenerator(),
    )
    assert client.post(f"/file-projects/{project['project_id']}/opening-directions").status_code == 200
    assert client.post(
        f"/file-projects/{project['project_id']}/opening-directions/direction-1/select"
    ).status_code == 200

    path = f"/file-projects/{project['project_id']}/story-core"
    current = client.get(path)
    assert current.status_code == 200
    payload = current.json()
    payload["reader_promise"] = "Every arc pays off one visible promise."

    updated = client.put(path, json=payload)

    assert updated.status_code == 200
    assert updated.json()["reader_promise"] == payload["reader_promise"]


def test_legacy_blank_project_persists_recovered_brief_before_direction_generation(creation_api, monkeypatch):
    client, _, _ = creation_api
    created = client.post(
        "/file-projects",
        json={"mode": "blank", "novel_type_id": "urban", "title": "迟到的响应"},
    ).json()
    root = Path(created["source_path"])
    brief_path = root / ".webnovel" / "opening_brief.json"
    brief_path.unlink()
    project_path = root / ".webnovel" / "project.json"
    project_payload = json.loads(project_path.read_text(encoding="utf-8"))
    project_payload["pipeline_stage"] = "draft"
    project_path.write_text(json.dumps(project_payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        _FakeOpeningDirectionGenerator(),
    )

    response = client.post(f"/file-projects/{created['project_id']}/opening-directions")

    assert response.status_code == 200, response.text
    assert response.json()["pipeline_stage"] == "direction_ready"
    assert response.json()["brief"]["mode"] == "blank"
    assert json.loads(brief_path.read_text(encoding="utf-8"))["working_title"] == "迟到的响应"


def test_generate_opening_directions_accepts_trimmed_one_time_guidance(
    creation_api, monkeypatch
):
    client, _, _ = creation_api
    project, root = _create_inspiration_project(client)
    generator = _FakeOpeningDirectionGenerator()
    monkeypatch.setattr(file_project_routes, "opening_direction_generator", generator)
    secret = "ONLY_FOR_THIS_REQUEST"
    secret_bytes = secret.encode("utf-8")
    files_before = {path for path in root.rglob("*") if path.is_file()}
    assert all(secret_bytes not in path.read_bytes() for path in files_before)

    response = client.post(
        f"/file-projects/{project['project_id']}/opening-directions",
        json={"guidance": f"  {secret}  "},
    )

    assert response.status_code == 200
    assert generator.guidance_calls == [secret]
    files_after = {path for path in root.rglob("*") if path.is_file()}
    assert root / ".webnovel" / "opening_directions.json" in files_after - files_before
    assert all(secret_bytes not in path.read_bytes() for path in files_after)


def test_generate_opening_directions_without_body_uses_empty_guidance(creation_api, monkeypatch):
    client, _, _ = creation_api
    project, _ = _create_inspiration_project(client)
    generator = _FakeOpeningDirectionGenerator()
    monkeypatch.setattr(file_project_routes, "opening_direction_generator", generator)

    response = client.post(f"/file-projects/{project['project_id']}/opening-directions")

    assert response.status_code == 200
    assert generator.guidance_calls == [""]


def test_generate_file_project_plan_passes_mode_and_trimmed_guidance(creation_api, monkeypatch):
    client, _, _ = creation_api
    project = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "断香炉", "novel_type_id": "xuanhuan"},
    ).json()
    calls = []

    def fake_generate(store, generator, *, mode, guidance):
        calls.append((generator, mode, guidance))
        return {
            "schema_version": "generated-outline-plan/v1",
            "mode": mode,
            "outline": {"chapters": [{"chapter_number": 1}]},
            "characters": [{"name": "林照", "character_tier": "protagonist"}],
            "source": "generated",
        }

    monkeypatch.setattr(file_project_routes.FileProjectStore, "generate_outline_plan", fake_generate)

    response = client.post(
        f"/file-projects/{project['project_id']}/outline/generate",
        json={"mode": "regenerate", "guidance": "  阶段对手要有现实利益  "},
    )

    assert response.status_code == 200
    assert response.json()["outline"]["chapters"][0]["chapter_number"] == 1
    assert calls[0][1:] == ("regenerate", "阶段对手要有现实利益")


def test_public_outline_to_writing_packet_chain_preserves_modules_genre_and_budget(
    creation_api,
    monkeypatch,
):
    client, _, _ = creation_api
    project = client.post(
        "/file-projects",
        json={
            "mode": "blank",
            "title": "石碑试炼",
            "novel_type_id": "xuanhuan",
            "narrative_enhancement_ids": ["commercial-shuangwen"],
        },
    ).json()
    selected_modules = [
        "commercial-shuangwen::genre-examples",
        "commercial-shuangwen::writer-execution",
    ]
    selection_response = client.put(
        f"/file-projects/{project['project_id']}",
        json={"enabled_skill_module_ids": selected_modules},
    )
    assert selection_response.status_code == 200, selection_response.text
    assert selection_response.json()["enabled_skill_module_ids"] == selected_modules

    trope = novel_type_prompt_context(runtime_novel_type("xuanhuan"))[
        "genre_trope_templates"
    ][0]
    captured = {}

    class OutlineGenerator:
        def generate(self, brief, *, mode, guidance):
            captured["enabled_skill_ids"] = brief.enabled_skill_ids
            captured["enabled_skill_module_ids"] = brief.enabled_skill_module_ids
            captured["novel_type_id"] = brief.novel_type_id
            return _outline_plan_with_trope(trope["id"], trope["beats"][0])

    monkeypatch.setattr(
        file_project_routes,
        "outline_planning_generator",
        OutlineGenerator(),
    )

    response = client.post(
        f"/file-projects/{project['project_id']}/outline/generate",
        json={"mode": "initial", "guidance": ""},
    )

    assert response.status_code == 200, response.text
    assert captured == {
        "enabled_skill_ids": ["commercial-shuangwen"],
        "enabled_skill_module_ids": selected_modules,
        "novel_type_id": "xuanhuan",
    }

    packet_response = client.get(
        f"/file-projects/{project['project_id']}/writing-packet?chapter_number=1"
    )
    assert packet_response.status_code == 200, packet_response.text
    writer_context = packet_response.json()["skill_context"]["writer"]
    serialized = json.dumps(writer_context, ensure_ascii=False)
    assert len(serialized) <= 2600
    assert [
        module["module_id"]
        for pack_context in writer_context
        for module in pack_context["modules"]
    ] == ["genre-examples", "writer-execution"]
    assert all(set(pack_context) == {"skill_id", "modules"} for pack_context in writer_context)
    assert all(
        set(module) == {"module_id", "instructions"}
        for pack_context in writer_context
        for module in pack_context["modules"]
    )
    assert "review-checklist" not in serialized
    assert "公会押上声望封锁副本" not in serialized


def test_outline_generation_checkpoint_api_and_restart_phase(creation_api, monkeypatch):
    client, _, _ = creation_api
    project = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "断香炉", "novel_type_id": "xuanhuan"},
    ).json()
    calls = []

    def fake_generate(store, generator, *, mode, guidance, restart_from=None):
        calls.append((mode, guidance, restart_from))
        return {"outline": {"chapters": []}, "characters": [], "source": "generated"}

    monkeypatch.setattr(file_project_routes.FileProjectStore, "generate_outline_plan", fake_generate)

    generated = client.post(
        f"/file-projects/{project['project_id']}/outline/generate",
        json={"mode": "initial", "guidance": "", "restart_from": "character_roster"},
    )
    checkpoints = client.get(
        f"/file-projects/{project['project_id']}/outline/generation-checkpoints"
    )

    assert generated.status_code == 200
    assert calls == [("initial", "", "character_roster")]
    assert checkpoints.status_code == 200
    assert [item["id"] for item in checkpoints.json()["phases"]] == [
        "outline_foundation",
        "character_roster",
        "chapter_window",
    ]


def test_outline_extension_readiness_api(creation_api, monkeypatch):
    client, _, _ = creation_api
    project = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Readiness", "novel_type_id": "xuanhuan"},
    ).json()
    expected = {
        "schema_version": "outline-extension-readiness/v1",
        "ready": False,
        "current_chapter": 10,
        "next_chapter_numbers": [11, 12],
        "blockers": [
            {
                "code": "stage_arc_required",
                "message": "阶段大纲不完整。",
                "section": "arcs",
            }
        ],
        "warnings": [],
    }
    monkeypatch.setattr(
        file_project_routes.FileProjectStore,
        "outline_extension_readiness",
        lambda _store: expected,
    )

    response = client.get(
        f"/file-projects/{project['project_id']}/outline/extension-readiness"
    )

    assert response.status_code == 200
    assert response.json() == expected


def test_outline_api_round_trips_trope_lock_fields(creation_api, monkeypatch):
    client, _, _ = creation_api
    project = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "Trope transport", "novel_type_id": "xuanhuan"},
    ).json()
    candidates = novel_type_prompt_context(runtime_novel_type("xuanhuan"))[
        "genre_trope_templates"
    ]
    selected = candidates[0]
    initial_beat = selected["beats"][0]
    updated_beat = selected["beats"][1]

    class OutlineGenerator:
        def generate(self, brief, *, mode, guidance):
            assert mode == "initial"
            return _outline_plan_with_trope(selected["id"], initial_beat)

    monkeypatch.setattr(
        file_project_routes,
        "outline_planning_generator",
        OutlineGenerator(),
    )

    generated = client.post(
        f"/file-projects/{project['project_id']}/outline/generate",
        json={"mode": "initial", "guidance": ""},
    )
    assert generated.status_code == 200
    generated_outline = generated.json()["outline"]
    assert generated_outline["overall"]["primary_trope_id"] == selected["id"]
    assert generated_outline["arcs"][0]["trope_id"] == selected["id"]
    assert generated_outline["chapters"][0]["trope_beat"] == initial_beat

    fetched = client.get(f"/file-projects/{project['project_id']}/outline")
    assert fetched.status_code == 200
    fetched_outline = fetched.json()
    assert fetched_outline["overall"]["primary_trope_id"] == selected["id"]
    assert fetched_outline["arcs"][0]["trope_id"] == selected["id"]
    assert fetched_outline["chapters"][0]["trope_beat"] == initial_beat

    updated_payload = {
        key: value for key, value in fetched_outline.items() if key != "source"
    }
    updated_payload["chapters"][0]["trope_beat"] = updated_beat
    updated = client.put(
        f"/file-projects/{project['project_id']}/outline",
        json=updated_payload,
    )
    assert updated.status_code == 200
    assert updated.json()["overall"]["primary_trope_id"] == selected["id"]
    assert updated.json()["arcs"][0]["trope_id"] == selected["id"]
    assert updated.json()["chapters"][0]["trope_beat"] == updated_beat

    refetched = client.get(f"/file-projects/{project['project_id']}/outline")
    assert refetched.status_code == 200
    assert refetched.json()["overall"]["primary_trope_id"] == selected["id"]
    assert refetched.json()["arcs"][0]["trope_id"] == selected["id"]
    assert refetched.json()["chapters"][0]["trope_beat"] == updated_beat


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "unknown", "guidance": ""},
        {"mode": "initial", "guidance": "x" * 1001},
        {"mode": "initial", "unexpected": True},
    ],
)
def test_generate_file_project_plan_rejects_invalid_request(creation_api, payload):
    client, _, _ = creation_api
    project = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "断香炉", "novel_type_id": "xuanhuan"},
    ).json()

    response = client.post(f"/file-projects/{project['project_id']}/outline/generate", json=payload)

    assert response.status_code == 422


def test_generate_file_project_plan_maps_model_failure_to_502(creation_api, monkeypatch):
    client, _, _ = creation_api
    project = client.post(
        "/file-projects",
        json={"mode": "blank", "title": "断香炉", "novel_type_id": "xuanhuan"},
    ).json()

    def fail_generation(store, generator, *, mode, guidance):
        raise ValueError("outline_planning_generation_failed")

    monkeypatch.setattr(file_project_routes.FileProjectStore, "generate_outline_plan", fail_generation)

    response = client.post(
        f"/file-projects/{project['project_id']}/outline/generate",
        json={"mode": "initial", "guidance": ""},
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "outline_planning_generation_failed"


@pytest.mark.parametrize(
    "payload",
    [
        {"guidance": "x" * 1001},
        {"guidance": "valid", "unexpected": "field"},
        {"guidance": 123},
        {"guidance": None},
    ],
)
def test_generate_opening_directions_rejects_invalid_guidance_request(
    creation_api, monkeypatch, payload
):
    client, _, _ = creation_api
    project, _ = _create_inspiration_project(client)
    generator = _FakeOpeningDirectionGenerator()
    monkeypatch.setattr(file_project_routes, "opening_direction_generator", generator)

    response = client.post(
        f"/file-projects/{project['project_id']}/opening-directions",
        json=payload,
    )

    assert response.status_code == 422
    assert generator.calls == 0


def test_invalid_model_output_returns_502_and_preserves_previous_candidates(creation_api, monkeypatch):
    client, _, _ = creation_api
    project, root = _create_inspiration_project(client)
    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        _FakeOpeningDirectionGenerator(),
    )
    first = client.post(f"/file-projects/{project['project_id']}/opening-directions")
    assert first.status_code == 200
    directions_path = root / ".webnovel" / "opening_directions.json"
    project_path = root / ".webnovel" / "project.json"
    before = (directions_path.read_bytes(), project_path.read_bytes())
    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        _FakeOpeningDirectionGenerator(
            {
                "schema_version": "opening-directions/v1",
                "directions": [
                    _opening_direction(
                        "direction-1",
                        "First direction",
                        primary_trope_id="not-a-real-trope",
                    ),
                    _opening_direction(
                        "direction-2",
                        "Second direction",
                        primary_trope_id=_urban_primary_trope_ids()[1],
                    ),
                    _opening_direction(
                        "direction-3",
                        "Third direction",
                        primary_trope_id=_urban_primary_trope_ids()[2],
                    ),
                ],
                "selected_id": "",
            }
        ),
    )

    response = client.post(f"/file-projects/{project['project_id']}/opening-directions")

    assert response.status_code == 502
    assert response.json()["detail"] == "opening_direction_generation_failed"
    assert (directions_path.read_bytes(), project_path.read_bytes()) == before


@pytest.mark.parametrize("brief_problem", ["missing", "corrupt"])
def test_invalid_local_opening_brief_returns_422_without_calling_model(
    creation_api,
    monkeypatch,
    brief_problem,
):
    client, _, _ = creation_api
    project, root = _create_inspiration_project(client)
    brief_path = root / ".webnovel" / "opening_brief.json"
    if brief_problem == "missing":
        brief_path.unlink()
    else:
        brief_path.write_text("{not-json", encoding="utf-8")

    calls = {"runtime": 0, "post": 0}

    def forbidden_runtime(name):
        calls["runtime"] += 1
        raise AssertionError("runtime must not be resolved for invalid local opening data")

    def forbidden_post(*args, **kwargs):
        calls["post"] += 1
        raise AssertionError("model must not be called for invalid local opening data")

    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        LLMOpeningDirectionGenerator(
            post_json=forbidden_post,
            runtime_resolver=forbidden_runtime,
        ),
    )

    response = client.post(f"/file-projects/{project['project_id']}/opening-directions")

    assert response.status_code == 422
    assert calls == {"runtime": 0, "post": 0}


def test_invalid_opening_brief_type_is_ignored_when_project_has_explicit_current_type(
    creation_api,
    monkeypatch,
):
    client, _, _ = creation_api
    project, root = _create_inspiration_project(client)
    brief_path = root / ".webnovel" / "opening_brief.json"
    brief = json.loads(brief_path.read_text(encoding="utf-8"))
    brief["novel_type_id"] = "unknown-type"
    brief_path.write_text(json.dumps(brief), encoding="utf-8")
    generator = _FakeOpeningDirectionGenerator()
    monkeypatch.setattr(file_project_routes, "opening_direction_generator", generator)

    response = client.post(f"/file-projects/{project['project_id']}/opening-directions")

    assert response.status_code == 200
    assert generator.calls == 1


@pytest.mark.parametrize(
    ("failure_kind", "expected_post_calls"),
    [("runtime", 0), ("http", 1), ("empty_output", 1)],
)
def test_generation_failures_remain_502_with_stable_detail(
    creation_api, monkeypatch, failure_kind, expected_post_calls
):
    client, _, _ = creation_api
    project, _ = _create_inspiration_project(client)
    provider_id = "openai" if failure_kind == "runtime" else "codexcli"
    runtime = StageRuntimeSettings(
        provider_id=provider_id,
        protocol="openai_compatible" if provider_id == "openai" else "codex_cli",
        model="direction-test-model",
        api_key="" if failure_kind == "runtime" else "test-key",
        codex_command="codex-test",
    )
    post_calls = []

    def fake_post(*args, **kwargs):
        post_calls.append((args, kwargs))
        if failure_kind == "http":
            raise OSError("model unavailable")
        if failure_kind == "empty_output":
            return {"choices": [{"message": {"content": ""}}]}
        raise AssertionError("missing runtime must not call the model")

    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        LLMOpeningDirectionGenerator(
            post_json=fake_post,
            runtime_resolver=lambda name: runtime,
        ),
    )

    response = client.post(f"/file-projects/{project['project_id']}/opening-directions")

    assert response.status_code == 502
    assert response.json()["detail"] == "opening_direction_generation_failed"
    assert len(post_calls) == expected_post_calls


def test_select_unknown_and_repeated_direction_returns_404_then_409(creation_api, monkeypatch):
    client, _, _ = creation_api
    project, _ = _create_inspiration_project(client)
    monkeypatch.setattr(
        file_project_routes,
        "opening_direction_generator",
        _FakeOpeningDirectionGenerator(),
    )
    assert client.post(f"/file-projects/{project['project_id']}/opening-directions").status_code == 200

    unknown = client.post(
        f"/file-projects/{project['project_id']}/opening-directions/missing/select"
    )
    selected = client.post(
        f"/file-projects/{project['project_id']}/opening-directions/direction-1/select"
    )
    repeated = client.post(
        f"/file-projects/{project['project_id']}/opening-directions/direction-1/select"
    )

    assert unknown.status_code == 404
    assert unknown.json()["detail"] == "direction_not_found"
    assert selected.status_code == 200
    assert repeated.status_code == 409
    assert repeated.json()["detail"] == "direction_already_selected"


def test_selected_opening_direction_cannot_be_regenerated(creation_api, monkeypatch):
    client, _, _ = creation_api
    project, root = _create_inspiration_project(client)
    generator = _FakeOpeningDirectionGenerator()
    monkeypatch.setattr(file_project_routes, "opening_direction_generator", generator)

    assert client.post(f"/file-projects/{project['project_id']}/opening-directions").status_code == 200
    assert client.post(
        f"/file-projects/{project['project_id']}/opening-directions/direction-1/select"
    ).status_code == 200
    tracked = {
        path: path.read_bytes()
        for path in (
            root / ".webnovel" / "project.json",
            root / ".webnovel" / "outline.json",
            root / ".webnovel" / "opening_directions.json",
        )
    }

    response = client.post(f"/file-projects/{project['project_id']}/opening-directions")

    assert response.status_code == 422
    assert response.json()["detail"] == "direction_already_selected"
    assert {path: path.read_bytes() for path in tracked} == tracked
