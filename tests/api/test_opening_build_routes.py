import json
from copy import deepcopy
from dataclasses import replace
import pytest
from pathlib import Path
from collections import Counter
from threading import Event
from types import SimpleNamespace

from fastapi.testclient import TestClient

from apps.api.main import app
from apps.api.routes import file_projects
from packages.story_core.opening_build import runtime
from tests.story_core.test_opening_build import opening_payloads
from tests.story_core.test_world_build_graph import _store
from tests.api.test_build_workbench_edit_route import _wait_orchestration


BASE = "/file-projects/generic_webnovel/build-graph"


@pytest.mark.parametrize("confirm_while_planning", [False, True])
def test_single_ready_chapter_can_be_written_while_later_outlines_run(tmp_path, monkeypatch, confirm_while_planning):
    from tests.api.test_creation_product_routes import client_for
    from tests.story_core.test_opening_prose import prepared_store, FakeEngine

    store = prepared_store(tmp_path, initial_chapters=1)
    monkeypatch.setattr(file_projects, "_store_for", lambda _: store)
    client = client_for(monkeypatch)
    waiting, release = Event(), Event()
    calls = []

    def complete(_stage, request):
        number = int(request.metadata["world_build_task"].removeprefix("chapter_outline_"))
        calls.append(number)
        if number == 3:
            assert f'"confirmed_through": {2 if waiting.is_set() else 1}' in request.prompt
        if number == 3 and not waiting.is_set():
            waiting.set()
            assert release.wait(30)
        chapter = opening_payloads()["chapter_outline_3"]
        chapter["chapter"].update(chapter_number=number, title=f"新书的线索{number}")
        return SimpleNamespace(ok=True, text=json.dumps(chapter), provider="test", model="test", resolved_model="test")

    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", SimpleNamespace(complete_stage=complete))
    assert runtime.settings(store)["chapter_count"] == 1
    assert store.build_graph_store().read_artifact("chapter_outline_2") is None
    candidate = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
    def confirm(candidate):
        response = client.post(f"/file-projects/generic_webnovel/candidates/{candidate['candidate_id']}/confirm")
        assert response.status_code == 200, response.text
    confirm(candidate)
    try:
        assert waiting.wait(12)
        assert store.build_graph_store().read_artifact("chapter_outline_3") is None
        assert store.build_graph_store().read_artifact("chapter_outline_4") is None
        assert store.project_outline()["chapters"][-1]["chapter_number"] == 2
        view = client.get("/file-projects/generic_webnovel/product/build").json()
        assert "开始写作" in {action["label"] for action in view["actions"]}
        second = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
        if confirm_while_planning:
            confirm(second)
    finally:
        release.set()
    job = client.get(BASE + "/orchestrations/current").json()
    done = _wait_orchestration(client, "generic_webnovel", job["job_id"])
    assert done["status"] == "completed" and done["materialized"], done
    assert calls == ([2, 3, 3, 4] if confirm_while_planning else [2, 3, 4])
    if not confirm_while_planning:
        confirm(second)
    assert store.state()["current_chapter"] == 2
    assert store.project_outline()["chapters"][-1]["chapter_number"] == 4


def test_publish_three_at_a_time_and_preserve_written_chapters(tmp_path, monkeypatch):
    from tests.api.test_creation_product_routes import client_for
    from tests.story_core.test_opening_prose import prepared_store, FakeEngine
    store = prepared_store(tmp_path, last_chapter=8)
    monkeypatch.setattr(file_projects, "_store_for", lambda _: store)
    client = client_for(monkeypatch)
    before = tree(store)
    initial = client.get(BASE).json()
    assert initial["opening_chapter_count"] == 3
    screen_base = "/file-projects/generic_webnovel/product"
    initial_screen = client.get(screen_base + "/build").json()
    assert "开始写作" in {item["label"] for item in initial_screen["actions"]}
    assert "补后续章纲" not in {item["label"] for item in initial_screen["actions"]}
    assert tree(store) == before
    assert client.post(BASE + "/opening/volume-detail", json={"expected_graph_revision": 0}).status_code == 409
    assert tree(store) == before
    calls = []
    def complete(_stage, request):
        task_id = request.metadata["world_build_task"]
        calls.append(task_id)
        assert "confirmed_through" in request.prompt
        number = int(task_id.removeprefix("chapter_outline_"))
        payload = deepcopy(opening_payloads()["chapter_outline_3"])
        payload["chapter"].update(chapter_number=number, title=f"线索推进{number}")
        return SimpleNamespace(ok=True, text=json.dumps(payload), provider="test", model="test", resolved_model="test")
    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", SimpleNamespace(complete_stage=complete))
    marker = store.build_graph_materialization()
    first = store.build_artifact("chapter_outline_1")
    response = client.post(BASE + "/opening/volume-detail", json={"expected_graph_revision": initial["graph_revision"]})
    assert response.status_code == 200, response.text
    assert response.json()["opening_chapter_count"] == 3
    assert calls == []
    assert store.build_graph_materialization() == marker
    for number in range(1, 4):
        candidate = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
        confirmed = client.post(f"/file-projects/generic_webnovel/candidates/{candidate['candidate_id']}/confirm")
        assert confirmed.status_code == 200, confirmed.text
        assert store.state()["current_chapter"] == number
        if number < 3:
            assert calls == []
    automatic = client.get(BASE + "/orchestrations/current").json()
    assert automatic and automatic["job_id"]
    completed = _wait_orchestration(client, "generic_webnovel", automatic["job_id"])
    assert completed["status"] == "completed" and completed["materialized"], completed
    assert calls == ["chapter_outline_4", "chapter_outline_5", "chapter_outline_6"]
    visible = client.get(BASE).json()
    assert visible["opening_execution_started"]
    assert visible["materialization_status"] == "in_use"
    assert visible["opening_chapter_count"] == 6
    assert client.get(BASE + "/tasks/story_core").json()["editable"] is False
    assert store.build_artifact("chapter_outline_1") == first
    for _ in range(3):
        candidate = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
        store.confirm_candidate(candidate["candidate_id"])
    before = tree(store)
    screen = client.get(screen_base + "/build").json()
    assert tree(store) == before
    manual = next(action for action in screen["actions"] if action["label"] == "补后续章纲")
    started = client.post(screen_base + "/actions", json={"token": manual["token"]})
    assert started.status_code == 200, started.text
    job = client.get(BASE + "/orchestrations/current").json()
    completed = _wait_orchestration(client, "generic_webnovel", job["job_id"])
    assert completed["status"] == "completed" and completed["materialized"], completed
    assert calls == [f"chapter_outline_{number}" for number in range(4, 9)]
    assert store.state()["current_chapter"] == 6
    assert store.build_artifact("chapter_outline_1") == first
    assert store.build_graph_store().read_artifact("chapter_outline_9") is None


@pytest.mark.parametrize("after_confirmation", [False, True])
def test_resume_legacy_unfinished_volume_retains_human_work(tmp_path, monkeypatch, after_confirmation):
    from packages.story_core.build_graph.store import BuildGraphStore
    from packages.story_core.models import NovelProject
    from packages.story_core.opening_build.definition import opening_graph
    from tests.story_core.test_opening_prose import prepared_store, FakeEngine

    store = prepared_store(tmp_path, last_chapter=10)
    build_store = store.build_graph_store()
    if after_confirmation:
        for _ in range(3):
            candidate = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
            store.confirm_candidate(candidate["candidate_id"])
        runtime.extend_chapter_window(store, build_store.read_state().graph_revision)
    # Reconstruct the previous format: ten graph slots, a three-chapter
    # materialization and a human-completed fourth chapter waiting for release.
    project = NovelProject.model_validate(store.project())
    graph = opening_graph(project, chapter_count=10)
    reserved = BuildGraphStore(tmp_path / "legacy-template").initialize(graph.definition)
    old = build_store.read_state()
    tasks = {**reserved.tasks, **old.tasks}
    tasks["chapter_outline_4"] = replace(tasks["chapter_outline_4"], status="ready")
    tasks["outline_execution_contract"] = replace(tasks["outline_execution_contract"], status="stale", validation_status="unknown")
    state = replace(old, tasks=tasks, definition_fingerprint=graph.definition.definition_fingerprint)
    config = runtime.settings(store)
    config["chapter_count"] = 10
    if after_confirmation:
        config["pending_extension"]["end_chapter"] = 10
    store.snapshot_store.replace_json_transaction({build_store.state_path: state.to_dict(), store.webnovel_dir / runtime.SETTINGS: config})
    service = store.build_graph_service(graph.definition, validators=runtime.validators_for(store, project))
    manual = opening_payloads()["chapter_outline_3"]
    manual["chapter"].update(chapter_number=4, title="作者已经写好的第四章安排")
    accepted = service.commit_candidate("chapter_outline_4", manual, source="human",
                                        requested_writes=graph.spec("chapter_outline_4").task.owns).artifact
    assert accepted
    first_contract = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", {})
    calls = []

    def complete(_stage, request):
        task_id = request.metadata["world_build_task"]
        calls.append(task_id)
        chapter = deepcopy(manual)
        number = int(task_id.removeprefix("chapter_outline_"))
        chapter["chapter"].update(chapter_number=number, title=f"后续线索{number}")
        return SimpleNamespace(ok=True, text=json.dumps(chapter), provider="test", model="test", resolved_model="test")

    monkeypatch.setattr(file_projects, "_store_for", lambda _: store)
    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", SimpleNamespace(complete_stage=complete))
    client = TestClient(app)
    start = client.post(BASE + "/orchestrations", json={"mode": "continue"})
    assert start.status_code == 200, start.text
    done = _wait_orchestration(client, "generic_webnovel", start.json()["job_id"])
    assert done["status"] == "completed" and done["materialized"], done
    assert calls == (["chapter_outline_5", "chapter_outline_6"] if after_confirmation else [])
    assert runtime.settings(store)["chapter_count"] == (6 if after_confirmation else 4)
    assert build_store.read_artifact("chapter_outline_4") == accepted
    handoff = store.snapshot_store.read_json(store.webnovel_dir / "opening_execution_contracts.json", {})
    assert handoff["outline_execution_contract"][:3] == first_contract["outline_execution_contract"]
    candidate = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
    assert candidate["chapter_number"] == (4 if after_confirmation else 1)


def setup(tmp_path, monkeypatch):
    store = _store(tmp_path, plugin_id="generic_webnovel")
    monkeypatch.setattr(file_projects, "_store_for", lambda _: store)
    return store, TestClient(app)


def test_resume_existing_unpublished_first_chapter_without_planning_chapters_two_or_three(tmp_path, monkeypatch):
    from packages.story_core.models import NovelProject
    from tests.story_core.test_opening_build import opening_store
    from tests.story_core.test_opening_prose import FakeEngine

    store, graph, service = opening_store(tmp_path, chapter_count=3)
    project = NovelProject.model_validate(store.project())
    payloads = opening_payloads()
    for task_id in graph.definition.ordered_task_ids:
        if task_id == "chapter_outline_2":
            break
        spec = graph.spec(task_id)
        candidate = (runtime.settings(store)["author_input"] if task_id == "opening_input" else
                     runtime.deterministic_candidate(store, task_id, project, graph) if spec.kind == "deterministic" else payloads[task_id])
        assert service.commit_candidate(task_id, candidate, requested_writes=spec.task.owns).artifact
    first = store.build_graph_store().read_artifact("chapter_outline_1")
    assert first and store.build_graph_store().read_artifact("outline_execution_contract") is None
    monkeypatch.setattr(file_projects, "_store_for", lambda _: store)
    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", SimpleNamespace(complete_stage=lambda *_: pytest.fail("unexpected model call")))
    client = TestClient(app)
    start = client.post(BASE + "/orchestrations", json={"mode": "continue"})
    assert start.status_code == 200, start.text
    finished = _wait_orchestration(client, "generic_webnovel", start.json()["job_id"])
    assert finished["status"] == "completed" and finished["materialized"], finished
    assert store.build_graph_store().read_artifact("chapter_outline_1") == first
    assert [chapter["chapter_number"] for chapter in store.project_outline()["chapters"]] == [1]
    assert store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]["chapter_number"] == 1


def tree(store):
    return {str(path.relative_to(store.root)): path.read_bytes() for path in store.root.rglob("*") if path.is_file()}


def test_browsing_never_initializes_and_explicit_activation_reload(tmp_path, monkeypatch):
    store, client = setup(tmp_path, monkeypatch)
    before = tree(store)
    assert client.get(BASE).json()["initialized"] is False
    assert client.get(BASE + "/tasks/story_core").status_code == 409
    assert tree(store) == before
    result = client.post(BASE + "/opening", json={"expected_graph_revision": None})
    assert result.status_code == 200, result.text
    graph = result.json()
    assert graph["opening_graph"]
    assert "outline_execution_contract" in {task["task_id"] for task in graph["tasks"]}
    before = tree(store)
    assert client.get(BASE).json() == graph
    assert client.get(BASE + "/tasks/story_core").status_code == 200
    assert tree(store) == before


def test_continue_opening_one_call_per_model_and_reload_from_backend(tmp_path, monkeypatch):
    store, client = setup(tmp_path, monkeypatch)
    payloads = opening_payloads()
    calls = []

    class Gateway:
        def complete_stage(self, _stage, request):
            task_id = request.metadata["world_build_task"]
            calls.append(task_id)
            return SimpleNamespace(ok=True, text=json.dumps(payloads[task_id], ensure_ascii=False), provider="test", model="test", resolved_model="test")

    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", Gateway())
    assert client.post(BASE + "/opening", json={}).status_code == 200
    start = client.post(BASE + "/orchestrations", json={"mode": "continue"})
    assert start.status_code == 200, start.text
    job = _wait_orchestration(client, "generic_webnovel", start.json()["job_id"])
    assert job["status"] == "completed", job
    assert job["materialized"]
    assert set(calls) == set(payloads) - {"chapter_outline_2", "chapter_outline_3"}
    assert all(count == 1 for count in Counter(calls).values())
    graph = client.get(BASE).json()
    assert graph["materialization_status"] == "current"
    assert graph["pipeline_stage"] == "environment_ready"
    assert len(json.loads((store.webnovel_dir / "outline.json").read_text(encoding="utf-8"))["chapters"]) == 1
    previous_calls = list(calls)
    again = client.post(BASE + "/orchestrations", json={"mode": "continue"})
    assert again.status_code == 200, again.text
    assert _wait_orchestration(client, "generic_webnovel", again.json()["job_id"])["status"] == "completed"
    assert calls == previous_calls
    marker = (store.webnovel_dir / "build_graph_materialization.json").read_bytes()
    original = store.build_artifact("story_core")
    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", SimpleNamespace(
        complete_stage=lambda *_: SimpleNamespace(ok=False),
    ))
    failure = client.post(BASE + "/tasks/story_core/rerun", json={"expected_revision": 1})
    assert failure.status_code == 422
    assert store.build_artifact("story_core") == original
    assert store.project()["pipeline_stage"] == "environment_ready"
    assert (store.webnovel_dir / "build_graph_materialization.json").read_bytes() == marker
    changed = payloads["story_core"]
    changed["story_core"]["main_conflict"] = "作者调整为公开名册的归属争议"
    edited = client.patch(BASE + "/tasks/story_core/artifact", json={"expected_revision": 1, "payload": changed})
    assert edited.status_code == 200, edited.text
    assert edited.json()["artifact"]["revision"] == 2
    assert edited.json()["artifact"]["source"] == "human"
    assert edited.json()["pipeline_stage"] == "world_ready"
    assert edited.json()["materialization_status"] == "outdated"
    assert store.build_graph_store().read_state().tasks["outline_execution_contract"].status == "stale"
    assert (store.webnovel_dir / "build_graph_materialization.json").read_bytes() == marker


def test_product_labels_failed_node_and_retry_includes_validation_feedback(tmp_path, monkeypatch):
    store, client = setup(tmp_path, monkeypatch)
    payloads = opening_payloads()
    invalid = deepcopy(payloads["character_seeds"])
    invalid["character_seeds"][0]["relationship_notes"] = []
    prompts = []

    class Gateway:
        def complete_stage(self, _stage, request):
            task = request.metadata["world_build_task"]
            payload = payloads[task]
            if task == "character_seeds":
                prompts.append(request.prompt)
                if len(prompts) == 1:
                    payload = invalid
            return SimpleNamespace(ok=True, text=json.dumps(payload, ensure_ascii=False), provider="test", model="test")

    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", Gateway())
    assert client.post(BASE + "/opening", json={}).status_code == 200
    start = client.post(BASE + "/orchestrations", json={"mode": "continue"}).json()
    failed = _wait_orchestration(client, "generic_webnovel", start["job_id"])
    assert failed["failure_task_id"] == "character_seeds"
    assert store.build_artifact("character_seeds") is None

    product_base = "/file-projects/generic_webnovel/product"
    view = client.get(product_base + "/build").json()
    assert view["selected"]["title"] == "角色种子"
    assert "具体关系" in view["selected"]["issues"][0]["message"]
    assert any(node["status"]["label"] == "等待前置任务" for node in view["parts"])
    retry = next(item for item in view["actions"] if item["label"] == "重试规划")
    response = client.post(product_base + "/actions", json={"token": retry["token"]})
    assert response.status_code == 200, response.text
    assert "已开始" in response.json()["message"]
    active = client.get(BASE + "/orchestrations/current").json()
    end = _wait_orchestration(client, "generic_webnovel", active["job_id"])
    assert end["status"] == "completed", end
    assert "上次校验发现的问题" in prompts[1]
    assert "具体关系" in prompts[1]


def test_opening_source_change_during_provider_never_commits_candidate(tmp_path, monkeypatch):
    store, client = setup(tmp_path, monkeypatch)
    entered, release = Event(), Event()

    class Gateway:
        def complete_stage(self, _stage, _request):
            entered.set()
            assert release.wait(10)
            return SimpleNamespace(ok=True, text=json.dumps(opening_payloads()["story_core"]), provider="test", model="test", resolved_model="test")

    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", Gateway())
    client.post(BASE + "/opening", json={})
    start = client.post(BASE + "/orchestrations", json={"mode": "continue"})
    try:
        assert entered.wait(5)
        store.update_project({"seed_outline": "作者在调用期间修改输入"})
    finally:
        release.set()
    job = _wait_orchestration(client, "generic_webnovel", start.json()["job_id"])
    assert job["status"] == "conflicted", job
    assert job["error_code"] == "project_world_changed"
    assert store.build_artifact("story_core") is None
    assert store.build_graph_store().artifact_history("story_core") == ()
    state = store.build_graph_store().read_state()
    assert state.tasks["story_core"].status == "ready"
    assert any(run.status == "conflict" for run in state.runs.values())
    assert not (store.webnovel_dir / "outline.json").exists()
    assert client.post(BASE + "/orchestrations", json={"mode": "continue"}).status_code == 409
    assert client.post(BASE + "/opening/input", json={"expected_graph_revision": state.graph_revision}).status_code == 200
    runtime.assert_sources_current(store)


def test_activation_rejects_written_projects_and_stale_revision(tmp_path, monkeypatch):
    store, client = setup(tmp_path, monkeypatch)
    before = tree(store)
    assert client.post(BASE + "/opening", json={"expected_graph_revision": 5}).status_code == 409
    assert tree(store) == before
    store.snapshot_store.replace_json_transaction({store.webnovel_dir / "state.json": {"current_chapter": 1}})
    before = tree(store)
    response = client.post(BASE + "/opening", json={})
    assert response.status_code == 409
    assert response.json()["detail"] == "opening_requires_unwritten_project"
    assert tree(store) == before


@pytest.mark.parametrize("initial,mode,task_set_changes", [
    ("generic_webnovel", "custom", True),
    ("game_webnovel", "traditional_class", False),
])
def test_topology_change_remains_readable_and_sync_migrates(tmp_path, monkeypatch, initial, mode, task_set_changes):
    from packages.story_core.models import NovelProject
    store = _store(tmp_path, plugin_id=initial)
    monkeypatch.setattr(file_projects, "_store_for", lambda _: store)
    client = TestClient(app)
    assert client.post(BASE + "/opening", json={}).status_code == 200
    assert client.post(BASE + "/opening/input", json={"expected_graph_revision": 0}).status_code == 200
    service = store.build_graph_service(runtime.graph_for(store, NovelProject.model_validate(store.project())).definition,
        validators=runtime.validators_for(store, NovelProject.model_validate(store.project())))
    run = service.start_run("story_core")
    assert service.commit_run(run.run_id, opening_payloads()["story_core"]).artifact is not None
    before_state = service.inspect_graph()
    history = {str(p): p.read_bytes() for p in store.build_graph_store().artifacts_dir.rglob("*.json")}
    old_run = store.build_graph_store().read_run(run.run_id)
    store.update_project({"world_blueprint": {"genre_plugin_ids": ["game_webnovel"], "power_progression_mode": mode}})
    before_read = tree(store)
    visible = client.get(BASE)
    assert visible.status_code == 200, visible.text
    assert client.get(BASE + "/tasks/story_core").status_code == 200
    assert tree(store) == before_read
    assert client.post(BASE + "/orchestrations", json={"mode": "continue"}).status_code == 409
    before_sync = tree(store)
    assert client.post(BASE + "/opening/input", json={"expected_graph_revision": 0}).status_code == 409
    assert tree(store) == before_sync
    synced = client.post(BASE + "/opening/input", json={"expected_graph_revision": before_state.graph_revision})
    assert synced.status_code == 200, synced.text
    state = store.build_graph_store().read_state()
    assert state.definition_fingerprint != before_state.definition_fingerprint
    assert (set(state.tasks) != set(before_state.tasks)) == task_set_changes
    assert "game_ecology" in state.tasks
    assert state.tasks["opening_input"].current_artifact_revision == 2
    assert state.tasks["story_core"].status == "stale"
    assert state.tasks["story_core"].current_artifact_revision == 1
    assert store.project()["pipeline_stage"] == "world_ready"
    assert store.build_graph_store().read_run(run.run_id) == old_run
    assert all(Path(p).read_bytes() == data for p, data in history.items())
    assert any(json.loads(p.read_text(encoding="utf-8")) == before_state.to_dict()
        for p in (store.webnovel_dir / "build_graph_archives").glob("opening-*/build_graph.json"))
    assert client.get(BASE).status_code == 200
    runtime.assert_sources_current(store)
    calls = []
    def complete(_stage, request):
        calls.append(request.metadata["world_build_task"])
        return SimpleNamespace(ok=True, text=json.dumps(opening_payloads()["story_core"]), provider="test", model="test", resolved_model="test")
    monkeypatch.setattr(file_projects, "shuangwen_model_gateway", SimpleNamespace(complete_stage=complete))
    resumed = client.post(BASE + "/orchestrations", json={"mode": "next"})
    assert resumed.status_code == 200, resumed.text
    job = _wait_orchestration(client, "generic_webnovel", resumed.json()["job_id"])
    assert job["status"] == "completed", job
    assert calls == ["story_core"]


def test_enabled_opening_rejects_legacy_outline_put_without_mutation(tmp_path, monkeypatch):
    from fastapi import FastAPI, APIRouter
    from apps.api.routes.file_project_outline import register_file_project_outline_routes
    store, client = setup(tmp_path, monkeypatch)
    fresh = FastAPI()
    router = APIRouter()
    register_file_project_outline_routes(router, store_for=lambda _: store, planning_generator=lambda: None)
    fresh.include_router(router)
    client = TestClient(fresh)
    runtime.activate(store, None)
    before = tree(store)
    response = client.put("/file-projects/generic_webnovel/outline", json={"arcs": [], "chapters": [{"chapter_number": 1}]})
    assert response.status_code == 422
    assert response.json()["detail"] == "opening_build_use_workbench"
    assert tree(store) == before
