from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from packages.story_core.skill_packs import (
    default_skill_modules,
    get_skill_pack,
    import_skill_pack_from_path,
    import_skill_pack_from_zip,
    list_skill_packs,
    normalize_skill_id,
    save_default_skill_modules,
    uninstall_skill_module,
    uninstall_skill_pack,
    without_installed_skill,
)
from packages.story_core.narrative_enhancements import (
    NARRATIVE_ENHANCEMENT_REQUIREMENTS,
    inspect_narrative_enhancement,
)

from apps.api.fs_access import require_allowed_path
from apps.api.routes import stories


router = APIRouter()


class ImportSkillPackRequest(BaseModel):
    source_path: str


class DefaultSkillSelection(BaseModel):
    enabled_skill_module_ids: list[str]


def _pack_summary(pack) -> dict[str, Any]:
    data = pack.summary()
    if pack.skill_id in NARRATIVE_ENHANCEMENT_REQUIREMENTS:
        data["narrative_enhancement_status"] = inspect_narrative_enhancement(
            pack.skill_id,
            pack,
        ).as_dict()
    return data


def _pack_detail(pack) -> dict[str, Any]:
    data = _pack_summary(pack)
    data["root_skill"] = pack.root_content
    data["modules"] = [
        {
            "module_id": module.module_id,
            "title": module.title,
            "description": module.description,
            "summary": module.summary,
            "purposes": module.purposes,
            "relative_path": module.relative_path,
            "content": module.content,
        }
        for module in pack.modules
    ]
    return data


def _clear_database_references(result: dict[str, Any]) -> dict[str, Any]:
    affected = result["affected_project_ids"]
    for project in stories.store.list_projects():
        selection = project.enabled_skill_ids, project.enabled_skill_module_ids
        updated = without_installed_skill(*selection, result["skill_id"], result.get("module_id"))
        if selection != updated:
            project.enabled_skill_ids, project.enabled_skill_module_ids = updated
            stories.store.update_project(project)
            affected.append(project.project_id)
    return {**result, "affected_project_count": len(affected)}


def init_skill_pack_routes() -> APIRouter:
    @router.get("/skill-pack-defaults")
    def get_defaults() -> DefaultSkillSelection:
        return DefaultSkillSelection(enabled_skill_module_ids=default_skill_modules())

    @router.put("/skill-pack-defaults")
    def update_defaults(payload: DefaultSkillSelection) -> DefaultSkillSelection:
        try:
            selected = save_default_skill_modules(payload.enabled_skill_module_ids)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return DefaultSkillSelection(enabled_skill_module_ids=selected)

    @router.get("/skill-packs")
    def list_registered_skill_packs() -> list[dict[str, Any]]:
        return [_pack_summary(pack) for pack in list_skill_packs()]

    @router.get("/skill-packs/{skill_id}")
    def get_registered_skill_pack(skill_id: str) -> dict[str, Any]:
        pack = get_skill_pack(skill_id)
        if pack is None:
            raise HTTPException(status_code=404, detail="skill_pack_not_found")
        return _pack_detail(pack)

    @router.post("/skill-packs/import")
    def import_registered_skill_pack(payload: ImportSkillPackRequest) -> dict[str, Any]:
        try:
            require_allowed_path(Path(payload.source_path))
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        try:
            pack = import_skill_pack_from_path(payload.source_path)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _pack_detail(pack)

    @router.post("/skill-packs/upload")
    async def upload_registered_skill_pack(body: bytes = Body(..., media_type="application/zip")) -> dict[str, Any]:
        try:
            pack = import_skill_pack_from_zip(body)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _pack_detail(pack)

    @router.delete("/skill-packs/{skill_id}")
    def uninstall_registered_skill_pack(skill_id: str) -> dict[str, Any]:
        try:
            return _clear_database_references(uninstall_skill_pack(skill_id))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.delete("/skill-packs/{skill_id}/modules/{module_id}")
    def uninstall_registered_skill_module(skill_id: str, module_id: str) -> dict[str, Any]:
        try:
            return _clear_database_references(uninstall_skill_module(skill_id, module_id))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/skill-packs/{skill_id}/exists")
    def skill_pack_exists(skill_id: str) -> dict[str, Any]:
        normalized = normalize_skill_id(skill_id)
        return {"skill_id": normalized, "exists": get_skill_pack(normalized) is not None}

    return router
