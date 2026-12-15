# Bazaar Helper

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)

*[Nederlandse versie (Dutch)](README.nl.md)*

A local Windows companion app for **[The Bazaar](https://www.playthebazaar.com/)**. It reads your live run (hero, gold, board, stash, skills and the choices on offer) and tells you **what to pick** and **how to order your board**, through two views:

- an always-on-top **in-game overlay** that sits over the game window, and
- a full **2nd-screen dashboard** in your browser.

Everything runs on your own machine. The only network call is fetching public meta builds from `bazaar-builds.net`. The UI is available in **English** and **Dutch** and you can switch language live from the header.

![Dashboard with the choice advisor and the recommended board](docs/screenshots/dashboard.png)

> **Note:** Bazaar Helper is an unofficial fan project and is not affiliated with or endorsed by Tempo Storm. Item names and card art shown in the screenshots belong to their respective owners. Computing or simulating combat outcomes may conflict with the publisher's mod policy — **use at your own risk**.

---

## Contents

- [Features](#features)
- [Screenshots](#screenshots)
- [Requirements](#requirements)
- [Installation](#installation)
- [Usage](#usage)
- [How it works](#how-it-works)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Licenses / Third-Party Notices](#licenses--third-party-notices)

---

## Features

### Live game state

Bazaar Helper reads the state of your run from three sources and uses the best one available:

| Priority | Source | What it gives you |
|---|---|---|
| 1 | **Direct Memory Capture** (Frida / Mono) | Hero, day/hour, gold, HP, prestige, PvP record, free slots, the exact board/stash order, skills, reroll cost and the shop/skill/event choices on offer. No hotkeys or OCR needed. |
| 2 | **`Player.log`** | The game's own log file is tailed live. Used when memory capture is off or not attached yet. |
| 3 | **Screen OCR + card-art matching** | Windows' built-in OCR and an image fingerprint index read the offered items from the screen (`F8` / `F9`). |

You can also add or remove items, skills and offers by hand at any time via the search boxes.

### Numbered step-by-step plan

For every shop, event, path choice or pedestal, Bazaar Helper combines all recommendations into a single **numbered step-by-step action plan** in plain sentences, shown in both the overlay and the dashboard (with expected win-chance delta where available). Instead of piecing together separate panels, you see the exact sequence of actions — what to sell, what to buy, whether to reroll, which item to enchant, which event option to pick, and how to rearrange your board.

### On-screen markers & best-board strip

A lightweight, click-through overlay layer draws recommendations directly on top of the game window (toggle with `🎯` in the overlay; it never steals focus and hides when the game is not active):

- **Choice markers:** highlights the best item in the shop and the best upgrade target on your board, with a compact top banner for the best skill, opponent or choice.
- **Best-board strip:** a strip directly beneath your board aligned to your unlocked slot grid (4 / 6 / 8 / 10 slots) shows where each item belongs (*stays*, *from slot N*, or *from stash*), while items that should leave the board get a **TO STASH** frame. The strip hides automatically during combat and as soon as your board already matches.

### Combat simulator & board win chance

Bazaar Helper includes an event-driven **Monte Carlo combat simulator** driven by the structured `Abilities` and `Auras` trees in `GameData.db` (with tooltip text parsing only as a fallback):

- **High effect coverage:** simulates ~92% of combat items, ~93% of skills and ~76% of monsters — including cooldowns, burn, poison, shield, heal/regen, haste/slow/freeze, crit, multicast, ammo, lifesteal, self-destroying items (bombs), Rage/Enraged, Flying, Heat/Chilled and sandstorm.
- **Honest warnings:** nothing is silently ignored. Whenever one or more effects are not simulated, the UI warns you that the win chance is a lower bound or has low simulation coverage.
- **Win chance against the day's opponents:** evaluates your board's weighted win chance (with Wilson confidence interval and spread) against representative opponents for the current day using fixed seeds and caching.
- **Calibration against real fights:** real fights recorded during your runs can be collected into `data/combat_fights.json` and compared against simulator predictions (Brier score, calibration buckets, fight duration, ending HP and items/skills with the largest discrepancies).

### Choice advisor, purchase plan & shop advice

For every shop, skill choice or encounter, each option gets a score from 0 to 100, a verdict (*Best pick*, *Situational*, …), simulated **win chance & delta** (with low-coverage hints when applicable) and the reasons behind it:

- **Simulation-backed shop picks & purchase plan:** shop offers are ranked by simulated win-chance gain (falling back to heuristics when simulation coverage is low or the time budget is reached), and a **purchase plan** picks the best combination of buys within your gold budget.
- **Phase- and economy-aware advice:** weighs tempo and income early in the run and scaling/endgame power later, values income items within your gold budget, scales down meta-build bonuses when your board diverges or a build is unreachable, and warns after day 6 if your fastest item fires later than 5 s.
- **Reroll, sell & enchantment advice:** estimates whether rerolling a shop is worth the cost given your remaining gold, ranks which items to sell (board contribution, gold needed for purchases, on-sell bonuses), and shows which board or stash item gains the most from an enchantment.
- **Event & path choices in a single currency:** converts different outcomes (gold, income, max HP, XP, item buffs and random or specific items) into **win-chance points** (percentage points of simulated win chance) so mixed options can be compared directly, with explicit assumptions shown.

Click **Preview on board** to see what your board would look like after buying an item.

### 10-slot board optimizer

The optimizer finds the best order for your board, combining the **positional rules** from the game data (`Neighbor`, `LeftCard`, `RightCard`, `LeftMostCard`, …) and haste/slow/charge/crit interactions with **simulated win-chance re-ranking** of the top candidate orders. It also looks at your stash and suggests **stash ↔ board swaps**. Every suggestion comes with a plain-language explanation ("Put Meat left of Unibou (Multicast buff)") and the expected win-chance delta.

### Online meta builds

10-win builds are fetched from [bazaar-builds.net](https://bazaar-builds.net/) and cached locally for 24 hours. Builds for your hero are ranked by how many of their key items you already own.

### Live battle report

As soon as a fight starts, the overlay switches to the **current battle** tab (marked with a red badge) and shows a live report of the current fight, read straight from the game's combat simulation via Direct Memory Capture:

- **you vs. your opponent** (monster or PvP hero) with day, hour, fight type and duration;
- **head-to-head bars** for total damage (with DPS), direct / burn / poison, heal + regen & shield, and crits & tempo (haste / slow);
- an **HP & shield timeline** of both sides, with a marker when the sandstorm starts;
- the **opponent's cards and skills** with their share of the impact, damage/heal per card and how often each was used, followed by your own board and skills.

During PvE fights the choice advisor also shows a simulated **win chance** for each monster encounter before you pick it.

### Combat log & match statistics after each fight

Every finished fight is saved to the combat log of the current run (up to the last 50 fights), so you can see **what actually won or lost the fight**:

- **Latest fight** (overlay *match statistics* tab): win/loss banner, KPI tiles for total damage, burn, poison, heal/regen, shield (and how much was absorbed), crits, uses, haste and slow, a damage-mix bar, and the **impact per card & skill** ranked by contribution.
- **Full run**: winrate and PvP/PvE record, totals over all fights, peak and average DPS, the **top MVP cards** of the run and a list of recent fights.
- **Dashboard combat log**: the same run KPIs plus a damage-per-fight trend, and one expandable entry per fight with the HP/shield timeline, a full *You vs. opponent* stat table and both sides' cards. Filter by **PvP / PvE** or **wins / losses**, or expand all fights at once.

The **↗ Log** button in the overlay jumps straight to the full combat log on the dashboard.

---

## Screenshots

| In-game overlay | Choice advisor |
|---|---|
| <img src="docs/screenshots/overlay.png" alt="Overlay" width="300"> | ![Choice advisor](docs/screenshots/choice-advisor.png) |

**Board optimizer:** the recommended order, with items to pull from the stash marked *From stash*.

![Board optimizer](docs/screenshots/board-optimizer.png)

**Placement explanation:** why each item goes where it does, next to your stash.

![Placement explanation and stash](docs/screenshots/placement-explanation.png)

**Meta builds:** matched against what you own (green = you already have it).

![Meta builds](docs/screenshots/meta-builds.png)

**Live battle report and post-battle statistics** in the overlay: the running fight, the latest fight's breakdown, and the totals for the whole run.

| Live battle report | Latest fight | Full run |
|---|---|---|
| <img src="docs/screenshots/live-battle.png" alt="Live battle report" width="280"> | <img src="docs/screenshots/battle-stats.png" alt="Statistics of the latest fight" width="280"> | <img src="docs/screenshots/run-stats.png" alt="Statistics of the full run" width="280"> |

**Combat log on the dashboard:** run KPIs, damage per fight, MVP cards, and an expandable entry per fight with the HP/shield timeline and the stats of both sides.

![Combat log and match statistics](docs/screenshots/combat-log.png)

---

## Requirements

- **Windows 10 or 11** (uses Windows OCR, global hotkeys and Win32 window APIs)
- **Python 3.10+** on your `PATH` (for the first-time setup)
- **The Bazaar** installed and launched at least once, so that `GameData.db` exists in
  `%USERPROFILE%\AppData\LocalLow\Tempo Storm\The Bazaar\prod\cache\`

Python dependencies (installed automatically): FastAPI, uvicorn, PyWebView, Frida, Pillow, mss, rapidfuzz, httpx, BeautifulSoup and UnityPy. See [`requirements.txt`](requirements.txt).

---

## Installation

```powershell
git clone https://github.com/dayvidvp/bazaartool.git
cd bazaartool
```

Then double-click **`Bazaar Helper.exe`** (or `start.bat`). On the first run it creates a virtual environment in `.venv` and installs the requirements; this takes a minute. After that it starts straight away.

To install by hand instead:

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

---

## Usage

### 1. In-game overlay + backend (recommended)

Double-click **`Bazaar Helper.exe`** or `start.bat`, or run:

```powershell
.\.venv\Scripts\python.exe -m backend.overlay
```

- The overlay appears on top of the game. Drag it by its header, resize it from the bottom-right corner, collapse it with `▾`, and toggle on-screen game markers with `🎯`. Its position and size are remembered.
- The tabs show: **choices**, **current battle**, **10-slot board**, **meta builds** and **match statistics**.
- Click `↗` to open the full dashboard (`http://127.0.0.1:8765`) in your browser, e.g. on a second monitor.
- While the game is running, the overlay hides as soon as another window gets focus and returns when you switch back to the game.
- Click `✕` to close the overlay and the backend.

### 2. Browser / 2nd screen only

Double-click `start_web.bat` (or run `"Bazaar Helper.exe" --web`), or start the backend by hand:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765` (dashboard) or `http://127.0.0.1:8765/overlay` (overlay layout) in your browser.

### Typical flow during a run

1. Start Bazaar Helper, then start (or continue) a run in The Bazaar.
2. The header shows **Direct Memory active** once Direct Memory Capture is attached. Your hero, day and board fill in automatically.
3. When a shop, skill choice or encounter opens, the app shows the numbered step-by-step plan and the choice advisor ranks the options. Click **Bought ✓** after buying so the board updates straight away (memory capture also picks this up by itself).
4. Check the board section (or the on-screen board strip): if the optimizer finds a better order, it shows it with an explanation. Rearrange your board in the game to match.
5. **Load last run** replays `Player-prev.log`, handy for reviewing a finished run.

### Global hotkeys (Windows)

| Key | Action |
|---|---|
| `F8` | Scan the offered shop items on screen (OCR fallback / manual) |
| `F9` | Toggle Hover-Scan: briefly move your mouse over each offered item |
| `F10` | Clear the currently offered items |

The hotkeys are registered system-wide, so they also work while the game has focus.

---

## How it works

```mermaid
flowchart LR
    Game["TheBazaar.exe"] -- Frida / Mono hooks --> Worker["mono_capture_worker<br/>(subprocess)"]
    Game -- Player.log --> Log["LogWatcher"]
    Screen["Screen"] -- OCR + art fingerprints --> OCR["OCR scanner"]
    Worker -- NDJSON snapshots --> State["RunState"]
    Log --> State
    OCR --> State
    DB[("GameData.db<br/>(read-only)")] --> Opt
    Builds["bazaar-builds.net<br/>(cached 24h)"] --> Opt
    State --> Opt["Optimizer &<br/>recommenders"]
    Opt -- WebSocket /ws --> Overlay["Overlay<br/>(PyWebView)"]
    Opt -- WebSocket /ws --> Dash["Dashboard<br/>(browser)"]
```

- **Backend:** a FastAPI app (`backend/main.py`) on `127.0.0.1:8765`. All input sources update one `RunState`; changes are bundled and pushed to every connected client over the `/ws` WebSocket. User actions (manual offers, settings, apply board, …) go through REST endpoints under `/api/*`.
- **Direct Memory Capture:** `backend/mono_capture_worker.py` runs as a separate process, attaches Frida to `TheBazaar.exe` and injects `capture_mono_agent.js`, which hooks the game's Mono classes. It detaches cleanly on shutdown so the game is not affected. You can turn it off in the settings (⚙ → *Direct Memory & Scan Display*).
- **Game data:** items, skills, encounters, tags, cooldowns and positional rules are read **read-only** from the game's local `GameData.db`. Nothing is written to the game.
- **Optimizer & simulation:**
  - `backend/optimizer.py` handles board ordering, stash swaps, purchase plans, phase/economy weighting and item, skill, encounter and upgrade recommendations.
  - `backend/combat_sim.py` is the event-driven Monte Carlo combat simulator (cooldowns, statuses, sandstorm, Wilson CI and tooltip fallback).
  - `backend/sim_structured.py` translates the structured `Abilities`/`Auras` trees from `GameData.db` into `combat_sim` effects and reports any unsupported effects instead of silently ignoring them.
  - `backend/sim_eval.py` evaluates a board's weighted win chance against representative opponents for the current day using fixed seeds, caching and a configurable time budget.
  - `backend/sim_validation.py` collects real fight records into `data/combat_fights.json` and benchmarks simulator predictions against actual outcomes (Brier score, duration, ending HP).
  - `backend/shop_advice.py` provides simulation-backed reroll, sell and enchantment advice on top of `sim_eval`.
  - `backend/choice_value.py` converts event and path outcomes (gold, income, max HP, XP, item buffs, items) into a single currency of win-chance points.
  - `backend/plan.py` combines the purchase plan, shop advice, choice values and optimal board into one numbered step-by-step plan per screen.
  - `backend/marker_overlay.py` & `backend/best_choice.py` run the click-through on-screen marker layer and best-board strip over the game window.
- **Frontend:** plain HTML/CSS/JavaScript in `static/`, no build step.
- **Launcher:** `Bazaar Helper.exe` is a small native C# launcher (`launcher/BazaarHelper.cs`) that starts `pythonw -m backend.overlay` without a console window.

---

## Configuration

Settings changed in the UI (language, memory capture, auto-scan, capture screen, overlay position) are saved in `data/settings.json`.

Paths can be overridden with environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `BAZAAR_DIR` | `%USERPROFILE%\AppData\LocalLow\Tempo Storm\The Bazaar` | Game data folder |
| `BAZAAR_DB_PATH` | `<BAZAAR_DIR>\prod\cache\GameData.db` | Game database |
| `BAZAAR_PLAYER_LOG` | `<BAZAAR_DIR>\Player.log` | Live log file |
| `BAZAAR_PLAYER_PREV_LOG` | `<BAZAAR_DIR>\Player-prev.log` | Previous run's log |
| `BAZAAR_GAME_DIR` | auto-detected | Game install folder (for card art), if auto-detection fails |
| `BAZAAR_HELPER_HOST` | `127.0.0.1` | Backend host |
| `BAZAAR_HELPER_PORT` | `8765` | Backend port |

The `data/` folder holds runtime files only (settings, caches, extracted icons, the last screen capture) and is not part of the source; deleting it resets your settings and caches.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| **Memory capture never shows "Direct Memory active"** | Make sure the game is running. Some antivirus software blocks Frida; add an exception for the project folder. The app keeps working through `Player.log` and OCR in the meantime. |
| **No items or empty board** | Check that `GameData.db` exists (start the game once). Set `BAZAAR_DB_PATH` if your game data lives elsewhere. |
| **No card art** | The art is extracted from the game install on first start, which takes a moment. Set `BAZAAR_GAME_DIR` if your Steam library is in an unusual location. |
| **OCR finds nothing** | Choose the right screen under the capture-screen setting and make sure the game is not minimised. Hover-Scan (`F9`) is more reliable on small resolutions. |
| **Port 8765 already in use** | Another Bazaar Helper is probably running; the overlay reuses it. Otherwise set `BAZAAR_HELPER_PORT`. |
| **Meta builds don't load** | They need internet access the first time. After that the 24-hour cache in `data/meta_builds_cache.json` is used. Use **Meta Builds** in the header to refresh. |

---

## Development

```powershell
# Run the tests (unittest, needs a local game install for GameData.db)
.\.venv\Scripts\python.exe -m unittest discover -s tests

# Measure combat simulator coverage against GameData.db (--tooltip to compare, --why N for top gaps)
.\.venv\Scripts\python.exe scripts\sim_coverage.py

# Compare structured effect translation against the legacy tooltip parser (--tol 0.05, --limit N)
.\.venv\Scripts\python.exe scripts\sim_compare.py

# Collect real fights and calibrate the combat simulator against actual outcomes
.\.venv\Scripts\python.exe -m backend.sim_validation collect
.\.venv\Scripts\python.exe -m backend.sim_validation report

# Rebuild the native launcher (uses the built-in .NET Framework csc.exe)
launcher\build_launcher.bat
```

Project layout:

```text
backend/    FastAPI app, game-state sources, optimizer, combat simulator, Frida agent
static/     Dashboard (index.html, app.js) and overlay (overlay.html, overlay.js)
scripts/    Simulator coverage & comparison tools (sim_coverage.py, sim_compare.py)
launcher/   Native "Bazaar Helper.exe" launcher (C#)
tests/      unittest suite
docs/       Screenshots for this README
data/       Runtime files (not in git)
```

---

## Licenses / Third-Party Notices

Bazaar Helper is licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)**. You may use, modify and share it for personal and other noncommercial purposes; **commercial use is not permitted**. See [LICENSE](LICENSE) and [NOTICE](NOTICE) for the full terms.

If you modify or fork Bazaar Helper, you must:
- include the license and [NOTICE](NOTICE) with your distribution, and
- visibly credit the original repository, [dayvidvp/bazaartool](https://github.com/dayvidvp/bazaartool), in your README and — if your version has a UI — in its info/version screen.

The Direct Memory instrumentation (`capture_mono_agent.js`) and the related merge and overlay patterns are based on [hearn1/bazaar_coach](https://github.com/hearn1/bazaar_coach) (MIT License); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (unchanged).
