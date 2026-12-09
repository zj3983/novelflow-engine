from __future__ import annotations

"""Filesystem persistence for candidate chapter drafts."""

import json
import os
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import Any, TypedDict

from packages.story_core.candidate_draft import CandidateDraft
from packages.story_core.persistence.snapshot_store import SnapshotStore

_CANDIDATE_CACHE: dict[Path, tuple[int, CandidateDraft]] = {}


class CandidateSummary(TypedDict):
    candidate_id: str
    project_id: str
    chapter_number: int
    operation: str
    status: str
    created_at: str
    confirmed_at: str
    review_state: str
    review_source: str
    historical_repair: bool


def _summary(payload: dict[str, Any]) -> CandidateSummary:
    binding = payload.get("review_binding") or {}
    return CandidateSummary(
        candidate_id=payload["candidate_id"], project_id=payload["project_id"],
        chapter_number=int(payload["chapter_number"]), operation=payload.get("operation") or "generate",
        status=payload.get("status") or "pending", created_at=payload.get("created_at") or "",
        confirmed_at=payload.get("confirmed_at") or "", review_state=binding.get("state") or "",
        review_source=binding.get("source") or "",
        historical_repair=bool(binding.get("kind") == "legacy-review-repair/v1"
                               and binding.get("parent") and binding.get("repair_contract")),
    )


class CandidateStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.directory = self.root / ".story-system" / "candidates"
        project_key = sha256(os.path.normcase(str(self.root.resolve())).encode()).hexdigest()
        self._index_path = Path(tempfile.gettempdir()) / "novelflow-candidate-index-v1" / f"{project_key}.json"

    def save(self, draft: CandidateDraft) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / f"{draft.candidate_id}.json"
        temporary = target.with_suffix(".json.tmp")
        payload = draft.to_dict()
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(target)
        index = self._read_index()
        stat = target.stat()
        index[target.name] = [[stat.st_mtime_ns, stat.st_size], _summary(payload)]
        self._write_index(index)
        return target

    def summaries(self) -> list[CandidateSummary]:
        """Use metadata outside the book so reads also work for read-only legacy projects."""
        cached = self._read_index()
        current = {}
        for path in self.directory.glob("cd-*.json"):
            try:
                stat = path.stat()
                stamp = [stat.st_mtime_ns, stat.st_size]
                entry = cached.get(path.name)
                if not entry or entry[0] != stamp:
                    entry = [stamp, _summary(json.loads(path.read_text(encoding="utf-8")))]
                    if entry[1]["candidate_id"] != path.stem:
                        continue
                current[path.name] = entry
            except (OSError, KeyError, TypeError, ValueError):
                continue
        if current != cached:
            self._write_index(current)
        return [entry[1] for entry in current.values()]

    def _read_index(self) -> dict:
        try:
            return json.loads(self._index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write_index(self, entries: dict) -> None:
        try:
            SnapshotStore().write_json_atomic(self._index_path, entries)
        except OSError:
            # The candidate file is authoritative even when the OS cache is read-only.
            pass

    def save_latest(self, draft: CandidateDraft) -> Path:
        for item in self.summaries():
            if (item["status"] == "pending" and item["candidate_id"] != draft.candidate_id
                    and item["chapter_number"] == draft.chapter_number
                    and item["project_id"].removeprefix("file:") == draft.project_id.removeprefix("file:")):
                existing = self.get(item["candidate_id"])
                if existing and existing.status == "pending":
                    self.save(existing.supersede())
        return self.save(draft)

    def get(self, candidate_id: str) -> CandidateDraft | None:
        target = self.directory / f"{candidate_id}.json"
        if not target.is_file():
            return None
        return CandidateDraft.from_dict(json.loads(target.read_text(encoding="utf-8")))

    def list(
        self,
        *,
        project_id: str | None = None,
        chapter_number: int | None = None,
    ) -> list[CandidateDraft]:
        if not self.directory.is_dir():
            return []
        items: list[CandidateDraft] = []
        for summary in self.summaries():
            if project_id is not None and summary["project_id"] != project_id:
                continue
            if chapter_number is not None and summary["chapter_number"] != chapter_number:
                continue
            path = self.directory / f"{summary['candidate_id']}.json"
            try:
                mtime = path.stat().st_mtime_ns
                cached = _CANDIDATE_CACHE.get(path)
                if cached is not None and cached[0] == mtime:
                    draft = cached[1]
                else:
                    draft = CandidateDraft.from_dict(json.loads(path.read_text(encoding="utf-8")))
                    _CANDIDATE_CACHE[path] = (mtime, draft)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            items.append(draft)
        return sorted(items, key=lambda item: item.created_at)
