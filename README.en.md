# Bazaar Helper

*[Nederlandse versie (Dutch)](README.md)*

Local companion app for **The Bazaar** with an always-on-top **in-game overlay** and a full **2nd-screen dashboard** (available in **English** and **Dutch**, switchable live in the header):

- **Direct Memory Capture (Frida/Mono):** Reads live game memory for your Hero, day/hour, gold, HP, prestige, PvP record, free slots, exact board/stash order, skills, reroll cost, and offered shop/skill/event choices — without hotkeys or OCR.
- **Automatic Fallback (`Player.log` + OCR):** If Direct Memory is disabled or not yet attached, `Player.log` and local Windows OCR (`F8` / `F9`) continue to work automatically.
- **Local Game Data (`GameData.db`):** Loads all items, cooldowns, tags, and exact positional rules directly from the local game database (read-only).
- **Choice Advisor:** Calculates the best pick for items, skills, and shops/encounters (upgrades, synergy, meta-build fit).
- **10-Slot Placement Optimizer:** Computes the optimal order of items on your board (taking into account `Neighbor`, `LeftCard`, `RightCard`, `LeftMostCard`, etc.) and stash↔board swaps.
- **Online Meta Builds:** Fetches 10-win meta builds from `bazaar-builds.net` and caches them locally in `data/meta_builds_cache.json`.

## Getting Started

### 1. In-Game Overlay + Backend (recommended)
Double-click `start.bat` or start manually:

```powershell
.\.venv\Scripts\python.exe -m backend.overlay
```

- The always-on-top overlay appears directly over the game and can be dragged, collapsed (`▾`), and resized.
- Click `↗` in the overlay header at any time to open the full 2nd-screen dashboard (`http://127.0.0.1:8765`).

### 2. Browser / 2nd Screen Only
Double-click `start_web.bat` or start manually:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765` (or `http://127.0.0.1:8765/overlay`) in your browser.

## Global Hotkeys (Windows)

- `F8` — Scan offered shop items on screen (fallback/manual)
- `F9` — Toggle Hover-Scan (briefly move your mouse over each offered item)
- `F10` — Clear the currently offered items

## Licenses / Third-Party Notices

Direct Memory instrumentation (`capture_mono_agent.js`) and associated merge/overlay patterns are based on [hearn1/bazaar_coach](https://github.com/hearn1/bazaar_coach) (MIT License); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
