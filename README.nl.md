# Bazaar Helper

[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)

*[English version](README.md)*

Een lokale Windows-companion-app voor **[The Bazaar](https://www.playthebazaar.com/)**. De app leest je live run (hero, goud, bord, stash, skills en het huidige aanbod) en vertelt je **wat je moet kiezen** en **hoe je je bord ordent**, via twee weergaven:

- een always-on-top **in-game overlay** boven het spelvenster, en
- een volledig **2e-scherm dashboard** in je browser.

Alles draait lokaal op je eigen pc. De enige netwerkoproep is het ophalen van publieke meta builds van `bazaar-builds.net`. De UI is beschikbaar in het **Nederlands** en **Engels**; je wisselt live van taal in de header.

![Dashboard met de keuze-adviseur en het aanbevolen bord](docs/screenshots/dashboard.png)

> **Let op:** Bazaar Helper is een onofficieel fanproject en is niet verbonden aan of goedgekeurd door Tempo Storm. Itemnamen en kaartafbeeldingen in de screenshots zijn eigendom van hun respectieve rechthebbenden. Het berekenen of simuleren van gevechtsuitkomsten kan ingaan tegen het mod-beleid van de uitgever — **gebruik op eigen risico**.

---

## Inhoud

- [Functies](#functies)
- [Screenshots](#screenshots)
- [Vereisten](#vereisten)
- [Installatie](#installatie)
- [Gebruik](#gebruik)
- [Hoe het werkt](#hoe-het-werkt)
- [Configuratie](#configuratie)
- [Problemen oplossen](#problemen-oplossen)
- [Ontwikkeling](#ontwikkeling)
- [Licenties / Derden](#licenties--derden)

---

## Functies

### Live spelstatus

Bazaar Helper leest de status van je run uit drie bronnen en gebruikt automatisch de beste die beschikbaar is:

| Prioriteit | Bron | Wat je krijgt |
|---|---|---|
| 1 | **Direct Memory Capture** (Frida / Mono) | Hero, dag/uur, goud, HP, prestige, PvP-stand, vrije slots, de exacte bord/stash-volgorde, skills, reroll-kosten en de aangeboden shop-, skill- en eventkeuzes. Geen hotkeys of OCR nodig. |
| 2 | **`Player.log`** | Het logbestand van het spel wordt live gevolgd. Wordt gebruikt als memory capture uitstaat of nog niet gekoppeld is. |
| 3 | **Scherm-OCR + kaartafbeelding-herkenning** | De ingebouwde Windows-OCR en een afbeeldingsvingerafdruk-index lezen het aanbod van het scherm (`F8` / `F9`). |

Je kunt op elk moment ook handmatig items, skills en aanbod toevoegen of verwijderen via de zoekvelden.

### Genummerd stappenplan

Voor elke winkel, event, padkeuze of pedestal bundelt Bazaar Helper alle adviezen in één **genummerd stappenplan** in volledige zinnen, zichtbaar in zowel de overlay als het dashboard (met het verwachte verschil in winstkans waar beschikbaar). In plaats van losse panelen te combineren, zie je direct de exacte volgorde — wat te verkopen, wat te kopen, of rerollen loont, welk item je moet enchanten, welke eventoptie het sterkst is en hoe je je bord ordent.

### Markeringen en beste bord op het spelscherm

Een lichte, doorklikbare laag tekent adviezen rechtstreeks over het spelvenster (aan/uit met `🎯` in de overlay; pakt nooit de focus en verbergt zich zodra het spel niet actief is):

- **Keuzemarkeringen:** een kader om het beste item in de winkel en om het beste upgrade-doelwit op je bord, met bovenaan een compacte balk voor de beste skill, tegenstander of keuze.
- **Strook met het beste bord:** een strook direct onder je bord op hetzelfde slotraster als je vrijgespeelde slots (4 / 6 / 8 / 10 slots) toont waar elk item hoort (*blijft*, *van plek N* of *uit de stash*), en items die van het bord moeten krijgen een kader **NAAR STASH**. De strook verdwijnt tijdens gevechten en zodra je bord al klopt.

### Gevechtssimulator & winstkans van je bord

Bazaar Helper bevat een event-gedreven **Monte Carlo-gevechtssimulator** op basis van de gestructureerde `Abilities`- en `Auras`-bomen uit `GameData.db` (met de tooltip-parser alleen als terugval):

- **Hoge effectdekking:** simuleert ~92% van de combat-items, ~93% van de skills en ~76% van de monsters — inclusief cooldowns, burn, poison, shield, heal/regen, haste/slow/freeze, crit, multicast, ammo, lifesteal, zelfvernietigende items (bommen), Rage/Enraged, Flying, Heat/Chilled en sandstorm.
- **Eerlijke waarschuwingen:** niets wordt stilzwijgend genegeerd. Zodra een of meer effecten niet worden gesimuleerd, waarschuwt de UI dat de winstkans een ondergrens is of dat de simulatiedekking laag is.
- **Winstkans tegen de tegenstanders van de dag:** berekent de gewogen winstkans van je bord (met Wilson-betrouwbaarheidsinterval en spreiding) tegen representatieve tegenstanders van de huidige dag met vaste seeds en caching.
- **Kalibratie tegen echte gevechten:** echte gevechten uit je runs kunnen worden verzameld in `data/combat_fights.json` en vergeleken met de voorspellingen van de simulator (Brier-score, kalibratiebuckets, gevechtsduur, eind-HP en items/skills met de grootste afwijking).

### Keuze-adviseur, aankoopplan & winkeladvies

Voor elke winkel, skillkeuze of encounter krijgt elke optie een score van 0 tot 100, een oordeel (*Beste keuze*, *Situationeel*, …), de gesimuleerde **winstkans & delta** (met lage-dekking-hint waar nodig) en de redenen erachter:

- **Shopkeuzes en aankoopplan op gesimuleerde winstkans:** winkelaanbod wordt gerangschikt op gesimuleerde winstkanswinst (met heuristiek als terugval bij lage dekking of tijdsbudget), en het **aankoopplan** kiest de beste combinatie binnen je goudbudget.
- **Fase- en economie-bewust advies:** weegt tempo en inkomsten zwaarder vroeg in de run en scaling/eindbuild later, geeft inkomsten-items economische waarde binnen je goudbudget, schaalt meta-buildbonussen omlaag bij een afwijkend bord of onhaalbare build, en waarschuwt na dag 6 als je snelste item pas na 5 s vuurt.
- **Advies over rerollen, verkopen en enchantments:** schat in of rerollen de kosten waard is gegeven je resterende goud, rangschikt welke items je kunt verkopen (bijdrage aan het bord, goud nodig voor aankopen, bonussen bij verkoop) en toont welk bord- of stash-item het meest wint bij een enchantment.
- **Event- en padkeuzes in één munt:** rekent ongelijksoortige uitkomsten (goud, inkomen, max HP, XP, item-buffs en willekeurige of specifieke items) om naar **winstkanspunten** (procentpunten gesimuleerde winstkans) zodat opties direct vergelijkbaar zijn, met expliciete aannames.

Klik op **Voorbeeld op bord** om te zien hoe je bord eruitziet na aankoop van een item.

### 10-slot bord-optimizer

De optimizer vindt de beste volgorde voor je bord door de **positieregels** uit de speldata (`Neighbor`, `LeftCard`, `RightCard`, `LeftMostCard`, …) en haste/slow/charge/crit-interacties te combineren met **herordening op gesimuleerde winstkans** van de topkandidaten. Hij bekijkt ook je stash en stelt **stash ↔ bord wissels** voor. Elke suggestie heeft een duidelijke uitleg ("Zet Meat links van Unibou (Multicast-buff)") en het verwachte verschil in winstkans.

### Online meta builds

10-win builds worden opgehaald van [bazaar-builds.net](https://bazaar-builds.net/) en 24 uur lokaal gecachet. Builds voor jouw hero worden gesorteerd op hoeveel sleutelitems je al bezit.

### Live gevechtsverslag

Zodra een gevecht begint, springt de overlay naar de tab **huidig gevecht** (met rode badge) en toont een live verslag rechtstreeks uit de gevechtssimulatie van het spel via Direct Memory Capture:

- **jij vs. tegenstander** (monster of PvP-hero) met dag, uur, type gevecht en duur;
- **head-to-head balken** voor totale schade (met DPS), direct / burn / poison, heal + regen & shield, en crits & tempo (haste / slow);
- een **HP- & shield-tijdlijn** van beide kanten, met markering wanneer de sandstorm begint;
- de **kaarten en skills van de tegenstander** met hun aandeel, schade/heal per kaart en aantal keer gebruikt, gevolgd door je eigen bord en skills.

Tijdens PvE-keuzes toont de keuze-adviseur bovendien vooraf een gesimuleerde **winstkans** voor elke monster-encounter.

### Gevechtslogboek & wedstrijdstatistieken na elk gevecht

Elk afgelopen gevecht wordt opgeslagen in het gevechtslogboek van de huidige run (tot de laatste 50 gevechten), zodat je ziet **wat het gevecht echt won of verloor**:

- **Laatste gevecht** (overlay-tab *statistieken*): winst/verlies-banner, KPI-tegels voor totale schade, burn, poison, heal/regen, shield (en hoeveel geabsorbeerd is), crits, aantal keer gebruikt, haste en slow, een schademix-balk en de **impact per kaart & skill** op bijdrage.
- **Hele run:** winrate en PvP/PvE-stand, totalen over alle gevechten, piek- en gemiddelde DPS, de **top MVP-kaarten** van de run en een lijst van recente gevechten.
- **Dashboard-gevechtslogboek:** dezelfde run-KPI's plus een schade-per-gevecht-trend, en per gevecht een uitklapbare kaart met HP/shield-tijdlijn, een volledige *Jij vs. tegenstander*-tabel en de kaarten van beide kanten. Filter op **PvP / PvE** of **gewonnen / verloren**, of klap alle gevechten tegelijk uit.

De knop **↗ Log** in de overlay opent direct het volledige gevechtslogboek op het dashboard.

---

## Screenshots

| In-game overlay | Keuze-adviseur |
|---|---|
| <img src="docs/screenshots/overlay.png" alt="Overlay" width="300"> | ![Keuze-adviseur](docs/screenshots/choice-advisor.png) |

**Bord-optimizer:** de aanbevolen volgorde, met items uit de stash gemarkeerd als *Uit stash*.

![Bord-optimizer](docs/screenshots/board-optimizer.png)

**Plaatsingsuitleg:** waarom elk item op zijn plek hoort, naast je stash.

![Plaatsingsuitleg en stash](docs/screenshots/placement-explanation.png)

**Meta builds:** vergeleken met wat je al hebt (groen = al in bezit).

![Meta builds](docs/screenshots/meta-builds.png)

**Live gevechtsverslag en statistieken achteraf** in de overlay: het lopende gevecht, de uitsplitsing van het laatste gevecht en de totalen voor de hele run.

| Live gevechtsverslag | Laatste gevecht | Hele run |
|---|---|---|
| <img src="docs/screenshots/live-battle.png" alt="Live gevechtsverslag" width="280"> | <img src="docs/screenshots/battle-stats.png" alt="Statistieken van het laatste gevecht" width="280"> | <img src="docs/screenshots/run-stats.png" alt="Statistieken van de hele run" width="280"> |

**Gevechtslogboek op het dashboard:** run-KPI's, schade per gevecht, MVP-kaarten en een uitklapbare kaart per gevecht met HP/shield-tijdlijn en statistieken van beide kanten.

![Gevechtslogboek en wedstrijdstatistieken](docs/screenshots/combat-log.png)

---

## Vereisten

- **Windows 10 of 11** (gebruikt Windows OCR, globale sneltoetsen en Win32-venster-API's)
- **Python 3.10+** in je `PATH` (voor de eerste installatie)
- **The Bazaar** geïnstalleerd en minstens één keer gestart, zodat `GameData.db` bestaat in
  `%USERPROFILE%\AppData\LocalLow\Tempo Storm\The Bazaar\prod\cache\`

Python-afhankelijkheden (automatisch geïnstalleerd): FastAPI, uvicorn, PyWebView, Frida, Pillow, mss, rapidfuzz, httpx, BeautifulSoup en UnityPy. Zie [`requirements.txt`](requirements.txt).

---

## Installatie

```powershell
git clone https://github.com/dayvidvp/bazaartool.git
cd bazaartool
```

Dubbelklik daarna op **`Bazaar Helper.exe`** (of `start.bat`). Bij de eerste keer wordt een virtuele omgeving aangemaakt in `.venv` en worden de pakketten geïnstalleerd; dat duurt ongeveer een minuut. Daarna start de app direct.

Handmatig installeren kan ook:

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

---

## Gebruik

### 1. In-game overlay + backend (aanbevolen)

Dubbelklik op **`Bazaar Helper.exe`** of `start.bat`, of start via de terminal:

```powershell
.\.venv\Scripts\python.exe -m backend.overlay
```

- De overlay verschijnt boven het spel. Versleep hem aan de header, pas het formaat aan rechtsonder, klap hem in met `▾` en zet de markeringen op het spelscherm aan/uit met `🎯`. Positie en formaat worden onthouden.
- De tabs tonen: **keuzes**, **huidig gevecht**, **10-slot bord**, **meta builds** en **statistieken**.
- Klik op `↗` om het volledige dashboard (`http://127.0.0.1:8765`) in je browser te openen, bijv. op een tweede scherm.
- Zolang het spel draait, verbergt de overlay zich zodra een ander venster de focus krijgt en komt hij terug wanneer je terugschakelt naar het spel.
- Klik op `✕` om zowel de overlay als de backend af te sluiten.

### 2. Alleen browser / 2e scherm

Dubbelklik op `start_web.bat` (of start `"Bazaar Helper.exe" --web`), of start de backend handmatig:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

Open daarna `http://127.0.0.1:8765` (dashboard) of `http://127.0.0.1:8765/overlay` (overlay-indeling) in je browser.

### Typisch verloop tijdens een run

1. Start Bazaar Helper en start (of hervat) daarna een run in The Bazaar.
2. De header toont **Direct Memory actief** zodra Direct Memory Capture gekoppeld is. Hero, dag en bord worden automatisch ingevuld.
3. Zodra een winkel, skillkeuze of encounter opent, toont de app het genummerde stappenplan en rangschikt de keuze-adviseur de opties. Klik op **Gekocht ✓** na aankoop om het bord direct bij te werken (memory capture pikt dit ook zelf op).
4. Bekijk het bordgedeelte (of de strook op het spelscherm): als de optimizer een betere volgorde vindt, toont hij die met uitleg. Pas je bord in het spel aan.
5. **Vorige run laden** speelt `Player-prev.log` opnieuw af, handig om een afgelopen run terug te kijken.

### Globale sneltoetsen (Windows)

| Toets | Actie |
|---|---|
| `F8` | Scan de aangeboden shop-items op het scherm (OCR-terugval / handmatig) |
| `F9` | Hover-Scan aan/uit: beweeg je muis kort over elk aangeboden item |
| `F10` | Wis de huidige aangeboden items |

De sneltoetsen zijn systeembreed geregistreerd, dus ze werken ook terwijl het spel focus heeft.

---

## Hoe het werkt

```mermaid
flowchart LR
    Game["TheBazaar.exe"] -- Frida / Mono hooks --> Worker["mono_capture_worker<br/>(subproces)"]
    Game -- Player.log --> Log["LogWatcher"]
    Screen["Scherm"] -- OCR + kaart-fingerprints --> OCR["OCR-scanner"]
    Worker -- NDJSON-snapshots --> State["RunState"]
    Log --> State
    OCR --> State
    DB[("GameData.db<br/>(alleen-lezen)")] --> Opt
    Builds["bazaar-builds.net<br/>(24u gecachet)"] --> Opt
    State --> Opt["Optimizer &<br/>adviseurs"]
    Opt -- WebSocket /ws --> Overlay["Overlay<br/>(PyWebView)"]
    Opt -- WebSocket /ws --> Dash["Dashboard<br/>(browser)"]
```

- **Backend:** een FastAPI-app (`backend/main.py`) op `127.0.0.1:8765`. Alle invoerbronnen werken één `RunState` bij; wijzigingen worden gebundeld en via de `/ws`-WebSocket naar alle verbonden clients gestuurd. Gebruikersacties (handmatig aanbod, instellingen, bord toepassen, …) lopen via REST-endpoints onder `/api/*`.
- **Direct Memory Capture:** `backend/mono_capture_worker.py` draait als apart proces, koppelt Frida aan `TheBazaar.exe` en injecteert `capture_mono_agent.js`, dat de Mono-klassen van het spel hookt. Bij afsluiten ontkoppelt het netjes zodat het spel er geen last van heeft. Uit te zetten via de instellingen (⚙ → *Direct Memory & Scan-weergave*).
- **Speldata:** items, skills, encounters, tags, cooldowns en positieregels worden **alleen-lezen** uit het lokale `GameData.db` geladen. Er wordt niets naar het spel geschreven.
- **Optimizer & simulatie:**
  - `backend/optimizer.py` verzorgt bordvolgorde, stash-wissels, aankoopplannen, fase-/economie-weging en item-, skill-, encounter- en upgrade-adviezen.
  - `backend/combat_sim.py` is de event-gedreven Monte Carlo-gevechtssimulator (cooldowns, statussen, sandstorm, Wilson-interval en tooltip-terugval).
  - `backend/sim_structured.py` vertaalt de gestructureerde `Abilities`/`Auras`-bomen uit `GameData.db` generiek naar `combat_sim`-effecten en meldt niet-ondersteunde effecten in plaats van ze stilzwijgend te negeren.
  - `backend/sim_eval.py` evalueert de gewogen winstkans van een bord tegen representatieve tegenstanders van de huidige dag met vaste seeds, caching en een instelbaar tijdsbudget.
  - `backend/sim_validation.py` verzamelt echte gevechten in `data/combat_fights.json` en toetst voorspellingen van de simulator aan echte uitkomsten (Brier-score, duur, eind-HP).
  - `backend/shop_advice.py` levert op simulatie gebaseerd reroll-, verkoop- en enchantmentadvies bovenop `sim_eval`.
  - `backend/choice_value.py` rekent event- en paduitkomsten (goud, inkomen, max HP, XP, item-buffs, items) om naar één munt: winstkanspunten.
  - `backend/plan.py` combineert aankoopplan, winkeladvies, keuze-waardering en beste bord tot één genummerd stappenplan per scherm.
  - `backend/marker_overlay.py` & `backend/best_choice.py` draaien de doorklikbare markeringen en de strook met het beste bord over het spelvenster.
- **Frontend:** gewone HTML/CSS/JavaScript in `static/`, zonder bouwstap.
- **Launcher:** `Bazaar Helper.exe` is een kleine native C#-launcher (`launcher/BazaarHelper.cs`) die `pythonw -m backend.overlay` zonder consolevenster start.

---

## Configuratie

Instellingen die je in de UI wijzigt (taal, memory capture, auto-scan, opnamescherm, overlay-positie) worden opgeslagen in `data/settings.json`.

Paden kunnen worden overschreven met omgevingsvariabelen:

| Variabele | Standaard | Doel |
|---|---|---|
| `BAZAAR_DIR` | `%USERPROFILE%\AppData\LocalLow\Tempo Storm\The Bazaar` | Map met speldata |
| `BAZAAR_DB_PATH` | `<BAZAAR_DIR>\prod\cache\GameData.db` | Speldatabase |
| `BAZAAR_PLAYER_LOG` | `<BAZAAR_DIR>\Player.log` | Live logbestand |
| `BAZAAR_PLAYER_PREV_LOG` | `<BAZAAR_DIR>\Player-prev.log` | Logbestand van de vorige run |
| `BAZAAR_GAME_DIR` | automatisch gedetecteerd | Installatiemap van het spel (voor kaartafbeeldingen), als automatische detectie faalt |
| `BAZAAR_HELPER_HOST` | `127.0.0.1` | Backend-host |
| `BAZAAR_HELPER_PORT` | `8765` | Backend-poort |

De map `data/` bevat alleen runtime-bestanden (instellingen, caches, geëxtraheerde iconen, laatste schermopname) en maakt geen deel uit van de broncode; verwijderen zet instellingen en caches terug.

---

## Problemen oplossen

| Probleem | Oplossing |
|---|---|
| **Memory capture toont nooit "Direct Memory actief"** | Zorg dat het spel draait. Sommige antivirussoftware blokkeert Frida; voeg een uitzondering toe voor de projectmap. De app werkt ondertussen verder via `Player.log` en OCR. |
| **Geen items of leeg bord** | Controleer of `GameData.db` bestaat (start het spel een keer). Stel `BAZAAR_DB_PATH` in als je speldata elders staat. |
| **Geen kaartafbeeldingen** | De afbeeldingen worden bij de eerste start uit de spelinstallatie gehaald; dat duurt even. Stel `BAZAAR_GAME_DIR` in als je Steam-bibliotheek op een ongebruikelijke plek staat. |
| **OCR vindt niets** | Kies het juiste scherm bij de instelling voor opnamescherm en zorg dat het spel niet geminimaliseerd is. Hover-Scan (`F9`) werkt betrouwbaarder op kleinere resoluties. |
| **Poort 8765 al in gebruik** | Waarschijnlijk draait Bazaar Helper al; de overlay hergebruikt die. Stel anders `BAZAAR_HELPER_PORT` in. |
| **Meta builds laden niet** | Voor de eerste keer is internettoegang nodig. Daarna wordt de 24-uurscache in `data/meta_builds_cache.json` gebruikt. Gebruik **Meta Builds** in de header om te vernieuwen. |

---

## Ontwikkeling

```powershell
# Draai de tests (unittest, vereist een lokale spelinstallatie voor GameData.db)
.\.venv\Scripts\python.exe -m unittest discover -s tests

# Meet de dekking van de gevechtssimulator op GameData.db (--tooltip ter vergelijking, --why N voor top-redenen)
.\.venv\Scripts\python.exe scripts\sim_coverage.py

# Vergelijk de gestructureerde vertaling met de oude tooltip-parser (--tol 0.05, --limit N)
.\.venv\Scripts\python.exe scripts\sim_compare.py

# Verzamel echte gevechten en kalibreer de gevechtssimulator tegen echte uitkomsten
.\.venv\Scripts\python.exe -m backend.sim_validation collect
.\.venv\Scripts\python.exe -m backend.sim_validation report

# Bouw de native launcher opnieuw (gebruikt ingebouwde .NET Framework csc.exe)
launcher\build_launcher.bat
```

Projectstructuur:

```text
backend/    FastAPI-app, spelstatusbronnen, optimizer, gevechtssimulator, Frida-agent
static/     Dashboard (index.html, app.js) en overlay (overlay.html, overlay.js)
scripts/    Hulpscripts voor simulatordekking en -vergelijking (sim_coverage.py, sim_compare.py)
launcher/   Native "Bazaar Helper.exe"-launcher (C#)
tests/      unittest-testsuite
docs/       Screenshots voor deze README
data/       Runtime-bestanden (niet in git)
```

---

## Licenties / Derden

Bazaar Helper valt onder de **[PolyForm Noncommercial License 1.0.0](LICENSE)**. Je mag het gebruiken, aanpassen en delen voor persoonlijk en ander niet-commercieel gebruik; **commercieel gebruik is niet toegestaan**. Zie [LICENSE](LICENSE) en [NOTICE](NOTICE) voor de volledige voorwaarden.

Als je Bazaar Helper aanpast of forkt, moet je:
- de licentie en [NOTICE](NOTICE) meeleveren bij je verspreiding, en
- zichtbaar vermelden dat het gebaseerd is op de oorspronkelijke repo, [dayvidvp/bazaartool](https://github.com/dayvidvp/bazaartool), in je README en — als je versie een UI heeft — in het info-/versievenster.

Direct Memory instrumentation (`capture_mono_agent.js`) en bijbehorende merge-/overlay-patronen zijn gebaseerd op [hearn1/bazaar_coach](https://github.com/hearn1/bazaar_coach) (MIT License); zie [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) (blijft ongewijzigd).
