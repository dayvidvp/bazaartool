"""Online meta builds fetcher & local JSON cache (bazaar-builds.net)."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup
from rapidfuzz import fuzz, process

from .config import BUILDS_CACHE_MAX_AGE_SECONDS, META_BUILDS_CACHE
from .gamedata import GameData

logger = logging.getLogger(__name__)

BUILDS_CAT = 172
HERO_CATS: dict[str, int] = {
    "Dooley": 174,
    "Pygmalien": 173,
    "Vanessa": 327,
    "Mak": 683,
    "Stelle": 1108,
    "Jules": 1539,
    "Karnok": 2175,
}
WP_POSTS_URL = "https://bazaar-builds.net/wp-json/wp/v2/posts"


class BuildsStore:
    """Manages cached meta builds fetched from bazaar-builds.net."""

    def __init__(
        self,
        gamedata: GameData,
        cache_path: Path = META_BUILDS_CACHE,
    ) -> None:
        self.gamedata = gamedata
        self.cache_path = cache_path
        self.builds: list[dict[str, Any]] = []
        self.fetched_at: str | None = None
        self.refreshing: bool = False
        self.last_error: str | None = None
        self._title_choices = list(self.gamedata.items_by_title_lower.keys())

    def load_cache(self) -> bool:
        if not self.cache_path.exists():
            return False
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
            self.builds = payload.get("builds") or []
            self.fetched_at = payload.get("fetched_at")
            return bool(self.builds)
        except Exception as exc:
            logger.warning("Kon meta-builds cache niet laden: %s", exc)
            return False

    def is_cache_stale(self) -> bool:
        if not self.builds or not self.fetched_at:
            return True
        try:
            dt = datetime.fromisoformat(self.fetched_at)
            age = (datetime.now(timezone.utc) - dt).total_seconds()
            return age > BUILDS_CACHE_MAX_AGE_SECONDS
        except Exception:
            return True

    def _map_item_name(self, raw_name: str) -> str | None:
        clean = html.unescape(raw_name).strip().lower()
        if not clean:
            return None
        card = self.gamedata.items_by_title_lower.get(clean)
        if card:
            return card.id
        if not self._title_choices:
            return None
        match = process.extractOne(clean, self._title_choices, scorer=fuzz.WRatio)
        if match and match[1] >= 86:
            return self.gamedata.items_by_title_lower[match[0]].id
        return None

    def _parse_post(self, post: dict[str, Any], default_hero: str) -> dict[str, Any] | None:
        title = html.unescape((post.get("title") or {}).get("rendered", "")).strip()
        date_str = (post.get("date") or "")[:10]
        url = post.get("link") or ""

        archetype = ""
        author = ""
        hero = default_hero
        raw_items: list[str] = []

        embedded = post.get("_embedded") or {}
        for group in embedded.get("wp:term") or []:
            if not isinstance(group, list):
                continue
            for term in group:
                tax = term.get("taxonomy")
                name = html.unescape(term.get("name", "")).strip()
                if not name:
                    continue
                if tax == "post_tag":
                    raw_items.append(name)
                elif tax == "category":
                    if name in HERO_CATS:
                        hero = name
                    elif name.endswith(" Build"):
                        archetype = name
                    elif name != "Builds" and not author:
                        author = name

        mapped_ids: list[str] = []
        mapped_titles: list[str] = []
        seen_ids: set[str] = set()
        for rname in raw_items:
            tid = self._map_item_name(rname)
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                mapped_ids.append(tid)
                card = self.gamedata.get_item(tid)
                mapped_titles.append(card.title if card else rname)

        if not mapped_ids:
            return None

        image_url = ""
        media = embedded.get("wp:featuredmedia") or []
        if media and isinstance(media[0], dict):
            image_url = media[0].get("source_url") or ""

        content_html = (post.get("content") or {}).get("rendered", "")
        quote = ""
        if content_html:
            soup = BeautifulSoup(content_html, "html.parser")
            text = soup.get_text(" ", strip=True)
            for prefix in ("Player's Quote", "Player’s Quote"):
                if text.startswith(prefix):
                    text = text[len(prefix) :].strip(" :|-")
            quote = text[:220]

        return {
            "id": post.get("id"),
            "hero": hero,
            "title": title,
            "archetype": archetype,
            "author": author,
            "date": date_str,
            "url": url,
            "image_url": image_url,
            "quote": quote,
            "item_ids": mapped_ids,
            "item_titles": mapped_titles,
            "raw_items": raw_items,
        }

    async def refresh(self, per_hero: int = 35) -> dict[str, Any]:
        if self.refreshing:
            return {"status": "already_refreshing", "count": len(self.builds)}
        self.refreshing = True
        self.last_error = None
        t0 = time.monotonic()
        sem = asyncio.Semaphore(3)
        collected: dict[Any, dict[str, Any]] = {}

        async def _fetch_hero(client: httpx.AsyncClient, hero: str, cat_id: int) -> None:
            async with sem:
                resp = await client.get(
                    WP_POSTS_URL,
                    params={
                        "categories": str(cat_id),
                        "per_page": per_hero,
                        "_embed": 1,
                    },
                )
                resp.raise_for_status()
                posts = resp.json()
                for post in posts:
                    parsed = self._parse_post(post, hero)
                    if parsed and parsed["id"] not in collected:
                        collected[parsed["id"]] = parsed

        try:
            async with httpx.AsyncClient(
                headers={"User-Agent": "Mozilla/5.0 BazaarHelper/1.0"},
                timeout=15.0,
                follow_redirects=True,
            ) as client:
                tasks = [_fetch_hero(client, h, cid) for h, cid in HERO_CATS.items()]
                results = await asyncio.gather(*tasks, return_exceptions=True)
                errors = [str(r) for r in results if isinstance(r, Exception)]
                if errors and not collected:
                    raise RuntimeError("; ".join(errors))

            new_builds = sorted(
                collected.values(),
                key=lambda b: (b.get("date", ""), b.get("id", 0)),
                reverse=True,
            )
            if new_builds:
                self.builds = new_builds
                self.fetched_at = datetime.now(timezone.utc).isoformat()
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(
                    json.dumps(
                        {"fetched_at": self.fetched_at, "builds": self.builds},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            return {
                "status": "ok",
                "count": len(self.builds),
                "elapsed_s": round(time.monotonic() - t0, 2),
                "fetched_at": self.fetched_at,
            }
        except Exception as exc:
            self.last_error = str(exc)
            logger.warning("Kon meta-builds niet verversen: %s", exc)
            return {"status": "error", "error": str(exc), "count": len(self.builds)}
        finally:
            self.refreshing = False

    def meta_info(self) -> dict[str, Any]:
        return {
            "count": len(self.builds),
            "fetched_at": self.fetched_at,
            "refreshing": self.refreshing,
            "last_error": self.last_error,
        }
