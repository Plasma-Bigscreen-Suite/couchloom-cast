"""What an IMDb id is when Stremio's catalog leaves it open: a film, or an episode of which series.

Cinemeta knows an episode only inside its series (``tt0903747:1:1``); asked for the episode's own
IMDb id it answers with the episode's name, typed "movie", and nothing about the series. IMDb's own
page is behind a bot check most of the time. **Wikidata** states it: its query service is public,
made for programs, needs no account or key, and its data is free (CC0). Only the IMDb id is sent,
through the receiver's ``SafeFetcher``, and only for an id the catalog leaves open. It is a source
of ids and numbers: what is opened and shown still comes from the catalog (``film.FilmResolver``).

``"open_data": null`` in ``<config>/adapters.json`` turns it off, an address changes it.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from urllib.parse import quote

from couchloom_protocol.ports import SafeFetcher

IMDB = re.compile(r"tt\d{5,10}")
WIKIDATA = "https://query.wikidata.org/sparql"
TIMEOUT = 6.0  # the receiver gives the whole link 20 seconds

# P345 IMDb id, P179 part of the series, P4908 season (its qualifier P1545: the number in it),
# P31/P279 is a, Q1983062 episode, Q11424 film.
_QUERY = """SELECT DISTINCT ?series ?season ?number ?episode ?film WHERE {
  ?item wdt:P345 "%s".
  OPTIONAL { ?item wdt:P179|(wdt:P4908/wdt:P179) ?whole. ?whole wdt:P345 ?series. }
  OPTIONAL {
    ?item p:P4908 ?in. ?in ps:P4908 ?part.
    OPTIONAL { ?in pq:P1545 ?number. }
    OPTIONAL { ?part p:P179/pq:P1545 ?season. }
  }
  BIND(EXISTS { ?item wdt:P31/wdt:P279* wd:Q1983062 } AS ?episode)
  BIND(EXISTS { ?item wdt:P31/wdt:P279* wd:Q11424 } AS ?film)
} LIMIT 20"""


@dataclass(frozen=True)
class Facts:
    kind: str | None = None  # movie | episode | None (not stated)
    series_id: str | None = None
    season: int | None = None
    number: int | None = None


class OpenData:
    def __init__(self, fetcher: SafeFetcher, base: str = WIKIDATA, *, timeout: float = TIMEOUT):
        self.fetcher = fetcher
        self.base = base
        self.timeout = timeout

    def address(self, imdb_id: str) -> str:
        if not IMDB.fullmatch(imdb_id):
            raise ValueError("not an IMDb title id")
        return f"{self.base}?format=json&query={quote(_QUERY % imdb_id, safe='')}"

    async def about(self, imdb_id: str) -> Facts:
        """Nothing stated when it cannot be read: the caller then says that it does not know."""
        try:
            async with asyncio.timeout(self.timeout):
                result = await self.fetcher.fetch(
                    self.address(imdb_id),
                    max_bytes=65536,
                    headers={"Accept": "application/sparql-results+json"},
                )
            if not result.ok or result.status != 200:
                return Facts()
            rows = json.loads(result.body)["results"]["bindings"]
            return _facts([{k: str(v["value"]) for k, v in row.items()} for row in rows])
        except (TimeoutError, ValueError, KeyError, TypeError, AttributeError):
            return Facts()


def _facts(rows: list[dict[str, str]]) -> Facts:
    def one(key: str, form: re.Pattern[str]) -> str | None:
        """The value all rows agree on: two answers are none."""
        values = {row[key] for row in rows if key in row}
        value = values.pop() if len(values) == 1 else ""
        return value if form.fullmatch(value) else None

    if any(row.get("episode") == "true" for row in rows):
        number = re.compile(r"\d{1,4}")
        season, episode = one("season", number), one("number", number)
        both = season is not None and episode is not None
        return Facts(
            "episode",
            one("series", IMDB),
            int(season) if both else None,
            int(episode) if both else None,
        )
    return Facts("movie") if any(row.get("film") == "true" for row in rows) else Facts()
