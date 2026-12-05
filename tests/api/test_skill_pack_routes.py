from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app


client = TestClient(app)


@pytest.fixture(autouse=True)
def allow_test_source_paths(monkeypatch, tmp_path: Path):
    from apps.api.routes import stories
    from apps.api.storage import SQLiteStoryStore

    monkeypatch.setattr(stories, "store", SQLiteStoryStore(str(tmp_path / "stories.db")))
    # Skill-pack imports use the same filesystem allowlist as book
    # imports; keep temp fixtures in scope without changing production
    # defaults.
    monkeypatch.setenv(
        "NOVEL_AUTOGROWTH_ALLOWED_FS_ROOTS",
        os.pathsep.join((str(tmp_path), str(Path.cwd()))),
    )


def test_new_book_defaults_project_overrides_and_global_uninstall(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(tmp_path / "registry"))
    monkeypatch.setenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR", str(tmp_path / "books"))
    source = Path("data/skill-packs/commercial-shuangwen").resolve()
    assert client.post("/skill-packs/import", json={"source_path": str(source)}).is_success
    module = "commercial-shuangwen::writer-execution"
    defaults = {"enabled_skill_module_ids": [module]}
    empty = {"enabled_skill_module_ids": []}
    create = {"mode": "blank", "title": "渡口", "novel_type_id": "urban"}
    old = client.post("/file-projects", json=create).json()["project_id"]
    assert client.put("/skill-pack-defaults", json=defaults).json() == defaults
    assert client.put("/skill-pack-defaults", json={"enabled_skill_module_ids": ["missing::writer"]}).status_code == 422
    book = client.post("/file-projects", json=create).json()
    url = "/file-projects/" + book["project_id"]
    assert book["enabled_skill_module_ids"] == [module]
    assert client.get("/file-projects/" + old).json()["enabled_skill_module_ids"] == []
    sql = client.post("/projects", json={"project_id": "scoped-sql", "title": "另一部"}).json()
    assert sql["enabled_skill_module_ids"] == [module]
    assert client.post("/projects", json={"project_id": "sql-empty", "title": "空", **empty}).json()["enabled_skill_ids"] == []
    assert client.put("/skill-pack-defaults", json=empty).json() == empty
    assert client.get(url).json()["enabled_skill_module_ids"] == [module]
    local = [{"id": "notice", "title": "渡口船报", "purpose": "writer", "instructions": "船报先写潮位。", "enabled": True}]
    assert client.put(url, json={"enabled_skill_ids": [], **empty, "project_skills": local}).json()["project_skills"] == local
    assert client.get("/projects/scoped-sql").json()["enabled_skill_module_ids"] == [module]
    assert client.put("/skill-pack-defaults", json=defaults).is_success
    deleted = client.delete("/skill-packs/commercial-shuangwen/modules/writer-execution").json()
    assert deleted["affected_project_ids"] == ["scoped-sql"]
    assert client.get("/projects/scoped-sql").json()["enabled_skill_ids"] == []
    assert client.get("/skill-pack-defaults").json() == empty
    assert client.get(url).json()["project_skills"] == local
    assert client.get("/file-projects/" + old).json()["project_skills"] == []


def test_reimport_updates_shared_content_and_keeps_only_installed_defaults(tmp_path, monkeypatch):
    registry = tmp_path / "shared"
    source = tmp_path / "ferry"
    module = source / "skills" / "notice"
    module.mkdir(parents=True)
    (source / "SKILL.md").write_text("# 船报", encoding="utf-8")
    (module / "SKILL.md").write_text("先写水位。", encoding="utf-8")
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(registry))
    assert client.post("/skill-packs/import", json={"source_path": str(source)}).is_success
    initial = {"enabled_skill_module_ids": ["ferry::notice", "ferry::root"]}
    assert client.put("/skill-pack-defaults", json=initial).json() == initial
    (module / "SKILL.md").write_text("正文先写潮汐。", encoding="utf-8")
    update = client.post("/skill-packs/import", json={"source_path": str(source)})
    assert update.json()["modules"][0]["content"] == "正文先写潮汐。"
    assert client.post("/skill-packs/import", json={"source_path": str(registry / "ferry")}).is_success
    assert client.get("/skill-pack-defaults").json() == initial
    (module / "SKILL.md").unlink()
    assert client.post("/skill-packs/import", json={"source_path": str(source)}).json()["modules"] == []
    assert client.get("/skill-pack-defaults").json() == {"enabled_skill_module_ids": ["ferry::root"]}


def test_skill_pack_import_and_list(tmp_path: Path, monkeypatch) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(registry))
    source = tmp_path / "pack"
    (source / "skills" / "dialogue").mkdir(parents=True)
    (source / "manifest.json").write_text(
        json.dumps({"skill_id": "dialogue-pack", "name": "Dialogue Pack", "version": "1.0.0"}, ensure_ascii=False),
        encoding="utf-8",
    )
    (source / "SKILL.md").write_text("# Dialogue Pack\n", encoding="utf-8")
    (source / "skills" / "dialogue" / "SKILL.md").write_text(
        "---\nname: dialogue\ndescription: 对话\n---\n\n说完整的人话。",
        encoding="utf-8",
    )

    imported = client.post("/skill-packs/import", json={"source_path": str(source)})

    assert imported.status_code == 200
    assert imported.json()["skill_id"] == "dialogue-pack"
    listed = client.get("/skill-packs")
    assert listed.status_code == 200
    assert listed.json()[0]["modules"][0]["module_id"] == "dialogue"


def test_commercial_shuangwen_pack_list_reports_missing_required_modules(
    tmp_path: Path,
    monkeypatch,
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(registry))
    source = tmp_path / "commercial-shuangwen"
    (source / "skills" / "plot-engine").mkdir(parents=True)
    (source / "manifest.json").write_text(
        json.dumps(
            {
                "skill_id": "commercial-shuangwen",
                "name": "Commercial Shuangwen",
                "version": "1.0.0",
            }
        ),
        encoding="utf-8",
    )
    (source / "SKILL.md").write_text("# Commercial Shuangwen\n", encoding="utf-8")
    (source / "skills" / "plot-engine" / "SKILL.md").write_text(
        "---\nname: plot-engine\npurposes: outline\n---\n\n# Plot Engine\n",
        encoding="utf-8",
    )
    assert client.post(
        "/skill-packs/import",
        json={"source_path": str(source)},
    ).status_code == 200

    response = client.get("/skill-packs")

    assert response.status_code == 200
    status = response.json()[0]["narrative_enhancement_status"]
    assert status["status"] == "incomplete"
    assert status["reason"] == "missing_required_modules"
    assert status["missing_module_ids"] == [
        "chapter-sop",
        "genre-examples",
        "review-checklist",
        "writer-execution",
    ]


def test_commercial_shuangwen_pack_list_reports_module_purpose_mismatch(
    tmp_path: Path,
    monkeypatch,
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(registry))
    source = tmp_path / "commercial-shuangwen"
    (source / "manifest.json").parent.mkdir(parents=True)
    (source / "manifest.json").write_text(
        json.dumps({"skill_id": "commercial-shuangwen", "name": "Commercial Shuangwen"}),
        encoding="utf-8",
    )
    (source / "SKILL.md").write_text("# Commercial Shuangwen\n", encoding="utf-8")
    purposes = {
        "plot-engine": "outline",
        "chapter-sop": "chapter_plan",
        "writer-execution": "writer,reviewer",
        "review-checklist": "reviewer",
        "genre-examples": "outline,chapter_plan,writer",
    }
    for module_id, module_purposes in purposes.items():
        module_root = source / "skills" / module_id
        module_root.mkdir(parents=True)
        (module_root / "SKILL.md").write_text(
            f"---\nname: {module_id}\npurposes: {module_purposes}\n---\n\n# {module_id}\n",
            encoding="utf-8",
        )
    assert client.post(
        "/skill-packs/import",
        json={"source_path": str(source)},
    ).status_code == 200

    response = client.get("/skill-packs")

    assert response.status_code == 200
    status = response.json()[0]["narrative_enhancement_status"]
    assert status["status"] == "incomplete"
    assert status["reason"] == "invalid_module_purposes"
    assert status["missing_module_ids"] == []
    assert status["purpose_mismatches"] == [
        {
            "module_id": "writer-execution",
            "required_purposes": ["writer"],
            "actual_purposes": ["reviewer", "writer"],
            "missing_purposes": [],
            "unexpected_purposes": ["reviewer"],
        }
    ]


def test_skill_pack_import_rejects_path_outside_allowed_roots(tmp_path: Path, monkeypatch) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("NOVEL_AUTOGROWTH_ALLOWED_FS_ROOTS", str(allowed))
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(tmp_path / "registry"))
    outside = tmp_path / "outside-pack"
    outside.mkdir()
    (outside / "SKILL.md").write_text("# Outside Pack\n", encoding="utf-8")

    response = client.post("/skill-packs/import", json={"source_path": str(outside)})

    assert response.status_code == 403
    assert "path_outside_allowed_roots" in response.json()["detail"]


def test_skill_pack_delete_uninstalls_pack_and_clears_project_selection(tmp_path: Path, monkeypatch) -> None:
    registry = tmp_path / "registry"
    projects = tmp_path / "projects"
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(registry))
    monkeypatch.setenv("NOVEL_AUTOGROWTH_FILE_PROJECTS_DIR", str(projects))
    source = tmp_path / "pack"
    source.mkdir()
    (source / "manifest.json").write_text(
        json.dumps({"skill_id": "delete-me", "name": "Delete Me"}), encoding="utf-8"
    )
    (source / "SKILL.md").write_text("# Delete Me\n", encoding="utf-8")
    assert client.post("/skill-packs/import", json={"source_path": str(source)}).status_code == 200

    project_root = projects / "p-one" / ".webnovel"
    project_root.mkdir(parents=True)
    (project_root / "project.json").write_text(
        json.dumps({"enabled_skill_ids": ["delete-me"]}), encoding="utf-8"
    )
    (project_root / "state.json").write_text(
        json.dumps({"enabled_skill_ids": ["delete-me"], "current_chapter": 2}), encoding="utf-8"
    )

    response = client.delete("/skill-packs/delete-me")

    assert response.status_code == 200
    assert response.json()["affected_project_count"] == 1
    assert client.get("/skill-packs/delete-me").status_code == 404
    assert json.loads((project_root / "project.json").read_text(encoding="utf-8"))["enabled_skill_ids"] == []
    assert json.loads((project_root / "state.json").read_text(encoding="utf-8"))["current_chapter"] == 2


def test_skill_module_delete_keeps_pack_and_other_modules(tmp_path: Path, monkeypatch) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(registry))
    source = tmp_path / "pack"
    (source / "skills" / "writer").mkdir(parents=True)
    (source / "skills" / "dialogue").mkdir(parents=True)
    (source / "manifest.json").write_text(
        json.dumps({"skill_id": "module-delete", "name": "Module Delete"}), encoding="utf-8"
    )
    (source / "SKILL.md").write_text("# Root\n", encoding="utf-8")
    (source / "skills" / "writer" / "SKILL.md").write_text("---\nname: writer\n---\nwriter", encoding="utf-8")
    (source / "skills" / "dialogue" / "SKILL.md").write_text("---\nname: dialogue\n---\ndialogue", encoding="utf-8")
    assert client.post("/skill-packs/import", json={"source_path": str(source)}).status_code == 200

    response = client.delete("/skill-packs/module-delete/modules/writer")

    assert response.status_code == 200
    assert response.json()["module_id"] == "writer"
    detail = client.get("/skill-packs/module-delete").json()
    assert detail["module_count"] == 1
    assert detail["modules"][0]["module_id"] == "dialogue"


def test_skill_root_module_delete_is_rejected(tmp_path: Path, monkeypatch) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("NOVEL_AUTOGROWTH_SKILL_PACKS_DIR", str(registry))
    source = tmp_path / "pack"
    source.mkdir()
    (source / "manifest.json").write_text(
        json.dumps({"skill_id": "root-delete", "name": "Root Delete"}), encoding="utf-8"
    )
    (source / "SKILL.md").write_text("# Root\n", encoding="utf-8")
    assert client.post("/skill-packs/import", json={"source_path": str(source)}).status_code == 200

    response = client.delete("/skill-packs/root-delete/modules/root")

    assert response.status_code == 400
    assert response.json()["detail"] == "skill_pack_root_module_cannot_uninstall"
