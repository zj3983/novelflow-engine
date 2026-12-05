from copy import deepcopy
import json

import pytest

from packages.story_core.candidate_editing import candidate_authority, review_digest, save_edit
from packages.story_core.opening_build.execution import source_fingerprint
from tests.story_core.test_opening_prose import FakeEngine, prepared_store


def test_review_of_edited_candidate_catches_omitted_outline_requirement(tmp_path):
    from packages.story_core.candidate_editing import recheck
    from packages.story_core.file_project_store import ChapterQualityError
    from tests.story_core.test_chapter_memory_flow import ferry_project, generate_ferry_candidate, FerryReviewer
    from tests.story_core.test_contextual_prose_review import Gateway

    store = ferry_project(tmp_path)
    path = store.webnovel_dir / "outline.json"
    outline = json.loads(path.read_text(encoding="utf-8"))
    outline["chapters"][3]["must_include"] = ["船报须报出潮位"]
    path.write_text(json.dumps(outline, ensure_ascii=False), encoding="utf-8")
    reviewer = FerryReviewer()
    generated, *_ = generate_ferry_candidate(store, reviewer)
    original = store.candidate_store.get(generated["candidate"]["candidate_id"])
    edited = save_edit(store, original.candidate_id, body=original.body + "\n船娘回到船头。",
                       expected=candidate_authority(original), expected_source=source_fingerprint(store))
    gateway = Gateway({"issues": [], "coverage": [
        {"index": 1, "status": "missing", "quote": "", "reason": "船娘虽在场，全文没有播报潮位。"}]})
    checked = recheck(store, edited.candidate_id, expected=candidate_authority(edited),
                      consistency_runtime=reviewer, context_review_gateway=gateway)
    assert checked.quality_report["contextual_prose_review"]["coverage"][0]["status"] == "missing"
    assert "船报" in checked.quality_report["simplified_review"]["issues"][0]["message"]
    with pytest.raises(ChapterQualityError, match="must_include"):
        store.confirm_candidate(checked.candidate_id, accept_quality_warnings=True)
    assert store.persisted_state()["current_chapter"] == 3


def test_manual_revision_preserves_old_body_and_cannot_reuse_old_review(tmp_path, monkeypatch):
    store = prepared_store(tmp_path)
    result = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
    old = store.candidate_store.get(result["candidate_id"])
    original = deepcopy(old.to_dict())
    from packages.story_core.model_gateway.runtime_gateway import RuntimeModelGateway

    monkeypatch.setattr(RuntimeModelGateway, "complete", lambda *_a, **_k: pytest.fail("Manual save called model"))
    revised = save_edit(store, old.candidate_id, body=old.body + "\n林照留下核对日期。",
                        expected=candidate_authority(old), expected_source=source_fingerprint(store))
    assert revised.candidate_id != old.candidate_id
    assert store.candidate_store.get(old.candidate_id).body == original["body"]
    assert revised.quality_report == {}
    assert revised.review_binding["state"] == "unchecked"
    with pytest.raises(ValueError, match="candidate_review_required"):
        store.confirm_candidate(revised.candidate_id, accept_quality_warnings=True)
    assert store.chapter_numbers() == []
    assert store.candidate_store.get(revised.candidate_id).body == revised.body
    with pytest.raises(ValueError):
        store.confirm_candidate(old.candidate_id, accept_quality_warnings=True)


def test_confirmation_rejects_body_changed_after_checked_binding(tmp_path):
    store = prepared_store(tmp_path)
    result = store.generate_next_chapter(engine=FakeEngine(), persist=False)["candidate"]
    candidate = store.candidate_store.get(result["candidate_id"])
    candidate.review_binding = {"state": "checked", "source": source_fingerprint(store),
                                "result": review_digest(candidate)}
    candidate.body += "\n未经检查的新内容。"
    store.candidate_store.save(candidate)
    with pytest.raises(ValueError, match="candidate_review_required"):
        store.confirm_candidate(candidate.candidate_id, accept_quality_warnings=True)
    assert store.chapter_numbers() == []
