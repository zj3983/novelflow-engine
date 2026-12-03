from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app
from apps.api.routes import file_projects
from apps.api.services.continuous_generation import ContinuousGenerationJobStore
from packages.story_core.engine import ChapterBundle
from packages.story_core.file_project_store import FileProjectStore
# The Python environment has an unrelated installed ``tests`` package;
# include this repository's tests directory so we can reuse its synthetic
# project builders without copying their setup logic.
import tests as installed_tests_package

installed_tests_package.__path__.append(str(Path(__file__).resolve().parents[1]))
from tests.api.test_story_routes import _make_file_project, _seed_generation_outline
from tests.story_core.test_candidate_confirmation_transaction import _long_body
from tests.story_core.test_opening_prose import prepared_store


class FakeEngine:
    """Provider-free engine that returns a deterministic synthetic chapter."""

    instances: list["FakeEngine"] = []

    def __init__(self, **_kwargs):
        self.calls = 0
        self.instances.append(self)

    def generate_next_chapter(self, story):
        self.calls += 1
        chapter_number = int(story.current_chapter or 0) + 1
        return ChapterBundle(
            chapter_number=chapter_number,
            chapter_title=f"合成章节{chapter_number}",
            body=_long_body(f"合成章节{chapter_number}"),
            next_outline="继续追查可验证的线索。",
            updated_story=story,
            quality_report={"ok": True},
            context_snapshot_id=f"synthetic-context-{chapter_number}",
        )


@pytest.fixture
def api(tmp_path: Path, monkeypatch):
    export_root = tmp_path / "projects"
    export_root.mkdir()
    monkeypatch.setenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR", str(export_root))
    monkeypatch.setattr("packages.story_core.engine.StoryEngine", FakeEngine)
    monkeypatch.setattr(file_projects, "_user_facing_generation_error", lambda exc: str(exc))
    FakeEngine.instances.clear()
    file_projects._file_generation_jobs.clear()
    file_projects._active_file_generation_jobs.clear()
    file_projects._active_continuous_generation_jobs.clear()
    submitted_generation: list[tuple[object, tuple[object, ...], dict[str, object]]] = []
    submitted_continuous: list[tuple[object, tuple[object, ...], dict[str, object]]] = []

    def run_generation_inline(fn, *args, **kwargs):
        submitted_generation.append((fn, args, kwargs))
        fn(*args, **kwargs)

    monkeypatch.setattr(file_projects._file_generation_executor, "submit", run_generation_inline)
    monkeypatch.setattr(
        file_projects._continuous_generation_executor,
        "submit",
        lambda fn, *args, **kwargs: submitted_continuous.append((fn, args, kwargs)),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, export_root, submitted_generation, submitted_continuous
    file_projects._file_generation_jobs.clear()
    file_projects._active_file_generation_jobs.clear()
    file_projects._active_continuous_generation_jobs.clear()


def _opening_project(export_root: Path):
    setup_root = export_root / ".opening-fixture"
    setup_root.mkdir()
    prepared = prepared_store(setup_root)
    project_root = export_root / "generic_webnovel"
    prepared.root.rename(project_root)
    store = FileProjectStore(project_root)
    return store, "generic_webnovel"


def _seed_old_project(export_root: Path) -> tuple[FileProjectStore, str]:
    root = export_root / "p-standard"
    root.mkdir()
    _make_file_project(root, project_id="p-standard", state={"story_id": "s-standard", "current_chapter": 0, "world_facts": []})
    _seed_generation_outline(root, 1)
    return FileProjectStore(root), "p-standard"


def test_opening_generation_job_saves_pending_candidate_without_persisting_chapter(
    api, monkeypatch
) -> None:
    client, export_root, submitted, _continuous = api
    store, project_id = _opening_project(export_root)
    original = FileProjectStore.generate_next_chapter
    calls: list[tuple[bool, bool]] = []

    def record_generation(self, *args, **kwargs):
        calls.append((kwargs.get("persist", True), kwargs.get("accept_quality_warnings", False)))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(FileProjectStore, "generate_next_chapter", record_generation)

    started = client.post(f"/file-projects/{project_id}/generation-jobs", json={})

    assert started.status_code == 200, started.text
    job_id = started.json()["job_id"]
    completed = client.get(f"/file-projects/{project_id}/generation-jobs/{job_id}")
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed", completed.json()
    assert calls == [(False, False)]
    assert len(submitted) == 1
    candidates = store.candidate_store.list(project_id=str(store.project()["project_id"]), chapter_number=1)
    assert len(candidates) == 1
    assert candidates[0].status == "pending"
    assert store.chapter_numbers() == []
    assert int(store.state().get("current_chapter") or 0) == 0
    assert store._candidate_canon_view() == {"by_id": {}, "by_kind": {}, "by_alias": {}}
    assert not (store.story_system_dir / "canon" / "registry.json").exists()
    assert "file:generic_webnovel" not in file_projects._active_file_generation_jobs


def test_existing_project_generation_job_keeps_legacy_persistence_behavior(api, monkeypatch) -> None:
    client, export_root, _submitted, _continuous = api
    store, project_id = _seed_old_project(export_root)
    original = FileProjectStore.generate_next_chapter
    calls: list[tuple[bool, bool]] = []

    def record_generation(self, *args, **kwargs):
        calls.append((kwargs.get("persist", True), kwargs.get("accept_quality_warnings", False)))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(FileProjectStore, "generate_next_chapter", record_generation)

    started = client.post(f"/file-projects/{project_id}/generation-jobs", json={})

    assert started.status_code == 200, started.text
    completed = client.get(f"/file-projects/{project_id}/generation-jobs/{started.json()['job_id']}")
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "completed"
    assert calls == [(True, True)]
    assert store.chapter_numbers() == [1]
    assert store.state()["current_chapter"] == 1
    assert FakeEngine.instances[-1].calls == 1


def test_opening_rejects_continuous_generation_without_creating_or_submitting_job(api) -> None:
    client, export_root, _submitted, submitted_continuous = api
    store, project_id = _opening_project(export_root)
    canon_before = store._candidate_canon_view()

    response = client.post(
        f"/file-projects/{project_id}/continuous-generation-jobs", json={"count": 2}
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "opening_continuous_generation_unsupported"
    direct_generate = client.post(f"/file-projects/{project_id}/generate-next", json={})
    assert direct_generate.status_code == 409
    assert direct_generate.json()["detail"] == "opening_candidate_confirmation_required"
    assert submitted_continuous == []
    assert not (store.story_system_dir / "continuous-generation-jobs").exists()
    assert store.chapter_numbers() == []
    assert int(store.state().get("current_chapter") or 0) == 0
    assert store._candidate_canon_view() == canon_before
    assert FakeEngine.instances == []
    assert file_projects._active_continuous_generation_jobs == {}


def test_opening_safe_recovery_stops_durable_continuous_job_and_clears_active_slot(api) -> None:
    client, export_root, _submitted, submitted_continuous = api
    store, project_id = _opening_project(export_root)
    story_id = file_projects._story_id_for(store)
    jobs = ContinuousGenerationJobStore(store.root)
    job = jobs.create(
        project_id=file_projects._public_project_id(store),
        story_id=story_id,
        count=2,
        start_chapter=1,
    )
    file_projects._active_continuous_generation_jobs[story_id] = str(job["job_id"])

    response = client.get(f"/file-projects/{project_id}/continuous-generation-jobs/current")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "stopped"
    assert response.json()["stop_reason"] == "opening_continuous_generation_unsupported"
    saved = jobs.load(str(job["job_id"]))
    assert saved is not None
    assert saved["status"] == "stopped"
    assert saved["stop_reason"] == "opening_continuous_generation_unsupported"
    assert not file_projects._active_continuous_generation_jobs
    assert submitted_continuous == []
    assert FakeEngine.instances == []
    assert store.chapter_numbers() == []
    assert int(store.state().get("current_chapter") or 0) == 0


def test_opening_rewrite_and_expand_requests_do_not_change_an_accepted_chapter(api) -> None:
    client, export_root, _submitted, _continuous = api
    store, project_id = _opening_project(export_root)
    started = client.post(f"/file-projects/{project_id}/generation-jobs", json={})
    assert started.status_code == 200, started.text
    candidates = store.candidate_store.list(project_id=str(store.project()["project_id"]), chapter_number=1)
    assert candidates and candidates[-1].status == "pending", store.root
    candidate_id = candidates[-1].candidate_id
    confirmed = client.post(f"/file-projects/{project_id}/candidates/{candidate_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert store.chapter_numbers() == [1]
    accepted_chapter_before = store.chapter(1)
    state_before = store.state()
    canon_path = store.story_system_dir / "canon" / "registry.json"
    canon_before = canon_path.read_bytes() if canon_path.exists() else None
    submitted_before = len(_submitted)

    rewrite = client.post(
        f"/file-projects/{project_id}/generation-jobs", json={"chapter_number": 1}
    )
    expand = client.post(
        f"/file-projects/{project_id}/generation-jobs",
        json={"chapter_number": 1, "operation": "expand"},
    )
    direct_rewrite = client.post(
        f"/file-projects/{project_id}/regenerate-chapter",
        json={"chapter_number": 1},
    )

    for response in (rewrite, expand, direct_rewrite):
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "opening_prose_operation_unsupported"
    assert len(_submitted) == submitted_before
    assert store.chapter(1) == accepted_chapter_before
    assert store.state() == state_before
    assert (canon_path.read_bytes() if canon_path.exists() else None) == canon_before
    assert not file_projects._active_file_generation_jobs

def test_trial_scene_is_candidate_only_until_confirmed_and_preserves_facts_on_discard(api, monkeypatch):
    from packages.story_core.agents import pipeline
    from packages.story_core.canon.registry import CanonRegistry
    from packages.story_core.modular_bundle_adapter import adapt_modular_bundle_to_legacy
    from tests.story_core.test_generated_candidate_semantics import Director, Writer, SemanticReview

    requests = []
    class SceneDirector(Director):
        def complete(self, request):
            requests.append(request.prompt)
            return {**super().complete(request), "entity_requirements": []}

    class SceneWriter(Writer):
        def complete(self, request):
            requests.append(request.prompt)
            return super().complete(request)

    class TrialEngine:
        def __init__(self, *, project_root, **_):
            self.root = project_root

        def generate_next_chapter(self, story):
            modular = pipeline.run_modular_pipeline(
                project_root=self.root, chapter_number=1, canon_registry=CanonRegistry(),
                director_runtime=SceneDirector(), writer_runtime=SceneWriter(_long_body("夜班失物处")),
                consistency_runtime=SemanticReview("supported", None),
            )
            return adapt_modular_bundle_to_legacy(story=story, modular_bundle=modular, chapter_number=1)

    monkeypatch.setattr("packages.story_core.engine.StoryEngine", TrialEngine)
    monkeypatch.setattr(pipeline, "_default_consistency_runtime", lambda root: SemanticReview("supported", None))
    client, _export_root, _jobs, _continuous = api
    created = client.post("/file-projects", json={
        "mode": "trial", "title": "夜班失物处", "novel_type_id": "urban",
        "publication_platform_id": "fanqie", "reader_channel_id": "female",
    })
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["next_path"].endswith("/trial")
    base = f"/file-projects/{project['project_id']}"
    store = FileProjectStore(Path(project["source_path"]))
    scene = {"goal": "夜班船工要找到失主", "obstacle": "两人拿着相同的号码牌", "payoff": "失主主动承认换过号码牌"}
    assert client.put(base + "/opening-trial", json={**scene, "obstacle": " "}).status_code == 422
    assert client.put(base + "/opening-trial", json=scene).json() == scene
    assert client.get(base + "/opening-trial").json() == scene
    assert [c["chapter_number"] for c in store.project_outline()["chapters"]] == [1]
    intent = client.get(base + "/future-intent").json()
    assert client.put(base + "/future-intent", json={"text": "让失主先指出号码牌的缺口", "expected_source": intent["source"]}).status_code == 200
    facts_before = store._candidate_canon_view()
    state_before = store.persisted_state()
    assert client.post(base + "/generate-next", json={}).status_code == 409
    for decision in ("discard", "confirm"):
        started = client.post(base + "/generation-jobs", json={})
        assert started.status_code == 200, started.text
        job = client.get(base + "/generation-jobs/" + started.json()["job_id"]).json()
        assert job["status"] == "completed", job
        pending = [c for c in store.candidate_store.list(chapter_number=1) if c.status == "pending"]
        assert len(pending) == 1 and store.chapter_numbers() == []
        assert client.put(base + "/opening-trial", json=scene).status_code == 409
        assert store.opening_setup()["next_path"].endswith(f"/write?chapter=1&candidate={pending[0].candidate_id}")
        path = base + f"/candidates/{pending[0].candidate_id}"
        if decision == "confirm":
            assert any(scene["goal"] in prompt for prompt in requests)
            assert all("让失主先指出号码牌的缺口" in prompt for prompt in requests)
            assert "番茄" in requests[-1]
            version = client.get(path).json()["workflow"]
            edited = client.post(path + "/edit", json={
                "body": pending[0].body + "他将号码牌放回桌面。",
                "expected": version["revision"], "expected_source": version["source_revision"],
            })
            assert edited.status_code == 200, edited.text
            path = base + "/candidates/" + edited.json()["candidate"]["candidate_id"]
            assert client.post(path + "/confirm").json()["detail"] == "candidate_review_required"
            monkeypatch.setattr(file_projects._file_generation_executor, "submit",
                                lambda fn, *args, **kwargs: _jobs.append((fn, args, kwargs)))
            review = client.post(path + "/recheck", json={"expected": edited.json()["workflow"]["revision"]})
            assert review.status_code == 200, review.text
            fn, args, kwargs = _jobs[-1]
            fn(*args, **kwargs)
            reviewed_job = client.get(base + "/generation-jobs/" + review.json()["job_id"]).json()
            assert reviewed_job["status"] == "completed", reviewed_job
        response = client.post(path + "/" + decision)
        assert response.status_code == 200, response.text
        if decision == "discard":
            assert store._candidate_canon_view() == facts_before
            assert store.persisted_state() == state_before and store.chapter_numbers() == []
    assert store.persisted_state()["current_chapter"] == 1
    assert client.put(base + "/opening-trial", json=scene).status_code == 409
    next_step = store.volume_workflow_status(2)
    assert next_step["first_volume"] and next_step["next_action"] == "design_next_volume" and not next_step.get("trial")
    from tests.story_core.test_file_project_store import _NextVolumeGenerator, _designed_next_volume

    chapter_before = store.chapter(1)
    generator = _NextVolumeGenerator(_designed_next_volume(start_chapter=1, end_chapter=50))
    first_volume = store.design_next_volume(generator)
    assert first_volume["volume_range"] == [1, 50]
    assert store.chapter(1) == chapter_before and store.persisted_state()["current_chapter"] == 1
    old = client.get(base + "/future-intent").json()
    assert old["from_chapter"] == 2
    saved = client.put(base + "/future-intent", json={"text": "下章让失主先作选择", "expected_source": old["source"]})
    assert saved.status_code == 200, saved.text
    assert saved.json() == client.get(base + "/future-intent").json()
    assert saved.json()["from_chapter"] == 2 and saved.json()["text"] == "下章让失主先作选择"
    assert client.put(base + "/future-intent", json={"text": "覆盖旧版本", "expected_source": old["source"]}).status_code == 409
