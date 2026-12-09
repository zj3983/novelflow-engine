"""Select chapter-specific evidence from the complete, time-bounded memory snapshot."""
from __future__ import annotations

import math
import re
from collections import Counter

from packages.story_core.canon.schemas import item_feature_names
from packages.story_core.context.prose_search import search_terms, text_values


FACT_LIMIT = 12


def scope_chapter_memory(snapshot, query: str, tail: str, stale: set[int], reference: str = "") -> str:
    """Filter the prompt projection without modifying the project's ledgers."""
    query = query.strip()
    timeline = snapshot["timeline"]
    previous = tail[-450:]
    handoff = [r for r in timeline if r.get("chapter_number") == snapshot["as_of_chapter"]][-FACT_LIMIT:]
    focus = query or " ".join([previous, text_values(handoff)]).strip()
    cards = snapshot["characters"]
    registry_names = {e["name"]: _names(e) for e in snapshot["entities"] if e.get("kind") == "character"}
    card_names = {c["name"]: set(_names(c)) | set(registry_names.get(c["name"], [])) for c in cards}
    lookup = focus + " " + reference
    selected = [c for c in cards if any(_mentions(n, lookup) for n in card_names[c["name"]])]
    if not selected:
        selected = [c for c in cards if any(_mentions(n, previous) for n in card_names[c["name"]])]
    if not selected:
        selected = [c for c in cards if str(c.get("role") or c.get("narrative_function") or "").lower()
                    in {"主角", "protagonist"}][:1]

    names = {n for card in selected for n in card_names[card["name"]]}
    for entity in _mentioned_entities(snapshot["entities"], lookup):
        names.update(_names(entity))
    focus = " ".join([focus, *sorted(names)]).strip()
    threads = _chapter_threads(snapshot, search_terms(focus), names, stale)
    focus = " ".join([focus, *(_thread_text(t) for t in threads)]).strip()
    lookup = focus + " " + reference
    entities = _mentioned_entities(snapshot["entities"], lookup)
    entity_names = {n for e in entities for n in _names(e)}
    focus = " ".join([focus, *sorted(entity_names - names)]).strip()
    names.update(entity_names)
    terms = search_terms(focus)

    facts = snapshot["facts"]
    eligible = [f for f in facts if f.get("chapter_number") not in stale]
    snapshot["facts"] = _rank_related(eligible, terms, names, _fact_text)
    snapshot["fact_selection"] = {"available": len(facts), "included": len(snapshot["facts"]), "limit": FACT_LIMIT}
    snapshot["characters"] = selected
    snapshot["entities"] = entities
    snapshot["foreshadowing"] = threads
    snapshot["relationships"] = _rank_related(snapshot["relationships"], terms, names, text_values)
    snapshot["timeline"] = _rank_related(timeline, terms, names, text_values)
    return focus


def _names(card):
    aliases = [*(card.get("aliases") or []), *((card.get("identity_profile") or {}).get("aliases") or [])]
    return [n for n in (card.get("name"), *aliases, card.get("game_id"), card.get("entity_id"))
            if isinstance(n, str) and n.strip()]


def _mentions(name: str, text: str) -> bool:
    if name.isascii():
        return re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I | re.ASCII) is not None
    return name.casefold() in text.casefold()


def _mentioned_entities(entities, text):
    return [e for e in entities if any(_mentions(n, text) for n in
            [*_names(e), *item_feature_names(e["kind"], e.get("attributes") or {})])]


def _thread_text(thread):
    return text_values([thread.get(k) for k in ("text", "detail", "name", "foreshadowing_id", "source_sentence")])


def _due(thread, number):
    if thread.get("status") in {"resolved", "expired"}:
        return False
    planned = thread.get("payoff_chapter") or thread.get("target_chapter")
    return str(planned) == str(number) or bool(re.search(rf"第\s*0*{number}\s*章", str(thread.get("payoff_plan") or "")))


def _chapter_threads(snapshot, terms, names, stale):
    due, others = [], []
    for row in snapshot["foreshadowing"]:
        thread = {"text": row} if isinstance(row, str) else row
        origin = thread.get("first_chapter") or thread.get("planted_chapter") or thread.get("chapter_number")
        if isinstance(origin, int) and (origin > snapshot["as_of_chapter"] or origin in stale):
            continue
        if _due(thread, snapshot["chapter_number"]):
            due.append(thread)
        else:
            others.append(thread)
    return (due + _rank_related(others, terms, names, _thread_text))[:FACT_LIMIT]


def _fact_text(fact):
    return text_values([fact.get("subject"), fact.get("field"), fact.get("value"), fact.get("evidence")])


def _rank_related(rows, terms, names, row_text):
    frequency = Counter()
    candidates = []
    for row in rows:
        text = row_text(row)
        matched = search_terms(text) & terms
        identities = sum(_mentions(name, text) for name in names)
        if matched or identities:
            candidates.append((row, matched, identities))
            frequency.update(matched)

    weights = {t: len(t) * (1 + math.log((1 + len(rows)) / (1 + count))) for t, count in frequency.items()}
    ranked = []
    for row, matched, identities in candidates:
        # A single common Chinese bigram ("当时", for example) is weak evidence in a long ledger.
        if len(rows) > 2 * FACT_LIMIT and not identities and not any(
            len(t) > 2 or frequency[t] <= len(rows) / 5 for t in matched
        ):
            continue
        score = sum(weights[t] for t in sorted(matched)) + 3 * identities
        chapter = row.get("chapter_number") or row.get("last_touched_chapter") or 0
        ranked.append(((score, row.get("authority") == "confirmed", chapter), row))
    ranked.sort(key=lambda entry: entry[0], reverse=True)
    return [row for _, row in ranked[:FACT_LIMIT]]
