"""Search a rebuildable index of confirmed chapter prose, including legacy inline bodies."""
from __future__ import annotations

import json
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from packages.story_core.persistence.chapter_store import ChapterStore


_CJK = re.compile(r"[\u3400-\u9fff]+")
_WORD = re.compile(r"[a-z0-9]+", re.I)
_SENTENCE = re.compile(r"[^。！？.!?\n]+[。！？.!?]?[”’」』]?")
_STOP = frozenset("本章 章节 目标 开始 已经 一个 这个 这是 那个 事情 之后 然后 继续 需要 进行 发现 出现 查明 查看 有关 线索 回收 回到 the and for with from this that".split())


def search_terms(text: str) -> set[str]:
    """Chinese bigrams also match short names that a trigram-only index misses."""
    terms = {word for word in _WORD.findall(text.casefold()) if len(word) > 1}
    for run in _CJK.findall(text):
        for size in (2, 3):
            terms.update(run[i:i + size] for i in range(len(run) - size + 1))
    return terms - _STOP


def text_values(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        value = value.values()
    elif not isinstance(value, (list, tuple)):
        return ""
    return " ".join(filter(None, (text_values(item) for item in value)))


def _body_stamp(root: Path, relative: str) -> tuple[int, int]:
    if relative:
        try:
            stat = (root / relative).stat()
            return stat.st_mtime_ns, stat.st_size
        except FileNotFoundError:
            pass
    return 0, -1


def _refresh_index(db, store, through, stale):
    db.execute("CREATE TABLE IF NOT EXISTS sources (number INTEGER PRIMARY KEY, meta_ns INTEGER, meta_size INTEGER,"
               " body_path TEXT, body_ns INTEGER, body_size INTEGER)")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS prose USING fts5(terms, hints, body UNINDEXED, record UNINDEXED)")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS vocabulary USING fts5vocab(prose, 'row')")
    saved = {row[0]: row[1:] for row in db.execute("SELECT * FROM sources")}
    signature = store.metadata_signature()
    official = {n for n, _, _ in signature}
    for n in saved.keys() - official:
        db.execute("DELETE FROM prose WHERE rowid=?", (n,))
        db.execute("DELETE FROM sources WHERE number=?", (n,))
    for n, ns, size in signature:
        if n > through or n in stale:
            continue
        prior = saved.get(n)
        if prior and prior[:2] == (ns, size) and prior[3:] == _body_stamp(store.root, prior[2]):
            continue
        chapter = store.read_chapter(n)
        body = chapter.get("body") or ""
        relative = str(chapter.get("body_path") or "")
        summary = chapter.get("chapter_summary") or {}
        if isinstance(summary, str):
            summary = {"summary": summary}
        record = {k: summary.get(k) or chapter[k] for k in (
            "facts", "unresolved_threads", "resolved_threads", "characters", "items", "tags", "locations",
        ) if summary.get(k) or chapter.get(k)}
        record.update(
            chapter_number=n,
            chapter_title=chapter.get("chapter_title") or summary.get("chapter_title") or chapter.get("title") or "",
            summary=summary.get("summary") or chapter.get("summary") or "",
        )
        db.execute("DELETE FROM prose WHERE rowid=?", (n,))
        db.execute("INSERT INTO prose(rowid,terms,hints,body,record) VALUES(?,?,?,?,?)", (
            n, " ".join(sorted(search_terms(body))), " ".join(sorted(search_terms(text_values(record)))),
            body, json.dumps(record, ensure_ascii=False)))
        db.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?)", (n, ns, size, relative, *_body_stamp(store.root, relative)))


def _passage(body: str, start: int, end: int) -> str:
    """Keep the matching span and its adjacent sentences within 500 original characters."""
    left = max(0, start - 500)
    right = min(len(body), end + 500)
    sentences = list(_SENTENCE.finditer(body, left, right))
    containing = [i for i, s in enumerate(sentences) if s.end() > start and s.start() < end]
    if containing:
        first, last = containing[0], containing[-1]
        a, b = sentences[max(0, first - 1)].start(), sentences[min(len(sentences) - 1, last + 1)].end()
        if b - a <= 500:
            return body[a:b].strip()
        a, b = sentences[first].start(), sentences[last].end()
        if b - a <= 500:
            return body[a:b].strip()
    left = max(0, min(start - max(0, (500 - (end - start)) // 2), len(body) - 500))
    return body[left:left + 500].strip()


def matching_passage(body: str, terms: set[str], weights: dict[str, float] | None = None) -> str:
    weights = weights or {t: len(t) for t in terms}
    best_score = (0, 0)
    best_span = None
    for sentence in _SENTENCE.finditer(body):
        shared = terms & search_terms(sentence.group())
        if not shared:
            continue
        word = max(sorted(shared), key=weights.__getitem__)
        score = (sum(weights[t] for t in sorted(shared)), weights[word])
        if score > best_score:
            best_score = score
            hit = re.search(re.escape(word), sentence.group(), re.IGNORECASE)
            best_span = (sentence.start() + hit.start(), sentence.start() + hit.end()) if hit else sentence.span()
    return _passage(body, *best_span) if best_span else ""


def search_confirmed_prose(store: ChapterStore, query: str, *, through: int, stale: set[int],
                           limit: int | None = 4, literal: bool = False) -> list[dict]:
    """Return one source passage per chapter. Literal mode serves the author's directory search."""
    query = query.strip()
    if not query or through < 1 or not store.chapters_directory.is_dir():
        return []
    cache = store.story_system_directory / "cache"
    cache.mkdir(exist_ok=True)
    terms = search_terms(query)
    with closing(sqlite3.connect(cache / "confirmed-prose.sqlite3")) as db, db:
        _refresh_index(db, store, through, stale)
        if literal:
            sql = "SELECT rowid, body, record FROM prose WHERE rowid<=? AND instr(lower(body), lower(?))>0"
            args = [through, query]
            # Chinese n-grams narrow the candidates before checking the exact substring.
            # Single characters, punctuation, and partial English words still work.
            chinese = sorted((t for t in terms if _CJK.fullmatch(t)), key=lambda t: (-len(t), t))[:12]
            if chinese:
                sql += " AND prose MATCH ?"
                args.append("terms: (" + " AND ".join(chinese) + ")")
            rows = db.execute(sql + " ORDER BY rowid DESC", args)
            return _search_results(rows, stale, terms, query, limit)
        if not terms:
            return []
        # Keep long outlines bounded and center excerpts on distinctive clues, even when
        # the protagonist appears earlier in the same long paragraph.
        chapters = db.execute("SELECT count(*) FROM sources").fetchone()[0]
        weights = {term: len(term) * (1 + math.log((1 + chapters) / (1 + frequency)))
                   for term, frequency in db.execute(
                       "SELECT term, doc FROM vocabulary WHERE term IN (SELECT value FROM json_each(?)) "
                       "ORDER BY doc, length(term) DESC, term LIMIT 96", (json.dumps(sorted(terms)),))}
        if not weights:
            return []
        expression = " OR ".join('"' + term + '"' for term in weights)
        rows = db.execute("SELECT rowid, body, record FROM prose WHERE prose MATCH ? AND rowid<=? "
                          "ORDER BY bm25(prose, 2.0, 1.0), rowid DESC", (expression, through))
        return _search_results(rows, stale, set(weights), "", limit, weights)


def _search_results(rows, stale, terms, literal, limit, weights=None):
    hits, references = [], []
    for number, body, raw_record in rows:
        if number in stale:
            continue
        record = json.loads(raw_record)
        if literal:
            match = re.search(re.escape(literal), body, re.IGNORECASE)
            passage = _passage(body, *match.span())
        else:
            passage = matching_passage(body, terms, weights)
        if passage:
            hits.append({"chapter_number": number, "title": record["chapter_title"], "source": "chapter_body", "text": passage})
        elif limit is not None and len(references) < limit:
            reference = record["summary"] or "；".join(record.get("facts", []))
            if reference:
                references.append({"chapter_number": number, "title": record["chapter_title"],
                                   "source": "memory_index", "text": reference[:500]})
        if limit is not None and len(hits) >= limit:
            break
    return (hits + references)[:limit]
