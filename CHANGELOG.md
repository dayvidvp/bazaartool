# Changelog

Alle noemenswaardige wijzigingen aan Bazaar Helper staan in dit bestand.
De opmaak volgt [Keep a Changelog](https://keepachangelog.com/nl/1.1.0/) en de
versies volgen [Semantic Versioning](https://semver.org/lang/nl/). De versie zelf
staat in `backend/version.py`; het buildnummer is de korte git-commit-hash.
De Engelse versie staat in `CHANGELOG.en.md`.

## [Unreleased]

## [0.11.1] - 2026-12-16

### Opgelost
- App gaf geen aanbevelingen meer zodra een monstergevecht werd aangeboden: de cachesleutel bevatte functie-adressen en veranderde bij elke aanroep, waardoor de herberekening eindeloos werd gecanceld. De sleutel is nu stabiel, `repr` van de gevechtsspecs bevat geen functie-adressen meer, en een vangnet laat de berekening afmaken na 5 opeenvolgende cancels (waarschuwing `recompute_livelock` in `logs/health.log`) (HOME-243).

### Gewijzigd
- Herberekening sneller: geen tweede referentiebord meer in de snelle fase, geen dubbele local-search-starts en hergebruik van de bord-synergieberekening tussen offers; `BAZAAR_SIM_TOPN` met ongeldige waarde of `<= 0` valt terug op de standaard (HOME-242).
- `logs/health.log` bevat nu per herberekening de tijd per onderdeel (`recompute_parts_ms`, snelle en volledige fase apart) en de aantallen board/stash/offers (`recompute_counts`) (HOME-242).

## [0.11.0] - 2026-12-16

### Toegevoegd
- Enchant-pedestals (zoals Murkwood Bayou) tonen nu een advies welk item de enchantment het best kan krijgen, ook in de encounter-lijst (HOME-238).
- In-game markeringen tonen nu een kader op de huidige plek van elk te verplaatsen item met label «NAAR PLEK n» en een stapnummer, en pijlen van de huidige plek of uit de stash naar de doelplek met hetzelfde stapnummer; de strook onder het bord toont dezelfde nummers (HOME-232).

### Gewijzigd
- Aanbevelingen verschijnen nu meteen in een snelle fase zonder winstkansen (aanduiding «berekenen…»); de gesimuleerde winstkansen, het aankoopplan en het stappenplan volgen in een tweede push. Het aantal gesimuleerde bordvolgordes is instelbaar via `BAZAAR_SIM_TOPN` (standaard 3) (HOME-241).
- Verouderde herberekening van aanbevelingen wordt afgebroken zodra de state verandert, zodat na een snel vervolg-event niet eerst het oude resultaat wordt afgemaakt (HOME-237).
- De markeringlaag over het spel wordt getekend met anti-aliasing, afgeronde kaders, doorschijnende vlakken en schaduw in de stijl van de app (HOME-232).
- De bordmarkeringen tonen alleen de echte verplaatsing: items die enkel opschuiven doordat er iets bijkomt of weggaat, schuiven vanzelf mee en krijgen geen kader, stapnummer of `van>naar`, maar «schuift mee» in de planstrook (HOME-239).

## [0.10.1] - 2026-12-16

### Gewijzigd
- De in-game markeringen (kaders en labels voor de beste keuze en het beste bord) zijn herstijld in de stijl van de app (HOME-227).
- De in-game markeringen hebben geen pijlen meer; het kader toont een compact label `van>naar` (`5>9`, `1>S`, `S>3`) en de markeringen verversen sneller na een verplaatsing (HOME-236).

### Opgelost
- Het beste bord en de markeringen staan nu op de juiste plek bij een bord met minder dan 10 slots, en items die blijven staan krijgen "blijft" (HOME-226).

## [0.10.0] - 2026-12-15

### Toegevoegd
- Encounter-aanbevelingen waarschuwen wanneer de slaagkans een ondergrens is omdat een of meer effecten niet in de simulatie zijn meegenomen (HOME-202).

### Gewijzigd
- Combat-simulatie: zelfvernietigende items (bommen), Spiked Buckler, Shoe Blade en Cooler worden nu meegerekend (HOME-199).
- Combat-simulatie: Refractor-scaling, Rage-opbouw en Enraged-effecten (zoals CDR en triggers) worden nu meegerekend (HOME-200).
- Combat-simulatie: Flying, Heat/Heated en extra Burn-interacties worden nu meegerekend (HOME-201).
- De overlay is slanker: compactere header, tabs en kaarten en minder randen (HOME-203).

### Opgelost
- De testsuite draait onafhankelijk van je persoonlijke instellingen en een actueel `Player-prev.log` (HOME-197).

## [0.9.0] - 2026-12-12

### Toegevoegd
- Het beste bord nu ook op het spel zelf: een strook onder je bord toont op hetzelfde raster waar elk item hoort (blijft, van welke plek, of uit de stash), en items die weg moeten krijgen een kader «NAAR STASH». De strook verdwijnt tijdens gevechten en zodra je bord klopt; aan/uit met 🎯 (HOME-196).

## [0.8.0] - 2026-12-12

### Toegevoegd
- Markeringen over het spel zelf: een kader om het beste item in de winkel en om het beste upgrade-doelwit op je bord, en bovenaan de beste skill, tegenstander of keuze. Klikken gaan door naar het spel; aan/uit met 🎯 in de overlay (HOME-195).

## [0.7.0] - 2026-12-07

### Toegevoegd
- De overlay verbergt zich wanneer The Bazaar niet het actieve venster is (bv. na Alt+Tab) en komt terug zodra je naar het spel terugkeert, zonder de focus van het spel af te nemen. Draait het spel niet, dan blijft de overlay zichtbaar (HOME-191).

## [0.6.0] - 2026-12-06

### Toegevoegd
- Versie- en buildnummer zichtbaar in dashboard en overlay, met een "Wat is er nieuw"-venster dat deze changelog toont (HOME-170).
- Endpoint `GET /api/version` met versie, build en changelog (NL/EN).

## [0.5.0] - 2026-12-06

### Toegevoegd
- Dashboard, overlay en README volledig tweetalig (NL/EN), inclusief Engelse README (HOME-164).
- Backendteksten tweetalig: optimizer-uitleg en -redenen, Direct Memory-status, keuze-context, event log, OCR-scaninfo en API-foutmeldingen (HOME-163).
- Nieuw veld `verdict_level` (best/strong/situational/skip) naast het vertaalde verdict (HOME-163).

### Gewijzigd
- De overlay springt automatisch naar de tab van het event: nieuwe keuze naar Keuzes, start gevecht naar Battle, einde gevecht naar Stats; een handmatige tabklik blijft staan tot de volgende overgang (HOME-168).

## [0.4.0] - 2026-12-06

### Toegevoegd
- Combatsimulatie-engine (`combat_sim.py`) met Monte Carlo-winkans, Wilson-betrouwbaarheidsinterval, cooldowns, burn, poison, shield, heal, haste/slow/freeze en meer (HOME-166).
- Monsterdata (HP, items, skills) wordt geladen uit `GameData.db` (HOME-165).
- i18n-fundament met taal-API en taalschakelaar NL/EN (HOME-162).

## [0.3.0] - 2026-12-06

### Toegevoegd
- Transform-advies voor Mandala: het minst waardevolle item wordt als doelwit aangeraden (meest links zetten), zichtbaar in dashboard en overlay (HOME-159).

## [0.2.0] - 2026-12-06

### Toegevoegd
- Native launcher "Bazaar Helper.exe" (C#) met buildscript en iconen.
- App-icoon en AppUserModelID voor de overlay, gedeeld met de launcher.

### Gewijzigd
- Direct Memory koppelt pas aan een net gestart spel zodra Mono geladen is.

### Opgelost
- De agent ontkoppelt zijn Mono-thread netjes bij afsluiten, zodat het spel niet crasht door een achtergebleven agent.
- Een hangende OCR-aanroep blokkeert de app niet meer (readline met time-out).

## [0.1.0] - 2026-12-06

### Toegevoegd
- Eerste versie: FastAPI-backend, always-on-top overlay en browserdashboard.
- Live spelstatus via Direct Memory (Frida), met `Player.log` en OCR als terugval.
- Keuze-advies voor items, skills en encounters, bord-optimizer en meta builds van bazaar-builds.net.
- Live gevechtsstatistieken.
