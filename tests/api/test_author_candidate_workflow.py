from functools import partial
from pathlib import Path

import pytest

from apps.api.routes import file_projects
from packages.story_core.agents import pipeline
from tests.api.test_creation_product_routes import client_for, tree
from tests.story_core.test_candidate_confirmation_transaction import _write_json
from tests.story_core.test_generated_candidate_semantics import SemanticReview, generate_candidate


def test_home_resumes_actionable_drafts_without_opening_archived_bodies(tmp_path, monkeypatch):
    from packages.story_core.candidate_draft import CandidateDraft
    from packages.story_core.file_project_store import FileProjectStore

    books = tmp_path / "books"
    store = FileProjectStore(books / "resume-test")
    project = {"project_id": "resume-test", "active_story_id": "file:resume-test", "status": "writing"}
    state = {"story_id": "resume-test", "current_chapter": 2}
    _write_json(store.webnovel_dir / "project.json", project)
    _write_json(store.webnovel_dir / "state.json", state)
    _write_json(store.story_system_dir / "MASTER_SETTING.json", {"project": project, "state": state})
    old = CandidateDraft.create(project_id="file:resume-test", chapter_number=1, body="旧稿", operation="regenerate")
    store.candidate_store.save(old)
    closed = CandidateDraft.create(project_id="resume-test", chapter_number=2, body="后续章节定稿").confirm()
    store.candidate_store.save(closed)
    orphan = CandidateDraft.create(project_id="file:resume-test", chapter_number=2, body="遗留初稿")
    store.candidate_store.save(orphan)
    monkeypatch.setenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR", str(books))
    client = client_for(monkeypatch)
    opened = []
    read = Path.read_text

    def observe(path, *args, **kwargs):
        if path.parent == store.candidate_store.directory and path.suffix == ".json":
            opened.append(path.name)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", observe)
    base = "/file-projects/file:resume-test"
    assert client.get(base).json()["writing_resume"] is None
    assert client.get("/file-projects").json()[0]["writing_resume"] is None
    assert opened == []

    rewrite = CandidateDraft.create(project_id="file:resume-test", chapter_number=1, body="正在重写", operation="regenerate")
    store.candidate_store.save(rewrite)
    assert client.get(base).json()["writing_resume"]["candidate_id"] == rewrite.candidate_id
    fresh = CandidateDraft.create(project_id="resume-test", chapter_number=3, body="新的候选")
    fresh.review_binding = {"state": "checked", "source": "earlier-state"}
    store.candidate_store.save(fresh)
    assert client.get(base).json()["writing_resume"] == {
        "kind": "needs_review", "candidate_id": fresh.candidate_id, "chapter_number": 3,
    }
    assert opened == []


def test_author_edits_rechecks_and_confirms_the_reviewed_version(tmp_path, monkeypatch):
    export_root = tmp_path / "books"
    store, original, _, _ = generate_candidate(export_root / "synthetic-review", "林照获得铜钱。")
    _write_json(store.story_system_dir / "MASTER_SETTING.json", {
        "project": store.project(), "state": store.persisted_state(),
    })
    monkeypatch.setenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR", str(export_root))
    monkeypatch.setattr(
        pipeline, "_default_consistency_runtime", lambda root: SemanticReview("supported", None),
    )
    original.project_id = "file:synthetic-review"
    store.candidate_store.save(original)
    base = "/file-projects/file:synthetic-review"
    client = client_for(monkeypatch)

    before = tree(store)
    summary = client.get("/file-projects").json()[0]
    project = client.get(base).json()
    assert summary["current_chapter"] == project["branches"][0]["current_chapter"] == 0
    assert summary["writing_resume"] == project["writing_resume"] == {
        "kind": "pending", "chapter_number": 1, "candidate_id": original.candidate_id,
    }
    candidate_path = f"{base}/candidates/{original.candidate_id}"
    initial = client.get(candidate_path).json()["workflow"]
    assert initial["can_edit"]
    assert any(
        change["change"]["source_sentence"] == "林照获得铜钱。"
        for change in initial["changes"]
    )
    assert tree(store) == before

    body = original.body.replace("铜钱", "银票", 1)
    response = client.post(f"{candidate_path}/edit", json={
        "body": body, "expected": initial["revision"], "expected_source": initial["source_revision"],
    })
    assert response.status_code == 200, response.text
    edit = response.json()
    edited_id = edit["candidate"]["candidate_id"]
    assert edited_id != original.candidate_id
    assert client.get(candidate_path).json()["candidate"]["body"] == original.body
    assert store.candidate_store.get(original.candidate_id).status == "superseded"
    assert client.get(base).json()["writing_resume"]["kind"] == "needs_review"
    assert store.persisted_state()["current_chapter"] == 0
    assert edit["workflow"]["changes"] is None

    edited_path = f"{base}/candidates/{edited_id}"
    expected = edit["workflow"]["revision"]
    premature = client.post(f"{edited_path}/confirm", params={"expected": expected, "force": True})
    assert premature.json()["detail"] == "candidate_review_required"
    scheduled = []
    with monkeypatch.context() as paused_executor:
        paused_executor.setattr(
            file_projects._file_generation_executor, "submit",
            lambda run, *args, **kwargs: scheduled.append(partial(run, *args, **kwargs)),
        )
        review = client.post(f"{edited_path}/recheck", json={"expected": expected})
        assert review.status_code == 200, review.text
        job_id = review.json()["job_id"]
        list_resume = client.get("/file-projects").json()[0]["writing_resume"]
        detail_resume = client.get(base).json()["writing_resume"]
    [run_review] = scheduled
    run_review()

    assert list_resume == detail_resume == {
        "kind": "reviewing", "chapter_number": 1, "job_id": job_id, "candidate_id": edited_id,
    }
    job = client.get(f"{base}/generation-jobs/{job_id}").json()
    assert job["status"] == "completed", job
    assert job["candidate_id"] == edited_id
    reviewed = client.get(edited_path).json()["workflow"]
    assert reviewed["revision"] != expected
    assert reviewed["review_state"] == "checked"
    inventory = next(item for item in reviewed["changes"] if item["change_id"].startswith("inventory_changes:"))
    assert inventory["change"]["item"] == "银票"
    assert inventory["change"]["delta"] == 1
    assert inventory["verdict"] == "supported"
    stale = client.post(f"{edited_path}/confirm", params={"expected": expected})
    assert stale.status_code == 409
    assert store.persisted_state()["current_chapter"] == 0

    final = client.post(f"{edited_path}/confirm", params={"expected": reviewed["revision"], "compact": True})
    assert final.status_code == 200, final.text
    saved = final.json()
    assert saved["project"]["writing_resume"] is None
    assert saved["chapter"]["body"] == body
    assert saved["overview"]["chapters"][0]["chapter_title"] == saved["chapter"]["chapter_title"]
    assert "history" not in saved["overview"] and "story" not in saved
    assert store.chapter(1)["body"] == body
    assert store.persisted_state()["current_chapter"] == 1
    repeated = client.post(f"{edited_path}/confirm", params={"expected": reviewed["revision"]})
    assert repeated.status_code == 200
    assert repeated.json()["story"]["history"][0]["body"] == body
    assert store._load_canon_registry().get("char-linzhao").extensions["inventory"] == {
        "银票": {"quantity": 1, "last_chapter": 1},
    }


@pytest.mark.parametrize("use_prefix", [False, True])
def test_confirmation_accepts_the_project_id_alias_without_bypassing_review(tmp_path, use_prefix):
    from packages.story_core.candidate_draft import CandidateDraft
    from packages.story_core.file_project_store import FileProjectStore

    store = FileProjectStore(tmp_path)
    candidate = CandidateDraft.create(
        project_id=("file:" if use_prefix else "") + tmp_path.name,
        chapter_number=1, body="尚未复核的修订稿。",
    )
    candidate.review_binding = {"state": "unchecked"}
    store.candidate_store.save(candidate)
    with pytest.raises(ValueError, match="candidate_review_required"):
        store.confirm_candidate(candidate.candidate_id)
