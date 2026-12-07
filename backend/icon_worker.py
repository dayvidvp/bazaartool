"""Kortlevend subprocess dat alle kaart-art uit de Unity-bundles haalt (HOME-185).

``python -m backend.icon_worker`` schrijft de ontbrekende item- en skill-iconen
en de art-fingerprints weg en sluit dan af, zodat de honderden MB's van UnityPy
terug naar het OS gaan. De backend start dit via ``prefetch_in_subprocess``.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import time

from .config import BASE_DIR, BAZAAR_DATA_DIR, DATA_DIR, GAME_DATA_DB, ICONS_DIR
from .gamedata import GameData
from .icon_extractor import IconExtractor
from .visual_matcher import VisualCardMatcher

logger = logging.getLogger(__name__)


def run_prefetch(extractor: IconExtractor, matcher: VisualCardMatcher) -> None:
    # Fingerprints en iconen samen, zodat elke bundle maar één keer geladen wordt
    matcher.ensure_skills_indexed()
    extractor.prefetch_icons(after_bundle=matcher.index_bundle)
    matcher.index_all_bundles()  # restant als er geen iconen ontbraken
    extractor.release_bundles()


async def prefetch_in_subprocess(extractor: IconExtractor, matcher: VisualCardMatcher) -> None:
    """Start de worker als er iconen of fingerprints ontbreken en wacht erop."""
    items, skills = await asyncio.to_thread(extractor.pending_prefetch)
    if not items and not skills and not matcher.needs_indexing():
        return

    logger.info("Icoon-worker start: %d items en %d skills zonder icoon", len(items), len(skills))
    # Lage prioriteit: het spel gaat voor
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    t0 = time.monotonic()
    extractor.prefetching = True
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "backend.icon_worker",
            cwd=str(BASE_DIR),
            creationflags=flags,
        )
        code = await proc.wait()
        logger.info("Icoon-worker klaar (exit %s) na %.0fs", code, time.monotonic() - t0)
        await asyncio.to_thread(matcher.reload_cache)
    except OSError as exc:
        logger.warning("Kon icoon-worker niet starten: %s", exc)
    finally:
        extractor.prefetching = False
        # Alle schrijfacties zijn atomair, dus hard stoppen is veilig
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    extractor = IconExtractor(GameData(GAME_DATA_DB), BAZAAR_DATA_DIR, ICONS_DIR)
    matcher = VisualCardMatcher(extractor.gamedata, extractor, DATA_DIR / "art_fingerprints_v3.json.gz")
    run_prefetch(extractor, matcher)


if __name__ == "__main__":
    main()
