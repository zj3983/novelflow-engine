"""Long-project fixture for comparing the actual workbench requests before and after retrieval."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from packages.story_core.agents.pipeline import prepare_chapter_inputs
from packages.story_core.context.prose_search import search_confirmed_prose
from packages.story_core.continuity.snapshot import ChapterSnapshot
from tests.story_core.test_chapter_memory_flow import FerryGateway, ferry_project
from tests.story_core.test_modular_pipeline_e2e import _write_json


LAMP = "迟霜灯纹的缺口朝南，灯座下压着半页借据。"
CAST_FACT = "阿昭答应替花匠保管北屋的备用门闩。"
ITEM_FACT = "铜灯座的底盘一直由西市匠人代修。"
THREAD_FACT = "旧纸鸢的右翼藏着一枚封蜡。"
UNRELATED = "号运单已经归档"
FERRY_NOTICE = "本章渡口必须有一次船报，实际报出当时的潮位，播报内容仅限潮位。"
BODY = """林昭抵达青石渡口。雨刚停，船娘把窗板支出去半尺，又扶住松动的榫头。他端着铜灯座站在船沿，等她把那截木楔敲牢，才将东西放到方桌上。油灯挪开后，桌上的湿印被风一点点吹淡。

船娘没急着验灯。她从袖口翻出一小方棉布，把底盘边缘的泥一寸寸擦净。灯身留着几圈细细的凿痕。她叫林昭捏着灯耳慢慢转，转到朝南的缺口才喊停。林昭低下身，借窗外的光看见了那道断口。外头有船靠岸，缆绳磨着木桩，他把桌脚垫稳，灯座才没再晃。

“别抠，纸会破。”船娘用两根竹签探进底盘，轻轻往上一托。发黄的纸角露了出来，还有一道被压平的旧折痕。林昭伸手扶住灯，任她一点一点把纸抽出来。

纸只有半页，边上少了一角。墨迹洇得厉害，最后一笔几乎看不见了。她找了块干木板垫在下面，把两支竹签横在两端，再用那方棉布吸走纸背的潮气。林昭看得仔细，纸边留着两个小小的针孔，孔距跟灯座底下两颗铜钉正好相合。

船娘将纸上还能辨认的字轻轻念了一遍。林昭听完没有催她，只把搭在船边的帘子拉低些。日头斜着打进来，两人就着那点光，把针孔一处一处对齐。"""


class LampGateway(FerryGateway):
    def complete_stage(self, stage, request):
        if request.operation == "item_feature_observations":
            return SimpleNamespace(ok=True, text='{"observations":[{"index":1,"quote":""}]}', raw={})
        if stage == "writer":
            body = BODY + "\n\n船头传来船报：“潮高三尺。”" if FERRY_NOTICE in request.prompt else BODY
            return SimpleNamespace(ok=True, text=body, raw={})
        response = super().complete_stage(stage, request)
        if request.operation == "contextual_prose_review" and FERRY_NOTICE in request.prompt:
            result = json.loads(response.text)
            result["coverage"] = [{"index": 1, "status": "met", "quote": "潮高三尺。", "reason": "船报只报潮位。"}]
            response.text = json.dumps(result, ensure_ascii=False)
        if stage == "director":
            plan = json.loads(response.text)
            plan.update(chapter_title="渡口验灯", chapter_goal="请船娘查看铜灯座", ending_state="薄纸铺到木板上")
            if FERRY_NOTICE in request.prompt:
                plan.setdefault("entity_requirements", []).append({"kind": "item", "name": "迟霜灯纹"})
            plan["scene_beats"][0].update(action="船娘和林昭查看旧灯", result="认出凿痕")
            plan["scene_beats"][1].update(action="托起底盘验纸", result="对齐针孔")
            response.text = json.dumps(plan, ensure_ascii=False)
        return response


def long_project(root):
    root = root.resolve()
    store = ferry_project(root)
    state = store.persisted_state()
    state["current_chapter"] = 1000
    state["characters"][0]["aliases"] = ["阿昭"]
    relevant = {18: CAST_FACT, 22: ITEM_FACT, 31: THREAD_FACT}
    state["continuity_facts"] = [
        {"text": relevant.get(n, f"西河商号的第{n:04d}号运单已经归档，收讫的蓝色戳记由当日值房保管。"),
         "source_chapter": n, "updated_chapter": n, "status": "active"} for n in range(1, 1001)]
    state["foreshadowing"] = [
        {"text": "旧纸鸢线索", "first_chapter": 31, "last_touched_chapter": 31, "status": "open", "payoff_plan": "第1001章回收"},
        {"text": "盐引押金下落", "first_chapter": 33, "last_touched_chapter": 33, "status": "open", "payoff_plan": "第1080章回收"}]
    rows = []
    padding = "雨停了，守夜人收起伞，把铺门外的板凳搬进屋去。" * 48
    for n in range(4, 1001):
        title, summary = ("暂歇", "船工和换班的人点头作别。") if n == 13 else ("过埠", "会馆核清当日的货票。")
        middle = LAMP if n == 13 else relevant.get(n, summary)
        body = padding + "\n\n" + middle + "\n\n" + padding
        paths = store.chapter_store.paths(n, title)
        paths["markdown"].write_text(body, encoding="utf-8")
        row = {"chapter_number": n, "chapter_title": title, "summary": summary}
        _write_json(paths["json"], {**row, "chapter_summary": row, "body_chars": len(body),
                    "body_path": paths["markdown"].relative_to(root).as_posix()})
        rows.append(row)
    state.update(chapter_summaries=rows[-240:], memory_index=rows[-240:])
    _write_json(root / ".webnovel/state.json", state)
    store.continuity_store.write_snapshot(ChapterSnapshot(chapter_number=1000, candidate_id="prior",
        operation="generate", confirmed_at="2026-01-01", body_sha256="", body_chars=len(body),
        state_after={"current_chapter": 1000, "characters": state["characters"]}))
    _write_json(root / ".webnovel/outline.json", {"arcs": [
        {"id": "earlier", "title": "旧卷", "start_chapter": 1, "end_chapter": 1000},
        {"id": "crossing", "title": "渡口", "start_chapter": 1001, "end_chapter": 1002}],
        "chapters": [{"chapter_number": 1001, "title": "渡口验灯", "cast": ["林昭"],
                      "goal": "林昭带上铜灯座，查明迟霜灯纹的缺口。"},
                     {"chapter_number": 1002, "title": "归册", "goal": "归还薄纸"}]})
    store.chapter_index()
    return store


def configure_ferry_chapter(book):
    """The revised chapter outline and author-specified identity of the lamp marking."""
    outline_path = book.root / ".webnovel/outline.json"
    outline = json.loads(outline_path.read_text(encoding="utf-8"))
    chapter = next(row for row in outline["chapters"] if row["chapter_number"] == 1001)
    chapter["must_include"] = [FERRY_NOTICE]
    _write_json(outline_path, outline)
    registry = book._load_canon_registry()
    registry.add_item(name="铜灯座", aliases=["灯座"], entity_id="copper-lamp-base", lifecycle="active",
                      extensions={"features": ["迟霜灯纹"]})
    book._save_canon_registry(registry)


def run_chapter(store, monkeypatch):
    gateway = LampGateway()
    for owner in ("model_gateway", "agent_base", "contextual_prose_review"):
        monkeypatch.setattr(f"packages.story_core.{owner}.RuntimeModelGateway", lambda: gateway)
    candidate = store.generate_next_chapter(persist=False, require_review=True)["candidate"]
    store.confirm_candidate(candidate["candidate_id"])
    log = store.prompt_call_log()
    calls = [log.get(r["call_id"]) for r in log.list(chapter_number=1001)]
    return store.chapter(1001)["chapter_brief_snapshot"], calls


def test_two_books_scope_skills_in_recorded_chapter_1001_prompts(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(Path("data/skill-packs").resolve()))
    shared = "写清施压者为什么误判"
    markers = {"writer": "渡口船报只写潮位。", "contextual_prose_review": "核对船报是否交代潮位。"}
    second_writer = "南城驿报先写到站时辰。"
    sizes = {}
    for name in ("渡口", "南城"):
        book = long_project(tmp_path / name)
        first = name == "渡口"
        if first:
            configure_ferry_chapter(book)
        project_id = "p-ferry" if first else "p-inn"
        _write_json(book.root / ".webnovel/project.json", {**book.project(), "project_id": project_id})
        _write_json(book.root / ".webnovel/state.json", {**book.persisted_state(), "story_id": "file:" + project_id})
        book.update_project({
            "enabled_skill_ids": ["commercial-shuangwen"] if first else [],
            "enabled_skill_module_ids": ["commercial-shuangwen::writer-execution"] if first else [],
            "project_skills": [
                {"id": "notice", "title": "播报", "purpose": "writer", "instructions": markers["writer"] if first else second_writer, "enabled": True},
                {"id": "check", "title": "核对", "purpose": "reviewer", "instructions": markers["contextual_prose_review"], "enabled": first},
            ],
        })
        snapshot, calls = run_chapter(book, monkeypatch)
        assert {call["purpose"] for call in calls} >= {"director", "writer", "contextual_prose_review", "consistency", "candidate_delta_semantics"}
        assert any(call["purpose"] == "item_feature_observations" for call in calls) == first
        if first:
            director = book.chapter(1001)["director_artifact"]
            assert director["outline_contract"]["must_include"] == [FERRY_NOTICE]
            assert all(card["name"] != "迟霜灯纹" for card in director["entity_requirements"])
        assert all(text not in snapshot["chapter_brief"] for text in [*markers.values(), second_writer, shared])
        for call in calls:
            purpose, prompt = call["purpose"], call["user_prompt"]
            assert (shared in prompt) == (first and purpose == "writer")
            for stage, marker in markers.items():
                assert (marker in prompt) == (first and purpose == stage)
            assert (second_writer in prompt) == (not first and purpose == "writer")
            if purpose in {"director", "writer", "contextual_prose_review", "consistency", "candidate_delta_semantics"}:
                assert LAMP in prompt
            if purpose in {"writer", "contextual_prose_review"}:
                sizes[name, purpose] = len(prompt)
    print("第1001章用户提示词字符数", sizes)


@pytest.mark.parametrize("prop_only", [False, True], ids=["same-outline-as-baseline", "only-the-lamp-base"])
def test_chapter_1001_reads_source_only_clue_and_scoped_facts(tmp_path, monkeypatch, prop_only):
    store = long_project(tmp_path)
    if prop_only:
        path = tmp_path / ".webnovel/outline.json"
        outline = json.loads(path.read_text(encoding="utf-8"))
        outline["chapters"][0]["goal"] = "林昭携铜灯座过渡。"
        _write_json(path, outline)
        assert "灯纹" not in json.dumps(outline, ensure_ascii=False)
    before = store.persisted_state()
    assert "灯纹" not in json.dumps(before, ensure_ascii=False)
    assert "灯纹" not in json.dumps(store.chapter_store.read_chapter(13, include_body=False), ensure_ascii=False)
    snapshot, calls = run_chapter(store, monkeypatch)
    assert [row["purpose"] for row in calls[1:]] == ["director", "writer", "contextual_prose_review",
                                                       "consistency", "candidate_delta_semantics"]
    assert any(row["chapter_number"] == 13 and row["source"] == "chapter_body" and LAMP in row["text"]
               for row in snapshot["reading"]["related"])
    assert {fact["value"] for fact in snapshot["facts"]} == {CAST_FACT, ITEM_FACT, THREAD_FACT}
    assert all(call["chapter_brief_id"] == snapshot["chapter_brief_id"] for call in calls)
    for call in calls[1:]:
        prompt = call["user_prompt"]
        assert snapshot["chapter_brief"] in prompt and LAMP in prompt
        assert all(text in prompt for text in (CAST_FACT, ITEM_FACT, THREAD_FACT))
        assert UNRELATED not in prompt and "盐引押金" not in prompt
    saved = store.persisted_state()
    assert saved["current_chapter"] == 1001
    old = {r["text"] for r in before["continuity_facts"]}
    current = {r["text"] for r in saved["continuity_facts"]}
    assert old <= current
    assert [fact.rstrip("。") for fact in current - old] == ["林昭抵达青石渡口"]
    if not prop_only:
        _write_json(tmp_path / ".webnovel/outline.json", {"chapters": [
            {"chapter_number": 1002, "goal": "核对西河商号的第0007号运单。"}]})
        _, next_brief = prepare_chapter_inputs(tmp_path, 1002, store._load_canon_registry())
        assert before["continuity_facts"][6]["text"] in {f["value"] for f in next_brief["facts"]}


def test_rare_prop_survives_many_protagonist_facts(tmp_path):
    store = ferry_project(tmp_path)
    state = store.persisted_state()
    state["continuity_facts"] = [
        {"text": f"林昭寄存的第{n}张货票留在西市。", "source_chapter": 3} for n in range(50)]
    state["continuity_facts"].append({"text": "旧船钥匙的匙柄能旋开。", "source_chapter": 1})
    state["world_facts"] = ["第2章事实：盐税账册运往北城。", "世界规则：渡口入夜封航。"]
    _write_json(tmp_path / ".webnovel/state.json", state)
    _write_json(tmp_path / ".webnovel/outline.json", {"chapters": [
        {"chapter_number": 4, "goal": "林昭托船娘验一把旧船钥匙。"}]})
    _, brief = prepare_chapter_inputs(tmp_path, 4, store._load_canon_registry())
    assert len(brief["facts"]) == 12
    assert "旧船钥匙的匙柄能旋开。" in brief["chapter_brief"]
    assert "世界规则：渡口入夜封航。" in brief["world_rules"]
    assert "盐税账册" not in brief["chapter_brief"]


def test_planned_prop_alias_connects_its_foreshadowing_and_fact(tmp_path):
    store = ferry_project(tmp_path)
    registry = store._load_canon_registry()
    registry.add_item(name="青玉环", aliases=["鱼眼圈"], entity_id="jade-ring", lifecycle="active")
    state = store.persisted_state()
    state["foreshadowing"] = [{"text": "青玉环牵出南库的火印", "first_chapter": 1, "status": "open"}]
    state["continuity_facts"] = [{"text": "南库的火印由赵管事收着。", "source_chapter": 1}]
    _write_json(tmp_path / ".webnovel/state.json", state)
    _write_json(tmp_path / ".webnovel/outline.json", {"chapters": [
        {"chapter_number": 4, "goal": "一早出发。", "items": ["鱼眼圈"]}]})
    _, brief = prepare_chapter_inputs(tmp_path, 4, registry)
    assert "南库的火印由赵管事收着。" in brief["chapter_brief"]
    assert [e["name"] for e in brief["entities"] if e["kind"] == "item"] == ["青玉环"]


def test_excerpt_centers_the_rare_clue_and_respects_the_chapter_boundary(tmp_path):
    store = ferry_project(tmp_path).chapter_store
    for n in range(4, 19):
        body = "林昭" + "望着远处" * 300 + (LAMP if n == 13 else "。")
        _write_json(store.paths(n, "")["json"], {"chapter_number": n, "body": body})
    query = "林昭 灯纹 " + " ".join(f"其他{n:04d}" for n in range(150))
    first = search_confirmed_prose(store, query, through=18, stale=set())[0]
    assert first["chapter_number"] == 13 and LAMP in first["text"] and len(first["text"]) <= 500
    assert search_confirmed_prose(store, "灯纹", through=12, stale=set()) == []
    assert search_confirmed_prose(store, "灯纹", through=18, stale={13}) == []
