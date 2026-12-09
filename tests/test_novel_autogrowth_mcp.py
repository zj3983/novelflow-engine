import json
import importlib.util
import subprocess
import sys
from pathlib import Path


def _load_mcp_module():
    path = Path("plugins/novel-autogrowth/mcp/novel_autogrowth_mcp.py")
    spec = importlib.util.spec_from_file_location("novel_autogrowth_mcp_test", path)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _text_payload(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


def test_mcp_lists_novel_autogrowth_tools():
    mcp = _load_mcp_module()

    response = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    assert response is not None
    assert response["result"]["tools"]
    assert {tool["name"] for tool in response["result"]["tools"]} >= {
        "get_context",
        "get_writing_packet",
        "review_chapter",
        "revise_chapter",
        "patch_world",
        "continue_generation",
        "generate_chapter_candidate",
        "get_chapter_job",
        "get_chapter_candidate",
        "get_writing_progress",
    }


def test_mcp_review_chapter_calls_agent_review(monkeypatch):
    mcp = _load_mcp_module()

    calls: list[tuple[str, str, int, bool]] = []

    def fake_fetch_review(api_base, project_id, chapter_number, include_body):
        calls.append((api_base, project_id, chapter_number, include_body))
        return {
            "schema_version": "agent-review/v1",
            "project": {"project_id": project_id},
            "chapter": {"chapter_number": chapter_number},
        }

    monkeypatch.setattr(mcp.novel_agent, "fetch_review", fake_fetch_review)

    result = mcp.call_tool(
        "review_chapter",
        {
            "api_base": "http://api.test",
            "project_id": "p-1",
            "chapter_number": 2,
            "include_body": True,
        },
    )

    assert calls == [("http://api.test", "p-1", 2, True)]
    assert _text_payload(result)["schema_version"] == "agent-review/v1"


def test_mcp_get_writing_packet_calls_agent_packet(monkeypatch):
    mcp = _load_mcp_module()

    calls: list[tuple[str, str, int]] = []

    def fake_fetch_writing_packet(api_base, project_id, chapter_number):
        calls.append((api_base, project_id, chapter_number))
        return {
            "schema_version": "writing-packet/v1",
            "project": {"project_id": project_id},
            "target_chapter": chapter_number,
        }

    monkeypatch.setattr(mcp.novel_agent, "fetch_writing_packet", fake_fetch_writing_packet)

    result = mcp.call_tool(
        "get_writing_packet",
        {
            "api_base": "http://api.test",
            "project_id": "p-1",
            "chapter_number": 2,
        },
    )

    assert calls == [("http://api.test", "p-1", 2)]
    assert _text_payload(result)["schema_version"] == "writing-packet/v1"


def test_mcp_patch_world_accepts_single_author_constraint(monkeypatch):
    mcp = _load_mcp_module()

    calls: list[tuple[str, str, dict]] = []

    def fake_patch_project(api_base, project_id, payload):
        calls.append((api_base, project_id, payload))
        return {"project_id": project_id, **payload}

    monkeypatch.setattr(mcp.novel_agent, "patch_project", fake_patch_project)

    result = mcp.call_tool(
        "patch_world",
        {
            "api_base": "http://api.test",
            "project_id": "p-1",
            "author_constraint": "NPC 行为必须有信息来源和利益动机。",
        },
    )

    assert calls == [
        (
            "http://api.test",
            "p-1",
            {"author_constraints": ["NPC 行为必须有信息来源和利益动机。"]},
        )
    ]
    assert _text_payload(result)["author_constraints"] == ["NPC 行为必须有信息来源和利益动机。"]


def test_mcp_continue_generation_fetches_context_generates_and_reviews(monkeypatch):
    mcp = _load_mcp_module()

    calls: list[tuple[str, str]] = []

    def fake_fetch_context(api_base, project_id, recent_chapters, include_body):
        calls.append(("context", project_id))
        return {
            "project": {"project_id": project_id, "active_story_id": "s-1"},
            "active_story": {"story_id": "s-1"},
        }

    def fake_generate_story_chapter(api_base, story_id):
        calls.append(("generate", story_id))
        return {"status": "completed", "chapter_number": 3}

    def fake_fetch_review(api_base, project_id, chapter_number, include_body):
        calls.append(("review", project_id))
        return {"schema_version": "agent-review/v1", "chapter": {"chapter_number": 3}}

    monkeypatch.setattr(mcp.novel_agent, "fetch_context", fake_fetch_context)
    monkeypatch.setattr(mcp.novel_agent, "generate_story_chapter", fake_generate_story_chapter)
    monkeypatch.setattr(mcp.novel_agent, "fetch_review", fake_fetch_review)

    result = mcp.call_tool("continue_generation", {"api_base": "http://api.test", "project_id": "p-1"})
    payload = _text_payload(result)

    assert calls == [("context", "p-1"), ("generate", "s-1"), ("review", "p-1")]
    assert payload["schema_version"] == "novel-autogrowth-mcp-continue/v1"
    assert payload["review"]["schema_version"] == "agent-review/v1"


def test_file_project_continue_uses_the_shared_candidate_job(monkeypatch):
    mcp = _load_mcp_module()

    def post(url, *, method, payload):
        assert url == "http://api.test/file-projects/file%3Ap-1/generation-jobs"
        assert method == "POST"
        assert payload == {"candidate_only": True}
        return {"job_id": "fgj-test", "status": "queued"}

    monkeypatch.setattr(mcp.novel_agent, "_json_request", post)
    args = {"project_id": "file:p-1", "api_base": "http://api.test"}
    assert _text_payload(mcp.call_tool("continue_generation", args))["status"] == "queued"
    assert _text_payload(mcp.call_tool("generate_chapter_candidate", args))["job_id"] == "fgj-test"


def test_mcp_subprocess_supports_newline_requests_and_legacy_framing():
    request = json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-11-25"},
    }).encode()
    notification = b'{"jsonrpc":"2.0","method":"notifications/initialized"}'
    list_tools = b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
    command = [sys.executable, "plugins/novel-autogrowth/mcp/novel_autogrowth_mcp.py"]
    result = subprocess.run(
        command, input=b"\n".join((request, notification, list_tools)) + b"\n",
        capture_output=True, timeout=10, check=True,
    )
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert [message["id"] for message in responses] == [1, 2]
    assert responses[0]["result"]["protocolVersion"] == "2025-11-25"
    assert "generate_chapter_candidate" in {item["name"] for item in responses[1]["result"]["tools"]}

    legacy = subprocess.run(
        command, input=f"Content-Length: {len(request)}\r\n\r\n".encode() + request,
        capture_output=True, timeout=10, check=True,
    )
    header, payload = legacy.stdout.split(b"\r\n\r\n", 1)
    assert header == f"Content-Length: {len(payload)}".encode()
    assert json.loads(payload)["result"]["serverInfo"]["name"] == "novel-autogrowth"
