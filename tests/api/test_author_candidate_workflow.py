import time

import pytest

from packages.story_core.agents import pipeline
from tests.api.test_creation_product_routes import client_for, tree
from tests.story_core.test_candidate_confirmation_transaction import _write_json
from tests.story_core.test_generated_candidate_semantics import SemanticReview, generate_candidate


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
    review = client.post(f"{edited_path}/recheck", json={"expected": expected})
    assert review.status_code == 200, review.text
    job_id = review.json()["job_id"]
    deadline = time.monotonic() + 10
    while True:
        job = client.get(f"{base}/generation-jobs/{job_id}").json()
        if job["status"] not in {"queued", "running"} or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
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

    final = client.post(f"{edited_path}/confirm", params={"expected": reviewed["revision"]})
    assert final.status_code == 200, final.text
    assert final.json()["project"]["writing_resume"] is None
    assert store.chapter(1)["body"] == body
    assert store.persisted_state()["current_chapter"] == 1
    assert client.post(f"{edited_path}/confirm", params={"expected": reviewed["revision"]}).status_code == 200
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
