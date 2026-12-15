# Bazaar Helper

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)

*[English version](README.md)*

Lokale companion app voor **The Bazaar** met een always-on-top **in-game overlay** én een uitgebreid **2e-scherm dashboard**:

- **Direct Memory Capture (Frida/Mono):** Leest live het spelgeheugen uit voor je Hero, dag/uur, goud, HP, prestige, PvP-stand, vrije slots, exacte bord/stash-volgorde, skills, reroll-kosten en aangeboden shop-/skill-/eventkeuzes — zonder hotkeys of OCR.
- **Automatische Fallback (`Player.log` + OCR):** Als Direct Memory uitstaat of nog niet gekoppeld is, blijven `Player.log` en lokale Windows OCR (`F8` / `F9`) automatisch werken.
- **Lokale Speldata (`GameData.db`):** Laadt alle items, cooldowns, tags en exacte positie-regels rechtstreeks uit de lokale speldatabase (read-only).
- **Shop-Keuze Adviseur:** Berekent de beste keuze voor items, skills en shops/encounters (upgrades, synergie, meta-build fit).
- **10-Slot Plaatsings-Optimizer:** Berekent de optimale volgorde van items op je bord (rekening houdend met `Neighbor`, `LeftCard`, `RightCard`, `LeftMostCard`, etc.) en stash↔bord wissels.
- **Online Meta Builds:** Haalt 10-win meta builds op van `bazaar-builds.net` en cachet ze lokaal in `data/meta_builds_cache.json`.

## Starten

### 1. In-Game Overlay + Backend (aanbevolen)
Dubbelklik op `start.bat` of start handmatig:

```powershell
.\.venv\Scripts\python.exe -m backend.overlay
```

- De always-on-top overlay verschijnt direct over het spel en is versleepbaar, inklapbaar (`▾`) en aanpasbaar qua formaat.
- Zolang het spel draait, verbergt de overlay zich zodra een ander venster de focus krijgt; hij komt terug als je naar het spel terugkeert.
- Klik op `↗` in de overlay-header om op elk moment het volledige 2e-scherm dashboard (`http://127.0.0.1:8765`) te openen.

### 2. Alleen Browser / 2e Scherm
Dubbelklik op `start_web.bat` of start handmatig:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

Open daarna `http://127.0.0.1:8765` (of `http://127.0.0.1:8765/overlay`) in je browser.

## Sneltoetsen (Globaal in Windows)

- `F8` — Scan aangeboden shop-items op het scherm (fallback/handmatig)
- `F9` — Hover-Scan aan/uit (beweeg je muis kort over elk aangeboden item)
- `F10` — Wis de huidige aangeboden items

## Licenties / Derden

Bazaar Helper valt onder de **[PolyForm Noncommercial License 1.0.0](LICENSE)**. Je mag het gebruiken, aanpassen en delen voor persoonlijk en ander niet-commercieel gebruik; **commercieel gebruik is niet toegestaan**. Zie [LICENSE](LICENSE) en [NOTICE](NOTICE) voor de volledige voorwaarden.

Als je Bazaar Helper aanpast of forkt, moet je:
- de licentie en [NOTICE](NOTICE) meeleveren bij je verspreiding, en
- zichtbaar vermelden dat het gebaseerd is op de oorspronkelijke repo, [dayvidvp/bazaartool](https://github.com/dayvidvp/bazaartool), in je README en — als je versie een UI heeft — in het info-/versievenster.

Direct Memory instrumentation (`capture_mono_agent.js`) en bijbehorende merge-/overlay-patronen zijn gebaseerd op [hearn1/bazaar_coach](https://github.com/hearn1/bazaar_coach) (MIT License); zie [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (blijft ongewijzigd).
