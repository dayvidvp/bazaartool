(() => {
  const STORAGE_KEY = "bazaar_helper_language";
  const SUPPORTED = ["nl", "en"];
  const DEFAULT_LANG = "nl";

  const nl = {
    "lang.label": "Taal",
    "lang.nl": "Nederlands",
    "lang.en": "Engels",
    "lang.switch_title": "Wissel taal (NL / EN)",
    "lang.switcher_aria": "Taal / Language",
    "status.ready": "Klaar",

    // Common
    "common.app_name": "Bazaar Helper",
    "common.close": "Sluiten",
    "common.remove": "Verwijder",
    "common.empty": "Leeg",
    "common.hero": "Hero",
    "common.no_hero": "Geen hero",
    "common.day": "Dag {day}",
    "common.hour_short": "u{hour}",
    "common.slots_count": "{used}/{max} slots",
    "common.slot_singular": "1 slot",
    "common.slot_plural": "{count} slots",
    "common.item": "Item",
    "common.skill": "Skill",
    "common.shop": "Shop",
    "common.on_board": "Op bord",
    "common.in_stash": "In stash",
    "common.passive": "Passief",
    "common.new": "Nieuw",
    "common.you": "Jij",
    "common.opponent": "Tegenstander",
    "common.win": "Winst",
    "common.loss": "Verlies",
    "common.win_upper": "WINST",
    "common.loss_upper": "VERLIES",
    "common.live": "LIVE",
    "common.used_x": "{count}x gebruikt",
    "common.loading": "Laden...",
    "common.enchant": "Enchant",
    "common.no_enchant": "Geen enchant",
    "common.unknown_skill": "Onbekende skill",
    "common.build": "Build",
    "common.never": "nooit",

    // Versie & Wat is er nieuw
    "whatsnew.title": "Wat is er nieuw",
    "whatsnew.open_title": "Toon wat er nieuw is",
    "whatsnew.version_line": "Versie {version} · build {build}",
    "whatsnew.build_unknown": "onbekend",
    "whatsnew.current": "huidig",
    "whatsnew.empty": "Geen changelog gevonden.",

    // Encounter kinds
    "kind.skill_shop": "Skill-shop",
    "kind.shop": "Winkel",
    "kind.pedestal": "Pedestal",
    "kind.combat": "Gevecht",
    "enc.win_chance": "Slaagkans ~{pct}%",
    "enc.win_chance_title": "Gesimuleerde slaagkans: {pct}% (95%-interval {lo}–{hi}%, {runs} runs)",
    "sim.pending": "⏳ berekenen…",
    "sim.pending_title": "Winstkansen worden nog berekend; de opties zijn al bruikbaar",
    "sim.win_chance": "{pct}% winstkans",
    "sim.win_chance_total": "{pct}% totaal",
    "sim.win_chance_title": "Gesimuleerde winstkans van dit bord: {pct}%",
    "sim.win_delta": "{delta}% winstkans",
    "sim.win_delta_vs_cur": "{delta}% t.o.v. huidig",
    "sim.win_delta_title": "Verschil in gesimuleerde winstkans t.o.v. je huidige bord: {delta}%",
    "sim.low_coverage": "~{pct}% sim",
    "sim.low_coverage_title": "Simulatiedekking laag ({pct}%): deel van de effecten valt terug op heuristiek",
    "plan.title": "Stappenplan",
    "plan.screen.shop": "Winkel",
    "plan.screen.event": "Event",
    "plan.screen.path": "Padkeuze",
    "plan.screen.pedestal": "Pedestal",
    "plan.more_one": "+1 stap",
    "plan.more_many": "+{count} stappen",
    "plan.less": "Minder",
    "plan.pos.shop": "Winkel #{slot}",
    "plan.pos.board": "Bord #{slot}",
    "plan.pos.plan": "→ Vak {slot}",
    "plan.marker_active_title": "Gekoppeld aan in-game markering",
    "plan.link_step_title": "Klik om dit item of vak te markeren",
    "plan.delta_title": "Verschil in gesimuleerde winstkans: {delta}%",
    "kind.event_choice": "Event-keuze",
    "kind.event": "Event",

    // Dashboard header & controls
    "dash.page_title": "Bazaar Helper — Live Adviseur & Bord Optimizer",
    "dash.subtitle": "Live keuze-adviseur, bord-optimizer & meta builds",
    "dash.hero_select_aria": "Kies actieve hero",
    "dash.hero_auto": "Auto / Alle",
    "dash.mono_pill_title": "Status van Direct Memory Capture (Frida/Mono)",
    "dash.mono_starting": "Memory starten...",
    "dash.mono_active": "Direct Memory actief",
    "dash.mono_warn": "Memory waarschuwing",
    "dash.mono_stopped": "Capture gestopt",
    "dash.mono_waiting": "Wacht op The Bazaar...",
    "dash.log_pill_title": "Status van Player.log",
    "dash.log_waiting": "Wachten op log...",
    "dash.log_prev_run": "Laatste run (Player-prev.log)",
    "dash.log_live": "Live log ({time})",
    "dash.log_active_word": "actief",
    "dash.log_inactive": "Spel niet actief / handmatig",
    "dash.day_phase": "Dag {day}{hour} · Lv {level} ({slots} slots) · {phase}",
    "dash.day_phase_init": "Dag 1 · Idle",
    "dash.stash_open_pill": "🎒 Stash open",
    "dash.choice_dealt": " ({count} opties)",
    "dash.btn_scan": "📷 Scan (F8)",
    "dash.btn_scan_title": "Scan aangeboden items, skills of shops op het scherm (F8)",
    "dash.btn_auto_scan_on": "⚡ Auto-scan: AAN",
    "dash.btn_auto_scan_off": "⚡ Auto-scan: UIT",
    "dash.btn_auto_scan_title": "Scan automatisch zodra een winkel-, skill- of shopkeuze opent",
    "dash.btn_hover_scan": "🖱️ Hover-Scan (F9)",
    "dash.btn_hover_scan_active": "🖱️ Hover-Scan ACTIEF (F9)",
    "dash.btn_hover_scan_title": "Beweeg je muis over items, skills of shops om ze toe te voegen (F9)",
    "dash.btn_load_prev": "📂 Laad laatste run",
    "dash.btn_load_prev_title": "Laad je laatste opgeslagen run uit Player-prev.log",
    "dash.btn_refresh_builds": "🔄 Meta Builds",
    "dash.btn_refresh_builds_title": "Haal nieuwste 10-win builds op van bazaar-builds.net",
    "dash.btn_settings_title": "Instellingen & OCR debug",
    "dash.btn_settings_aria": "Instellingen en OCR debug",

    // Dashboard section 1: Offers
    "dash.offers_heading": "1. Keuze-Advies (Items, Skills & Shops)",
    "dash.offers_hint_html":
      "Detecteert automatisch of via <kbd>F8</kbd> / <kbd>F9</kbd> aangeboden <strong>items</strong>, <strong>skills</strong> en <strong>shops</strong>, of zoek rechts handmatig.",
    "dash.offer_search_placeholder": "+ Zoek item, skill of shop...",
    "dash.offer_search_aria": "Zoek aangeboden item, skill of shop",
    "dash.btn_clear_offers": "Wis (F10)",
    "dash.btn_clear_offers_title": "Wis alle aangeboden keuzes (F10)",
    "dash.offers_empty_html":
      "Nog geen actieve keuzes. Open een shop, skill-keuze of encounter — of druk op <kbd>F8</kbd> / <kbd>F9</kbd>.",
    "dash.stash_open_heading": "1. Stash / Rugzak Open ({count} items)",
    "dash.stash_open_hint":
      "Je bekijkt nu je Stash — geen shop-aanbiedingen. Sluit je stash in het spel om weer winkel-voorstellen te zien.",
    "dash.stash_active_bar_html": "🎒 <strong>Stash actief:</strong> {count} item(s) in je stash",
    "dash.btn_sync_stash": "🔄 Sync Stash",
    "dash.btn_back_to_shop": "← Terug naar Shop-advies",
    "dash.stash_open_empty_html":
      "Nog geen stash-items bekend. Klik op <strong>🔄 Sync Stash</strong> om de open stash te scannen of voeg handmatig items toe.",
    "dash.stash_rec_badge": "✨ Aanbevolen voor bord",
    "dash.enchant_for_aria": "Enchantment voor {title}",
    "dash.btn_move_to_board": "↑ Zet op bord",
    "dash.upgrade_default_label": "Upgrade een item",
    "dash.section_transform": "🔀 Transform-Advies",
    "dash.section_enchant": "✨ Enchant-Advies",
    "dash.best_enchant_target": "✨ Beste enchant-doelwit: {title} ({enchantment})",
    "dash.section_upgrade": "⚒️ Upgrade-Advies",
    "dash.upgrade_leftmost_html":
      "↔️ <strong>Let op:</strong> zet het gekozen item eerst helemaal links op je bord vóór je de {action} activeert.",
    "dash.upgrade_none": "Geen geschikt item in je bezit voor deze {action}.",
    "dash.btn_upgrade_to": "⬆️ Upgrade naar {tier}",
    "dash.section_event_choices": "🎭 Event-keuzes ({count})",
    "dash.section_shops_encounters": "🏬 Shops & Encounters ({count})",
    "dash.best_transform_target": "🔀 Beste transform-doelwit: {title} ({tier})",
    "dash.best_upgrade_target": "⚒️ Beste upgrade: {title} ({from} → {to})",
    "dash.section_offered_skills": "✨ Aangeboden Skills ({count})",
    "dash.board_score_delta": "+{delta} bordscore",
    "dash.btn_pick_skill": "+ Neem skill",
    "dash.section_offered_items": "🛍️ Aangeboden Items ({count})",
    "dash.btn_bought": "Gekocht ✓",
    "dash.btn_stop_preview": "Stop preview",
    "dash.btn_preview_board": "Bekijk op bord",

    // Dashboard section 2: Board
    "dash.board_heading_prefix": "2. Jouw Bord & Beste Plaatsing (",
    "dash.board_heading_suffix": " slots)",
    "dash.board_score_init": "Positie-synergie wordt automatisch berekend uit GameData.db.",
    "dash.board_score_summary":
      "Totale bordscore: {score} (Positie: {pos} · Synergie: {syn})",
    "dash.board_size_title": "Huidige bordgrootte (4 op Lv1, 6 op Lv2, 8 op Lv3, 10 op Lv4+)",
    "dash.board_size_label": "Veld",
    "dash.board_size_aria": "Bordgrootte in slots",
    "dash.board_size_auto": "Auto",
    "dash.board_size_auto_slots": "Auto ({slots} slots)",
    "dash.board_view_aria": "Bordweergave",
    "dash.view_optimized": "Aanbevolen plaatsing",
    "dash.view_current": "Huidige log-volgorde",
    "dash.owned_search_placeholder": "+ Eigen item toevoegen...",
    "dash.owned_search_aria": "Voeg eigen item toe",
    "dash.btn_best_placement": "✨ Beste plaatsing (Bord + Stash)",
    "dash.btn_best_placement_title":
      "Bereken de beste plaatsing met alle items op je bord én in je stash",
    "dash.btn_sync_board": "🔄 Sync Bord",
    "dash.btn_sync_board_title": "Scan je huidige 10-slots bord op het hoofdscherm",
    "dash.btn_reset_board": "Leegmaken",
    "dash.btn_reset_board_title": "Maak bord handmatig leeg",
    "dash.preview_prefix": "Voorvertoning: bord als je ",
    "dash.preview_suffix": " koopt",
    "dash.btn_exit_preview": "Terug naar huidig bord",
    "dash.btn_apply_opt": "✓ Overnemen naar huidig bord",
    "dash.close_notice_aria": "Melding sluiten",
    "dash.opt_banner_empty":
      "Voeg eerst items toe op je bord of in je stash om te optimaliseren.",
    "dash.opt_diff_gain": "+{delta} t.o.v. huidig bord",
    "dash.opt_diff_better": "betere volgorde / wissel",
    "dash.opt_diff_optimal": "je huidige bord is al optimaal",
    "dash.opt_banner_summary":
      "Beste plaatsing uit {board} bord + {stash} stash items: score {score} ({diff}){swap}",
    "dash.board_slots_aria": "10-slots bord",
    "dash.board_slot_effects_aria": "Enchantments per bordvak",
    "dash.from_stash_badge": "↑ Uit stash",
    "dash.remove_item_title": "Verwijder item",
    "dash.tier_aria": "Tier",
    "dash.to_stash_title": "Naar stash",
    "dash.to_stash_btn": "↓ Stash",
    "dash.to_board_btn": "↑ Bord",
    "dash.to_board_title": "Zet op bord",
    "dash.slot_n": "Slot {n}",
    "dash.slot_locked_title": "Slot {n} is nog vergrendeld",
    "dash.slot_cell_none": "Vak {n}: —",
    "dash.slot_cell_locked": "🔒 Vak {n}",
    "dash.slot_cell_locked_aria": "Bordvak {n} vergrendeld",
    "dash.slot_cell_enchant_aria": "Bordvak {n} enchant",
    "dash.slot_group_jules": "Bord-vak (Jules)",
    "dash.slot_group_notes": "Muzieknoten",
    "dash.explanations_heading": "Plaatsings-uitleg & Synergieën",
    "dash.explanations_init":
      "Voeg items toe of laad je laatste run om plaatsingsadvies te zien.",
    "dash.explanations_none": "Geen specifieke positie-regels actief voor deze combinatie.",
    "dash.stash_heading_prefix": "Stash / Rugzak (",
    "dash.skills_heading": "Actieve Skills & Recente Events",
    "dash.skill_search_placeholder": "+ Skill toevoegen...",
    "dash.skill_search_aria": "Zoek en voeg skill toe",
    "dash.no_skills": "Geen skills",
    "dash.no_skills_hint": "Geen skills (voeg toe via zoekbalk rechtsboven)",
    "dash.unlinked_skill_tip": "Niet-gekoppelde skill uit log",
    "dash.remove_skill_title": "Verwijder skill",

    // Dashboard section 3: Meta Builds
    "dash.builds_heading": "3. Online 10-Win Meta Builds",
    "dash.builds_meta_init": "Bron: bazaar-builds.net (lokaal gecachet)",
    "dash.builds_loading": "Meta builds worden geladen...",
    "dash.builds_refreshing": "Bezig met ophalen van bazaar-builds.net...",
    "dash.builds_meta_cached": "Bron: bazaar-builds.net · {count} builds gecachet ({fetched})",
    "dash.builds_empty":
      "Nog geen meta builds geladen. Klik op '🔄 Meta Builds' om op te halen.",
    "dash.open_build": "Open build ↗",

    // Meta-statistieken (bazaardb) (HOME-247)
    "meta.heading": "Meta-statistieken (bazaardb)",
    "meta.status_loaded": "Geladen",
    "meta.status_stale": "Verouderd (> 7 dagen)",
    "meta.status_empty": "Niet geladen",
    "meta.summary_loaded": "Bijgewerkt op {updated} · {runs} runs · ouderdom {age}",
    "meta.summary_empty": "Nog geen meta-stats.json geïmporteerd.",
    "meta.stale_warning":
      "Let op: deze meta-statistieken zijn ouder dan 7 dagen — importeer een recenter bestand.",
    "meta.btn_import": "Importeer meta-stats",
    "meta.btn_importing": "Importeren…",
    "meta.how_to_html":
      "Open <a href=\"https://bazaardb.gg/run/meta\" target=\"_blank\" rel=\"noopener\">bazaardb.gg/run/meta</a>, F12 → Netwerk → <code>meta-stats</code> → Response opslaan als .json",
    "meta.import_success": "Meta-statistieken geïmporteerd ({runs} runs).",
    "meta.import_failed": "Importeren mislukt: {reason}",
    "meta.age_lt_hour": "< 1 uur",
    "meta.age_hours": "{hours} uur",
    "meta.age_days": "{days} dagen",
    "meta.age_unknown": "onbekend",
    "meta.badge_tooltip": "Gem. {wins} wins · 10-win {ten_win}% · {runs} runs",
    "meta.badge_tooltip_no_ten": "Gem. {wins} wins · {runs} runs",

    // Dashboard section 4: Combat Log
    "dash.combat_heading": "4. Gevechtslog & Match Statistieken",
    "dash.combat_meta_init":
      "Live damage, burn, poison, heal, shield, DPS en gevechtstimelines per ronde.",
    "dash.combat_meta_summary":
      "{fights} gevechten · {wins} W / {losses} V ({wr}%) · Gem. {avg_dur}s · {avg_dps} DPS",
    "dash.combat_filter_aria": "Filter gevechten",
    "dash.filter_all": "Alle",
    "dash.filter_won": "Winst",
    "dash.filter_lost": "Verlies",
    "dash.expand_all": "Alles uitklappen",
    "dash.collapse_all": "Alles inklappen",
    "dash.combat_empty":
      "Start een gevecht om live schade-, heal-, burn- en matchstatistieken te zien.",
    "dash.combat_filter_empty": "Geen gevechten gevonden voor dit filter.",
    "dash.combat_in_progress": "⚔️ Gevecht bezig…",
    "dash.combat_in_progress_short": "Gevecht bezig…",
    "dash.combat_in_progress_hint": "Uitslag wordt getoond zodra het gevecht afgelopen is.",
    "dash.combat_no_fights": "Nog geen gevechten.",
    "dash.combat_dmg_chart_aria": "Damage per gevecht",
    "dash.combat_timeline_short": "Te kort gevecht voor timeline-grafiek.",
    "dash.combat_timeline_aria": "HP en Shield timeline",
    "dash.legend_your_hp": "Jouw HP",
    "dash.legend_opp_hp": "Tegenstander HP",
    "dash.legend_your_shield": "Jouw Shield",
    "dash.legend_opp_shield": "Tegenstander Shield",
    "dash.preview_share": "{pct}% aandeel",
    "dash.kpi_winrate": "Winrate & Record",
    "dash.kpi_total_dmg": "Totale Damage",
    "dash.kpi_direct_peak": "Direct {direct} · Piek {peak} DPS",
    "dash.kpi_burn_poison": "Burn & Poison",
    "dash.kpi_heal_regen": "Heal & Regen",
    "dash.kpi_shield": "Shield",
    "dash.kpi_absorbed": "Opgevangen: {val}",
    "dash.kpi_tempo_crits": "Tempo & Crits",
    "dash.kpi_crits": "{count} crits",
    "dash.run_dmg_dist": "Run Schadeverdeling & DPS Trend",
    "dash.run_mvp_cards": "Run MVP Kaarten (Totale impact)",
    "dash.mvp_preview_meta": "{kind} · {impact} impact · {fights} gevechten",
    "dash.no_card_stats": "Nog geen kaart-statistieken beschikbaar.",
    "dash.no_card_actions": "Geen geregistreerde kaart-acties.",
    "dash.fight_vs": "Jij vs {opponent}",
    "dash.table_stat": "Stat",
    "dash.table_total_dmg_dps": "Totale Damage (DPS)",
    "dash.table_direct_dmg": "Directe Damage",
    "dash.table_shield_absorbed": "Shield (opgevangen)",
    "dash.your_cards_skills": "Jouw Kaarten & Skills",
    "dash.opp_cards_skills": "Tegenstander Kaarten & Skills",

    // Dashboard dialogs
    "dash.settings_title": "Instellingen, Hotkeys & OCR Debug",
    "dash.settings_memory_heading": "Direct Memory & Scan-scherm",
    "dash.settings_mono_toggle": "Direct Memory Capture (Frida/Mono) inschakelen",
    "dash.settings_mono_hint":
      "Leest bord, goud, HP en winkelkeuzes direct uit TheBazaar.exe (valt automatisch terug op Player.log + OCR).",
    "dash.settings_mono_status": "Status: {label}{detail} · Snapshots: {count}",
    "dash.settings_hide_combat_result_toggle": "Uitslag verbergen tot het gevecht afgelopen is",
    "dash.settings_hide_combat_result_hint":
      "Verbergt winst/verlies, schade en gevechtslog zolang het gevecht in het spel nog bezig is.",
    "dash.settings_target_label": "Doelscherm voor OCR-scans",
    "dash.settings_target_primary": "Hoofdscherm (altijd primair scherm)",
    "dash.settings_target_tip":
      "Tip: kies je hoofdscherm als het spel daarop draait, of zet het spel op Borderless Windowed.",
    "dash.hotkey_f8_html":
      "<kbd>F8</kbd> — Schermscan van de shop-items (bovenste deel van het spel)",
    "dash.hotkey_f9_html":
      "<kbd>F9</kbd> — Hover-Scan aan/uit (beweeg je muis naar het spel-scherm en hover over elk item)",
    "dash.hotkey_f10_html": "<kbd>F10</kbd> — Huidige aangeboden items wissen",
    "dash.settings_files_heading": "Lokale Spelbestanden",
    "dash.settings_game_files_dt": "Spelbestanden (icons)",
    "dash.settings_db_items_dt": "Database items",
    "dash.settings_last_ocr_dt": "Laatste OCR scan",
    "dash.db_loaded": "geladen",
    "dash.db_not_found": "NIET gevonden",
    "dash.game_dir_fallback": "Niet gedetecteerd (SVG fallback)",
    "dash.ocr_not_scanned": "Nog niet gescand",
    "dash.ocr_debug_heading": "Laatste OCR Capture & Ruwe Tekst",
    "dash.ocr_no_img": "Nog geen screenshot vastgelegd.",
    "dash.ocr_no_lines": "Geen OCR-regels.",
    "dash.lightbox_title": "Meta Build Bord",
    "dash.lang_switch_failed": "Taalwissel mislukt",

    // Overlay
    "ov.page_title": "Bazaar Helper Overlay",
    "ov.status_dot_title": "Verbindingsstatus",
    "ov.btn_scan_title": "Scan scherm (F8)",
    "ov.btn_markers_title": "Markeringen op het spel aan/uit (beste keuze en beste bord)",
    "ov.btn_dashboard_title": "Open volledig 2e-scherm dashboard",
    "ov.btn_collapse_title": "Inklappen / Uitklappen",
    "ov.btn_autosize_title": "Automatische hoogte aan/uit (venster past zich aan de inhoud aan)",
    "ov.btn_quit_title": "Sluit Bazaar Helper",
    "ov.tabs_aria": "Overlay secties",
    "ov.tab_choices": "Keuze-advies",
    "ov.tab_battle": "Huidige battle",
    "ov.tab_board": "10-slots bord",
    "ov.tab_builds": "Meta builds",
    "ov.tab_stats": "Match statistieken",
    "ov.capture_manual": "Handmatig",
    "ov.capture_direct": "Direct Memory",
    "ov.capture_ready": "Memory klaar",
    "ov.capture_waiting": "Wacht op spel",
    "ov.capture_live_log": "Live log",
    "ov.capture_prev_run": "Vorige run",
    "ov.choices_waiting": "Wachten op winkel, skill of event...",
    "ov.choices_stash_open": "Stash geopend",
    "ov.btn_clear": "Wis",
    "ov.btn_clear_title": "Wis aanbod (F10)",
    "ov.choices_empty_mono":
      "Geen actieve winkel- of eventkeuzes.<br>Keuzes verschijnen automatisch zodra je een shop/event opent.",
    "ov.choices_empty_manual":
      "Geen actieve winkel- of eventkeuzes.<br>Druk op <kbd>F8</kbd> of zoek hierboven.",
    "ov.upgrade_leftmost_tip": "↔️ Sleep het gekozen item eerst meest links op je bord!",
    "ov.upgrade_none": "Geen geschikt item in bezit gevonden voor deze {action}.",
    "ov.section_event_choices": "Event-keuzes",
    "ov.section_shops_encounters": "Shops & Encounters",
    "ov.transform_tip_html": "🔀 Transform-tip: <strong>{title}</strong> ({tier})",
    "ov.enchant_tip_html": "✨ Enchant-tip: <strong>{title}</strong> ({enchantment})",
    "ov.upgrade_tip_html": "⚒️ Upgrade-tip: <strong>{title}</strong> ({from} → {to})",
    "ov.section_offered_skills": "Aangeboden Skills",
    "ov.section_offered_items": "Aangeboden Items",
    "ov.board_delta_short": " · +{delta} bord",
    "ov.btn_pick": "+ Kies",
    "ov.btn_buy": "Koop ✓",
    "ov.btn_mode_opt": "Beste",
    "ov.btn_mode_cur": "Huidig",
    "ov.score_init": "Score: 0",
    "ov.score_best": "Beste: {score}{delta}",
    "ov.score_current": "Huidig: {score}",
    "ov.btn_apply": "✓ Toepassen",
    "ov.ench_select_aria": "Kies enchantment",
    "ov.explanations_title": "Plaatsings-uitleg",
    "ov.explanations_empty": "Voeg items toe om synergieën te zien.",
    "ov.stash_title_prefix": "Stash (",
    "ov.skills_title_prefix": "Actieve Skills (",
    "ov.builds_default": "Live 10-win meta builds",
    "ov.builds_for_hero": "Meta builds voor {hero}",
    "ov.btn_refresh": "🔄 Vernieuw",
    "ov.builds_empty": "Geen meta builds geladen. Klik op Vernieuw.",
    "ov.build_have": "Heb: {items}",
    "ov.build_missing": "Mist: {items}",
    "ov.build_complete": "Compleet!",
    "ov.build_view": "Bekijk build ↗",
    "ov.btn_stats_latest": "Laatste",
    "ov.btn_stats_run": "Hele run",
    "ov.fights_count_zero": "0 gevechten",
    "ov.btn_open_log": "↗ Log",
    "ov.btn_open_log_title": "Open gedetailleerde log op de website",
    "ov.resize_grip_title": "Sleep om formaat aan te passen",
    "ov.battle_legend_you": "💚 Jij HP",
    "ov.battle_legend_opp": "❤️ Tegenstander HP",
    "ov.battle_legend_shield": "🛡️ Shield (gestippeld)",
    "ov.battle_pvp_opp": "PvP Tegenstander",
    "ov.battle_combat": "Gevecht",
    "ov.battle_sim_processing":
      "Combat-simulatie wordt verwerkt... Live damage, burn, heal & tegenstander-kaarten verschijnen zo.",
    "ov.battle_result_hidden":
      "⚔️ Gevecht bezig… Uitslag en statistieken verschijnen zodra het gevecht afgelopen is.",
    "ov.battle_your_board": "Jouw actieve bord ({count})",
    "ov.battle_your_skills": "Jouw skills ({count})",
    "ov.battle_empty_html":
      "Nog geen actieve battle.<br>Zodra een PvP- of PvE-gevecht start verschijnen hier beide kanten, HP-verloop, en live stats.",
    "ov.battle_end_hp": "Eind-HP {hp}/{max}",
    "ov.battle_end_shield": "🛡️ Eind-shield {shield}",
    "ov.battle_max_hp": "Max HP {max}",
    "ov.battle_h2h_total_dmg": "Totale Damage",
    "ov.battle_h2h_direct_burn_psn": "Direct / Burn / Poison",
    "ov.battle_h2h_heal_shield": "Heal+Regen & Shield",
    "ov.battle_h2h_crits_tempo": "Crits & Tempo",
    "ov.battle_opp_cards": "Tegenstander Kaarten & Skills ({count})",
    "ov.battle_opp_cards_empty": "Geen actieve tegenstander-kaarten geregistreerd.",
    "ov.battle_player_cards": "Jouw Kaarten & Skills ({count})",
    "ov.battle_player_cards_empty": "Geen actieve speler-kaarten geregistreerd.",
    "ov.stats_empty_live":
      "⚔️ Gevecht is bezig — statistieken verschijnen zodra de combat-simulatie binnenkomt.",
    "ov.stats_empty_idle_html":
      "Nog geen gevechtsstatistieken in deze run.<br>Zodra een gevecht begint verschijnen hier damage, burn, poison, heal, shield en DPS.",
    "ov.stats_impact_heading": "Impact per kaart & skill",
    "ov.stats_run_total": "Run Totaal ({count} gevechten)",
    "ov.stats_run_sub": "PvP {pvp_w}-{pvp_l} · PvE {pve_w}-{pve_l} · Gem. {avg_dps} DPS",
    "ov.stats_peak_dps": "Piek DPS: {dps}/s",
    "ov.stats_top_mvp": "Top MVP Kaarten (hele run)",
    "ov.stats_recent_fights": "Recente gevechten",
  };

  const en = {
    "lang.label": "Language",
    "lang.nl": "Dutch",
    "lang.en": "English",
    "lang.switch_title": "Switch language (NL / EN)",
    "lang.switcher_aria": "Language",
    "status.ready": "Ready",

    // Common
    "common.app_name": "Bazaar Helper",
    "common.close": "Close",
    "common.remove": "Remove",
    "common.empty": "Empty",
    "common.hero": "Hero",
    "common.no_hero": "No hero",
    "common.day": "Day {day}",
    "common.hour_short": "h{hour}",
    "common.slots_count": "{used}/{max} slots",
    "common.slot_singular": "1 slot",
    "common.slot_plural": "{count} slots",
    "common.item": "Item",
    "common.skill": "Skill",
    "common.shop": "Shop",
    "common.on_board": "On board",
    "common.in_stash": "In stash",
    "common.passive": "Passive",
    "common.new": "New",
    "common.you": "You",
    "common.opponent": "Opponent",
    "common.win": "Win",
    "common.loss": "Loss",
    "common.win_upper": "WIN",
    "common.loss_upper": "LOSS",
    "common.live": "LIVE",
    "common.used_x": "used {count}x",
    "common.loading": "Loading...",
    "common.enchant": "Enchant",
    "common.no_enchant": "No enchant",
    "common.unknown_skill": "Unknown skill",
    "common.build": "Build",
    "common.never": "never",

    // Version & What's new
    "whatsnew.title": "What's new",
    "whatsnew.open_title": "Show what's new",
    "whatsnew.version_line": "Version {version} · build {build}",
    "whatsnew.build_unknown": "unknown",
    "whatsnew.current": "current",
    "whatsnew.empty": "No changelog found.",

    // Encounter kinds
    "kind.skill_shop": "Skill shop",
    "kind.shop": "Shop",
    "kind.pedestal": "Pedestal",
    "kind.combat": "Combat",
    "enc.win_chance": "Win chance ~{pct}%",
    "enc.win_chance_title": "Simulated win chance: {pct}% (95% interval {lo}–{hi}%, {runs} runs)",
    "sim.pending": "⏳ calculating…",
    "sim.pending_title": "Win chances are still being calculated; the options are already usable",
    "sim.win_chance": "{pct}% win chance",
    "sim.win_chance_total": "{pct}% total",
    "sim.win_chance_title": "Simulated win chance of this board: {pct}%",
    "sim.win_delta": "{delta}% win chance",
    "sim.win_delta_vs_cur": "{delta}% vs current",
    "sim.win_delta_title": "Difference in simulated win chance vs your current board: {delta}%",
    "sim.low_coverage": "~{pct}% sim",
    "sim.low_coverage_title": "Low simulation coverage ({pct}%): some effects fall back to heuristics",
    "plan.title": "Action plan",
    "plan.screen.shop": "Shop",
    "plan.screen.event": "Event",
    "plan.screen.path": "Path choice",
    "plan.screen.pedestal": "Pedestal",
    "plan.more_one": "+1 step",
    "plan.more_many": "+{count} steps",
    "plan.less": "Less",
    "plan.pos.shop": "Shop #{slot}",
    "plan.pos.board": "Board #{slot}",
    "plan.pos.plan": "→ Slot {slot}",
    "plan.marker_active_title": "Linked to in-game marker",
    "plan.link_step_title": "Click to highlight this item or slot",
    "plan.delta_title": "Difference in simulated win chance: {delta}%",
    "kind.event_choice": "Event choice",
    "kind.event": "Event",

    // Dashboard header & controls
    "dash.page_title": "Bazaar Helper — Live Advisor & Board Optimizer",
    "dash.subtitle": "Live choice advisor, board optimizer & meta builds",
    "dash.hero_select_aria": "Choose active hero",
    "dash.hero_auto": "Auto / All",
    "dash.mono_pill_title": "Direct Memory Capture status (Frida/Mono)",
    "dash.mono_starting": "Starting memory...",
    "dash.mono_active": "Direct Memory active",
    "dash.mono_warn": "Memory warning",
    "dash.mono_stopped": "Capture stopped",
    "dash.mono_waiting": "Waiting for The Bazaar...",
    "dash.log_pill_title": "Player.log status",
    "dash.log_waiting": "Waiting for log...",
    "dash.log_prev_run": "Last run (Player-prev.log)",
    "dash.log_live": "Live log ({time})",
    "dash.log_active_word": "active",
    "dash.log_inactive": "Game inactive / manual",
    "dash.day_phase": "Day {day}{hour} · Lv {level} ({slots} slots) · {phase}",
    "dash.day_phase_init": "Day 1 · Idle",
    "dash.stash_open_pill": "🎒 Stash open",
    "dash.choice_dealt": " ({count} options)",
    "dash.btn_scan": "📷 Scan (F8)",
    "dash.btn_scan_title": "Scan offered items, skills, or shops on screen (F8)",
    "dash.btn_auto_scan_on": "⚡ Auto-scan: ON",
    "dash.btn_auto_scan_off": "⚡ Auto-scan: OFF",
    "dash.btn_auto_scan_title": "Automatically scan when a shop, skill, or encounter choice opens",
    "dash.btn_hover_scan": "🖱️ Hover-Scan (F9)",
    "dash.btn_hover_scan_active": "🖱️ Hover-Scan ACTIVE (F9)",
    "dash.btn_hover_scan_title": "Hover your mouse over items, skills, or shops to add them (F9)",
    "dash.btn_load_prev": "📂 Load last run",
    "dash.btn_load_prev_title": "Load your last saved run from Player-prev.log",
    "dash.btn_refresh_builds": "🔄 Meta Builds",
    "dash.btn_refresh_builds_title": "Fetch latest 10-win builds from bazaar-builds.net",
    "dash.btn_settings_title": "Settings & OCR debug",
    "dash.btn_settings_aria": "Settings and OCR debug",

    // Dashboard section 1: Offers
    "dash.offers_heading": "1. Choice Advisor (Items, Skills & Shops)",
    "dash.offers_hint_html":
      "Automatically or via <kbd>F8</kbd> / <kbd>F9</kbd> detects offered <strong>items</strong>, <strong>skills</strong>, and <strong>shops</strong>, or search manually on the right.",
    "dash.offer_search_placeholder": "+ Search item, skill, or shop...",
    "dash.offer_search_aria": "Search offered item, skill, or shop",
    "dash.btn_clear_offers": "Clear (F10)",
    "dash.btn_clear_offers_title": "Clear all offered choices (F10)",
    "dash.offers_empty_html":
      "No active choices yet. Open a shop, skill choice, or encounter — or press <kbd>F8</kbd> / <kbd>F9</kbd>.",
    "dash.stash_open_heading": "1. Stash / Backpack Open ({count} items)",
    "dash.stash_open_hint":
      "You are viewing your Stash — no shop offers. Close your stash in-game to see shop recommendations again.",
    "dash.stash_active_bar_html": "🎒 <strong>Stash active:</strong> {count} item(s) in your stash",
    "dash.btn_sync_stash": "🔄 Sync Stash",
    "dash.btn_back_to_shop": "← Back to Shop advice",
    "dash.stash_open_empty_html":
      "No stash items detected yet. Click <strong>🔄 Sync Stash</strong> to scan your open stash or add items manually.",
    "dash.stash_rec_badge": "✨ Recommended for board",
    "dash.enchant_for_aria": "Enchantment for {title}",
    "dash.btn_move_to_board": "↑ Move to board",
    "dash.upgrade_default_label": "Upgrade an item",
    "dash.section_transform": "🔀 Transform Advice",
    "dash.section_enchant": "✨ Enchant Advice",
    "dash.best_enchant_target": "✨ Best enchant target: {title} ({enchantment})",
    "dash.section_upgrade": "⚒️ Upgrade Advice",
    "dash.upgrade_leftmost_html":
      "↔️ <strong>Note:</strong> place the chosen item on the leftmost slot of your board before activating the {action}.",
    "dash.upgrade_none": "No eligible owned item found for this {action}.",
    "dash.btn_upgrade_to": "⬆️ Upgrade to {tier}",
    "dash.section_event_choices": "🎭 Event Choices ({count})",
    "dash.section_shops_encounters": "🏬 Shops & Encounters ({count})",
    "dash.best_transform_target": "🔀 Best transform target: {title} ({tier})",
    "dash.best_upgrade_target": "⚒️ Best upgrade: {title} ({from} → {to})",
    "dash.section_offered_skills": "✨ Offered Skills ({count})",
    "dash.board_score_delta": "+{delta} board score",
    "dash.btn_pick_skill": "+ Pick skill",
    "dash.section_offered_items": "🛍️ Offered Items ({count})",
    "dash.btn_bought": "Bought ✓",
    "dash.btn_stop_preview": "Stop preview",
    "dash.btn_preview_board": "Preview on board",

    // Dashboard section 2: Board
    "dash.board_heading_prefix": "2. Your Board & Best Placement (",
    "dash.board_heading_suffix": " slots)",
    "dash.board_score_init": "Positional synergy is calculated automatically from GameData.db.",
    "dash.board_score_summary":
      "Total board score: {score} (Position: {pos} · Synergy: {syn})",
    "dash.board_size_title": "Current board size (4 at Lv1, 6 at Lv2, 8 at Lv3, 10 at Lv4+)",
    "dash.board_size_label": "Field",
    "dash.board_size_aria": "Board size in slots",
    "dash.board_size_auto": "Auto",
    "dash.board_size_auto_slots": "Auto ({slots} slots)",
    "dash.board_view_aria": "Board view",
    "dash.view_optimized": "Recommended placement",
    "dash.view_current": "Current log order",
    "dash.owned_search_placeholder": "+ Add owned item...",
    "dash.owned_search_aria": "Add owned item",
    "dash.btn_best_placement": "✨ Best placement (Board + Stash)",
    "dash.btn_best_placement_title":
      "Calculate the best placement using all items on your board and in your stash",
    "dash.btn_sync_board": "🔄 Sync Board",
    "dash.btn_sync_board_title": "Scan your current 10-slot board on the main screen",
    "dash.btn_reset_board": "Clear",
    "dash.btn_reset_board_title": "Manually clear board",
    "dash.preview_prefix": "Preview: board if you buy ",
    "dash.preview_suffix": "",
    "dash.btn_exit_preview": "Back to current board",
    "dash.btn_apply_opt": "✓ Apply to current board",
    "dash.close_notice_aria": "Close notification",
    "dash.opt_banner_empty": "Add items to your board or stash first to optimize.",
    "dash.opt_diff_gain": "+{delta} vs. current board",
    "dash.opt_diff_better": "better order / swap",
    "dash.opt_diff_optimal": "your current board is already optimal",
    "dash.opt_banner_summary":
      "Best placement from {board} board + {stash} stash items: score {score} ({diff}){swap}",
    "dash.board_slots_aria": "10-slot board",
    "dash.board_slot_effects_aria": "Enchantments per board slot",
    "dash.from_stash_badge": "↑ From stash",
    "dash.remove_item_title": "Remove item",
    "dash.tier_aria": "Tier",
    "dash.to_stash_title": "Move to stash",
    "dash.to_stash_btn": "↓ Stash",
    "dash.to_board_btn": "↑ Board",
    "dash.to_board_title": "Move to board",
    "dash.slot_n": "Slot {n}",
    "dash.slot_locked_title": "Slot {n} is still locked",
    "dash.slot_cell_none": "Slot {n}: —",
    "dash.slot_cell_locked": "🔒 Slot {n}",
    "dash.slot_cell_locked_aria": "Board slot {n} locked",
    "dash.slot_cell_enchant_aria": "Board slot {n} enchant",
    "dash.slot_group_jules": "Board slot (Jules)",
    "dash.slot_group_notes": "Music notes",
    "dash.explanations_heading": "Placement Explanation & Synergies",
    "dash.explanations_init": "Add items or load your last run to see placement advice.",
    "dash.explanations_none": "No specific positional rules active for this combination.",
    "dash.stash_heading_prefix": "Stash / Backpack (",
    "dash.skills_heading": "Active Skills & Recent Events",
    "dash.skill_search_placeholder": "+ Add skill...",
    "dash.skill_search_aria": "Search and add skill",
    "dash.no_skills": "No skills",
    "dash.no_skills_hint": "No skills (add via the search bar top-right)",
    "dash.unlinked_skill_tip": "Unlinked skill from log",
    "dash.remove_skill_title": "Remove skill",

    // Dashboard section 3: Meta Builds
    "dash.builds_heading": "3. Online 10-Win Meta Builds",
    "dash.builds_meta_init": "Source: bazaar-builds.net (cached locally)",
    "dash.builds_loading": "Loading meta builds...",
    "dash.builds_refreshing": "Fetching from bazaar-builds.net...",
    "dash.builds_meta_cached": "Source: bazaar-builds.net · {count} builds cached ({fetched})",
    "dash.builds_empty": "No meta builds loaded yet. Click '🔄 Meta Builds' to fetch.",
    "dash.open_build": "Open build ↗",

    // Meta statistics (bazaardb) (HOME-247)
    "meta.heading": "Meta statistics (bazaardb)",
    "meta.status_loaded": "Loaded",
    "meta.status_stale": "Stale (> 7 days)",
    "meta.status_empty": "Not loaded",
    "meta.summary_loaded": "Updated {updated} · {runs} runs · age {age}",
    "meta.summary_empty": "No meta-stats.json imported yet.",
    "meta.stale_warning":
      "Warning: these meta statistics are older than 7 days — import a newer file.",
    "meta.btn_import": "Import meta-stats",
    "meta.btn_importing": "Importing…",
    "meta.how_to_html":
      "Open <a href=\"https://bazaardb.gg/run/meta\" target=\"_blank\" rel=\"noopener\">bazaardb.gg/run/meta</a>, F12 → Network → <code>meta-stats</code> → Save response as .json",
    "meta.import_success": "Meta statistics imported ({runs} runs).",
    "meta.import_failed": "Import failed: {reason}",
    "meta.age_lt_hour": "< 1 hour",
    "meta.age_hours": "{hours} hours",
    "meta.age_days": "{days} days",
    "meta.age_unknown": "unknown",
    "meta.badge_tooltip": "Avg. {wins} wins · 10-win {ten_win}% · {runs} runs",
    "meta.badge_tooltip_no_ten": "Avg. {wins} wins · {runs} runs",

    // Dashboard section 4: Combat Log
    "dash.combat_heading": "4. Combat Log & Match Statistics",
    "dash.combat_meta_init":
      "Live damage, burn, poison, heal, shield, DPS, and combat timelines per round.",
    "dash.combat_meta_summary":
      "{fights} fights · {wins} W / {losses} L ({wr}%) · Avg {avg_dur}s · {avg_dps} DPS",
    "dash.combat_filter_aria": "Filter fights",
    "dash.filter_all": "All",
    "dash.filter_won": "Wins",
    "dash.filter_lost": "Losses",
    "dash.expand_all": "Expand all",
    "dash.collapse_all": "Collapse all",
    "dash.combat_empty":
      "Start a fight to see live damage, heal, burn, and match statistics.",
    "dash.combat_filter_empty": "No fights found for this filter.",
    "dash.combat_in_progress": "⚔️ Fight in progress…",
    "dash.combat_in_progress_short": "Fight in progress…",
    "dash.combat_in_progress_hint": "Result will be shown once the fight finishes.",
    "dash.combat_no_fights": "No fights yet.",
    "dash.combat_dmg_chart_aria": "Damage per fight",
    "dash.combat_timeline_short": "Fight too short for timeline chart.",
    "dash.combat_timeline_aria": "HP and Shield timeline",
    "dash.legend_your_hp": "Your HP",
    "dash.legend_opp_hp": "Opponent HP",
    "dash.legend_your_shield": "Your Shield",
    "dash.legend_opp_shield": "Opponent Shield",
    "dash.preview_share": "{pct}% share",
    "dash.kpi_winrate": "Winrate & Record",
    "dash.kpi_total_dmg": "Total Damage",
    "dash.kpi_direct_peak": "Direct {direct} · Peak {peak} DPS",
    "dash.kpi_burn_poison": "Burn & Poison",
    "dash.kpi_heal_regen": "Heal & Regen",
    "dash.kpi_shield": "Shield",
    "dash.kpi_absorbed": "Absorbed: {val}",
    "dash.kpi_tempo_crits": "Tempo & Crits",
    "dash.kpi_crits": "{count} crits",
    "dash.run_dmg_dist": "Run Damage Distribution & DPS Trend",
    "dash.run_mvp_cards": "Run MVP Cards (Total impact)",
    "dash.mvp_preview_meta": "{kind} · {impact} impact · {fights} fights",
    "dash.no_card_stats": "No card statistics available yet.",
    "dash.no_card_actions": "No recorded card actions.",
    "dash.fight_vs": "You vs {opponent}",
    "dash.table_stat": "Stat",
    "dash.table_total_dmg_dps": "Total Damage (DPS)",
    "dash.table_direct_dmg": "Direct Damage",
    "dash.table_shield_absorbed": "Shield (absorbed)",
    "dash.your_cards_skills": "Your Cards & Skills",
    "dash.opp_cards_skills": "Opponent Cards & Skills",

    // Dashboard dialogs
    "dash.settings_title": "Settings, Hotkeys & OCR Debug",
    "dash.settings_memory_heading": "Direct Memory & Scan Display",
    "dash.settings_mono_toggle": "Enable Direct Memory Capture (Frida/Mono)",
    "dash.settings_mono_hint":
      "Reads board, gold, HP, and shop choices directly from TheBazaar.exe (automatically falls back to Player.log + OCR).",
    "dash.settings_mono_status": "Status: {label}{detail} · Snapshots: {count}",
    "dash.settings_hide_combat_result_toggle": "Hide fight result until the fight finishes",
    "dash.settings_hide_combat_result_hint":
      "Hides win/loss, damage, and combat log while the fight is still playing in-game.",
    "dash.settings_target_label": "Target display for OCR scans",
    "dash.settings_target_primary": "Main display (always primary monitor)",
    "dash.settings_target_tip":
      "Tip: select your main monitor if the game runs there, or set the game to Borderless Windowed.",
    "dash.hotkey_f8_html":
      "<kbd>F8</kbd> — Screen scan of shop items (upper part of the game)",
    "dash.hotkey_f9_html":
      "<kbd>F9</kbd> — Toggle Hover-Scan (move your mouse to the game screen and hover over each item)",
    "dash.hotkey_f10_html": "<kbd>F10</kbd> — Clear current offered items",
    "dash.settings_files_heading": "Local Game Files",
    "dash.settings_game_files_dt": "Game files (icons)",
    "dash.settings_db_items_dt": "Database items",
    "dash.settings_last_ocr_dt": "Last OCR scan",
    "dash.db_loaded": "loaded",
    "dash.db_not_found": "NOT found",
    "dash.game_dir_fallback": "Not detected (SVG fallback)",
    "dash.ocr_not_scanned": "Not scanned yet",
    "dash.ocr_debug_heading": "Last OCR Capture & Raw Text",
    "dash.ocr_no_img": "No screenshot captured yet.",
    "dash.ocr_no_lines": "No OCR lines.",
    "dash.lightbox_title": "Meta Build Board",
    "dash.lang_switch_failed": "Language switch failed",

    // Overlay
    "ov.page_title": "Bazaar Helper Overlay",
    "ov.status_dot_title": "Connection status",
    "ov.btn_scan_title": "Scan screen (F8)",
    "ov.btn_markers_title": "In-game markers on/off (best choice and best board)",
    "ov.btn_dashboard_title": "Open full 2nd-screen dashboard",
    "ov.btn_collapse_title": "Collapse / Expand",
    "ov.btn_autosize_title": "Auto height on/off (window fits its content)",
    "ov.btn_quit_title": "Quit Bazaar Helper",
    "ov.tabs_aria": "Overlay sections",
    "ov.tab_choices": "Choice advisor",
    "ov.tab_battle": "Current battle",
    "ov.tab_board": "10-slot board",
    "ov.tab_builds": "Meta builds",
    "ov.tab_stats": "Match statistics",
    "ov.capture_manual": "Manual",
    "ov.capture_direct": "Direct Memory",
    "ov.capture_ready": "Memory ready",
    "ov.capture_waiting": "Waiting for game",
    "ov.capture_live_log": "Live log",
    "ov.capture_prev_run": "Previous run",
    "ov.choices_waiting": "Waiting for shop, skill, or event...",
    "ov.choices_stash_open": "Stash opened",
    "ov.btn_clear": "Clear",
    "ov.btn_clear_title": "Clear offers (F10)",
    "ov.choices_empty_mono":
      "No active shop or event choices.<br>Choices appear automatically when you open a shop/event.",
    "ov.choices_empty_manual":
      "No active shop or event choices.<br>Press <kbd>F8</kbd> or search above.",
    "ov.upgrade_leftmost_tip": "↔️ Drag the chosen item to the leftmost slot on your board first!",
    "ov.upgrade_none": "No eligible owned item found for this {action}.",
    "ov.section_event_choices": "Event Choices",
    "ov.section_shops_encounters": "Shops & Encounters",
    "ov.transform_tip_html": "🔀 Transform tip: <strong>{title}</strong> ({tier})",
    "ov.enchant_tip_html": "✨ Enchant tip: <strong>{title}</strong> ({enchantment})",
    "ov.upgrade_tip_html": "⚒️ Upgrade tip: <strong>{title}</strong> ({from} → {to})",
    "ov.section_offered_skills": "Offered Skills",
    "ov.section_offered_items": "Offered Items",
    "ov.board_delta_short": " · +{delta} board",
    "ov.btn_pick": "+ Pick",
    "ov.btn_buy": "Buy ✓",
    "ov.btn_mode_opt": "Best",
    "ov.btn_mode_cur": "Current",
    "ov.score_init": "Score: 0",
    "ov.score_best": "Best: {score}{delta}",
    "ov.score_current": "Current: {score}",
    "ov.btn_apply": "✓ Apply",
    "ov.ench_select_aria": "Choose enchantment",
    "ov.explanations_title": "Placement explanation",
    "ov.explanations_empty": "Add items to see synergies.",
    "ov.stash_title_prefix": "Stash (",
    "ov.skills_title_prefix": "Active Skills (",
    "ov.builds_default": "Live 10-win meta builds",
    "ov.builds_for_hero": "Meta builds for {hero}",
    "ov.btn_refresh": "🔄 Refresh",
    "ov.builds_empty": "No meta builds loaded. Click Refresh.",
    "ov.build_have": "Have: {items}",
    "ov.build_missing": "Missing: {items}",
    "ov.build_complete": "Complete!",
    "ov.build_view": "View build ↗",
    "ov.btn_stats_latest": "Latest",
    "ov.btn_stats_run": "Full run",
    "ov.fights_count_zero": "0 fights",
    "ov.btn_open_log": "↗ Log",
    "ov.btn_open_log_title": "Open detailed log on the dashboard",
    "ov.resize_grip_title": "Drag to resize",
    "ov.battle_legend_you": "💚 You HP",
    "ov.battle_legend_opp": "❤️ Opponent HP",
    "ov.battle_legend_shield": "🛡️ Shield (dashed)",
    "ov.battle_pvp_opp": "PvP Opponent",
    "ov.battle_combat": "Combat",
    "ov.battle_sim_processing":
      "Processing combat simulation... Live damage, burn, heal & opponent cards will appear shortly.",
    "ov.battle_result_hidden":
      "⚔️ Fight in progress… Result and statistics will appear once the fight finishes.",
    "ov.battle_your_board": "Your active board ({count})",
    "ov.battle_your_skills": "Your skills ({count})",
    "ov.battle_empty_html":
      "No active battle yet.<br>Once a PvP or PvE fight starts, both sides, HP timeline, and live stats will appear here.",
    "ov.battle_end_hp": "End HP {hp}/{max}",
    "ov.battle_end_shield": "🛡️ End shield {shield}",
    "ov.battle_max_hp": "Max HP {max}",
    "ov.battle_h2h_total_dmg": "Total Damage",
    "ov.battle_h2h_direct_burn_psn": "Direct / Burn / Poison",
    "ov.battle_h2h_heal_shield": "Heal+Regen & Shield",
    "ov.battle_h2h_crits_tempo": "Crits & Tempo",
    "ov.battle_opp_cards": "Opponent Cards & Skills ({count})",
    "ov.battle_opp_cards_empty": "No active opponent cards recorded.",
    "ov.battle_player_cards": "Your Cards & Skills ({count})",
    "ov.battle_player_cards_empty": "No active player cards recorded.",
    "ov.stats_empty_live":
      "⚔️ Fight in progress — statistics will appear as soon as the combat simulation arrives.",
    "ov.stats_empty_idle_html":
      "No combat statistics in this run yet.<br>Once a fight begins, damage, burn, poison, heal, shield, and DPS will appear here.",
    "ov.stats_impact_heading": "Impact per card & skill",
    "ov.stats_run_total": "Run Total ({count} fights)",
    "ov.stats_run_sub": "PvP {pvp_w}-{pvp_l} · PvE {pve_w}-{pve_l} · Avg {avg_dps} DPS",
    "ov.stats_peak_dps": "Peak DPS: {dps}/s",
    "ov.stats_top_mvp": "Top MVP Cards (full run)",
    "ov.stats_recent_fights": "Recent fights",
  };

  const dictionaries = { nl, en };
  const listeners = new Set();

  function normalize(lang) {
    const val = String(lang || "").trim().toLowerCase();
    return SUPPORTED.includes(val) ? val : DEFAULT_LANG;
  }

  function readStoredLanguage() {
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (saved && SUPPORTED.includes(saved.trim().toLowerCase())) {
        return saved.trim().toLowerCase();
      }
    } catch (_) {}
    return DEFAULT_LANG;
  }

  function writeStoredLanguage(lang) {
    try {
      window.localStorage.setItem(STORAGE_KEY, lang);
    } catch (_) {}
  }

  let currentLang = readStoredLanguage();
  if (document.documentElement) {
    document.documentElement.lang = currentLang;
  }

  function getLanguage() {
    return currentLang;
  }

  function notifyListeners(lang) {
    for (const fn of listeners) {
      try {
        fn(lang);
      } catch (err) {
        console.error("[i18n] listener error", err);
      }
    }
    try {
      window.dispatchEvent(
        new CustomEvent("bazaar:language-change", { detail: { language: lang } })
      );
    } catch (_) {}
  }

  function setLanguage(lang, { notify = true, force = false } = {}) {
    const next = normalize(lang);
    const changed = next !== currentLang;
    currentLang = next;
    writeStoredLanguage(next);
    if (document.documentElement) {
      document.documentElement.lang = next;
    }
    if (notify && (changed || force)) {
      notifyListeners(next);
    }
    return changed;
  }

  function syncFromPayload(payload, { notify = true } = {}) {
    if (!payload || typeof payload !== "object") return false;
    const raw =
      payload.language ??
      (payload.system && payload.system.language) ??
      null;
    if (!raw) return false;
    const val = String(raw).trim().toLowerCase();
    if (!SUPPORTED.includes(val)) return false;
    return setLanguage(val, { notify });
  }

  function onChange(fn) {
    if (typeof fn !== "function") return () => {};
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function formatTemplate(template, params) {
    if (!params || typeof params !== "object") return template;
    return String(template).replace(/\{([a-zA-Z0-9_]+)\}/g, (match, name) => {
      if (Object.prototype.hasOwnProperty.call(params, name) && params[name] !== undefined) {
        return String(params[name]);
      }
      return match;
    });
  }

  function t(key, params) {
    const table = dictionaries[currentLang] || nl;
    let template;
    if (Object.prototype.hasOwnProperty.call(table, key)) {
      template = table[key];
    } else {
      console.warn(`[i18n] Missing translation key "${key}" for language "${currentLang}"`);
      if (Object.prototype.hasOwnProperty.call(nl, key)) {
        template = nl[key];
      } else if (Object.prototype.hasOwnProperty.call(en, key)) {
        template = en[key];
      } else {
        template = key;
      }
    }
    return formatTemplate(template, params);
  }

  function applyDom(root = document) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    root.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      if (key) el.textContent = t(key);
    });
    root.querySelectorAll("[data-i18n-html]").forEach((el) => {
      const key = el.getAttribute("data-i18n-html");
      if (key) el.innerHTML = t(key);
    });
    root.querySelectorAll("[data-i18n-title]").forEach((el) => {
      const key = el.getAttribute("data-i18n-title");
      if (key) el.title = t(key);
    });
    root.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      const key = el.getAttribute("data-i18n-placeholder");
      if (key) el.placeholder = t(key);
    });
    root.querySelectorAll("[data-i18n-aria-label]").forEach((el) => {
      const key = el.getAttribute("data-i18n-aria-label");
      if (key) el.setAttribute("aria-label", t(key));
    });
  }

  const api = {
    SUPPORTED,
    DEFAULT_LANG,
    STORAGE_KEY,
    nl,
    en,
    dictionaries,
    t,
    getLanguage,
    setLanguage,
    syncFromPayload,
    onChange,
    applyDom,
  };

  window.I18n = api;
  window.t = t;
})();
