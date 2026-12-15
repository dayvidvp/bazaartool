# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Bazaar Helper: a local Windows companion app for the game **The Bazaar** — a FastAPI backend, an always-on-top PyWebView overlay, and a browser "2nd screen" dashboard. It reads live game state (via Frida memory instrumentation, with `Player.log` + OCR as a fallback) and recommends shop picks, skills, encounters and the optimal board order. User-facing strings, README, status labels and batch-file messages are in **Dutch**; keep new UI text in Dutch.

## Workflow: Multica

Every change to this repo must go through an issue in **Multica** (self-hosted, workspace `Homelab`, project `bazaartool`, issue keys `HOME-…`). Don't change code without a matching issue; create one first if it doesn't exist.

- CLI: `%LOCALAPPDATA%\Programs\@multicadesktop\resources\app.asar.unpacked\resources\bin\multica.exe --profile desktop-192.168.0.2-8090` (workspace via `--workspace-id` / `MULTICA_WORKSPACE_ID`).
- Developer agents (indeling sinds 2026-12-15):
  - **Developer (DeepSeek)**: standaard-implementer, maximaal 4 runs tegelijk.
  - **Developer (Gemini)**: volwaardige tweede implementer, maximaal 4 runs tegelijk; bij voorkeur voor frontend/UI (`static/`).
  - **Developer (Claude)** (Sonnet): werk waar oordeel voor nodig is — architectuur, lastige refactors.
  - **Senior Developer (lokaal)** (Opus) en **Principal Developer (lokaal)** (Fable): alleen voor escalatie.
  - **Reviewer (lokaal)**: reviewt PR's automatisch.
- Split work into sub-issues with `--parent`, `--stage` and `--blocked-by`, so that parallel tasks never touch the same files (typical split: backend Python vs `static/`, or a new module vs existing ones). Complex/architectural work goes to **Developer (Claude)**; if that gets stuck, escalate to **Senior Developer (lokaal)**.

## Commands

All Python runs from the project venv (`.venv`, created by `start.bat` on first run from `requirements.txt`).

```powershell
# Overlay + backend (what start.bat / "Bazaar Helper.exe" run)
.\.venv\Scripts\python.exe -m backend.overlay

# Backend only (browser dashboard at http://127.0.0.1:8765, overlay page at /overlay)
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765

# Tests (unittest, no pytest in requirements)
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m unittest tests.test_core
.\.venv\Scripts\python.exe -m unittest tests.test_core.TestBazaarHelper.test_01_gamedata_loads_and_parses_positional_rules
# tijdelijke testbestanden komen in <repo>/.tmp (via tests/_tmpdir.py, HOME-218), zodat sandbox-agents de tests kunnen draaien

# Rebuild the native launcher "Bazaar Helper.exe" (uses Windows' built-in csc.exe, .NET Framework 4.x)
launcher\build_launcher.bat
```

There is no linter/formatter configured.

**Tests depend on a local game install**: `GameData` is loaded from the real `GameData.db` (default `%USERPROFILE%\AppData\LocalLow\Tempo Storm\The Bazaar\prod\cache\GameData.db`) and assertions reference real item names. Paths are overridable via env vars in `backend/config.py` (`BAZAAR_DIR`, `BAZAAR_DB_PATH`, `BAZAAR_PLAYER_LOG`, `BAZAAR_PLAYER_PREV_LOG`, `BAZAAR_HELPER_HOST/PORT`).

## Architecture

**Process layout**
- `backend/overlay.py` is the entry point for normal use: it starts the uvicorn backend as a **subprocess** (unless one is already listening on the port), then opens a PyWebView window on `/overlay`. `OverlayApi` is exposed to JS for window geometry, opacity, collapse and shutdown; geometry persists in `data/settings.json`.
- `launcher/BazaarHelper.cs` is a thin native exe that runs `pythonw -m backend.overlay` (or `start_web.bat` with `--web`, or `start.bat` on first run to create the venv).

**Backend core (`backend/main.py`)**
- A single `AppContext` (via `get_ctx()`) owns everything: `GameData`, `RunState`, `LogWatcher`, `MonoCaptureManager`, OCR scanner, `IconExtractor`, `VisualCardMatcher`, `BuildsStore`, hotkeys, and the set of WebSocket clients.
- State flows one way: input sources mutate `RunState` → `ctx.schedule_broadcast()` (coalesced, ~120 ms) → `compute_payload()` (runs the optimizer/recommenders in a thread) → pushed to all clients over `/ws`. REST endpoints under `/api/*` are for user actions (manual offers/owned items, settings, optimize/apply board, scan); they mutate state and then broadcast.
- `lifespan` starts background tasks: log watcher loop, mono capture, visual/icon indexing, meta-build fetch.

**Game-state sources (priority order)**
1. **Direct Memory** — `mono_manager.py` spawns `python -m backend.mono_capture_worker` as a subprocess and reads its **NDJSON stdout** (status/log/snapshot frames). The worker attaches Frida to `TheBazaar.exe` and injects `capture_mono_agent.js` (hooks Mono classes). `SnapshotMerger` in the worker merges partial agent messages into full snapshots; `RunState.apply_mono_snapshot` applies them. Shutdown is via stdin EOF with a graceful timeout — killing the worker early can leave the agent injected and **crash the game**, so preserve the clean detach path (`mono_thread_attach`/unload handling in the agent, `GRACEFUL_STOP_TIMEOUT_S`).
2. **`Player.log` fallback** — `log_watcher.py` (`LogWatcher` tails the log; `RunState` is the canonical run model: hero, day, gold, board/stash `OwnedItem`s, skills, offers). Used when memory capture is off or not yet hooked.
3. **OCR fallback** — `ocr_scanner.py` captures the screen (`mss`) and calls Windows OCR through `win_ocr.ps1`; text is fuzzy-matched (`rapidfuzz`) to cards/skills/encounters. `visual_matcher.py` matches card art against fingerprints (`data/*_fingerprints_*.json.gz`) built from game asset bundles via `icon_extractor.py` (UnityPy). Global hotkeys F8/F9/F10 in `hotkeys.py`.

**Game data & recommendations**
- `gamedata.py` loads items, skills, encounters, tags, cooldowns and **positional rules** (`Neighbor`, `LeftCard`, `RightCard`, `LeftMostCard`, …) read-only from `GameData.db`.
- `optimizer.py` is pure logic over `GameData` + `RunState`: `optimize_placement` / `score_board_order` (10-slot board ordering and stash↔board swaps), `recommend_offers`, `recommend_skills`, `recommend_encounters`, `recommend_upgrades`, `match_meta_builds`.
- `builds_store.py` scrapes 10-win meta builds from bazaar-builds.net (httpx + BeautifulSoup), cached 24h in `data/meta_builds_cache.json`.

**Frontend** — plain vanilla JS, no build step: `static/index.html`+`app.js`+`styles.css` (dashboard) and `static/overlay.html`+`overlay.js`+`overlay.css` (overlay). Both render from the `/ws` state payload; changes to the payload shape in `compute_payload` must be mirrored in both JS files.

## Notes

- `capture_mono_agent.js` and the merge/status patterns are derived from hearn1/bazaar_coach (MIT); keep attribution in `THIRD_PARTY_NOTICES.md` and module docstrings.
- `data/` holds runtime artifacts (settings, caches, extracted icons, last capture) — don't treat it as source.
