"""Read the Geng8 monthly chart and newly indexed dictionary entries."""

from __future__ import annotations

import http.client
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from time import time
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from packages.story_core.http_retry import read_bounded_response_bytes

MONTH_URL = "https://www.geng8.com/rank/month/"
RSS_URL = "https://www.geng8.com/feed.xml"
_MAX_REFERENCES = 3
_READ_ERRORS = (OSError, http.client.HTTPException, ValueError, ElementTree.ParseError)


@dataclass(frozen=True)
class _Term:
    name: str
    url: str
    category: str
    description: str = ""
    rss_date: str = ""


def geng8_references(scenes: dict[str, set[str]]) -> tuple[list[dict[str, str]], int, int]:
    with ThreadPoolExecutor(max_workers=2) as pool:
        monthly, recent = pool.map(_available_index, (MONTH_URL, RSS_URL))

    ranks = {term.url: rank for rank, term in enumerate(monthly, start=1)}
    feed_urls = {term.url for term in recent}
    terms = {term.url: term for term in (*monthly, *recent)}
    references = []
    detail_budget = _MAX_REFERENCES
    for term, scene in _scene_matches(terms, scenes):
        description = term.description
        if detail_budget and (not description or description.endswith(("…", "..."))):
            detail_budget -= 1
            try:
                description = _read_page(term.url).description or description
            except _READ_ERRORS:
                pass
        if not description:
            continue
        channels = []
        if term.url in ranks:
            channels.append(f"月榜第{ranks[term.url]}位")
        if term.url in feed_urls:
            channels.append("RSS 新收录")
        reference = {
            "词条": term.name, "分类": term.category, "来源": "梗吧词典 · " + "、".join(channels),
            "网址": term.url, "释义摘录": description[:360], "对应场景": scene[:140],
        }
        if term.rss_date:
            reference["RSS 收录日期"] = term.rss_date
        references.append(reference)
        if len(references) == _MAX_REFERENCES:
            break
    return references, len(monthly), len(recent)


def _scene_matches(terms: dict[str, _Term], scenes: dict[str, set[str]]) -> list[tuple[_Term, str]]:
    matches = []
    for term in terms.values():
        context = f"{term.category} {term.name} {term.description}"
        score, scene = match_slang_scene(context, scenes, term.name)
        if scene:
            matches.append((score, term, scene))
    matches.sort(key=lambda match: match[0], reverse=True)
    return [(term, scene) for _, term, scene in matches]


def match_slang_scene(text: str, scenes: dict[str, set[str]], term: str = "") -> tuple[tuple[bool, int], str]:
    best_score = (False, 0)
    best_scene = ""
    for scene, keywords in scenes.items():
        score = (bool(term) and term.casefold() in scene.casefold(), sum(word in text for word in keywords))
        if score > best_score:
            best_score, best_scene = score, scene
    return best_score, best_scene


def _available_index(url: str) -> tuple[_Term, ...]:
    try:
        return _read_index(url, int(time() // 3600))
    except _READ_ERRORS:
        return ()


@lru_cache(maxsize=4)
def _read_index(url: str, hour: int) -> tuple[_Term, ...]:
    # Both public lists are shared across chapters. Only cache successful parses.
    if url == MONTH_URL:
        terms = _read_page(url).rows
    else:
        items = ElementTree.fromstring(_read_bytes(url)).findall("./channel/item")
        terms = []
        for item in items:
            name = (item.findtext("title") or "").strip()
            link = _word_url(item.findtext("link") or "")
            if name and link:
                terms.append(_Term(
                    name, link, (item.findtext("category") or "").strip(),
                    (item.findtext("description") or "").strip(),
                    (item.findtext("pubDate") or "").strip(),
                ))
    if not terms:
        raise ValueError("empty_geng8_index")
    return tuple(terms)


def _read_bytes(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "NovelFlow/1.0"})
    with urllib.request.urlopen(request, timeout=4) as response:
        return read_bounded_response_bytes(response, 512 * 1024)


def _word_url(link: str) -> str:
    parts = urlsplit(urljoin(MONTH_URL, link.strip()))
    if parts.netloc == "www.geng8.com" and parts.path.startswith("/word/"):
        return "https://www.geng8.com" + parts.path
    return ""


def _read_page(url: str) -> _DictionaryPage:
    page = _DictionaryPage()
    page.feed(_read_bytes(url).decode("utf-8-sig"))
    page.close()
    return page


class _DictionaryPage(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[_Term] = []
        self.description = ""
        self._url = ""
        self._fields: dict[str, str] = {}
        self._field = ""

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if tag == "meta" and attributes.get("name") == "description":
            self.description = (attributes.get("content") or "").strip()
        elif tag == "a" and "rk-row" in classes:
            self._url = _word_url(attributes.get("href") or "")
            self._fields = {}
        elif self._url and tag == "span":
            self._field = next((name for name in classes if name in ("rk-word", "rk-cat")), "")

    def handle_data(self, data):
        if self._field:
            self._fields[self._field] = self._fields.get(self._field, "") + data

    def handle_endtag(self, tag):
        if tag == "span":
            self._field = ""
        elif tag == "a" and self._url:
            name = self._fields.get("rk-word", "").strip()
            if name:
                self.rows.append(_Term(name, self._url, self._fields.get("rk-cat", "").strip()))
            self._url = self._field = ""
