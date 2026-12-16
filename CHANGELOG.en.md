# Changelog

All notable changes to Bazaar Helper are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
versions follow [Semantic Versioning](https://semver.org/). The version itself
lives in `backend/version.py`; the build number is the short git commit hash.
The Dutch version is `CHANGELOG.md`.

## [Unreleased]

## [0.11.1] - 2026-12-16

### Fixed
- The app stopped giving recommendations as soon as a monster fight was offered: the cache key contained function addresses and changed on every call, so the recompute was cancelled endlessly. The key is now stable, the `repr` of combat specs no longer contains function addresses, and a safety net lets the computation finish after 5 consecutive cancels (`recompute_livelock` warning in `logs/health.log`) (HOME-243).

### Changed
- Faster recomputation: no second reference board in the fast phase, no duplicate local-search starts, and board synergy results are reused across offers; an invalid or `<= 0` `BAZAAR_SIM_TOPN` falls back to the default (HOME-242).
- `logs/health.log` now records per-part timings of each recompute (`recompute_parts_ms`, fast and full phase separately) and the board/stash/offer counts (`recompute_counts`) (HOME-242).

## [0.11.0] - 2026-12-16

### Added
- Enchant pedestals (such as Murkwood Bayou) now show advice on which item is best to give the enchantment to, also in the encounter list (HOME-238).
- In-game markers now show a frame at the current position of each item to move, with a "TO SLOT n" label and a step number, and arrows from the current position or from the stash to the target slot with the same step number; the strip below the board shows the same numbers (HOME-232).

### Changed
- Recommendations now appear immediately in a fast phase without win chances ("calculating…" indicator); simulated win chances, the purchase plan and the step plan follow in a second push. The number of simulated board orders is configurable via `BAZAAR_SIM_TOPN` (default 3) (HOME-241).
- The board markers show only real moves: items that merely shift because something is added or removed shift along automatically and get no frame, step number or `from>to`, but "shifts along" in the plan strip (HOME-239).

## [0.10.1] - 2026-12-16

### Changed
- The in-game markers (frames and labels for the best choice and best board) are restyled to match the app (HOME-227).
- The in-game markers no longer have arrows; the frame shows a compact `from>to` label (`5>9`, `1>S`, `S>3`) and markers refresh faster after a move (HOME-236).

### Fixed
- The best board and markers now sit in the right place on a board with fewer than 10 slots, and items that stay put show "stays" (HOME-226).

## [0.10.0] - 2026-12-15

### Added
- Encounter recommendations warn when the win chance is a lower bound because one or more effects are not included in the simulation (HOME-202).

### Changed
- Combat simulation: self-destroying items (bombs), Spiked Buckler, Shoe Blade and Cooler are now taken into account (HOME-199).
- Combat simulation: Refractor scaling, Rage build-up and Enraged effects (such as CDR and triggers) are now taken into account (HOME-200).
- Combat simulation: Flying, Heat/Heated and additional Burn interactions are now taken into account (HOME-201).
- The overlay is leaner: more compact header, tabs and cards, and fewer borders (HOME-203).

### Fixed
- The test suite runs independently of your personal settings and a current `Player-prev.log` (HOME-197).

## [0.9.0] - 2026-12-12

### Added
- The best board is now shown on the game itself: a strip below your board shows on the same grid where each item belongs (stays, from which slot, or from the stash), and items that should leave get a “TO STASH” frame. The strip is hidden during combat and once your board matches; toggle with 🎯 (HOME-196).

## [0.8.0] - 2026-12-12

### Added
- Markers on the game itself: a frame around the best shop item and the best upgrade target on your board, and the best skill, opponent or choice at the top. Clicks pass through to the game; toggle with 🎯 in the overlay (HOME-195).

## [0.7.0] - 2026-12-07

### Added
- The overlay hides when The Bazaar is not the active window (e.g. after Alt+Tab) and returns when you switch back to the game, without taking focus away from it. While the game is not running, the overlay stays visible (HOME-191).

## [0.6.0] - 2026-12-06

### Added
- Version and build number shown in the dashboard and overlay, with a "What's new" window showing this changelog (HOME-170).
- Endpoint `GET /api/version` returning version, build and changelog (NL/EN).

## [0.5.0] - 2026-12-06

### Added
- Dashboard, overlay and README fully bilingual (NL/EN), including an English README (HOME-164).
- Backend texts bilingual: optimizer explanations and reasons, Direct Memory status, choice context, event log, OCR scan info and API error messages (HOME-163).
- New field `verdict_level` (best/strong/situational/skip) next to the translated verdict (HOME-163).

### Changed
- The overlay automatically switches to the tab of the event: new choice to Choices, combat start to Battle, combat end to Stats; a manual tab click sticks until the next transition (HOME-168).

## [0.4.0] - 2026-12-06

### Added
- Combat simulation engine (`combat_sim.py`) with Monte Carlo win rate, Wilson confidence interval, cooldowns, burn, poison, shield, heal, haste/slow/freeze and more (HOME-166).
- Monster data (HP, items, skills) is loaded from `GameData.db` (HOME-165).
- i18n foundation with language API and NL/EN language switcher (HOME-162).

## [0.3.0] - 2026-12-06

### Added
- Transform advice for Mandala: the least valuable item is recommended as target (place it leftmost), shown in dashboard and overlay (HOME-159).

## [0.2.0] - 2026-12-06

### Added
- Native launcher "Bazaar Helper.exe" (C#) with build script and icons.
- App icon and AppUserModelID for the overlay, shared with the launcher.

### Changed
- Direct Memory only attaches to a freshly started game once Mono is loaded.

### Fixed
- The agent cleanly detaches its Mono thread on shutdown, so the game no longer crashes from a leftover agent.
- A hanging OCR call no longer blocks the app (readline with timeout).

## [0.1.0] - 2026-12-06

### Added
- First release: FastAPI backend, always-on-top overlay and browser dashboard.
- Live game state via Direct Memory (Frida), with `Player.log` and OCR as fallback.
- Choice advice for items, skills and encounters, board optimizer and meta builds from bazaar-builds.net.
- Live combat statistics.
