from __future__ import annotations

import json
import re
from copy import deepcopy
from hashlib import sha256
from typing import Any

from packages.story_core.chapter_continuity import build_continuity_interface
from packages.story_core.character_profiles import is_non_character_card, is_placeholder_character_name
from packages.story_core.context.legacy_adapter import legacy_active_characters
from packages.story_core.elastic_outline import completed_closing_volume, outline_window_status
from packages.story_core.outline_extension_readiness import inspect_outline_extension_readiness
from packages.story_core.outline_generation_checkpoints import OutlineCheckpointStore
from packages.story_core.outline_planning import CHAPTER_SOP_MODULE_ID
from packages.story_core.outline_planning_generation import OutlinePlanningBrief, validate_next_volume
from packages.story_core.outline_rolling import validate_rolling_batch
from packages.story_core.outline_rolling_store import RollingOutlineStore
from packages.story_core.persistence.project_locking import project_update_lock, with_project_update_lock
from packages.story_core.volume_detail_checkpoints import VolumeDetailCheckpointStore
from packages.story_core.volume_outline import (
    CHAPTER_WINDOW_SIZE,
    find_volume_for_chapter,
    usable_chapter_outlines,
    volume_detail_batches_for_missing,
)


class VolumeOutlineWorkflowMixin:
    """Volume planning, rolling detail generation, and prose readiness gates."""

    @staticmethod
    def _generated_detail_to_rolling_chapter(chapter: Any) -> dict[str, Any]:
        payload = (
            chapter.model_dump(mode="json")
            if hasattr(chapter, "model_dump")
            else dict(chapter)
        )
        cast = [
            {
                "name": str(name).strip(),
                "role": "character",
                "this_chapter_role": "participates in the chapter action",
            }
            for name in payload.get("cast", [])
            if str(name).strip()
        ]
        scenes = []
        for scene in payload.get("scene_chain", []):
            if not isinstance(scene, dict):
                continue
            result = str(
                scene.get("change") or scene.get("next") or ""
            ).strip()
            scenes.append(
                {
                    "location": str(scene.get("location") or "").strip(),
                    "action": str(scene.get("action") or "").strip(),
                    "result": result,
                }
            )
        rolling = {
            "chapter_number": int(payload["chapter_number"]),
            "title": str(payload.get("title") or "").strip(),
            "chapter_goal": str(payload.get("goal") or "").strip(),
            "core_conflict": str(payload.get("core_conflict") or "").strip(),
            "cast": cast,
            "scenes": scenes,
            "gain": str(payload.get("gain") or "").strip(),
            "cost": str(payload.get("cost") or "").strip(),
            "foreshadowing": list(payload.get("foreshadowing") or []),
            "hook": str(payload.get("ending_hook") or "").strip(),
            "state_delta": str(
                payload.get("state_delta_summary") or ""
            ).strip(),
        }
        for optional in ("payoff_contract", "chapter_sop"):
            if isinstance(payload.get(optional), dict):
                rolling[optional] = dict(payload[optional])
        return rolling

    @staticmethod
    def _validate_volume_detail_handoff(
        *,
        batch_id: str,
        chapter_numbers: list[int],
        generated_chapters: list[Any],
        previous_batch: dict[str, Any] | None,
        adjacent_chapters: list[dict[str, Any]],
        volume_range: tuple[int, int],
        previous_missing_batch: tuple[int, int] | None,
        next_missing_batch: tuple[int, int] | None,
    ) -> dict[str, Any]:
        def payload(item: Any) -> dict[str, Any]:
            if hasattr(item, "model_dump"):
                return item.model_dump(mode="json")
            return dict(item) if isinstance(item, dict) else {}

        def hook_and_delta(item: dict[str, Any]) -> tuple[str, str]:
            return (
                str(item.get("ending_hook") or item.get("hook") or "").strip(),
                str(
                    item.get("state_delta_summary")
                    or item.get("state_delta")
                    or ""
                ).strip(),
            )

        rows = [payload(item) for item in generated_chapters]
        actual = [int(item.get("chapter_number") or 0) for item in rows]
        invalid = actual != chapter_numbers or not rows
        if rows:
            first = rows[0]
            invalid = invalid or not str(
                first.get("goal") or first.get("chapter_goal") or ""
            ).strip()
            invalid = invalid or not str(first.get("core_conflict") or "").strip()
            ending_hook, ending_delta = hook_and_delta(rows[-1])
            invalid = invalid or not ending_hook or not ending_delta

        previous_ending: dict[str, Any] | None = None
        if previous_batch:
            previous_rows = previous_batch.get("chapters")
            if isinstance(previous_rows, list) and previous_rows:
                previous_ending = payload(previous_rows[-1])
                previous_number = int(previous_ending.get("chapter_number") or 0)
                if previous_number + 1 == chapter_numbers[0]:
                    previous_hook, previous_delta = hook_and_delta(previous_ending)
                    invalid = invalid or not previous_hook or not previous_delta

        adjacent_by_number = {
            int(item.get("chapter_number") or 0): dict(item)
            for item in adjacent_chapters
            if isinstance(item, dict) and int(item.get("chapter_number") or 0) > 0
        }
        start, end = chapter_numbers[0], chapter_numbers[-1]
        volume_start, volume_end = volume_range
        previous_is_contiguous = bool(
            previous_missing_batch and previous_missing_batch[1] + 1 == start
        )
        next_is_contiguous = bool(
            next_missing_batch and end + 1 == next_missing_batch[0]
        )
        if start > volume_start and not previous_is_contiguous:
            invalid = invalid or start - 1 not in adjacent_by_number
        if end < volume_end and not next_is_contiguous:
            invalid = invalid or end + 1 not in adjacent_by_number
        if invalid:
            raise ValueError(f"volume_detail_continuity_invalid:{batch_id}")
        return {
            "previous_batch_ending": previous_ending,
            "adjacent_chapters": list(adjacent_by_number.values()),
        }

    @staticmethod
    def _volume_design_outline_hash(outline: dict[str, Any]) -> str:
        payload = deepcopy(outline)
        payload.pop("source", None)
        return sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()

    def volume_workflow_status(self, target_chapter: int) -> dict[str, Any]:
        """Report whole-volume coverage and the prose readiness of one chapter."""

        if (
            not isinstance(target_chapter, int)
            or isinstance(target_chapter, bool)
            or target_chapter < 1
        ):
            raise ValueError("invalid_chapter_number")
        outline = dict(self.project_outline())
        outline.pop("source", None)
        state = self._read_json(self.webnovel_dir / "state.json", {}) or {}
        current_chapter = int(state.get("current_chapter") or 0)
        closing_volume = completed_closing_volume(outline, current_chapter=current_chapter)
        if closing_volume is not None and target_chapter > int(closing_volume["end_chapter"]):
            return {
                "schema_version": "volume-workflow/v1",
                "target_chapter": target_chapter,
                "status": "ending_reached",
                "detail_status": "ending_reached",
                "next_action": "review_ending",
                "volume_id": str(closing_volume["id"]),
                "volume_range": [int(closing_volume["start_chapter"]), int(closing_volume["end_chapter"])],
                "window_missing_chapters": [],
            }
        volume = find_volume_for_chapter(outline.get("arcs", []), target_chapter)
        if volume is None:
            return {
                "schema_version": "volume-workflow/v1",
                "target_chapter": target_chapter,
                "status": "volume_missing",
                "detail_status": "volume_missing",
                "next_action": "design_next_volume",
                "volume_id": None,
                "volume_range": None,
                "window_missing_chapters": [],
            }

        start = int(volume["start_chapter"])
        end = int(volume["end_chapter"])
        detailed = {n for n in self.usable_chapter_outlines(outline) if start <= n <= end}
        if len(detailed) == end - start + 1:
            status, detail_status = "detail_complete", "detail_complete"
        elif detailed:
            status, detail_status = "detail_partial", "partial"
        else:
            status, detail_status = "volume_plan_ready", "missing"
        return {
            "schema_version": "volume-workflow/v1",
            "target_chapter": target_chapter,
            "status": status,
            "detail_status": detail_status,
            "next_action": "generate_prose" if target_chapter in detailed else "generate_chapter_window",
            "volume_id": str(volume["id"]),
            "volume_range": [start, end],
            "window_missing_chapters": [
                n for n in range(target_chapter, min(end + 1, target_chapter + CHAPTER_WINDOW_SIZE))
                if n not in detailed
            ],
        }

    def usable_chapter_outlines(self, outline: dict[str, Any]) -> dict[int, dict[str, Any]]:
        canonical = self._read_json(self.story_system_dir / "outline.json", {}) or {}
        rolling = RollingOutlineStore(self.root).read_rolling_outline() or {}
        return usable_chapter_outlines(canonical, outline, rolling)

    def require_volume_detail_for_prose(self, target_chapter: int) -> dict[str, Any]:
        """Require an outline with plot content for the chapter being written."""

        workflow = self.volume_workflow_status(target_chapter)
        status = str(workflow.get("status") or "")
        if status == "ending_reached":
            raise ValueError("ending_chapter_reached")
        if status == "volume_missing":
            raise ValueError(f"next_volume_required:{target_chapter}")
        if workflow["next_action"] == "generate_prose":
            return workflow
        if status in {"volume_plan_ready", "detail_partial"}:
            raise ValueError(f"chapter_outline_required:{target_chapter}")
        raise ValueError(f"invalid_volume_workflow_status:{status or 'missing'}")

    def generate_chapter_window(self, generator: Any, *, guidance: str = "") -> dict[str, Any]:
        """Fill the next unwritten chapter and up to three successors in its volume."""
        # Window jobs share a queue while authors keep reading, editing and confirming chapters.
        with project_update_lock(self.story_system_dir / "outline-generation"):
            while True:
                result = self._fill_current_chapter_window(generator, guidance=guidance)
                if result is not None:
                    return result

    def _fill_current_chapter_window(self, generator: Any, *, guidance: str) -> dict[str, Any] | None:
        from packages.story_core.opening_build.runtime import reject_legacy_generation

        with project_update_lock(self.root):
            reject_legacy_generation(self)
            target = int(self.persisted_state().get("current_chapter") or 0) + 1
            workflow = self.volume_workflow_status(target)
        if workflow["status"] == "ending_reached":
            raise ValueError("ending_chapter_reached")
        if workflow["status"] == "volume_missing":
            raise ValueError(f"next_volume_required:{target}")
        start, end = workflow["volume_range"]
        window_end = min(end, target + CHAPTER_WINDOW_SIZE - 1)
        missing = workflow["window_missing_chapters"]
        written = []
        if missing:
            rolling_store = RollingOutlineStore(self.root)
            try:
                if not hasattr(generator, "generate_chapter_batch"):
                    raise ValueError("volume_detail_generator_required")
                brief = self._planning_brief()
                details = self.usable_chapter_outlines(brief.existing_outline)
                volume = find_volume_for_chapter(brief.existing_outline["arcs"], target)
                brief = self._brief_with_chapter_outlines(brief, details)
                if not brief.existing_character_names:
                    brief = self._window_cast_from_existing_story(brief, window_end)
                neighbors = {n for chapter in missing for n in (chapter - 1, chapter + 1)}
                previous = self.chapter_store.read_chapter(target - 1) if target > 1 else None
                context = build_continuity_interface(target, previous=previous, next_chapter=None)
                if not brief.existing_character_names:
                    context["cast_from_chapter_context"] = True
                partial_rows = [
                    {key: value for key, value in row.items() if value}
                    for row in brief.existing_outline["chapters"] if row["chapter_number"] in missing
                ]
                if partial_rows:
                    context["existing_target_notes"] = partial_rows
                generated = self._generate_detail_batch(
                    generator, brief,
                    volume=volume, chapter_numbers=missing, previous_batches=[],
                    adjacent_chapters=[details[n] for n in sorted(neighbors & details.keys())],
                    first_appearance_by_name=self._first_appearances_for_volume_detail(brief),
                    extra_context=context,
                    guidance=guidance.strip(),
                )
                with project_update_lock(self.root):
                    reject_legacy_generation(self)
                    if int(self.persisted_state().get("current_chapter") or 0) + 1 != target:
                        return None
                    latest_outline = self.project_outline()
                    if find_volume_for_chapter(latest_outline["arcs"], target) != volume:
                        return None
                    latest_details = self.usable_chapter_outlines(latest_outline)
                    if any(
                        latest_details.get(n) != details.get(n)
                        for n in neighbors.union(range(target, window_end + 1))
                    ):
                        return None
                    written = rolling_store.apply_rolling_batch(
                        chapters=[self._generated_detail_to_rolling_chapter(chapter) for chapter in generated],
                        expected_chapter_numbers=missing, volume_range=(start, end),
                        require_chapter_contracts=self._requires_chapter_contracts(brief),
                    )
                    workflow = self.volume_workflow_status(target)
            except Exception as exc:
                with project_update_lock(self.root):
                    if int(self.persisted_state().get("current_chapter") or 0) + 1 != target:
                        return None
                    pending = self.volume_workflow_status(target)["window_missing_chapters"]
                    failed = [n for n in missing if n in pending]
                    if not failed:
                        return None
                    rolling_store.append_fill_log(
                        chapter_numbers=failed, volume_range=(start, end), status="failed",
                        error=str(exc)[:500],
                    )
                raise

        total = window_end - target + 1
        return {
            "schema_version": "chapter-window-generation/v1",
            "target_chapter": target,
            "volume_id": workflow["volume_id"],
            "volume_range": [start, end],
            "window_range": [target, window_end],
            "generated_chapter_numbers": written,
            "completed_chapters": total - len(workflow["window_missing_chapters"]),
            "total_chapters": total,
            "workflow": workflow,
        }

    @staticmethod
    def _brief_with_chapter_outlines(
        brief: OutlinePlanningBrief, details: dict[int, dict[str, Any]],
    ) -> OutlinePlanningBrief:
        chapters = {row["chapter_number"]: row for row in brief.existing_outline.get("chapters", [])}
        chapters.update(details)
        return brief.model_copy(update={"existing_outline": {
            **brief.existing_outline, "chapters": [chapters[n] for n in sorted(chapters)],
        }})

    def _window_cast_from_existing_story(
        self, brief: OutlinePlanningBrief, window_end: int,
    ) -> OutlinePlanningBrief:
        """Recover named participants for older books that have no workbench character cards."""
        cards = {
            card["name"]: {key: card[key] for key in ("name", "role", "first_appearance") if key in card}
            for card in legacy_active_characters(self.story_system_dir)
            if isinstance(card, dict) and card.get("name") and not is_non_character_card(card)
        }
        for number in range(max(1, brief.current_chapter - 2), brief.current_chapter + 1):
            chapter = self._read_json(self.story_system_dir / "chapters" / f"{number:04d}.json", {}) or {}
            for name in self._character_names_in_chapter({}, chapter):
                cards.setdefault(name, {"name": name})
        for row in brief.existing_outline["chapters"]:
            if row["chapter_number"] > window_end:
                continue
            for member in row.get("cast") or []:
                name = member.get("name") if isinstance(member, dict) else member
                if isinstance(name, str) and name.strip() and not is_placeholder_character_name(name):
                    cards.setdefault(name, {"name": name, "first_appearance": row["chapter_number"]})
        return brief.model_copy(update={"existing_characters": list(cards.values()), "existing_character_names": list(cards)})

    def _first_appearances_for_volume_detail(self, brief: OutlinePlanningBrief) -> dict[str, int]:
        return {
            str(card["name"]).strip(): int(card.get("first_appearance") or 0)
            for card in [*brief.existing_characters, *self.project().get("character_profiles", [])]
            if isinstance(card, dict) and str(card.get("name") or "").strip()
        }

    @staticmethod
    def _requires_chapter_contracts(brief: OutlinePlanningBrief) -> bool:
        modules = brief.enabled_skill_module_ids
        if modules is None:
            return CHAPTER_SOP_MODULE_ID.split("::", 1)[0] in brief.enabled_skill_ids
        return CHAPTER_SOP_MODULE_ID in modules

    def _generate_detail_batch(
        self, generator: Any, brief: OutlinePlanningBrief, *, volume: dict[str, Any],
        chapter_numbers: list[int], previous_batches: list[dict[str, Any]],
        adjacent_chapters: list[dict[str, Any]], first_appearance_by_name: dict[str, int],
        guidance: str, extra_context: dict[str, Any] | None = None,
    ) -> list[Any]:
        extra_context = extra_context or {}
        correcting_cast = False
        while True:
            generated = generator.generate_chapter_batch(
                brief, volume=deepcopy(volume), chapter_numbers=chapter_numbers,
                previous_batches=deepcopy(previous_batches), adjacent_chapters=deepcopy(adjacent_chapters),
                committed_context={
                    "world_facts": deepcopy(brief.world_facts),
                    "continuity_facts": deepcopy(brief.continuity_facts),
                    "committed_facts": deepcopy(brief.committed_facts),
                    **deepcopy(extra_context),
                },
                guidance=guidance,
            )
            chapters = list(generated.chapters)
            if [chapter.chapter_number for chapter in chapters] != chapter_numbers:
                raise ValueError("generated_chapters_do_not_match_target_batch")
            known_names = set(brief.existing_character_names)
            if extra_context.get("cast_from_chapter_context"):
                known_names.update(
                    name for chapter in chapters for name in chapter.cast
                    if name.strip() and not is_placeholder_character_name(name)
                )
            try:
                self._validate_volume_detail_cast(
                    chapters, known_character_names=known_names,
                    first_appearance_by_name=first_appearance_by_name,
                )
                return chapters
            except ValueError as exc:
                if correcting_cast or not str(exc).startswith(
                    ("missing_character_card:", "character_appears_before_card:")
                ):
                    raise
                correcting_cast = True
                guidance = (guidance + "\nCorrect this cast validation error without changing "
                            f"the fixed volume or story nodes: {exc}").strip()

    @with_project_update_lock
    def design_next_volume(
        self,
        generator: Any,
        *,
        guidance: str = "",
    ) -> dict[str, Any]:
        """Append one successor volume, leaving chapter detail untouched.

        A brand-new project with zero arcs bootstraps the first volume
        instead of raising ``previous_volume_missing``; in that case the
        generator and validator receive ``previous_volume=None`` and
        ``target_chapter=1`` with the whole-book length floor relaxed.
        """

        from packages.story_core.opening_build.runtime import reject_legacy_generation
        reject_legacy_generation(self)
        if not hasattr(generator, "generate_next_volume"):
            raise ValueError("next_volume_generator_required")
        state = dict(self._read_json(self.webnovel_dir / "state.json", {}) or {})
        current_chapter = int(state.get("current_chapter") or 0)
        target_chapter = current_chapter + 1
        original = dict(self.project_outline())
        original.pop("source", None)
        if completed_closing_volume(original, current_chapter=current_chapter) is not None:
            raise ValueError("ending_chapter_reached")
        existing = find_volume_for_chapter(original.get("arcs", []), target_chapter)
        if existing is not None:
            return {
                "schema_version": "volume-design/v1",
                "status": "volume_plan_ready",
                "next_action": self.volume_workflow_status(target_chapter)["next_action"],
                "volume_id": str(existing["id"]),
                "volume_range": [
                    int(existing["start_chapter"]),
                    int(existing["end_chapter"]),
                ],
                "created": False,
            }

        previous_candidates = [
            dict(arc)
            for arc in original.get("arcs", [])
            if isinstance(arc, dict)
            and int(arc.get("end_chapter") or 0) < target_chapter
        ]
        if previous_candidates:
            previous = max(
                previous_candidates, key=lambda arc: int(arc["end_chapter"])
            )
            if int(previous["end_chapter"]) + 1 != target_chapter:
                raise ValueError("next_volume_start_gap")
        else:
            previous = None

        version_before = self._volume_design_outline_hash(original)
        brief = self._planning_brief()
        generated = generator.generate_next_volume(
            brief,
            previous_volume=deepcopy(previous) if previous is not None else None,
            guidance=str(guidance or "").strip(),
        )
        overall = original.get("overall") if isinstance(original.get("overall"), dict) else {}
        allow_short_final = (
            str(overall.get("current_strategy") or "observe") == "close"
        )
        volume = validate_next_volume(
            generated,
            previous_volume=previous,
            allow_short_final=allow_short_final,
        )
        if allow_short_final and not volume.is_final_arc:
            raise ValueError("closing_volume_must_be_final")

        latest = dict(self.project_outline())
        latest.pop("source", None)
        if self._volume_design_outline_hash(latest) != version_before:
            raise ValueError("outline_changed_during_volume_design")

        updated = deepcopy(latest)
        arcs = [dict(arc) for arc in updated.get("arcs", [])]
        if any(str(arc.get("id") or "") == volume.id for arc in arcs):
            raise ValueError(f"duplicate_arc_id:{volume.id}")
        for arc in arcs:
            if arc.get("is_final_arc") is True:
                arc["is_final_arc"] = False
        arcs.append(volume.model_dump(mode="json"))
        updated["arcs"] = arcs
        updated_overall = dict(updated.get("overall") or {})
        if volume.is_final_arc:
            updated_overall["core_ending_chapter"] = volume.end_chapter
        else:
            updated_overall["core_ending_chapter"] = max(
                int(updated_overall.get("core_ending_chapter") or 1),
                volume.end_chapter,
            )
        updated_overall["extension_ceiling_chapter"] = max(
            int(updated_overall.get("extension_ceiling_chapter") or 1),
            int(updated_overall["core_ending_chapter"]),
            volume.end_chapter,
        )
        updated_overall["planned_arc_count"] = len(arcs)
        updated_overall["planned_length"] = max(
            int(updated_overall.get("planned_length") or 0),
            volume.end_chapter,
        )
        updated["overall"] = updated_overall
        saved = self.update_project_outline(updated)
        return {
            "schema_version": "volume-design/v1",
            "status": "volume_plan_ready",
            "next_action": "generate_chapter_window",
            "volume_id": volume.id,
            "volume_range": [volume.start_chapter, volume.end_chapter],
            "created": True,
            "outline": saved,
        }

    @with_project_update_lock
    def generate_volume_detail(
        self,
        generator: Any,
        *,
        volume_id: str,
        guidance: str = "",
    ) -> dict[str, Any]:
        """Generate every missing detail row in one volume, then publish once."""

        from packages.story_core.opening_build.runtime import reject_legacy_generation
        reject_legacy_generation(self)
        if not hasattr(generator, "generate_chapter_batch"):
            raise ValueError("volume_detail_generator_required")
        normalized_volume_id = str(volume_id or "").strip()
        outline = dict(self.project_outline())
        outline.pop("source", None)
        volume = next(
            (
                dict(arc)
                for arc in outline.get("arcs", [])
                if isinstance(arc, dict)
                and str(arc.get("id") or "").strip() == normalized_volume_id
            ),
            None,
        )
        if volume is None:
            raise ValueError(
                f"volume_detail_volume_missing:{normalized_volume_id or volume_id}"
            )
        start = int(volume["start_chapter"])
        end = int(volume["end_chapter"])
        volume_range = (start, end)

        rolling_store = RollingOutlineStore(self.root)
        existing_chapter_map = self.usable_chapter_outlines(outline)
        existing_numbers = {n for n in existing_chapter_map if start <= n <= end}
        missing_batches = volume_detail_batches_for_missing(
            start,
            end,
            existing=sorted(existing_numbers),
        )
        total_chapters = end - start + 1
        if not missing_batches:
            return {
                "schema_version": "volume-detail-generation/v1",
                "volume_id": normalized_volume_id,
                "volume_range": [start, end],
                "detail_status": "complete",
                "completed_chapters": total_chapters,
                "total_chapters": total_chapters,
                "batches": [],
            }

        normalized_guidance = str(guidance or "").strip()
        volume_fingerprint = sha256(
            json.dumps(
                {
                    "volume": volume,
                    "guidance": normalized_guidance,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        roster_path = (
            self.story_system_dir
            / "volume-characters"
            / f"{normalized_volume_id}.json"
        )
        roster_payload = self._read_json(roster_path, {})
        has_cached_roster = (
            isinstance(roster_payload, dict)
            and roster_payload.get("schema_version") == "volume-character-roster/v1"
            and roster_payload.get("volume_fingerprint") == volume_fingerprint
            and isinstance(roster_payload.get("characters"), list)
        )
        if has_cached_roster:
            self._persist_volume_character_cards(
                list(roster_payload["characters"]),
                roster_path=roster_path,
                volume_id=normalized_volume_id,
                volume_fingerprint=volume_fingerprint,
            )
        elif hasattr(generator, "generate_volume_characters"):
            generated_characters = generator.generate_volume_characters(
                self._planning_brief(),
                volume=deepcopy(volume),
                guidance=normalized_guidance,
            )
            self._persist_volume_character_cards(
                list(generated_characters or []),
                roster_path=roster_path,
                volume_id=normalized_volume_id,
                volume_fingerprint=volume_fingerprint,
            )
        brief = self._brief_with_chapter_outlines(self._planning_brief(), existing_chapter_map)
        require_chapter_contracts = self._requires_chapter_contracts(brief)
        outline_version = sha256(
            json.dumps(
                {
                    "overall": outline.get("overall", {}),
                    "arcs": outline.get("arcs", []),
                    "existing_chapter_numbers": sorted(existing_numbers),
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        checkpoints = VolumeDetailCheckpointStore(
            self.story_system_dir / "volume-detail"
        )
        manifest = checkpoints.prepare(
            volume_id=normalized_volume_id,
            batches=[[batch[0], batch[-1]] for batch in missing_batches],
            volume_range=[start, end],
            story_nodes=volume.get("story_nodes", []),
            existing_outline_version=outline_version,
            user_guidance=normalized_guidance,
        )
        completed_payloads = checkpoints.completed_payloads()
        invalidate_downstream = False
        invalid_upstream_id = ""
        for batch in manifest["batches"]:
            batch_id = str(batch["id"])
            payload = completed_payloads.get(batch_id)
            if invalidate_downstream:
                if payload is not None:
                    checkpoints.fail(
                        batch_id,
                        f"upstream_batch_invalid:{invalid_upstream_id}",
                    )
                    completed_payloads.pop(batch_id, None)
                continue
            if payload is None:
                continue
            chapter_numbers = list(
                range(batch["start_chapter"], batch["end_chapter"] + 1)
            )
            try:
                payload["chapters"] = validate_rolling_batch(
                    payload.get("chapters", []),
                    expected_chapter_numbers=chapter_numbers,
                    volume_range=volume_range,
                    require_chapter_contracts=require_chapter_contracts,
                )
            except Exception as exc:
                detail = re.sub(r"\s+", " ", str(exc)).strip()[:500]
                checkpoints.fail(
                    batch_id,
                    f"cached_payload_invalid:{type(exc).__name__}:"
                    f"{detail or 'no_detail'}",
                )
                completed_payloads.pop(batch_id, None)
                invalidate_downstream = True
                invalid_upstream_id = batch_id
        previous_batches = [
            completed_payloads[batch["id"]]
            for batch in manifest["batches"]
            if batch["id"] in completed_payloads
        ]
        first_appearance_by_name = self._first_appearances_for_volume_detail(brief)

        while True:
            batch = checkpoints.next_incomplete_batch()
            if batch is None:
                break
            batch_id = str(batch["id"])
            batch_index = next(
                index
                for index, item in enumerate(manifest["batches"])
                if item["id"] == batch_id
            )
            chapter_numbers = list(
                range(batch["start_chapter"], batch["end_chapter"] + 1)
            )
            adjacent_chapters = [
                deepcopy(existing_chapter_map[number])
                for number in (chapter_numbers[0] - 1, chapter_numbers[-1] + 1)
                if number in existing_chapter_map
            ]
            previous_manifest_batch = (
                manifest["batches"][batch_index - 1] if batch_index > 0 else None
            )
            next_manifest_batch = (
                manifest["batches"][batch_index + 1]
                if batch_index + 1 < len(manifest["batches"])
                else None
            )
            previous_payload = (
                completed_payloads.get(previous_manifest_batch["id"])
                if previous_manifest_batch
                else None
            )
            checkpoints.running(batch_id)
            try:
                generated_chapters = self._generate_detail_batch(
                    generator, brief, volume=volume, chapter_numbers=chapter_numbers,
                    previous_batches=previous_batches, adjacent_chapters=adjacent_chapters,
                    first_appearance_by_name=first_appearance_by_name, guidance=normalized_guidance,
                )
                handoff = self._validate_volume_detail_handoff(
                    batch_id=batch_id,
                    chapter_numbers=chapter_numbers,
                    generated_chapters=generated_chapters,
                    previous_batch=previous_payload,
                    adjacent_chapters=adjacent_chapters,
                    volume_range=volume_range,
                    previous_missing_batch=(
                        (
                            int(previous_manifest_batch["start_chapter"]),
                            int(previous_manifest_batch["end_chapter"]),
                        )
                        if previous_manifest_batch
                        else None
                    ),
                    next_missing_batch=(
                        (
                            int(next_manifest_batch["start_chapter"]),
                            int(next_manifest_batch["end_chapter"]),
                        )
                        if next_manifest_batch
                        else None
                    ),
                )
                payload = {
                    "chapters": [
                        self._generated_detail_to_rolling_chapter(chapter)
                        for chapter in generated_chapters
                    ],
                    "handoff_context": handoff,
                }
                payload["chapters"] = validate_rolling_batch(
                    payload["chapters"],
                    expected_chapter_numbers=chapter_numbers,
                    volume_range=volume_range,
                    require_chapter_contracts=require_chapter_contracts,
                )
                checkpoints.complete(batch_id, payload)
                completed_payloads[batch_id] = payload
                previous_batches.append(payload)
            except Exception as exc:
                detail = re.sub(r"\s+", " ", str(exc)).strip()[:500]
                checkpoints.fail(
                    batch_id,
                    f"{type(exc).__name__}:{detail or 'no_detail'}",
                )
                if detail.startswith("volume_detail_continuity_invalid:"):
                    raise ValueError(detail) from exc
                raise ValueError(
                    f"volume_detail_generation_failed:{batch_id}:"
                    f"{type(exc).__name__}:{detail or 'no_detail'}"
                ) from exc

        manifest = checkpoints.load(normalized_volume_id)
        completed_payloads = checkpoints.completed_payloads()
        generated_chapters: list[dict[str, Any]] = []
        expected_missing: list[int] = []
        previous_payload = None
        for batch_index, batch in enumerate(manifest["batches"]):
            payload = completed_payloads.get(batch["id"])
            if payload is None:
                raise ValueError(
                    f"volume_detail_checkpoint_incomplete:{batch['id']}"
                )
            expected_missing.extend(
                range(batch["start_chapter"], batch["end_chapter"] + 1)
            )
            handoff = payload.get("handoff_context")
            if not isinstance(handoff, dict):
                checkpoints.fail(
                    str(batch["id"]),
                    f"volume_detail_continuity_invalid:{batch['id']}",
                )
                raise ValueError(
                    f"volume_detail_continuity_invalid:{batch['id']}"
                )
            previous_manifest_batch = (
                manifest["batches"][batch_index - 1] if batch_index > 0 else None
            )
            next_manifest_batch = (
                manifest["batches"][batch_index + 1]
                if batch_index + 1 < len(manifest["batches"])
                else None
            )
            try:
                self._validate_volume_detail_cast(
                    list(payload.get("chapters") or []),
                    known_character_names=set(brief.existing_character_names),
                    first_appearance_by_name=first_appearance_by_name,
                )
                self._validate_volume_detail_handoff(
                    batch_id=str(batch["id"]),
                    chapter_numbers=list(
                        range(batch["start_chapter"], batch["end_chapter"] + 1)
                    ),
                    generated_chapters=list(payload["chapters"]),
                    previous_batch=previous_payload,
                    adjacent_chapters=list(handoff.get("adjacent_chapters") or []),
                    volume_range=volume_range,
                    previous_missing_batch=(
                        (
                            int(previous_manifest_batch["start_chapter"]),
                            int(previous_manifest_batch["end_chapter"]),
                        )
                        if previous_manifest_batch
                        else None
                    ),
                    next_missing_batch=(
                        (
                            int(next_manifest_batch["start_chapter"]),
                            int(next_manifest_batch["end_chapter"]),
                        )
                        if next_manifest_batch
                        else None
                    ),
                )
            except ValueError as exc:
                checkpoints.fail(str(batch["id"]), str(exc))
                raise
            generated_chapters.extend(payload["chapters"])
            previous_payload = payload
        actual_missing = [
            int(chapter.get("chapter_number") or 0)
            for chapter in generated_chapters
        ]
        if (
            actual_missing != expected_missing
            or len(actual_missing) != len(set(actual_missing))
            or any(number < start or number > end for number in actual_missing)
        ):
            raise ValueError("volume_detail_publish_validation_failed")

        rolling_store.apply_rolling_batch(
            chapters=generated_chapters,
            expected_chapter_numbers=expected_missing,
            volume_range=volume_range,
            require_chapter_contracts=require_chapter_contracts,
        )
        return {
            "schema_version": "volume-detail-generation/v1",
            "volume_id": normalized_volume_id,
            "volume_range": [start, end],
            "detail_status": "complete",
            "completed_chapters": total_chapters,
            "total_chapters": total_chapters,
            "batches": manifest["batches"],
        }

    def outline_extension_readiness(self) -> dict[str, Any]:
        outline = dict(
            self._read_json(self.webnovel_dir / "outline.json", {})
            or self.project_outline()
        )
        outline.pop("source", None)
        readiness = inspect_outline_extension_readiness(
            project=dict(self.project()),
            state=dict(self._read_json(self.webnovel_dir / "state.json", {}) or {}),
            outline=outline,
        )
        raw_arcs = outline.get("arcs") if isinstance(outline.get("arcs"), list) else []
        has_actionable_arc = any(
            isinstance(arc, dict)
            and all(str(arc.get(field) or "").strip() for field in ("goal", "obstacle", "payoff"))
            for arc in raw_arcs
        )
        if not has_actionable_arc and not any(
            item.get("code") == "stage_arc_required"
            for item in readiness.get("blockers", [])
            if isinstance(item, dict)
        ):
            readiness.setdefault("blockers", []).append(
                {
                    "code": "stage_arc_required",
                    "message": "阶段大纲缺少可执行的目标、阻力和兑现。",
                    "section": "arcs",
                }
            )
            readiness["ready"] = False
        window = outline_window_status(
            outline,
            current_chapter=int(readiness.get("current_chapter") or 0),
        )
        detail_batches = window.get("detail_batches") or []
        readiness["next_chapter_numbers"] = (
            list(detail_batches[0])
            if detail_batches
            else list(
                range(
                    int(readiness.get("current_chapter") or 0) + 1,
                    int(readiness.get("current_chapter") or 0) + 16,
                )
            )
        )
        return readiness

    def outline_generation_checkpoints(self) -> dict[str, Any]:
        checkpoints = OutlineCheckpointStore(
            self.story_system_dir / "outline-generation"
        )
        status = checkpoints.status()
        payloads = checkpoints.completed_payloads()
        for phase in status.get("phases", []):
            if not isinstance(phase, dict):
                continue
            payload = payloads.get(str(phase.get("id") or ""))
            phase["has_payload"] = payload is not None
            if payload is not None:
                phase["payload"] = payload
        return status
