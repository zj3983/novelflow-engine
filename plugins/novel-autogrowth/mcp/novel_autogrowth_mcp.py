from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote


REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import novel_agent  # noqa: E402


DEFAULT_API_BASE = os.environ.get("NOVEL_AUTOGROWTH_API_BASE", novel_agent.DEFAULT_API_BASE)
DEFAULT_WEB_BASE = os.environ.get("NOVEL_AUTOGROWTH_WEB_BASE", "http://localhost:3000")
SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _json_text(payload: Any) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False, indent=2),
            }
        ]
    }


def _str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return [str(value)]


def _file_project_url(api_base: str, project_id: str) -> str:
    if not project_id.startswith("file:") or project_id == "file:":
        raise ValueError("file_project_id_required")
    return f"{api_base.rstrip('/')}/file-projects/{quote(project_id, safe='')}"


def _chapter_url(project_id: str, chapter_number: int, candidate_id: str | None = None) -> str:
    suffix = f"&candidate={quote(candidate_id, safe='')}" if candidate_id else ""
    return f"{DEFAULT_WEB_BASE.rstrip('/')}/projects/{quote(project_id, safe='')}/write?chapter={chapter_number}{suffix}"


def _start_chapter_candidate(api_base: str, project_id: str) -> dict[str, Any]:
    return novel_agent._json_request(
        f"{_file_project_url(api_base, project_id)}/generation-jobs",
        method="POST",
        payload={"candidate_only": True},
    )


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    args = arguments or {}
    api_base = str(args.get("api_base") or DEFAULT_API_BASE)

    if name == "get_context":
        return _json_text(
            novel_agent.fetch_context(
                api_base,
                str(args["project_id"]),
                int(args.get("recent_chapters", 3)),
                bool(args.get("include_body", False)),
            )
        )

    if name == "get_world":
        return _json_text(novel_agent.fetch_project(api_base, str(args["project_id"])))

    if name == "review_chapter":
        chapter_number = args.get("chapter_number")
        return _json_text(
            novel_agent.fetch_review(
                api_base,
                str(args["project_id"]),
                int(chapter_number) if chapter_number is not None else None,
                bool(args.get("include_body", True)),
            )
        )

    if name == "get_writing_packet":
        chapter_number = args.get("chapter_number")
        return _json_text(
            novel_agent.fetch_writing_packet(
                api_base,
                str(args["project_id"]),
                int(chapter_number) if chapter_number is not None else None,
            )
        )

    if name == "get_writing_progress":
        project_id = str(args["project_id"])
        project = novel_agent._json_request(_file_project_url(api_base, project_id))
        current_chapter = project["branches"][0]["current_chapter"]
        resume = project.get("writing_resume")
        return _json_text({
            "project_id": project["project_id"],
            "title": project["title"],
            "current_chapter": current_chapter,
            "writing_resume": resume,
            "chapter_url": _chapter_url(project_id, resume["chapter_number"], resume.get("candidate_id"))
            if resume else _chapter_url(project_id, current_chapter + 1),
        })

    if name == "generate_chapter_candidate":
        return _json_text(_start_chapter_candidate(api_base, str(args["project_id"])))

    if name == "get_chapter_job":
        base = _file_project_url(api_base, str(args["project_id"]))
        job_id = quote(str(args["job_id"]), safe="")
        return _json_text(novel_agent._json_request(f"{base}/generation-jobs/{job_id}"))

    if name == "get_chapter_candidate":
        project_id = str(args["project_id"])
        base = _file_project_url(api_base, project_id)
        candidate_id = quote(str(args["candidate_id"]), safe="")
        detail = novel_agent._json_request(f"{base}/candidates/{candidate_id}")
        candidate = detail["candidate"]
        return _json_text({
            "candidate_id": candidate["candidate_id"],
            "status": candidate["status"],
            "chapter_number": candidate["chapter_number"],
            "chapter_title": candidate["chapter_title"],
            "body": candidate["body"],
            "review": candidate["quality_report"].get("simplified_review"),
            "facts": detail["workflow"]["changes"],
            "chapter_url": _chapter_url(project_id, candidate["chapter_number"], candidate["candidate_id"]),
        })

    if name == "revise_chapter":
        chapter_number = args.get("chapter_number")
        return _json_text(
            novel_agent.post_revision(
                api_base,
                str(args["project_id"]),
                int(chapter_number) if chapter_number is not None else None,
                _str_list(args.get("instructions")),
                bool(args.get("include_body", True)),
            )
        )

    if name == "patch_world":
        payload: dict[str, Any] = {}
        for key in [
            "world_summary",
            "current_focus",
            "author_constraints",
            "world_blueprint",
            "character_profiles",
            "relationship_graph",
            "status",
            "pipeline_stage",
        ]:
            if key in args:
                payload[key] = args[key]
        if "author_constraint" in args:
            payload["author_constraints"] = _str_list(args.get("author_constraint"))
        return _json_text(novel_agent.patch_project(api_base, str(args["project_id"]), payload))

    if name == "continue_generation":
        project_id = str(args["project_id"])
        if project_id.startswith("file:"):
            return _json_text(_start_chapter_candidate(api_base, project_id))
        context = novel_agent.fetch_context(
            api_base,
            project_id,
            int(args.get("recent_chapters", 3)),
            bool(args.get("include_body", False)),
        )
        story_id = (
            context.get("project", {}).get("active_story_id")
            or context.get("active_story", {}).get("story_id")
            or args.get("story_id")
        )
        if not story_id:
            raise ValueError("active_story_id_required")
        generated = novel_agent.generate_story_chapter(api_base, str(story_id))
        review = novel_agent.fetch_review(api_base, project_id, None, bool(args.get("include_body", True)))
        return _json_text(
            {
                "schema_version": "novel-autogrowth-mcp-continue/v1",
                "project_id": project_id,
                "story_id": story_id,
                "generated": generated,
                "review": review,
            }
        )

    if name == "dashboard":
        return _json_text(
            {
                "schema_version": "novel-autogrowth-dashboard/v1",
                "url": str(args.get("url") or "http://localhost:3000"),
            }
        )

    raise ValueError(f"unknown_tool:{name}")


TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_context",
        "description": "Fetch the current project context, recent chapters, world gaps, and suggested next actions.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "recent_chapters": {"type": "integer", "default": 3},
                "include_body": {"type": "boolean", "default": False},
                "api_base": {"type": "string"},
            },
        },
    },
    {
        "name": "get_world",
        "description": "Fetch the project world bible, rules, character profiles, and active story metadata.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "api_base": {"type": "string"},
            },
        },
    },
    {
        "name": "review_chapter",
        "description": "Review one chapter through the local/self webnovel review agent.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "chapter_number": {"type": "integer"},
                "include_body": {"type": "boolean", "default": True},
                "api_base": {"type": "string"},
            },
        },
    },
    {
        "name": "get_writing_packet",
        "description": "Fetch the writing packet (context, constraints, scene cards) for reviewing a target chapter.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "chapter_number": {"type": "integer"},
                "api_base": {"type": "string"},
            },
        },
    },
    {
        "name": "get_writing_progress",
        "description": "Read a file project's confirmed chapter and its current draft or job. Use the file: project ID shown by the web workbench.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "string"}},
        },
    },
    {
        "name": "generate_chapter_candidate",
        "description": "Queue one next-chapter candidate for a file project. Returns a job ID. The author confirms the chapter in the web workbench.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {"project_id": {"type": "string"}},
        },
    },
    {
        "name": "get_chapter_job",
        "description": "Read a file project's single-chapter job. A completed draft job includes the candidate ID.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "job_id"],
            "properties": {"project_id": {"type": "string"}, "job_id": {"type": "string"}},
        },
    },
    {
        "name": "get_chapter_candidate",
        "description": "Read one candidate's prose, review, proposed facts, and web link. Status records whether the author has confirmed it.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "candidate_id"],
            "properties": {"project_id": {"type": "string"}, "candidate_id": {"type": "string"}},
        },
    },
    {
        "name": "revise_chapter",
        "description": "Revise a chapter with explicit editorial instructions.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id", "instructions"],
            "properties": {
                "project_id": {"type": "string"},
                "chapter_number": {"type": "integer"},
                "instructions": {"type": "array", "items": {"type": "string"}},
                "include_body": {"type": "boolean", "default": True},
                "api_base": {"type": "string"},
            },
        },
    },
    {
        "name": "patch_world",
        "description": "Patch project worldbuilding, current focus, constraints, profiles, or rulebook fields.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "world_summary": {"type": "string"},
                "current_focus": {"type": "string"},
                "author_constraint": {"type": "string"},
                "author_constraints": {"type": "array", "items": {"type": "string"}},
                "world_blueprint": {"type": "object"},
                "character_profiles": {"type": "array"},
                "relationship_graph": {"type": "array"},
                "status": {"type": "string"},
                "pipeline_stage": {"type": "string"},
                "api_base": {"type": "string"},
            },
        },
    },
    {
        "name": "continue_generation",
        "description": "Queue a candidate for a file project. For legacy database projects, generate the next chapter and fetch its review.",
        "inputSchema": {
            "type": "object",
            "required": ["project_id"],
            "properties": {
                "project_id": {"type": "string"},
                "story_id": {"type": "string"},
                "recent_chapters": {"type": "integer", "default": 3},
                "include_body": {"type": "boolean", "default": True},
                "api_base": {"type": "string"},
            },
        },
    },
    {
        "name": "dashboard",
        "description": "Return the local web dashboard URL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "default": "http://localhost:3000"},
            },
        },
    },
]


def _read_message() -> tuple[dict[str, Any], bool] | None:
    stream = sys.stdin.buffer
    line = stream.readline()
    while line and not line.strip():
        line = stream.readline()
    if not line:
        return None
    if not line.lower().startswith(b"content-length:"):
        return json.loads(line), False
    # Match the framing of older installed clients on the same stdio endpoint.
    length = int(line.partition(b":")[2])
    while (header := stream.readline()) and header.strip():
        pass
    return json.loads(stream.read(length)), True


def _write_message(message: dict[str, Any], *, framed: bool) -> None:
    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
    if framed:
        sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
        sys.stdout.buffer.write(body)
    else:
        sys.stdout.buffer.write(body + b"\n")
    sys.stdout.buffer.flush()


def _success(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle_request(message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    request_id = message.get("id")

    if "id" not in message:
        return None
    if method == "initialize":
        proposed = (message.get("params") or {}).get("protocolVersion")
        return _success(
            request_id,
            {
                "protocolVersion": proposed if proposed in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "novel-autogrowth", "version": "0.1.0"},
            },
        )
    if method == "ping":
        return _success(request_id, {})
    if method == "tools/list":
        return _success(request_id, {"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            return _success(request_id, call_tool(str(params.get("name")), params.get("arguments") or {}))
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read()).get("detail") or str(exc)
            except (ValueError, AttributeError):
                detail = str(exc)
            return _success(request_id, {**_json_text({"error": detail}), "isError": True})
        except Exception as exc:
            return _error(request_id, -32000, str(exc))
    return _error(request_id, -32601, f"method_not_found:{method}")


def main() -> int:
    while True:
        try:
            incoming = _read_message()
        except (ValueError, UnicodeError):
            _write_message(_error(None, -32700, "parse_error"), framed=False)
            continue
        if incoming is None:
            return 0
        message, framed = incoming
        if not isinstance(message, dict):
            _write_message(_error(None, -32600, "invalid_request"), framed=framed)
            continue
        response = handle_request(message)
        if response is not None:
            _write_message(response, framed=framed)


if __name__ == "__main__":
    raise SystemExit(main())
