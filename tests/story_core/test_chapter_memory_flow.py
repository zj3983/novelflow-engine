import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from packages.story_core.agents import pipeline
from packages.story_core.agents.fact_extractor import FactExtractor
from packages.story_core.canon.registry import CanonRegistry
from packages.story_core.character_agent import RuleBasedCharacterProposalProvider
from packages.story_core.continuity.snapshot import ChapterSnapshot
from packages.story_core.file_project_store import FileProjectStore
from packages.story_core.models import StoryState
from packages.story_core.orchestrator import StoryOrchestrator
from packages.story_core.world_state import append_continuity_facts
from tests.story_core.test_modular_pipeline_e2e import _StubDirectorRuntime, _StubWriterRuntime, _write_json


PREVIOUS = "船娘把断开的铜铃轻轻放进青瓷碗里。"
OLD = "青铜钥匙的齿背刻着三只白鹭。"
DEBT = "林昭欠船娘一枚青铜钥匙"
PLAN = "船主把朱砂账本送给了城南乐师"
ARRIVED = "林昭抵达青石渡口"
BODY = """林昭抵达青石渡口。台阶淹了两级，他扶住木桩，把踩进水里的那只鞋拔出来。船娘蹲在篷下，昨夜那只碗还搁在她脚边。他把鞋拎在手里，光脚跨上跳板。

“拿来了？”她手上缠着一团旧麻线，嘴里咬住线头，腾不出手。他把钥匙搁在自己膝头，让她先忙。湿裤脚往下滴水，过了好一会儿，船娘才把麻线绕完。她没伸手接，只叫他翻一面。三只白鹭一齐露出来，中间那只磨得浅些，翅尖让人摸得发亮。

船娘低头翻她的木箱。箱里尽是些不值钱的零碎，补过的网针、半截梳子，还有一本被水泡胀的渡钱簿。她从簿子底下摸出一张薄纸，摊在板上。纸上留着个黑印，三只鸟的翅尖一深一浅，连中间那道缺口都对得上。

“我替你拿回来的，是这个。”林昭说。

她点了点头，又把薄纸推到他手边。“先替我按住。纸干透以前，这印子碰一下就花。”船身被浪推了一把，他赶紧按住两角。船娘把碗往里挪了挪，断铃在瓷底滚了半圈。两个人蹲在一张窄板上，谁也没顾得上把钥匙收走。

岸上的卖茶人开始收摊，凳脚拖过石阶，响了两声。船娘伸指试了试纸角，才叫他松手。林昭把膝头让出来给她放纸，钥匙仍搁在两人中间。"""


class FerryDirector(_StubDirectorRuntime):
    def complete(self, request):
        result = super().complete(request)
        result.update(chapter_title="渡口对印", chapter_goal="带青铜钥匙去渡口认印", ending_state="纸上的印子晾干", hook="")
        result["scene_beats"][0].update(location="青石渡口", action="林昭来找船娘", result=PLAN)
        result["scene_beats"][1].update(location="渡船", action="对照齿印", result="薄纸晾干")
        return result


class FerryReviewer:
    def __init__(self):
        self.calls = []

    def complete(self, request):
        self.calls.append(request)
        if request.metadata.get("operation") != "candidate_delta_semantics":
            return {"issues": []}
        proposed = json.loads(request.prompt.split("## 拟提交变更\n")[-1])
        decisions = []
        for row in proposed:
            supported = (row["change"].get("to_location") == "青石渡口" and
                         row["change"]["source_sentence"].strip("。") == ARRIVED)
            decisions.append({"change_id": row["change_id"], "verdict": "supported" if supported else "unsupported",
                              "reason_code": "actual_event" if supported else "hypothetical"})
        return {"review_id": request.metadata["review_id"], "issues": [], "decisions": decisions}


class RecordingExtractor(FactExtractor):
    def extract(self, context):
        self.context = context
        return super().extract(context)


class FerryGateway:
    """Fixed provider responses; the production runtimes still assemble and log each request."""
    def __init__(self):
        self.director = FerryDirector()
        self.review = FerryReviewer()

    def complete_stage(self, stage, request):
        if request.operation == "character":
            payload = {"proposals": [{"name": "林昭", "goal": "认清钥匙齿印", "action": "请船娘验印", "priority": 6}]}
        elif stage == "director":
            payload = self.director.complete(request)
        elif stage == "writer":
            return SimpleNamespace(ok=True, text=BODY, raw={})
        elif request.operation == "contextual_prose_review":
            payload = {"issues": [], "pressure_check": {"verdict": "aligned", "planned_tone": "平静认印",
                       "existing_costs": "无", "added_pressure": "无", "teaching_tone": "平静交流",
                       "risk_change": "无", "interaction_pressure": "无", "interaction_quotes": []}}
        else:
            payload = self.review.complete(request)
        return SimpleNamespace(ok=True, text=json.dumps(payload, ensure_ascii=False), raw={})


def ferry_project(root: Path):
    root = root.resolve()
    store = FileProjectStore(root)
    _write_json(root / ".webnovel/project.json", {"project_id": "ferry", "title": "渡口旧事", "target_chapter_words": 500,
                "author_constraints": ["保留船娘的视角边界"]})
    _write_json(root / ".webnovel/outline.json", {
        "arcs": [{"id": "crossing", "title": "渡口", "start_chapter": 1, "end_chapter": 5}],
        "chapters": [{"chapter_number": n, "title": title, "goal": goal} for n, title, goal in [
            (1, "旧钥", "留下齿印"), (2, "雨夜", "修补窗户"), (3, "断铃", "安顿渡船"),
            (4, "渡口对印", "林昭带青铜钥匙寻船娘核对齿印"), (5, "揭纸", "收好拓印")]]})
    state = StoryState(story_id="ferry", outline="渡口寻物", genre="悬疑", style="朴素", current_chapter=3,
        characters=[{"name": "林昭", "role": "protagonist"}],
        continuity_facts=append_continuity_facts([], chapter_number=1, facts=[DEBT]),
        memory_index=[{"chapter_number": 1, "chapter_title": "旧钥", "summary": "留下了钥匙的齿印", "items": ["青铜钥匙"]},
                      {"chapter_number": 2, "chapter_title": "雨夜", "summary": "窗棂已经补好", "items": ["窗棂"]}],
        chapter_summaries=[{"chapter_number": 3, "summary": "船娘收好断铃", "next_focus": "明日安排船娘去城南订布"}])
    _write_json(root / ".webnovel/state.json", state.model_dump(mode="json"))
    for n, title, body in [(1, "旧钥", OLD), (2, "雨夜", "窗棂已经补好。"), (3, "断铃", PREVIOUS)]:
        paths = store.chapter_store.paths(n, title)
        paths["markdown"].parent.mkdir(parents=True, exist_ok=True)
        paths["markdown"].write_text(body, encoding="utf-8")
        _write_json(paths["json"], {"chapter_number": n, "chapter_title": title,
                                   "body_path": paths["markdown"].relative_to(root).as_posix()})
    registry = CanonRegistry()
    registry.add_character(name="林昭", entity_id="lin", lifecycle="active")
    store._save_canon_registry(registry)
    return store


def generate_ferry_candidate(store, review, *, body=BODY, persist=False):
    director, writer, extractor = FerryDirector(), _StubWriterRuntime(body), RecordingExtractor()
    orchestrator = StoryOrchestrator(use_modular_agents=True, project_root=store.root)
    engine = SimpleNamespace(generate_next_chapter=lambda story: orchestrator.generate_next_chapter(
        story, director_runtime=director, writer_runtime=writer, consistency_runtime=review, fact_extractor=extractor,
        character_agent=RuleBasedCharacterProposalProvider()))
    result = store.generate_next_chapter(engine=engine, persist=persist)
    return result, director, writer, extractor


def test_three_prompts_and_confirmed_facts_share_one_chapter(tmp_path, monkeypatch):
    store = ferry_project(tmp_path)
    review = FerryReviewer()
    monkeypatch.setattr(pipeline, "_default_consistency_runtime", lambda root: review)
    result, director, writer, extractor = generate_ferry_candidate(store, review)
    candidate = result["candidate"]
    snapshot = candidate["submission_payload"]["chapter_brief_snapshot"]
    prompts = [director.calls[0], writer.calls[0], review.calls[0]]
    assert {r.metadata["chapter_brief_id"] for r in prompts} == {candidate["context_snapshot_id"]}
    assert all(snapshot["chapter_brief"] in r.prompt for r in prompts)
    for marker in (PREVIOUS, DEBT, OLD, "保留船娘的视角边界"):
        assert all(marker in r.prompt for r in prompts)
    assert snapshot["reading"]["related"] == [{"chapter_number": 1, "title": "旧钥", "source": "chapter_body", "text": OLD}]
    assert "明日安排船娘去城南订布" not in snapshot["chapter_brief"]
    assert extractor.context.body == candidate["body"] == BODY
    assert PLAN in writer.calls[0].prompt and PLAN not in candidate["body"]
    assert store.persisted_state()["current_chapter"] == 3
    assert not store.chapter_store.paths(4, "渡口对印")["json"].exists()
    store.confirm_candidate(candidate["candidate_id"])
    assert review.calls[-1].metadata["operation"] == "candidate_delta_semantics"
    assert snapshot["chapter_brief"] in review.calls[-1].prompt
    state = store.persisted_state()
    assert state["current_chapter"] == 4
    for block in ("chapter_summaries", "memory_index", "continuity_facts", "timeline", "foreshadowing"):
        assert PLAN not in json.dumps(state[block], ensure_ascii=False)
    assert any(row["text"] == ARRIVED + "。" and row["source_chapter"] == 4 for row in state["continuity_facts"])
    assert store._load_canon_registry().get("lin").extensions["location"] == "青石渡口"
    _, next_snapshot = pipeline.prepare_chapter_inputs(tmp_path, 5, store._load_canon_registry())
    assert ARRIVED in next_snapshot["chapter_brief"] and PLAN not in next_snapshot["chapter_brief"]


def test_workbench_records_same_brief_through_managed_review(tmp_path, monkeypatch):
    store = ferry_project(tmp_path)
    gateway = FerryGateway()
    monkeypatch.setattr("packages.story_core.model_gateway.RuntimeModelGateway", lambda: gateway)
    monkeypatch.setattr("packages.story_core.agent_base.RuntimeModelGateway", lambda: gateway)
    monkeypatch.setattr("packages.story_core.contextual_prose_review.RuntimeModelGateway", lambda: gateway)
    candidate = store.generate_next_chapter(persist=False, require_review=True)["candidate"]
    store.confirm_candidate(candidate["candidate_id"])
    snapshot = store.chapter(4)["chapter_brief_snapshot"]
    log = store.prompt_call_log()
    calls = [log.get(row["call_id"]) for row in log.list(chapter_number=4)]
    assert [call["purpose"] for call in calls] == [
        "character", "director", "writer", "contextual_prose_review", "consistency", "candidate_delta_semantics"]
    assert all(call["chapter_brief_id"] == snapshot["chapter_brief_id"] for call in calls)
    assert all(snapshot["chapter_brief"] in call["user_prompt"] for call in calls[1:])
    preview = store.prompt_preview(4)
    common = next(row for row in preview["modules"] if row["key"] == "chapter_brief")
    assert common["content"] == snapshot["chapter_brief"]
    for key, call in zip(("director_plan", "writer_body", "review_agents"), (calls[1], calls[2], calls[4])):
        entry = next(row for row in preview["prompts"] if row["key"] == key)
        assert entry["content"] == call["user_prompt"]


@pytest.mark.parametrize("direct", [True, False])
def test_hypothetical_with_literal_quote_cannot_commit(tmp_path, monkeypatch, direct):
    store = ferry_project(tmp_path)
    review = FerryReviewer()
    monkeypatch.setattr(pipeline, "_default_consistency_runtime", lambda root: review)
    body = BODY.replace(ARRIVED, "林昭梦见自己抵达青石渡口")
    with pytest.raises(ValueError, match=r"generate_quality_failed:candidate\.semantic_unsupported"):
        result, *_ = generate_ferry_candidate(store, review, body=body, persist=direct)
        if not direct:
            store.confirm_candidate(result["candidate"]["candidate_id"], accept_quality_warnings=True)
    assert store.persisted_state()["current_chapter"] == 3
    assert "location" not in store._load_canon_registry().get("lin").extensions


def test_rewrite_omits_later_and_stale_sources(tmp_path):
    store = ferry_project(tmp_path)
    state = store.persisted_state()
    state["current_chapter"] = 9
    state["characters"][0]["location"] = "九章新址"
    _write_json(tmp_path / ".webnovel/state.json", state)
    store.continuity_store.write_snapshot(ChapterSnapshot(chapter_number=1, candidate_id="first", operation="generate",
        confirmed_at="2026-01-01", body_sha256="1", body_chars=len(OLD),
        state_after={"current_chapter": 1, "characters": [{"name": "林昭", "role": "主角", "location": "一章旧址"}],
                     "continuity_facts": [{"text": "九章新增事实", "source_chapter": 9}]}))
    director, snapshot = pipeline.prepare_chapter_inputs(tmp_path, 2, store._load_canon_registry())
    assert snapshot["as_of_chapter"] == 1 and director.character_cards[0]["location"] == "一章旧址"
    assert "九章" not in json.dumps(snapshot, ensure_ascii=False)
    runtimes = FerryDirector(), _StubWriterRuntime(BODY), FerryReviewer()
    StoryOrchestrator(use_modular_agents=True).generate_next_chapter_via_modular_pipeline(
        project_root=tmp_path, chapter_number=2, director_runtime=runtimes[0],
        writer_runtime=runtimes[1], consistency_runtime=runtimes[2])
    for runtime in runtimes:
        assert "一章旧址" in runtime.calls[0].prompt and "九章" not in runtime.calls[0].prompt
    store.continuity_store.mark_stale([1])
    _, stale = pipeline.prepare_chapter_inputs(tmp_path, 2, store._load_canon_registry())
    assert stale["stale_base_state"] and not stale["reading"]["tail"] and not stale["characters"]
    _, first = pipeline.prepare_chapter_inputs(tmp_path, 1, store._load_canon_registry())
    assert not first["reading"]["tail"] and not first["reading"]["related"]


def test_older_pending_plan_summary_cannot_be_promoted_when_extraction_is_empty(tmp_path):
    from packages.story_core.continuity.delta import ContinuityDelta
    store = ferry_project(tmp_path)
    result, *_ = generate_ferry_candidate(store, FerryReviewer(), body=BODY.replace(ARRIVED, "渡口的风吹来"))
    candidate = store.candidate_store.get(result["candidate"]["candidate_id"])
    candidate.submission_payload.pop("chapter_brief_snapshot")
    candidate.submission_payload["chapter_summary"].update(summary=PLAN, facts=[PLAN], unresolved_threads=[PLAN], next_focus=PLAN)
    candidate.continuity_delta = ContinuityDelta(chapter_number=4)
    store.candidate_store.save(candidate)
    store.confirm_candidate(candidate.candidate_id)
    summary = store.persisted_state()["chapter_summaries"][-1]
    assert summary["facts"] == [] and not summary["unresolved_threads"]
    assert PLAN not in str(summary) and PLAN not in str(store.persisted_state()["continuity_facts"])


def test_candidate_revision_writer_and_reviewer_use_the_same_brief(tmp_path):
    from packages.story_core.candidate_editing import candidate_authority, revise_with_ai
    store = ferry_project(tmp_path)
    result, *_ = generate_ferry_candidate(store, FerryReviewer())
    candidate = store.candidate_store.get(result["candidate"]["candidate_id"])
    guidance = "认印后再给船娘一句对白。"
    writer = _StubWriterRuntime(BODY + "船娘说：“收好了。”")
    review = FerryReviewer()
    revised = revise_with_ai(store, candidate.candidate_id, expected=candidate_authority(candidate),
                             guidance=guidance, writer_runtime=writer, consistency_runtime=review)
    snapshot = revised.submission_payload["chapter_brief_snapshot"]
    assert revised.context_snapshot_id == writer.calls[0].metadata["chapter_brief_id"] == snapshot["chapter_brief_id"]
    assert snapshot["chapter_brief"] in writer.calls[0].prompt and snapshot["chapter_brief"] in review.calls[-1].prompt
    assert guidance in snapshot["chapter_brief"] and OLD in snapshot["chapter_brief"]


def test_game_chapter_does_not_infer_facts_from_quoted_panel_or_keywords(tmp_path, monkeypatch):
    store = ferry_project(tmp_path)
    state = store.persisted_state()
    state.update(genre="网游", genre_plugin_ids=["game_webnovel"])
    _write_json(tmp_path / ".webnovel/state.json", state)
    review = FerryReviewer()
    monkeypatch.setattr(pipeline, "_default_consistency_runtime", lambda root: review)
    body = BODY + "有人打趣：“要是论坛肯把钱袋改成这样就好了，钱袋：999铜币。”"
    result, *_ = generate_ferry_candidate(store, review, body=body)
    store.confirm_candidate(result["candidate"]["candidate_id"])
    saved = store.persisted_state()
    assert all("999" not in row["text"] for row in saved["continuity_facts"])
    assert "999" not in str(saved.get("progression_ledger"))
    assert all(card["name"] != "论坛" for card in saved["characters"])
    assert not (saved.get("time_state") or {}).get("chapter_time_spans")
    assert store._load_canon_registry().get("lin").extensions["location"] == "青石渡口"
