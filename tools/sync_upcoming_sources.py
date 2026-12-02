"""Refresh future release hints from configured editorial pages.

The current public Crunchyroll lineup page is client-rendered. This collector
keeps the HTML parser as a fallback; the structured/API extraction remains a
tracked TODO until the page exposes a stable public payload.

The pages are advisory sources. A candidate is stored only when its title can
be matched to an existing local catalog item; this prevents an editorial page
from creating unverified catalogue records. BetaSeries remains authoritative
for episode-level calendar data.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parents[1]
DB_PATH = Path(__import__("os").environ.get("STREAMING_DB_PATH", "streaming.db"))
SOURCES_PATH = ROOT / "config" / "upcoming_sources.json"
DEFAULT_SOURCES = [
    {
        "name": "Crunchyroll News",
        "url": "https://www.crunchyroll.com/fr/news/seasonal-lineup",
    },
    {
        "name": "IMDb - What's on TV",
        "url": "https://www.imdb.com/fr/whats-on-tv/?ref_=rlm_nv_menu",
    },
    {
        "name": "IMDb - Fall TV Guide",
        "url": "https://www.imdb.com/fr/whats-on-tv/fall-tv-guide/?ref_=fea_eds_top-1_wot_nav_2",
    },
]
MONTHS = {
    "janvier": 1, "février": 2, "fevrier": 2, "mars": 3, "avril": 4,
    "mai": 5, "juin": 6, "juillet": 7, "août": 8, "aout": 8,
    "septembre": 9, "octobre": 10, "novembre": 11, "décembre": 12,
    "decembre": 12,
}


class HeadingParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.level = 0
        self.buffer: list[str] = []
        self.headings: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"h1", "h2", "h3", "h4"}:
            self.level += 1
            self.buffer = []

    def handle_data(self, data: str) -> None:
        if self.level:
            self.buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"h1", "h2", "h3", "h4"} and self.level:
            text = re.sub(r"\s+", " ", " ".join(self.buffer)).strip()
            if text:
                self.headings.append(text)
            self.level -= 1


def normalize(value: str) -> str:
    value = value.casefold().replace("’", "'")
    return re.sub(r"[^a-z0-9]+", "", value)


def extract_dates(text: str) -> list[str]:
    found: set[str] = set()
    for day, month, year in re.findall(
        r"\b(\d{1,2})\s+(janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|novembre|décembre|decembre)\s+(20\d{2})\b",
        text,
        re.I,
    ):
        found.add(f"{year}-{MONTHS[month.casefold()]:02d}-{int(day):02d}")
    found.update(re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", text))
    return sorted(item for item in found if item >= date.today().isoformat())


def main() -> None:
    if SOURCES_PATH.exists():
        sources = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    else:
        # Docker deployments can expose an older read-only config volume. Keep
        # the public source fallback so the daily job remains functional.
        print(f"Upcoming source config not found: {SOURCES_PATH}; using defaults")
        sources = DEFAULT_SOURCES
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        catalog = conn.execute("SELECT id, titre, plateforme FROM series").fetchall()
        inserted = 0
        for source in sources:
            try:
                response = httpx.get(
                    source["url"],
                    timeout=30,
                    follow_redirects=True,
                    headers={
                        "User-Agent": (
                            "Mozilla/5.0 (X11; Linux x86_64) "
                            "AppleWebKit/537.36 Chrome/124 Safari/537.36"
                        ),
                        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.7",
                    },
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                print(f"Upcoming source skipped: {source['name']}: {exc}")
                continue
            parser = HeadingParser()
            parser.feed(response.text)
            page_text = re.sub(r"<[^>]+>", " ", response.text)
            dates = extract_dates(page_text)
            if not dates:
                continue
            for item in catalog:
                if normalize(item["titre"]) not in normalize(" ".join(parser.headings)):
                    continue
                for release_date in dates[:3]:
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO upcoming_sources
                           (serie_id, platform, release_date, source_name, source_url)
                           VALUES (?, ?, ?, ?, ?)""",
                        (item["id"], item["plateforme"], release_date, source["name"], source["url"]),
                    )
                    inserted += cursor.rowcount
        print(f"Upcoming sources refreshed: {inserted} new records")


if __name__ == "__main__":
    main()
