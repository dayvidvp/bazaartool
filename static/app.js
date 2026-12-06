(() => {
  const $ = (id) => document.getElementById(id);

  let latestData = null;
  let boardMode = "optimized"; // "optimized" | "current"
  let previewOfferId = null;
  let showOptBanner = false;
  let combatFilter = "all";
  const openFightIds = new Set();
  let autoOpenedLatestFightId = "";
  let activeCombatPreviewTrigger = null;
  let combatPreviewHideTimer = null;
  let lastCombatLogRenderKey = "";

  const TIERS = ["Bronze", "Silver", "Gold", "Diamond", "Legendary"];
  const ENCHANTMENTS = [
    "",
    "Fiery",
    "Icy",
    "Heavy",
    "Turbo",
    "Shielded",
    "Restorative",
    "Toxic",
    "Mossy",
    "Obsidian",
    "Deadly",
    "Shiny",
    "Radiant",
    "Golden",
  ];

  function enchBadgeHtml(ench) {
    if (!ench) return "";
    return `<span class="ench-badge ench-${escapeHtml(ench)}">🔮 ${escapeHtml(ench)}</span>`;
  }

  function enchOptionsHtml(current, availableMap) {
    const avail = availableMap && typeof availableMap === "object" ? Object.keys(availableMap) : [];
    const list = avail.length
      ? ["", ...ENCHANTMENTS.slice(1).filter((e) => avail.includes(e) || current === e)]
      : ENCHANTMENTS;
    return list
      .map(
        (e) =>
          `<option value="${escapeHtml(e)}" ${current === e ? "selected" : ""}>${e || "Enchant"}</option>`
      )
      .join("");
  }

  const SLOT_EFFECT_LABELS = {
    Heated: "🔥 Heated",
    Chilled: "❄️ Chilled",
    Note_A: "🎵 A · Weapon",
    Note_B: "🎵 B · Burn",
    Note_C: "🎵 C · Slow",
    Note_D: "🎵 D · Shield",
    Note_E: "🎵 E · Heal/Regen",
    Note_F: "🎵 F · Haste",
    Note_G: "🎵 G · Tempo",
  };

  function slotEffectOptionsHtml(slotIdx, current, displayIdx = slotIdx) {
    const julesOpts = [
      ["Heated", "🔥 Heated (Stove)"],
      ["Chilled", "❄️ Chilled (Cooler)"],
    ]
      .map(
        ([v, lbl]) =>
          `<option value="${v}" ${current === v ? "selected" : ""}>${lbl}</option>`
      )
      .join("");
    const noteOpts = [
      ["Note_A", "🎵 A · Weapon"],
      ["Note_B", "🎵 B · Burn"],
      ["Note_C", "🎵 C · Slow"],
      ["Note_D", "🎵 D · Shield"],
      ["Note_E", "🎵 E · Heal/Regen"],
      ["Note_F", "🎵 F · Haste"],
      ["Note_G", "🎵 G · Tempo"],
    ]
      .map(
        ([v, lbl]) =>
          `<option value="${v}" ${current === v ? "selected" : ""}>${lbl}</option>`
      )
      .join("");
    return `<option value="" ${!current ? "selected" : ""}>Vak ${displayIdx + 1}: —</option>`
      + `<optgroup label="Bord-vak (Jules)">${julesOpts}</optgroup>`
      + `<optgroup label="Muzieknoten">${noteOpts}</optgroup>`;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || res.statusText);
    }
    return res.json();
  }

  function renderHeader(data) {
    const st = data.state;
    const heroSel = $("hero-select");
    if (heroSel.value !== (st.hero || "")) {
      heroSel.value = st.hero || "";
    }

    const monoPill = $("mono-pill");
    const monoText = $("mono-status-text");
    const mono = (data.system && data.system.mono) || {};
    if (monoPill && monoText) {
      if (st.mono_active || mono.is_live) {
        monoPill.className = "pill pill-live";
        monoText.textContent = "Direct Memory actief";
      } else if (mono.level === "warn") {
        monoPill.className = "pill pill-warn";
        monoText.textContent = mono.label || "Memory waarschuwing";
      } else if (mono.level === "bad") {
        monoPill.className = "pill pill-bad";
        monoText.textContent = mono.label || "Capture gestopt";
      } else {
        monoPill.className = "pill pill-info";
        monoText.textContent = mono.label || "Wacht op The Bazaar...";
      }
    }

    const logPill = $("log-pill");
    const logText = $("log-status-text");
    if (st.source === "prev") {
      logPill.className = "pill pill-info";
      logText.textContent = "Laatste run (Player-prev.log)";
    } else if (st.log_active) {
      logPill.className = "pill pill-live";
      logText.textContent = `Live log (${st.last_event_time || "actief"})`;
    } else {
      logPill.className = "pill";
      logText.textContent = "Spel niet actief / handmatig";
    }

    const hourTxt = st.hour ? ` · u${st.hour}` : "";
    $("day-phase-text").textContent = `Dag ${st.day || 1}${hourTxt} · Lv ${st.level || 1} (${st.max_board_slots || 4} slots) · ${st.phase || "Idle"}`;

    const hudPill = $("hud-pill");
    const hudText = $("hud-stats-text");
    if (hudPill && hudText) {
      const parts = [];
      if (st.gold !== null && st.gold !== undefined) parts.push(`💰 ${st.gold}g`);
      if (st.health !== null && st.health !== undefined) {
        parts.push(`❤️ ${st.health}${st.health_max ? `/${st.health_max}` : ""}`);
      }
      if (st.prestige !== null && st.prestige !== undefined) parts.push(`👑 ${st.prestige}`);
      if (st.mono_active || st.victories > 0 || st.defeats > 0) {
        parts.push(`🏆 ${st.victories || 0}-${st.defeats || 0}`);
      }
      if (parts.length) {
        hudPill.hidden = false;
        hudText.textContent = parts.join(" · ");
      } else {
        hudPill.hidden = true;
      }
    }

    const encPill = $("encounter-pill");
    if (st.current_encounter && st.current_encounter.title) {
      encPill.hidden = false;
      $("encounter-text").textContent = st.current_encounter.title;
    } else {
      encPill.hidden = true;
    }

    const choicePill = $("choice-pill");
    const cctx = st.choice_context || {};
    if (st.stash_open) {
      choicePill.hidden = false;
      choicePill.className = "pill pill-stash";
      $("choice-text").textContent = "🎒 Stash open";
    } else if (cctx.kind && cctx.kind !== "none" && cctx.label) {
      choicePill.hidden = false;
      choicePill.className = "pill pill-choice";
      const dealtTxt = cctx.dealt_count ? ` (${cctx.dealt_count} opties)` : "";
      $("choice-text").textContent = `🎯 ${cctx.label}${dealtTxt}`;
    } else {
      choicePill.hidden = true;
    }

    const autoBtn = $("btn-auto-scan");
    const autoOn = Boolean(data.system && data.system.auto_scan_choices !== false);
    if (autoBtn) {
      autoBtn.classList.toggle("btn-auto-on", autoOn);
      autoBtn.textContent = autoOn ? "⚡ Auto-scan: AAN" : "⚡ Auto-scan: UIT";
    }

    const hoverBtn = $("btn-hover-scan");
    if (data.hover_scan_active) {
      hoverBtn.classList.add("btn-active-pulse");
      hoverBtn.textContent = "🖱️ Hover-Scan ACTIEF (F9)";
    } else {
      hoverBtn.classList.remove("btn-active-pulse");
      hoverBtn.textContent = "🖱️ Hover-Scan (F9)";
    }
  }

  function verdictClass(verdict) {
    if (verdict === "Beste keuze" || verdict === "Beste upgrade") return "verdict-best";
    if (verdict === "Sterke optie" || verdict === "Sterke upgrade") return "verdict-strong";
    if (verdict === "Situationeel" || verdict === "Goede optie") return "verdict-situational";
    return "verdict-skip";
  }

  function renderOffers(data) {
    const st = data.state || {};
    const opt = data.optimization || {};
    const container = $("offers-container");
    const heading = $("offers-heading");
    const hint = $("offers-hint");

    if (st.stash_open) {
      const stashList = st.stash || [];
      const fromStashSet = new Set(opt.from_stash_ids || []);
      if (heading) heading.textContent = `1. Stash / Rugzak Open (${stashList.length} items)`;
      if (hint) {
        hint.textContent =
          "Je bekijkt nu je Stash — geen shop-aanbiedingen. Sluit je stash in het spel om weer winkel-voorstellen te zien.";
      }

      const barHtml = `<div class="stash-open-bar">
        <span>🎒 <strong>Stash actief:</strong> ${stashList.length} item(s) in je stash</span>
        <div class="opt-banner-actions">
          <button type="button" class="btn btn-primary btn-sm" data-sync-stash="1">🔄 Sync Stash</button>
          <button type="button" class="btn btn-secondary btn-sm" data-close-stash-view="1">← Terug naar Shop-advies</button>
        </div>
      </div>`;

      if (!stashList.length) {
        container.innerHTML =
          barHtml +
          `<div class="empty-state">Nog geen stash-items bekend. Klik op <strong>🔄 Sync Stash</strong> om de open stash te scannen of voeg handmatig items toe.</div>`;
        return;
      }

      const cardsHtml = stashList
        .map((it) => {
          const isRec = fromStashSet.has(it.instance_id);
          const tip = (it.tooltips && it.tooltips[0]) || "";
          const tags = (it.tags || [])
            .slice(0, 3)
            .map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`)
            .join("");
          const curEnch = it.enchantment || "";
          const selEnchCls = curEnch ? ` ench-active ench-${escapeHtml(curEnch)}` : "";
          return `<article class="offer-card ${isRec ? "best" : ""}">
            <div class="offer-top">
              <div class="offer-head-left">
                <img class="offer-art slots-${it.slots || 1}" src="/api/icons/${encodeURIComponent(it.template_id)}?v=3" alt="${escapeHtml(it.title)}" loading="lazy" decoding="async">
                <div class="offer-title-row">
                  <div class="offer-title">${escapeHtml(it.title)}</div>
                  <div class="offer-badges">
                    ${isRec ? `<span class="stash-rec-badge">✨ Aanbevolen voor bord</span>` : ""}
                    ${enchBadgeHtml(curEnch)}
                    <span class="tag-chip">${escapeHtml(it.tier)} · ${it.slots} slot${it.slots > 1 ? "s" : ""}</span>
                    ${tags}
                  </div>
                </div>
              </div>
            </div>
            ${tip ? `<p class="offer-tooltip">${escapeHtml(tip)}</p>` : ""}
            <div class="offer-actions">
              <select class="enchant-select${selEnchCls}" data-enchant-owned="${escapeHtml(it.instance_id)}" aria-label="Enchantment voor ${escapeHtml(it.title)}">${enchOptionsHtml(curEnch, it.available_enchantments)}</select>
              <button type="button" class="btn btn-primary btn-sm" data-move-section="${escapeHtml(it.instance_id)}" data-target-section="Player">↑ Zet op bord</button>
              <button type="button" class="btn btn-ghost btn-sm" data-del-owned="${escapeHtml(it.instance_id)}">Verwijder</button>
            </div>
          </article>`;
        })
        .join("");

      container.innerHTML = barHtml + cardsHtml;
      return;
    }

    if (heading) heading.textContent = "1. Keuze-Advies (Items, Skills & Shops)";
    if (hint) {
      hint.innerHTML =
        'Detecteert automatisch of via <kbd>F8</kbd> / <kbd>F9</kbd> aangeboden <strong>items</strong>, <strong>skills</strong> en <strong>shops</strong>, of zoek rechts handmatig.';
    }

    const itemRecs = data.recommendations || [];
    const skillRecs = data.skill_recommendations || [];
    const encRecs = data.encounter_recommendations || [];
    const upgAdvice = data.upgrade_advice || {};
    const upgRecs = upgAdvice.active ? upgAdvice.recommendations || [] : [];

    if (!itemRecs.length && !skillRecs.length && !encRecs.length && !upgAdvice.active) {
      container.innerHTML = `<div class="empty-state">
        Nog geen actieve keuzes. Open een shop, skill-keuze of encounter — of druk op <kbd>F8</kbd> / <kbd>F9</kbd>.
      </div>`;
      return;
    }

    const renderUpgradeSectionHtml = () => {
      if (!upgAdvice.active) return "";
      const isTransform = upgAdvice.mode === "transform";
      const headLabel = upgAdvice.label || "Upgrade een item";
      const trigTitle = upgAdvice.trigger_title ? `${escapeHtml(upgAdvice.trigger_title)} · ` : "";
      let sec = `<div class="choice-section-title">${isTransform ? "🔀 Transform-Advies" : "⚒️ Upgrade-Advies"}: ${trigTitle}${escapeHtml(headLabel)}</div>`;
      if (upgAdvice.is_leftmost) {
        sec += `<div class="upgrade-banner">↔️ <strong>Let op:</strong> zet het gekozen item eerst helemaal links op je bord vóór je de ${isTransform ? "transform" : "upgrade"} activeert.</div>`;
      }
      if (!upgRecs.length) {
        sec += `<div class="empty-state">Geen geschikt item in je bezit voor deze ${isTransform ? "transform" : "upgrade"}.</div>`;
        return sec;
      }
      sec += upgRecs
        .slice(0, 6)
        .map((u) => {
          const isBest = u.rank === 1 && u.score >= 55;
          const locLbl = u.section === "Player" ? "Op bord" : "In stash";
          const diffs = (u.stat_changes || [])
            .map((d) => `<span class="upgrade-diff-chip">${escapeHtml(d)}</span>`)
            .join("");
          const reasons = (u.reasons || []).map((rs) => `<li>${escapeHtml(rs)}</li>`).join("");
          return `<article class="offer-card ${isBest ? "best" : ""}">
            <div class="offer-top">
              <div class="offer-head-left">
                <img class="offer-art slots-${u.slots || 1}" src="/api/icons/${encodeURIComponent(u.template_id)}?v=3" alt="${escapeHtml(u.title)}" loading="lazy" decoding="async">
                <div class="offer-title-row">
                  <div class="offer-title">#${u.rank} ${escapeHtml(u.title)}</div>
                  <div class="offer-badges">
                    <span class="upgrade-tier-chip">${isTransform ? `🔀 ${escapeHtml(u.current_tier)}` : `${escapeHtml(u.current_tier)} → ${escapeHtml(u.next_tier)}`}</span>
                    <span class="tag-chip">${escapeHtml(locLbl)}</span>
                    <span class="tag-chip">${escapeHtml(u.size)}</span>
                  </div>
                </div>
              </div>
              <span class="verdict-badge ${verdictClass(u.verdict)}">${escapeHtml(u.verdict)}</span>
            </div>
            <div class="score-bar-wrap">
              <div class="score-bar"><div class="score-bar-fill" style="width:${u.score}%"></div></div>
              <span class="score-num">${u.score}/100</span>
            </div>
            ${diffs ? `<div class="upgrade-diff-row">${diffs}</div>` : ""}
            <ul class="offer-reasons">${reasons}</ul>
            ${
              st.mono_active || isTransform
                ? ""
                : `<div class="offer-actions">
                    <button type="button" class="btn btn-primary btn-sm" data-upgrade-owned="${escapeHtml(u.instance_id)}" data-upgrade-tier="${escapeHtml(u.next_tier)}">⬆️ Upgrade naar ${escapeHtml(u.next_tier)}</button>
                  </div>`
            }
          </article>`;
        })
        .join("");
      return sec;
    };

    let html = "";
    if (upgAdvice.active && upgAdvice.trigger_source === "pedestal") {
      html += renderUpgradeSectionHtml();
    }

    if (encRecs.length) {
      const allSteps = encRecs.every((e) => e.card_type === "TCardEncounterStep");
      html += `<div class="choice-section-title">${allSteps ? "🎭 Event-keuzes" : "🏬 Shops &amp; Encounters"} (${encRecs.length})</div>`;
      html += encRecs
        .map((e) => {
          const isBest = e.rank === 1 && e.score >= 55;
          const tags = (e.focus_tags || []).slice(0, 4).map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`).join("");
          const reasons = (e.reasons || []).map((rs) => `<li>${escapeHtml(rs)}</li>`).join("");
          const kindLabel = e.is_skill_vendor ? "Skill-shop" : e.is_shop ? "Winkel" : (e.is_upgrade_or_enchant || e.card_type === "TCardEncounterPedestal") ? "Pedestal" : (e.card_type === "TCardEncounterCombat" ? "Gevecht" : (e.card_type === "TCardEncounterStep" ? "Event-keuze" : "Event"));
          const bu = e.best_upgrade;
          const upgChip = bu
            ? bu.mode === "transform"
              ? `<div class="upgrade-diff-row"><span class="upgrade-tier-chip">🔀 Beste transform-doelwit: ${escapeHtml(bu.title)} (${escapeHtml(bu.current_tier)})</span></div>`
              : `<div class="upgrade-diff-row"><span class="upgrade-tier-chip">⚒️ Beste upgrade: ${escapeHtml(bu.title)} (${escapeHtml(bu.current_tier)} → ${escapeHtml(bu.next_tier)})</span></div>`
            : "";
          return `<article class="offer-card ${isBest ? "best" : ""}">
            <div class="offer-top">
              <div class="offer-head-left">
                <div class="encounter-badge">${e.is_skill_vendor ? "✨" : e.is_shop ? "🛒" : e.is_upgrade_or_enchant ? "⚒️" : "🎭"}</div>
                <div class="offer-title-row">
                  <div class="offer-title">#${e.rank} ${escapeHtml(e.title)}</div>
                  <div class="offer-badges">
                    <span class="tag-chip">${escapeHtml(kindLabel)}</span>
                    ${(e.focus_sizes || []).map((s) => `<span class="tag-chip">${escapeHtml(s)}</span>`).join("")}
                    ${tags}
                  </div>
                </div>
              </div>
              <span class="verdict-badge ${verdictClass(e.verdict)}">${escapeHtml(e.verdict)}</span>
            </div>
            <div class="score-bar-wrap">
              <div class="score-bar"><div class="score-bar-fill" style="width:${e.score}%"></div></div>
              <span class="score-num">${e.score}/100</span>
            </div>
            ${upgChip}
            <ul class="offer-reasons">${reasons}</ul>
            ${e.description ? `<p class="offer-tooltip">${escapeHtml(e.description)}</p>` : ""}
            <div class="offer-actions">
              <button type="button" class="btn btn-ghost btn-sm" data-remove-encounter="${escapeHtml(e.template_id)}">Verwijder</button>
            </div>
          </article>`;
        })
        .join("");
    }

    if (upgAdvice.active && upgAdvice.trigger_source !== "pedestal") {
      html += renderUpgradeSectionHtml();
    }

    if (skillRecs.length) {
      html += `<div class="choice-section-title">✨ Aangeboden Skills (${skillRecs.length})</div>`;
      html += skillRecs
        .map((s) => {
          const isBest = s.rank === 1 && s.score >= 55;
          const tip = (s.tooltips && s.tooltips[0]) || "";
          const tags = (s.tags || []).slice(0, 3).map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`).join("");
          const reasons = (s.reasons || []).map((rs) => `<li>${escapeHtml(rs)}</li>`).join("");
          return `<article class="offer-card ${isBest ? "best" : ""}">
            <div class="offer-top">
              <div class="offer-head-left">
                <img class="offer-art offer-art-skill" src="/api/skill-icons/${encodeURIComponent(s.template_id)}" alt="${escapeHtml(s.title)}" loading="lazy" decoding="async">
                <div class="offer-title-row">
                  <div class="offer-title">#${s.rank} ${escapeHtml(s.title)}</div>
                  <div class="offer-badges">
                    <span class="tag-chip">${escapeHtml(s.starting_tier || "Bronze")}</span>
                    ${s.synergy_delta > 0 ? `<span class="tag-chip">+${s.synergy_delta} bordscore</span>` : ""}
                    ${tags}
                  </div>
                </div>
              </div>
              <span class="verdict-badge ${verdictClass(s.verdict)}">${escapeHtml(s.verdict)}</span>
            </div>
            <div class="score-bar-wrap">
              <div class="score-bar"><div class="score-bar-fill" style="width:${s.score}%"></div></div>
              <span class="score-num">${s.score}/100</span>
            </div>
            <ul class="offer-reasons">${reasons}</ul>
            ${tip ? `<p class="offer-tooltip">${escapeHtml(tip)}</p>` : ""}
            <div class="offer-actions">
              <button type="button" class="btn btn-primary btn-sm" data-pick-skill="${escapeHtml(s.template_id)}">+ Neem skill</button>
              <button type="button" class="btn btn-ghost btn-sm" data-remove-skill="${escapeHtml(s.template_id)}">Verwijder</button>
            </div>
          </article>`;
        })
        .join("");
    }

    if (itemRecs.length) {
      if (encRecs.length || skillRecs.length) {
        html += `<div class="choice-section-title">🛍️ Aangeboden Items (${itemRecs.length})</div>`;
      }
      html += itemRecs
        .map((r) => {
          const isBest = r.rank === 1 && r.score >= 55;
          const tip = (r.tooltips && r.tooltips[0]) || "";
          const tags = (r.tags || []).slice(0, 3).map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`).join("");
          const reasons = (r.reasons || []).map((rs) => `<li>${escapeHtml(rs)}</li>`).join("");
          const previewActive = previewOfferId === r.template_id;
          return `<article class="offer-card ${isBest ? "best" : ""}">
            <div class="offer-top">
              <div class="offer-head-left">
                <img class="offer-art slots-${r.slots || 1}" src="/api/icons/${encodeURIComponent(r.template_id)}?v=3" alt="${escapeHtml(r.title)}" loading="lazy" decoding="async">
                <div class="offer-title-row">
                  <div class="offer-title">#${r.rank} ${escapeHtml(r.title)}</div>
                  <div class="offer-badges">
                    ${enchBadgeHtml(r.enchantment)}
                    <span class="tag-chip">${escapeHtml(r.size)} (${r.slots} slot${r.slots > 1 ? "s" : ""})</span>
                    ${tags}
                  </div>
                </div>
              </div>
              <span class="verdict-badge ${verdictClass(r.verdict)}">${escapeHtml(r.verdict)}</span>
            </div>
            <div class="score-bar-wrap">
              <div class="score-bar"><div class="score-bar-fill" style="width:${r.score}%"></div></div>
              <span class="score-num">${r.score}/100</span>
            </div>
            <ul class="offer-reasons">${reasons}</ul>
            ${tip ? `<p class="offer-tooltip">${escapeHtml(tip)}</p>` : ""}
            <div class="offer-actions">
              <button type="button" class="btn btn-primary btn-sm" data-buy="${escapeHtml(r.template_id)}">Gekocht ✓</button>
              <button type="button" class="btn btn-secondary btn-sm" data-preview="${escapeHtml(r.template_id)}">
                ${previewActive ? "Stop preview" : "Bekijk op bord"}
              </button>
              <button type="button" class="btn btn-ghost btn-sm" data-remove-offer="${escapeHtml(r.template_id)}">Verwijder</button>
            </div>
          </article>`;
        })
        .join("");
    }

    container.innerHTML = html;
  }

  function renderBoard(data) {
    const st = data.state;
    let opt = data.optimization;
    let previewTitle = "";

    if (previewOfferId) {
      const rec = (data.recommendations || []).find((r) => r.template_id === previewOfferId);
      if (rec && rec.preview_board) {
        opt = rec.preview_board;
        previewTitle = rec.title;
      } else {
        previewOfferId = null;
      }
    }

    const banner = $("preview-banner");
    if (previewTitle) {
      banner.hidden = false;
      $("preview-item-name").textContent = previewTitle;
    } else {
      banner.hidden = true;
    }

    const optBanner = $("opt-banner");
    if (optBanner) {
      if (showOptBanner && !previewTitle) {
        const poolTotal = (opt.board_pool_count || 0) + (opt.stash_pool_count || 0);
        if (!poolTotal) {
          $("opt-banner-text").textContent = "Voeg eerst items toe op je bord of in je stash om te optimaliseren.";
          $("btn-apply-opt").hidden = true;
        } else {
          const delta = Number(opt.score_delta || 0);
          const diffTxt =
            delta > 0
              ? `+${delta.toFixed(1)} t.o.v. huidig bord`
              : opt.has_changes
                ? "betere volgorde / wissel"
                : "je huidige bord is al optimaal";
          const swapNote =
            opt.swap_suggestions && opt.swap_suggestions.length
              ? ` · ${opt.swap_suggestions[0]}`
              : "";
          $("opt-banner-text").textContent =
            `Beste plaatsing uit ${opt.board_pool_count || 0} bord + ${opt.stash_pool_count || 0} stash items: score ${opt.score} (${diffTxt})${swapNote}`;
          $("btn-apply-opt").hidden = !(opt.has_changes && (opt.recommended_board || []).length > 0);
        }
        optBanner.hidden = false;
      } else {
        optBanner.hidden = true;
      }
    }

    const items =
      boardMode === "optimized" || previewTitle
        ? opt.recommended_board || []
        : st.board || [];
    const stash =
      boardMode === "optimized" || previewTitle
        ? opt.recommended_stash || []
        : st.stash || [];

    const maxSlots = opt.max_slots || st.max_board_slots || 10;
    const usedSlots = items.reduce((acc, it) => acc + (it.slots || 1), 0);
    $("board-slots-count").textContent = usedSlots;
    $("board-max-slots").textContent = maxSlots;
    $("board-score-summary").textContent =
      `Totale bordscore: ${opt.score} (Positie: ${opt.positional_score} · Synergie: ${opt.synergy_score})`;

    const sizeSel = $("board-size-select");
    if (sizeSel) {
      sizeSel.options[0].textContent = `Auto (${st.max_board_slots || 4} slots)`;
      sizeSel.value = st.manual_max_slots ? String(st.manual_max_slots) : "0";
    }

    const slotsEl = $("board-slots");
    const totalSlots = 10;
    const clampedMax = Math.max(1, Math.min(totalSlots, maxSlots));
    const lockedSide = Math.max(0, Math.floor((totalSlots - clampedMax) / 2));
    const activeStart = lockedSide;
    const activeEnd = activeStart + clampedMax;
    slotsEl.style.setProperty("--board-slots", String(totalSlots));
    const slotEffects = st.slot_effects && typeof st.slot_effects === "object" ? st.slot_effects : {};

    const renderBoardCardHtml = (it) => {
      const span = Math.max(1, Math.min(3, it.slots || 1));
      const tip = (it.tooltips && it.tooltips.join(" | ")) || "";
      const cd = it.cooldown_ms ? `${(it.cooldown_ms / 1000).toFixed(1)}s` : "Passief";
      const isSim = String(it.instance_id || "").startsWith("sim_");
      const tierOpts = TIERS.map(
        (t) => `<option value="${t}" ${it.tier === t ? "selected" : ""}>${t}</option>`
      ).join("");

      const curEnch = it.enchantment || "";
      const isFromStash = (boardMode === "optimized" || Boolean(previewTitle)) && !isSim && it.section === "Storage";
      const fromStashCls = isFromStash ? " from-stash" : "";
      const fromStashBadge = isFromStash ? `<span class="stash-origin-badge">↑ Uit stash</span>` : "";
      const enchCls = curEnch ? ` has-ench ench-card-${escapeHtml(curEnch)}` : "";
      const selEnchCls = curEnch ? ` ench-active ench-${escapeHtml(curEnch)}` : "";

      return `<div class="board-card tier-${escapeHtml(it.tier || "Bronze")}${enchCls}${fromStashCls}" style="grid-column: span ${span};" title="${escapeHtml(tip)}">
        <div class="board-card-head">
          <span class="board-card-title">${escapeHtml(it.title)}</span>
          ${
            isSim
              ? `<span class="tag-chip">Nieuw</span>`
              : `<button type="button" class="icon-btn" data-del-owned="${escapeHtml(it.instance_id)}" title="Verwijder item">✕</button>`
          }
        </div>
        <img class="board-card-art" src="/api/icons/${encodeURIComponent(it.template_id)}?v=3" alt="${escapeHtml(it.title)}" loading="lazy" decoding="async">
        <div class="board-card-meta">${fromStashBadge}${enchBadgeHtml(curEnch)}${escapeHtml(it.size)} · ${cd} · ${(it.tags || []).slice(0, 2).join(", ")}</div>
        ${
          isSim
            ? ""
            : `<div class="board-card-controls">
                <div class="board-card-controls-row">
                  <select class="tier-select" data-tier-owned="${escapeHtml(it.instance_id)}" aria-label="Tier">${tierOpts}</select>
                  <button type="button" class="icon-btn" data-move-section="${escapeHtml(it.instance_id)}" data-target-section="Storage" title="Naar stash">↓ Stash</button>
                </div>
                <div class="board-card-enchant-row">
                  <select class="enchant-select${selEnchCls}" data-enchant-owned="${escapeHtml(it.instance_id)}" aria-label="Enchantment voor ${escapeHtml(it.title)}">${enchOptionsHtml(curEnch, it.available_enchantments)}</select>
                </div>
              </div>`
        }
      </div>`;
    };

    const renderEmptySlotHtml = (localIdx, globalIdx = localIdx) => {
      const se = slotEffects[String(localIdx)] || "";
      const seLbl = se ? SLOT_EFFECT_LABELS[se] || se : "";
      const badge = se ? `<span class="empty-slot-eff">${escapeHtml(seLbl)}</span>` : "";
      return `<div class="empty-slot${se ? " has-slot-eff" : ""}">Slot ${globalIdx + 1}${badge}</div>`;
    };

    const renderLockedSlotHtml = (globalIdx) =>
      `<div class="empty-slot locked" aria-disabled="true" title="Slot ${globalIdx + 1} is nog vergrendeld">
        <span class="locked-slot-icon" aria-hidden="true">🔒</span>
        <span>Slot ${globalIdx + 1}</span>
      </div>`;

    const grid = new Array(clampedMax).fill(null);
    const overflow = [];

    if (boardMode === "optimized" || previewTitle) {
      const unplaced = [];
      for (const it of items) {
        const span = Math.max(1, Math.min(clampedMax, it.slots || 1));
        const s0 = Number.isInteger(it.slot_start) ? it.slot_start : -1;
        let placed = false;
        if (s0 >= 0 && s0 + span <= clampedMax) {
          let free = true;
          for (let k = s0; k < s0 + span; k++) {
            if (grid[k] !== null) {
              free = false;
              break;
            }
          }
          if (free) {
            grid[s0] = { it, span };
            for (let k = s0 + 1; k < s0 + span; k++) grid[k] = "CONT";
            placed = true;
          }
        }
        if (!placed) unplaced.push({ it, span });
      }
      for (const { it, span } of unplaced) {
        let fitted = false;
        for (let s = 0; s <= clampedMax - span; s++) {
          let free = true;
          for (let k = s; k < s + span; k++) {
            if (grid[k] !== null) {
              free = false;
              break;
            }
          }
          if (free) {
            grid[s] = { it, span };
            for (let k = s + 1; k < s + span; k++) grid[k] = "CONT";
            fitted = true;
            break;
          }
        }
        if (!fitted) overflow.push(it);
      }
    } else {
      const fitsRange = (minSlot, maxSlot) => {
        const used = new Set();
        for (const it of items) {
          const span = Math.max(1, Math.min(clampedMax, it.slots || 1));
          const sock = it.socket;
          if (!Number.isInteger(sock) || sock < minSlot || sock + span > maxSlot) {
            return false;
          }
          for (let k = sock; k < sock + span; k++) {
            if (used.has(k)) return false;
            used.add(k);
          }
        }
        return true;
      };
      const useDirectGlobal = fitsRange(activeStart, activeEnd);
      const useLocalOffset = !useDirectGlobal && fitsRange(0, clampedMax);
      let cursor = 0;
      for (const it of items) {
        const span = Math.max(1, Math.min(clampedMax, it.slots || 1));
        let localStart = -1;
        if (useDirectGlobal) {
          localStart = it.socket - activeStart;
        } else if (useLocalOffset) {
          localStart = it.socket;
        } else {
          for (let s = cursor; s <= clampedMax - span; s++) {
            let free = true;
            for (let k = s; k < s + span; k++) {
              if (grid[k] !== null) {
                free = false;
                break;
              }
            }
            if (free) {
              localStart = s;
              break;
            }
          }
        }
        if (localStart >= 0 && localStart + span <= clampedMax) {
          grid[localStart] = { it, span };
          for (let k = localStart + 1; k < localStart + span; k++) grid[k] = "CONT";
          cursor = Math.max(cursor, localStart + span);
        } else {
          overflow.push(it);
        }
      }
    }

    let boardInnerHtml = "";
    for (let g = 0; g < activeStart; g++) {
      boardInnerHtml += renderLockedSlotHtml(g);
    }
    for (let s = 0; s < clampedMax; s++) {
      const cell = grid[s];
      if (cell === "CONT") continue;
      if (cell === null) {
        boardInnerHtml += renderEmptySlotHtml(s, activeStart + s);
      } else {
        boardInnerHtml += renderBoardCardHtml(cell.it);
      }
    }
    for (let g = activeEnd; g < totalSlots; g++) {
      boardInnerHtml += renderLockedSlotHtml(g);
    }
    for (const extraIt of overflow) {
      boardInnerHtml += renderBoardCardHtml(extraIt);
    }
    slotsEl.innerHTML = boardInnerHtml;

    const slotEffEl = $("board-slot-effects");
    if (slotEffEl) {
      slotEffEl.style.setProperty("--board-slots", String(totalSlots));
      const cells = [];
      for (let g = 0; g < totalSlots; g++) {
        if (g < activeStart || g >= activeEnd) {
          cells.push(
            `<div class="slot-effect-cell locked"><select class="slot-effect-select" disabled aria-label="Bordvak ${g + 1} vergrendeld"><option>🔒 Vak ${g + 1}</option></select></div>`
          );
        } else {
          const localIdx = g - activeStart;
          const curEff = slotEffects[String(localIdx)] || "";
          const cls = curEff
            ? curEff.startsWith("Note_")
              ? " has-slot-eff slot-eff-Note"
              : ` has-slot-eff slot-eff-${escapeHtml(curEff)}`
            : "";
          cells.push(
            `<div class="slot-effect-cell"><select class="slot-effect-select${cls}" data-slot-effect="${localIdx}" aria-label="Bordvak ${g + 1} enchant">${slotEffectOptionsHtml(localIdx, curEff, g)}</select></div>`
          );
        }
      }
      slotEffEl.innerHTML = cells.join("");
    }

    // Explanations
    const expList = $("explanations-list");
    const notes = [...(opt.swap_suggestions || []), ...(opt.explanations || [])];
    if (!notes.length) {
      expList.innerHTML = `<li class="muted">Geen specifieke positie-regels actief voor deze combinatie.</li>`;
    } else {
      expList.innerHTML = notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("");
    }

    // Stash
    $("stash-count").textContent = stash.length;
    const stashEl = $("stash-list");
    if (!stash.length) {
      stashEl.innerHTML = `<span class="muted">Leeg</span>`;
    } else {
      stashEl.innerHTML = stash
        .map((it) => {
          const isSim = String(it.instance_id || "").startsWith("sim_");
          const curEnch = it.enchantment || "";
          const selEnchCls = curEnch ? ` ench-active ench-${escapeHtml(curEnch)}` : "";
          return `<span class="stash-chip">
            <img class="mini-icon" src="/api/icons/${encodeURIComponent(it.template_id)}?v=3" alt="" loading="lazy" decoding="async">
            ${enchBadgeHtml(curEnch)}
            <strong>${escapeHtml(it.title)}</strong>
            <span class="sugg-meta">(${escapeHtml(it.tier)} · ${it.slots}s)</span>
            ${
              isSim
                ? ""
                : `<select class="enchant-select${selEnchCls}" data-enchant-owned="${escapeHtml(it.instance_id)}" aria-label="Enchantment voor ${escapeHtml(it.title)}">${enchOptionsHtml(curEnch, it.available_enchantments)}</select>
                   <button type="button" class="icon-btn" data-move-section="${escapeHtml(it.instance_id)}" data-target-section="Player" title="Zet op bord">↑ Bord</button>
                   <button type="button" class="icon-btn" data-del-owned="${escapeHtml(it.instance_id)}" title="Verwijder">✕</button>`
            }
          </span>`;
        })
        .join("");
    }

    // Skills & recent events
    const skEl = $("skills-list");
    skEl.innerHTML = (st.skills || []).length
      ? st.skills
          .map((s) => {
            const tip = (s.tooltips && s.tooltips.join(" | ")) || "Niet-gekoppelde skill uit log";
            const cls = s.resolved ? "resolved" : "unresolved";
            const delKey = s.instance_id || s.template_id || "";
            const iconHtml =
              s.resolved && s.template_id
                ? `<img class="skill-chip-icon" src="/api/skill-icons/${encodeURIComponent(s.template_id)}" alt="" loading="lazy" decoding="async">`
                : `<span>✨</span>`;
            return `<span class="skill-chip ${cls}" title="${escapeHtml(tip)}">
              ${iconHtml}
              <span>${escapeHtml(s.title)}</span>
              <button type="button" class="icon-btn" data-del-skill="${escapeHtml(delKey)}" title="Verwijder skill">✕</button>
            </span>`;
          })
          .join("")
      : `<span class="muted">Geen skills (voeg toe via zoekbalk rechtsboven)</span>`;

    const evEl = $("events-list");
    evEl.innerHTML = (st.recent_events || [])
      .slice(0, 6)
      .map((e) => `<div>${escapeHtml(e)}</div>`)
      .join("");
  }

  function renderBuilds(data) {
    const meta = data.builds_meta || {};
    const fetched = meta.fetched_at ? meta.fetched_at.slice(0, 16).replace("T", " ") : "nooit";
    $("builds-meta-text").textContent = meta.refreshing
      ? "Bezig met ophalen van bazaar-builds.net..."
      : `Bron: bazaar-builds.net · ${meta.count || 0} builds gecachet (${fetched})`;

    const grid = $("builds-grid");
    const builds = data.matched_builds || [];
    if (!builds.length) {
      grid.innerHTML = `<div class="empty-state">Nog geen meta builds geladen. Klik op '🔄 Meta Builds' om op te halen.</div>`;
      return;
    }

    grid.innerHTML = builds
      .map((b) => {
        const matchedPills = (b.matched || [])
          .map(
            (m) =>
              `<span class="item-pill item-matched"><img class="pill-icon" src="/api/icons/${encodeURIComponent(m.template_id)}?v=3" alt="" loading="lazy" decoding="async">✓ ${escapeHtml(m.title)}</span>`
          )
          .join("");
        const missingPills = (b.missing || [])
          .map(
            (m) =>
              `<span class="item-pill item-missing"><img class="pill-icon" src="/api/icons/${encodeURIComponent(m.template_id)}?v=3" alt="" loading="lazy" decoding="async">${escapeHtml(m.title)}</span>`
          )
          .join("");
        const thumb = b.image_url
          ? `<img class="build-thumb" src="${escapeHtml(b.image_url)}" alt="${escapeHtml(b.title)}" data-lightbox-img="${escapeHtml(b.image_url)}" data-lightbox-title="${escapeHtml(b.title)}" data-lightbox-caption="${escapeHtml(b.quote || "")}" loading="lazy">`
          : "";
        return `<article class="build-card">
          <div class="build-head">
            <div>
              <h3 class="build-title">${escapeHtml(b.title)}</h3>
              <div class="build-meta">${escapeHtml(b.hero)} · ${escapeHtml(b.archetype || "Build")} · ${escapeHtml(b.date || "")}</div>
            </div>
            <span class="verdict-badge ${b.match_count > 0 ? "verdict-best" : "verdict-situational"}">
              ${b.match_count}/${b.total_items} (${b.match_pct}%)
            </span>
          </div>
          ${thumb}
          <div class="build-items">${matchedPills}${missingPills}</div>
          <div class="build-foot">
            <span class="muted">${escapeHtml((b.quote || "").slice(0, 85))}</span>
            <a href="${escapeHtml(b.url)}" target="_blank" rel="noopener">Open build ↗</a>
          </div>
        </article>`;
      })
      .join("");
  }

  function renderSettingsDebug(data) {
    const sys = data.system || {};
    const dbg = data.ocr_debug || {};
    $("dbg-db-path").textContent = `${sys.db_path || "-"} (${sys.gamedata_loaded ? "geladen" : "NIET gevonden"})`;
    $("dbg-game-dir").textContent = sys.game_data_dir || "Niet gedetecteerd (SVG fallback)";
    $("dbg-log-path").textContent = sys.player_log_path || "-";
    $("dbg-items-count").textContent = `${sys.items_count || 0} items · ${sys.skills_count || 0} skills`;
    $("dbg-ocr-info").textContent = dbg.last_scan_info || "Nog niet gescand";

    const monoToggle = $("mono-capture-toggle");
    if (monoToggle) {
      monoToggle.checked = sys.mono_capture_enabled !== false;
    }
    const monoDetail = $("dbg-mono-detail");
    if (monoDetail && sys.mono) {
      const m = sys.mono;
      monoDetail.textContent = `Status: ${m.label || "-"}${m.detail ? ` (${m.detail})` : ""} · Snapshots: ${m.snapshots_received || 0}`;
    }

    const capSel = $("capture-target-select");
    const monitors = sys.monitors || [];
    const currentTarget = sys.capture_target === "auto" || !sys.capture_target ? "primary" : sys.capture_target;
    const opts = [`<option value="primary">Hoofdscherm (altijd primair scherm)</option>`];
    for (const m of monitors) {
      opts.push(`<option value="monitor:${m.index}">${escapeHtml(m.label)}</option>`);
    }
    capSel.innerHTML = opts.join("");
    capSel.value = currentTarget;

    const lines = (dbg.raw_lines || []).map((l) => `[y=${l.y}] ${l.text}`).join("\n");
    $("ocr-raw-lines").textContent = lines || "Geen OCR-regels.";

    const imgEl = $("ocr-preview-img");
    const noImg = $("ocr-no-img");
    if (dbg.has_capture) {
      imgEl.src = `/api/last-capture.png?t=${Date.now()}`;
      imgEl.hidden = false;
      noImg.hidden = true;
    } else {
      imgEl.hidden = true;
      noImg.hidden = false;
    }
  }

  function fmtNum(n) {
    return Number(n || 0).toLocaleString("nl-NL");
  }

  function renderRunDamageBarSvg(history) {
    if (!history.length) return `<p class="muted">Nog geen gevechten.</p>`;
    const width = 460;
    const height = 140;
    const padL = 8;
    const padR = 8;
    const padT = 18;
    const padB = 22;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const maxDmg = Math.max(10, ...history.map((f) => (f.player_totals || {}).total_damage || 0));
    const slotW = plotW / history.length;
    const barW = Math.max(10, Math.min(34, slotW * 0.68));

    const bars = history
      .map((f, i) => {
        const dmg = (f.player_totals || {}).total_damage || 0;
        const dps = (f.player_totals || {}).dps || 0;
        const h = Math.max(3, Math.round((dmg / maxDmg) * plotH));
        const x = padL + i * slotW + (slotW - barW) / 2;
        const y = padT + plotH - h;
        const color = f.won ? "#4cc38a" : "#ef6464";
        return `<g>
          <title>Dag ${f.day} · ${escapeHtml(f.opponent_name || "")}: ${fmtNum(dmg)} dmg (${dps} DPS)</title>
          <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h}" rx="3" fill="${color}" opacity="0.88" />
          <text x="${(x + barW / 2).toFixed(1)}" y="${(y - 4).toFixed(1)}" text-anchor="middle" fill="#9fb0c8" font-size="9">${fmtNum(dmg)}</text>
          <text x="${(x + barW / 2).toFixed(1)}" y="${height - 5}" text-anchor="middle" fill="#9fb0c8" font-size="9">D${f.day}</text>
        </g>`;
      })
      .join("");

    return `<svg class="combat-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="Damage per gevecht">
      <line x1="${padL}" y1="${padT + plotH}" x2="${width - padR}" y2="${padT + plotH}" stroke="rgba(255,255,255,0.12)" stroke-width="1" />
      ${bars}
    </svg>`;
  }

  function renderTimelineSvg(fight) {
    const tl = fight.timeline || [];
    if (tl.length < 2) {
      return `<p class="muted" style="margin:6px 0">Te kort gevecht voor timeline-grafiek.</p>`;
    }
    const width = 460;
    const height = 165;
    const padL = 38;
    const padR = 12;
    const padT = 14;
    const padB = 22;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const maxT = Math.max(0.5, tl[tl.length - 1].t || fight.duration_s || 1);

    const vals = [];
    for (const pt of tl) {
      if (pt.p_hp !== null && pt.p_hp !== undefined) vals.push(pt.p_hp + (pt.p_sh || 0));
      if (pt.o_hp !== null && pt.o_hp !== undefined) vals.push(pt.o_hp + (pt.o_sh || 0));
    }
    const maxY = Math.max(100, fight.player_health_max || 0, fight.opponent_health_max || 0, ...vals);
    const xOf = (t) => (padL + (t / maxT) * plotW).toFixed(1);
    const yOf = (v) => (padT + plotH - (Math.max(0, v) / maxY) * plotH).toFixed(1);

    const pathFor = (getter) => {
      const pts = tl
        .map((pt) => ({ t: pt.t || 0, v: getter(pt) }))
        .filter((p) => p.v !== null && p.v !== undefined);
      if (pts.length < 2) return "";
      return pts.map((p, idx) => `${idx === 0 ? "M" : "L"}${xOf(p.t)},${yOf(p.v)}`).join(" ");
    };

    const pHpPath = pathFor((p) => p.p_hp);
    const oHpPath = pathFor((p) => p.o_hp);
    const pShPath = pathFor((p) => (p.p_sh > 0 ? p.p_sh : null));
    const oShPath = pathFor((p) => (p.o_sh > 0 ? p.o_sh : null));

    const sandX =
      fight.sandstorm_s !== null && fight.sandstorm_s !== undefined && fight.sandstorm_s <= maxT
        ? `<line x1="${xOf(fight.sandstorm_s)}" y1="${padT}" x2="${xOf(fight.sandstorm_s)}" y2="${padT + plotH}" stroke="#eab308" stroke-dasharray="3 3" stroke-width="1.2" />
           <text x="${xOf(fight.sandstorm_s)}" y="${padT + 10}" text-anchor="middle" fill="#eab308" font-size="9">🌪️ ${fight.sandstorm_s}s</text>`
        : "";

    return `
      <svg class="combat-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="HP en Shield timeline">
        <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${padT + plotH}" stroke="rgba(255,255,255,0.14)" />
        <line x1="${padL}" y1="${padT + plotH}" x2="${width - padR}" y2="${padT + plotH}" stroke="rgba(255,255,255,0.14)" />
        <text x="${padL - 4}" y="${padT + 8}" text-anchor="end" fill="#9fb0c8" font-size="9">${fmtNum(maxY)}</text>
        <text x="${padL - 4}" y="${padT + plotH}" text-anchor="end" fill="#9fb0c8" font-size="9">0</text>
        <text x="${padL}" y="${height - 5}" text-anchor="start" fill="#9fb0c8" font-size="9">0s</text>
        <text x="${(padL + plotW / 2).toFixed(1)}" y="${height - 5}" text-anchor="middle" fill="#9fb0c8" font-size="9">${(maxT / 2).toFixed(1)}s</text>
        <text x="${width - padR}" y="${height - 5}" text-anchor="end" fill="#9fb0c8" font-size="9">${maxT.toFixed(1)}s</text>
        ${sandX}
        ${pShPath ? `<path d="${pShPath}" fill="none" stroke="#38bdf8" stroke-width="1.5" stroke-dasharray="4 3" />` : ""}
        ${oShPath ? `<path d="${oShPath}" fill="none" stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="4 3" />` : ""}
        ${oHpPath ? `<path d="${oHpPath}" fill="none" stroke="#ef6464" stroke-width="2.2" />` : ""}
        ${pHpPath ? `<path d="${pHpPath}" fill="none" stroke="#4cc38a" stroke-width="2.4" />` : ""}
      </svg>
      <div class="dmg-mix-legend" style="margin-top:4px;margin-bottom:0">
        <span><span class="legend-dot" style="background:#4cc38a"></span>Jouw HP</span>
        <span><span class="legend-dot" style="background:#ef6464"></span>Tegenstander HP</span>
        <span><span class="legend-dot" style="background:#38bdf8"></span>Jouw Shield</span>
        <span><span class="legend-dot" style="background:#f59e0b"></span>Tegenstander Shield</span>
      </div>`;
  }

  function renderCardBadgesHtml(c) {
    const out = [];
    if (c.damage > 0) out.push(`<span class="cstat-pill cstat-dmg">⚔️ ${fmtNum(c.damage)} dmg</span>`);
    if (c.burn > 0) out.push(`<span class="cstat-pill cstat-burn">🔥 ${fmtNum(c.burn)} burn</span>`);
    if (c.poison > 0) out.push(`<span class="cstat-pill cstat-poison">☠️ ${fmtNum(c.poison)} psn</span>`);
    if (c.heal > 0) out.push(`<span class="cstat-pill cstat-heal">💚 ${fmtNum(c.heal)} heal</span>`);
    if (c.regen > 0) out.push(`<span class="cstat-pill cstat-heal">🌿 ${fmtNum(c.regen)} regen</span>`);
    if (c.shield > 0) out.push(`<span class="cstat-pill cstat-shield">🛡️ ${fmtNum(c.shield)} sh</span>`);
    if (c.haste > 0) out.push(`<span class="cstat-pill cstat-util">⚡ Haste ${c.haste}</span>`);
    if (c.slow > 0) out.push(`<span class="cstat-pill cstat-util">🕸️ Slow ${c.slow}</span>`);
    if (c.freeze > 0) out.push(`<span class="cstat-pill cstat-util">❄️ Freeze ${c.freeze}</span>`);
    if (c.uses > 0) out.push(`<span class="cstat-pill">${c.uses}x</span>`);
    return out.join("");
  }

  function formatCombatPreviewMeta(c) {
    const parts = [c.card_type === "Skill" ? "Skill" : "Item"];
    if (c.share_pct) parts.push(`${c.share_pct}% aandeel`);
    if (c.damage > 0) parts.push(`${fmtNum(c.damage)} dmg`);
    if (c.burn > 0) parts.push(`${fmtNum(c.burn)} burn`);
    if (c.poison > 0) parts.push(`${fmtNum(c.poison)} psn`);
    if (c.heal > 0) parts.push(`${fmtNum(c.heal)} heal`);
    if (c.regen > 0) parts.push(`${fmtNum(c.regen)} regen`);
    if (c.shield > 0) parts.push(`${fmtNum(c.shield)} sh`);
    if (c.uses > 0) parts.push(`${c.uses}x gebruikt`);
    return parts.join(" · ");
  }

  function positionCombatPreview(triggerEl, previewEl) {
    if (!triggerEl || !previewEl) return;
    const rect = triggerEl.getBoundingClientRect();
    const prevRect = previewEl.getBoundingClientRect();
    const margin = 10;
    const gap = 10;

    let left = rect.right + gap;
    if (left + prevRect.width > window.innerWidth - margin) {
      left = rect.left - prevRect.width - gap;
    }
    if (left < margin) {
      left = Math.max(margin, Math.min(window.innerWidth - prevRect.width - margin, rect.left + (rect.width - prevRect.width) / 2));
    }

    let top = rect.top + (rect.height - prevRect.height) / 2;
    top = Math.max(margin, Math.min(window.innerHeight - prevRect.height - margin, top));

    previewEl.style.left = `${Math.round(left)}px`;
    previewEl.style.top = `${Math.round(top)}px`;
  }

  function showCombatPreview(triggerEl) {
    const previewEl = $("combat-card-preview");
    const imgEl = $("combat-preview-img");
    const titleEl = $("combat-preview-title");
    const metaEl = $("combat-preview-meta");
    if (!previewEl || !imgEl || !titleEl || !metaEl || !triggerEl) return;

    const imgUrl = triggerEl.getAttribute("data-preview-img");
    if (!imgUrl) return;

    clearTimeout(combatPreviewHideTimer);
    combatPreviewHideTimer = null;

    if (activeCombatPreviewTrigger && activeCombatPreviewTrigger !== triggerEl) {
      activeCombatPreviewTrigger.removeAttribute("aria-describedby");
    }

    const kind = triggerEl.getAttribute("data-preview-kind") || "Item";
    const title = triggerEl.getAttribute("data-preview-title") || "";
    const meta = triggerEl.getAttribute("data-preview-meta") || "";

    imgEl.classList.toggle("is-skill", kind === "Skill");
    if (imgEl.getAttribute("src") !== imgUrl) {
      imgEl.setAttribute("src", imgUrl);
    }
    imgEl.alt = title;
    titleEl.textContent = title;
    metaEl.textContent = meta;
    metaEl.hidden = !meta;

    if (typeof previewEl.showPopover === "function") {
      try {
        if (!previewEl.matches(":popover-open")) {
          previewEl.showPopover();
        }
      } catch (_) {
        previewEl.classList.add("is-open");
      }
    } else {
      previewEl.classList.add("is-open");
    }

    activeCombatPreviewTrigger = triggerEl;
    triggerEl.setAttribute("aria-describedby", "combat-card-preview");
    positionCombatPreview(triggerEl, previewEl);

    imgEl.onload = () => {
      if (activeCombatPreviewTrigger === triggerEl) {
        positionCombatPreview(triggerEl, previewEl);
      }
    };
  }

  function hideCombatPreview() {
    clearTimeout(combatPreviewHideTimer);
    combatPreviewHideTimer = null;
    if (activeCombatPreviewTrigger) {
      activeCombatPreviewTrigger.removeAttribute("aria-describedby");
      activeCombatPreviewTrigger = null;
    }
    const previewEl = $("combat-card-preview");
    if (!previewEl) return;
    if (typeof previewEl.hidePopover === "function") {
      try {
        if (previewEl.matches(":popover-open")) {
          previewEl.hidePopover();
        }
      } catch (_) {}
    }
    previewEl.classList.remove("is-open");
  }

  function scheduleHideCombatPreview() {
    clearTimeout(combatPreviewHideTimer);
    combatPreviewHideTimer = setTimeout(hideCombatPreview, 90);
  }

  function renderCombatLog(data) {
    const combat = data.combat || {};
    const history = combat.history || [];
    const ms = combat.match_stats || {};
    const kpiGrid = $("combat-kpi-grid");
    const overviewRow = $("combat-overview-row");
    const listEl = $("combat-fights-list");
    if (!kpiGrid || !listEl) return;

    const combatKey = `${combat.version ?? history.length}|${history.length}|${combatFilter}`;
    if (combatKey === lastCombatLogRenderKey) return;
    lastCombatLogRenderKey = combatKey;

    $("combat-meta-text").textContent = history.length
      ? `${ms.fights || 0} gevechten · ${ms.wins || 0} W / ${ms.losses || 0} V (${ms.win_rate_pct || 0}%) · Gem. ${ms.avg_duration_s || 0}s · ${ms.avg_dps || 0} DPS`
      : "Live damage, burn, poison, heal, shield, DPS en gevechtstimelines per ronde.";

    if (!history.length) {
      kpiGrid.innerHTML = "";
      overviewRow.hidden = true;
      overviewRow.innerHTML = "";
      listEl.innerHTML = `<div class="empty-state">Start een gevecht om live schade-, heal-, burn- en matchstatistieken te zien.</div>`;
      return;
    }

    kpiGrid.innerHTML = `
      <div class="combat-kpi-card" style="--kpi-accent:#4cc38a">
        <div class="combat-kpi-lbl">Winrate &amp; Record</div>
        <div class="combat-kpi-val">${ms.win_rate_pct || 0}%</div>
        <div class="combat-kpi-sub">PvP ${ms.pvp_wins || 0}-${ms.pvp_losses || 0} · PvE ${ms.pve_wins || 0}-${ms.pve_losses || 0}</div>
      </div>
      <div class="combat-kpi-card" style="--kpi-accent:#ef4444">
        <div class="combat-kpi-lbl">Totale Damage</div>
        <div class="combat-kpi-val">${fmtNum(ms.total_damage)}</div>
        <div class="combat-kpi-sub">Direct ${fmtNum(ms.damage)} · Piek ${ms.best_dps || 0} DPS</div>
      </div>
      <div class="combat-kpi-card" style="--kpi-accent:#f97316">
        <div class="combat-kpi-lbl">Burn &amp; Poison</div>
        <div class="combat-kpi-val">${fmtNum((ms.burn || 0) + (ms.poison || 0))}</div>
        <div class="combat-kpi-sub">🔥 ${fmtNum(ms.burn)} · ☠️ ${fmtNum(ms.poison)}</div>
      </div>
      <div class="combat-kpi-card" style="--kpi-accent:#22c55e">
        <div class="combat-kpi-lbl">Heal &amp; Regen</div>
        <div class="combat-kpi-val">${fmtNum(ms.total_heal)}</div>
        <div class="combat-kpi-sub">💚 ${fmtNum(ms.heal)} · 🌿 ${fmtNum(ms.regen)}</div>
      </div>
      <div class="combat-kpi-card" style="--kpi-accent:#38bdf8">
        <div class="combat-kpi-lbl">Shield</div>
        <div class="combat-kpi-val">${fmtNum(ms.shield)}</div>
        <div class="combat-kpi-sub">Opgevangen: ${fmtNum(ms.shield_absorbed)}</div>
      </div>
      <div class="combat-kpi-card" style="--kpi-accent:#a855f7">
        <div class="combat-kpi-lbl">Tempo &amp; Crits</div>
        <div class="combat-kpi-val">${fmtNum(ms.crits)} crits</div>
        <div class="combat-kpi-sub">⚡ ${fmtNum(ms.haste)} Haste · 🕸️ ${fmtNum(ms.slow)} Slow · ❄️ ${fmtNum(ms.freeze)}</div>
      </div>
    `;

    const totMix = (ms.damage || 0) + (ms.burn || 0) + (ms.poison || 0) + (ms.sandstorm || 0);
    const pctMix = (v) => (totMix > 0 ? ((100 * (v || 0)) / totMix).toFixed(1) : "0.0");
    const topCards = (ms.top_cards || []).slice(0, 5);
    const maxTop = Math.max(1, ...topCards.map((c) => c.impact || 0));

    overviewRow.hidden = false;
    overviewRow.innerHTML = `
      <div class="subpanel">
        <h3>Run Schadeverdeling &amp; DPS Trend</h3>
        <div class="dmg-mix-bar">
          ${ms.damage > 0 ? `<div class="dmg-seg-dmg" style="width:${pctMix(ms.damage)}%"></div>` : ""}
          ${ms.burn > 0 ? `<div class="dmg-seg-burn" style="width:${pctMix(ms.burn)}%"></div>` : ""}
          ${ms.poison > 0 ? `<div class="dmg-seg-poison" style="width:${pctMix(ms.poison)}%"></div>` : ""}
          ${ms.sandstorm > 0 ? `<div class="dmg-seg-sand" style="width:${pctMix(ms.sandstorm)}%"></div>` : ""}
        </div>
        <div class="dmg-mix-legend">
          <span><span class="legend-dot" style="background:#ef4444"></span>Direct ${fmtNum(ms.damage)} (${pctMix(ms.damage)}%)</span>
          <span><span class="legend-dot" style="background:#f97316"></span>Burn ${fmtNum(ms.burn)} (${pctMix(ms.burn)}%)</span>
          <span><span class="legend-dot" style="background:#84cc16"></span>Poison ${fmtNum(ms.poison)} (${pctMix(ms.poison)}%)</span>
          ${ms.sandstorm > 0 ? `<span><span class="legend-dot" style="background:#eab308"></span>Sandstorm ${fmtNum(ms.sandstorm)}</span>` : ""}
        </div>
        <div class="combat-chart-wrap">${renderRunDamageBarSvg(history)}</div>
      </div>
      <div class="subpanel">
        <h3>Run MVP Kaarten (Totale impact)</h3>
        <div class="mvp-list">
          ${
            topCards.length
              ? topCards
                  .map((c, idx) => {
                    const w = Math.round((100 * (c.impact || 0)) / maxTop);
                    const iconUrl = c.template_id
                      ? (c.card_type === "Skill"
                        ? `/api/skill-icons/${encodeURIComponent(c.template_id)}`
                        : `/api/icons/${encodeURIComponent(c.template_id)}?v=3`)
                      : "";
                    const previewMeta = `${c.card_type === "Skill" ? "Skill" : "Item"} · ${fmtNum(c.impact)} impact · ${c.fights || 0} gevechten`;
                    const previewAttrs = c.template_id
                      ? ` tabindex="0" data-preview-img="${escapeHtml(iconUrl)}" data-preview-title="${escapeHtml(c.title)}" data-preview-kind="${escapeHtml(c.card_type || "Item")}" data-preview-meta="${escapeHtml(previewMeta)}"`
                      : "";
                    return `<div class="mvp-row${c.template_id ? " has-card-preview" : ""}"${previewAttrs}>
                      <div class="mvp-top">
                        <div class="mvp-left">
                          ${c.template_id ? `<img class="${c.card_type === "Skill" ? "skill-chip-icon" : "mini-icon"}" src="${iconUrl}" alt="">` : ""}
                          <span class="mvp-title">#${idx + 1} ${escapeHtml(c.title)}</span>
                        </div>
                        <span class="mvp-val">${fmtNum(c.impact)} (${c.fights}x)</span>
                      </div>
                      <div class="combat-bar-bg"><div class="combat-bar-fill" style="width:${w}%"></div></div>
                    </div>`;
                  })
                  .join("")
              : `<p class="muted">Nog geen kaart-statistieken beschikbaar.</p>`
          }
        </div>
      </div>
    `;

    const latestFight = history[history.length - 1];
    if (latestFight && latestFight.id && latestFight.id !== autoOpenedLatestFightId) {
      autoOpenedLatestFightId = latestFight.id;
      openFightIds.add(latestFight.id);
    }

    const filtered = history
      .slice()
      .reverse()
      .filter((f) => {
        if (combatFilter === "PVP") return f.combat_type === "PVP";
        if (combatFilter === "PVE") return f.combat_type === "PVE";
        if (combatFilter === "won") return Boolean(f.won);
        if (combatFilter === "lost") return !f.won;
        return true;
      });

    if (!filtered.length) {
      listEl.innerHTML = `<div class="empty-state">Geen gevechten gevonden voor dit filter.</div>`;
      return;
    }

    listEl.innerHTML = filtered
      .map((f) => {
        const p = f.player_totals || {};
        const o = f.opponent_totals || {};
        const isOpen = openFightIds.has(f.id);
        const sandBadge =
          f.sandstorm_s !== null && f.sandstorm_s !== undefined
            ? `<span class="cstat-pill">🌪️ ${f.sandstorm_s}s</span>`
            : "";

        const renderSideCards = (cards) => {
          if (!cards || !cards.length) return `<p class="muted">Geen geregistreerde kaart-acties.</p>`;
          const mx = Math.max(1, ...cards.map((c) => c.impact || 0));
          return cards
            .map((c) => {
              const barPct = Math.round((100 * (c.impact || 0)) / mx);
              const iconUrl = c.template_id
                ? (c.card_type === "Skill"
                  ? `/api/skill-icons/${encodeURIComponent(c.template_id)}`
                  : `/api/icons/${encodeURIComponent(c.template_id)}?v=3`)
                : "";
              const previewMeta = formatCombatPreviewMeta(c);
              const previewAttrs = c.template_id
                ? ` tabindex="0" data-preview-img="${escapeHtml(iconUrl)}" data-preview-title="${escapeHtml(c.title)}" data-preview-kind="${escapeHtml(c.card_type || "Item")}" data-preview-meta="${escapeHtml(previewMeta)}"`
                : "";
              return `<div class="fight-card-entry${c.template_id ? " has-card-preview" : ""}"${previewAttrs}>
                <div class="fight-card-entry-top">
                  <div class="mvp-left">
                    ${c.template_id ? `<img class="${c.card_type === "Skill" ? "skill-chip-icon" : "mini-icon"}" src="${iconUrl}" alt="">` : ""}
                    <span>${escapeHtml(c.title)}</span>
                  </div>
                  <span style="color:var(--accent)">${c.share_pct ? `${c.share_pct}%` : `${c.uses || 0}x`}</span>
                </div>
                ${barPct > 0 ? `<div class="combat-bar-bg" style="margin-top:5px"><div class="combat-bar-fill" style="width:${barPct}%"></div></div>` : ""}
                <div class="fight-card-badges">${renderCardBadgesHtml(c)}</div>
              </div>`;
            })
            .join("");
        };

        return `<details class="fight-item ${f.won ? "won" : "lost"}" data-fight-id="${escapeHtml(f.id)}" ${isOpen ? "open" : ""}>
          <summary>
            <div class="fight-summary-left">
              <div>
                <div class="fight-title">${f.won ? "🏆 Winst" : "💀 Verlies"} · Dag ${f.day}${f.hour ? ` · u${f.hour}` : ""} — ${escapeHtml(f.opponent_name || "Tegenstander")}</div>
                <div class="fight-meta">${escapeHtml(f.combat_type || "PVE")} · ⏱️ ${f.duration_s || 0}s · ${p.dps || 0} DPS · ${escapeHtml(f.timestamp || "")}</div>
              </div>
            </div>
            <div class="fight-summary-right">
              <span class="cstat-pill cstat-dmg">⚔️ ${fmtNum(p.total_damage)}</span>
              ${p.burn > 0 ? `<span class="cstat-pill cstat-burn">🔥 ${fmtNum(p.burn)}</span>` : ""}
              ${p.poison > 0 ? `<span class="cstat-pill cstat-poison">☠️ ${fmtNum(p.poison)}</span>` : ""}
              ${p.total_heal > 0 ? `<span class="cstat-pill cstat-heal">💚 ${fmtNum(p.total_heal)}</span>` : ""}
              ${p.shield > 0 ? `<span class="cstat-pill cstat-shield">🛡️ ${fmtNum(p.shield)}</span>` : ""}
              ${sandBadge}
            </div>
          </summary>
          <div class="fight-body">
            <div class="fight-top-grid">
              <div class="subpanel">
                <h3>HP &amp; Shield Timeline</h3>
                ${renderTimelineSvg(f)}
              </div>
              <div class="subpanel">
                <h3>Jij vs ${escapeHtml(f.opponent_name || "Tegenstander")}</h3>
                <table class="fight-compare-table">
                  <thead><tr><th>Stat</th><th>Jij</th><th>Tegenstander</th></tr></thead>
                  <tbody>
                    <tr><td>Totale Damage (DPS)</td><td>${fmtNum(p.total_damage)} (${p.dps || 0}/s)</td><td>${fmtNum(o.total_damage)} (${o.dps || 0}/s)</td></tr>
                    <tr><td>Directe Damage</td><td>${fmtNum(p.damage)}</td><td>${fmtNum(o.damage)}</td></tr>
                    <tr><td>Burn / Poison</td><td>${fmtNum(p.burn)} / ${fmtNum(p.poison)}</td><td>${fmtNum(o.burn)} / ${fmtNum(o.poison)}</td></tr>
                    <tr><td>Heal / Regen</td><td>${fmtNum(p.heal)} / ${fmtNum(p.regen)}</td><td>${fmtNum(o.heal)} / ${fmtNum(o.regen)}</td></tr>
                    <tr><td>Shield (opgevangen)</td><td>${fmtNum(p.shield)} (${fmtNum(p.shield_absorbed)})</td><td>${fmtNum(o.shield)} (${fmtNum(o.shield_absorbed)})</td></tr>
                    <tr><td>Crits / Uses</td><td>${fmtNum(p.crits)} / ${fmtNum(p.uses)}</td><td>${fmtNum(o.crits)} / ${fmtNum(o.uses)}</td></tr>
                    <tr><td>Haste / Slow / Freeze</td><td>${p.haste || 0} / ${p.slow || 0} / ${p.freeze || 0}</td><td>${o.haste || 0} / ${o.slow || 0} / ${o.freeze || 0}</td></tr>
                  </tbody>
                </table>
              </div>
            </div>
            <div class="fight-cards-split">
              <div class="subpanel">
                <h3>Jouw Kaarten &amp; Skills</h3>
                <div class="fight-card-list">${renderSideCards(f.player_cards)}</div>
              </div>
              <div class="subpanel">
                <h3>Tegenstander Kaarten &amp; Skills</h3>
                <div class="fight-card-list">${renderSideCards(f.opponent_cards)}</div>
              </div>
            </div>
          </div>
        </details>`;
      })
      .join("");

    const toggleBtn = $("btn-toggle-all-fights");
    if (toggleBtn) {
      const items = listEl.querySelectorAll(":scope > details.fight-item");
      toggleBtn.setAttribute(
        "aria-expanded",
        items.length > 0 && Array.prototype.every.call(items, (d) => d.open) ? "true" : "false"
      );
    }

    const combatSection = $("combat-log-section");
    const hoveredPreview = combatSection
      ? combatSection.querySelector(".has-card-preview:hover, .has-card-preview:focus-visible")
      : null;
    if (hoveredPreview) {
      showCombatPreview(hoveredPreview);
    } else {
      hideCombatPreview();
    }
  }

  function renderLanguageSwitcher(lang) {
    const switcher = $("lang-switcher");
    if (!switcher) return;
    const active = lang || (window.I18n ? window.I18n.getLanguage() : "nl");
    switcher.querySelectorAll("[data-lang]").forEach((btn) => {
      const isSelected = btn.getAttribute("data-lang") === active;
      btn.classList.toggle("active", isSelected);
      btn.setAttribute("aria-pressed", isSelected ? "true" : "false");
    });
    if (window.I18n) {
      switcher.title = window.I18n.t("lang.switch_title");
    }
  }

  function renderAll(data) {
    latestData = data;
    if (window.I18n) {
      const langChanged = window.I18n.syncFromPayload(data, { notify: false });
      if (langChanged) {
        lastCombatLogRenderKey = "";
        window.I18n.applyDom();
      }
      renderLanguageSwitcher(window.I18n.getLanguage());
    }
    renderHeader(data);
    renderOffers(data);
    renderBoard(data);
    renderBuilds(data);
    renderCombatLog(data);
    if ($("settings-dialog").open) {
      renderSettingsDebug(data);
    }
  }

  // Autocomplete wiring (shared for items and skills)
  function setupAutocomplete(inputEl, listEl, { endpoint, renderRow, onSelect }) {
    let timer = null;
    inputEl.addEventListener("input", () => {
      clearTimeout(timer);
      const q = inputEl.value.trim();
      if (!q) {
        listEl.hidden = true;
        listEl.innerHTML = "";
        return;
      }
      timer = setTimeout(async () => {
        const hero = $("hero-select").value;
        const rows = await api(
          `${endpoint}?q=${encodeURIComponent(q)}&hero=${encodeURIComponent(hero)}&limit=12`
        );
        if (!rows.length) {
          listEl.hidden = true;
          return;
        }
        listEl.innerHTML = rows.map(renderRow).join("");
        listEl.hidden = false;
      }, 140);
    });

    listEl.addEventListener("click", async (e) => {
      const li = e.target.closest("li[data-tid]");
      if (!li) return;
      const tid = li.getAttribute("data-tid");
      const kind = li.getAttribute("data-kind") || "";
      inputEl.value = "";
      listEl.hidden = true;
      await onSelect(tid, kind);
    });

    document.addEventListener("click", (e) => {
      if (!inputEl.contains(e.target) && !listEl.contains(e.target)) {
        listEl.hidden = true;
      }
    });
  }

  const renderItemRow = (it) => `<li data-tid="${escapeHtml(it.id)}">
    <span class="sugg-left">
      <img class="sugg-icon" src="/api/icons/${encodeURIComponent(it.id)}?v=3" alt="" loading="lazy" decoding="async">
      <span>${escapeHtml(it.title)}</span>
    </span>
    <span class="sugg-meta">${escapeHtml(it.size)} · ${escapeHtml((it.heroes || []).join("/"))}</span>
  </li>`;

  setupAutocomplete($("offer-search"), $("offer-suggestions"), {
    endpoint: "/api/choices/search",
    renderRow: (ch) => {
      const k = ch.kind || "item";
      const badge = k === "skill" ? "Skill" : k === "encounter" ? "Shop" : "Item";
      const iconHtml =
        k === "skill"
          ? `<img class="sugg-icon sugg-icon-skill" src="/api/skill-icons/${encodeURIComponent(ch.id)}" alt="" loading="lazy" decoding="async">`
          : k === "item"
            ? `<img class="sugg-icon" src="/api/icons/${encodeURIComponent(ch.id)}?v=3" alt="" loading="lazy" decoding="async">`
            : `<span class="sugg-shop-badge">🏬</span>`;
      return `<li data-tid="${escapeHtml(ch.id)}" data-kind="${escapeHtml(k)}">
        <span class="sugg-left">
          ${iconHtml}
          <span><span class="tag-chip">${badge}</span> ${escapeHtml(ch.title)}</span>
        </span>
        <span class="sugg-meta">${escapeHtml(ch.subtitle || "")}</span>
      </li>`;
    },
    onSelect: async (tid, kind) => {
      const path =
        kind === "skill"
          ? "/api/offered-skills"
          : kind === "encounter"
            ? "/api/offered-encounters"
            : "/api/offers";
      const data = await api(path, {
        method: "POST",
        body: JSON.stringify({ template_id: tid }),
      });
      renderAll(data);
    },
  });

  setupAutocomplete($("owned-search"), $("owned-suggestions"), {
    endpoint: "/api/cards/search",
    renderRow: renderItemRow,
    onSelect: async (tid) => {
      const data = await api("/api/owned", {
        method: "POST",
        body: JSON.stringify({ template_id: tid, section: "Player" }),
      });
      renderAll(data);
    },
  });

  setupAutocomplete($("skill-search"), $("skill-suggestions"), {
    endpoint: "/api/skills/search",
    renderRow: (sk) => `<li data-tid="${escapeHtml(sk.id)}" title="${escapeHtml((sk.tooltips || []).join(" | "))}">
      <span>✨ ${escapeHtml(sk.title)}</span>
      <span class="sugg-meta">${escapeHtml((sk.heroes || []).join("/"))}</span>
    </li>`,
    onSelect: async (tid) => {
      const data = await api("/api/skills", {
        method: "POST",
        body: JSON.stringify({ template_id: tid }),
      });
      renderAll(data);
    },
  });

  $("capture-target-select").addEventListener("change", async (e) => {
    const data = await api("/api/settings/capture-target", {
      method: "POST",
      body: JSON.stringify({ target: e.target.value }),
    });
    renderAll(data);
  });

  const monoToggleEl = $("mono-capture-toggle");
  if (monoToggleEl) {
    monoToggleEl.addEventListener("change", async (e) => {
      const data = await api("/api/settings/mono-capture", {
        method: "POST",
        body: JSON.stringify({ enabled: Boolean(e.target.checked) }),
      });
      renderAll(data);
    });
  }

  // Topbar controls
  $("hero-select").addEventListener("change", async (e) => {
    const data = await api("/api/hero", {
      method: "POST",
      body: JSON.stringify({ hero: e.target.value }),
    });
    renderAll(data);
  });

  $("board-size-select").addEventListener("change", async (e) => {
    const val = parseInt(e.target.value, 10);
    const data = await api("/api/board-size", {
      method: "POST",
      body: JSON.stringify({ max_slots: val > 0 ? val : null }),
    });
    renderAll(data);
  });

  $("btn-scan").addEventListener("click", async () => {
    const res = await api("/api/scan", { method: "POST" });
    if (res.payload) renderAll(res.payload);
  });

  $("btn-auto-scan").addEventListener("click", async () => {
    const cur = Boolean(latestData && latestData.system && latestData.system.auto_scan_choices !== false);
    const data = await api("/api/settings/auto-scan", {
      method: "POST",
      body: JSON.stringify({ enabled: !cur }),
    });
    renderAll(data);
  });

  $("btn-hover-scan").addEventListener("click", async () => {
    await api("/api/hover-scan/toggle", { method: "POST" });
  });

  $("btn-load-prev").addEventListener("click", async () => {
    const data = await api("/api/load-prev-log", { method: "POST" });
    renderAll(data);
  });

  $("btn-refresh-builds").addEventListener("click", async () => {
    await api("/api/builds/refresh", { method: "POST" });
    const data = await api("/api/state");
    renderAll(data);
  });

  $("btn-clear-offers").addEventListener("click", async () => {
    previewOfferId = null;
    const data = await api("/api/offers", { method: "DELETE" });
    renderAll(data);
  });

  $("btn-best-placement").addEventListener("click", async () => {
    previewOfferId = null;
    boardMode = "optimized";
    $("view-optimized").classList.add("active");
    $("view-current").classList.remove("active");
    showOptBanner = true;
    const data = await api("/api/optimize-board", { method: "POST" });
    renderAll(data);
  });

  $("btn-apply-opt").addEventListener("click", async () => {
    showOptBanner = true;
    const data = await api("/api/apply-optimization", { method: "POST" });
    renderAll(data);
  });

  $("btn-close-opt-banner").addEventListener("click", () => {
    showOptBanner = false;
    $("opt-banner").hidden = true;
  });

  $("btn-sync-board").addEventListener("click", async () => {
    const data = await api("/api/sync-board", { method: "POST" });
    renderAll(data);
  });

  $("btn-reset-board").addEventListener("click", async () => {
    previewOfferId = null;
    showOptBanner = false;
    const data = await api("/api/reset-run", { method: "POST" });
    renderAll(data);
  });

  $("view-optimized").addEventListener("click", () => {
    boardMode = "optimized";
    $("view-optimized").classList.add("active");
    $("view-current").classList.remove("active");
    if (latestData) renderBoard(latestData);
  });

  $("view-current").addEventListener("click", () => {
    boardMode = "current";
    $("view-current").classList.add("active");
    $("view-optimized").classList.remove("active");
    if (latestData) renderBoard(latestData);
  });

  $("btn-exit-preview").addEventListener("click", () => {
    previewOfferId = null;
    if (latestData) {
      renderOffers(latestData);
      renderBoard(latestData);
    }
  });

  // Delegated offer actions
  $("offers-container").addEventListener("click", async (e) => {
    const buyBtn = e.target.closest("[data-buy]");
    if (buyBtn) {
      const tid = buyBtn.getAttribute("data-buy");
      previewOfferId = null;
      const data = await api(`/api/offers/${encodeURIComponent(tid)}/buy`, { method: "POST" });
      renderAll(data);
      return;
    }
    const prevBtn = e.target.closest("[data-preview]");
    if (prevBtn) {
      const tid = prevBtn.getAttribute("data-preview");
      previewOfferId = previewOfferId === tid ? null : tid;
      if (latestData) {
        renderOffers(latestData);
        renderBoard(latestData);
      }
      return;
    }
    const delBtn = e.target.closest("[data-remove-offer]");
    if (delBtn) {
      const tid = delBtn.getAttribute("data-remove-offer");
      if (previewOfferId === tid) previewOfferId = null;
      const data = await api(`/api/offers/${encodeURIComponent(tid)}`, { method: "DELETE" });
      renderAll(data);
      return;
    }
    const pickSkBtn = e.target.closest("[data-pick-skill]");
    if (pickSkBtn) {
      const sid = pickSkBtn.getAttribute("data-pick-skill");
      const data = await api(`/api/offered-skills/${encodeURIComponent(sid)}/pick`, { method: "POST" });
      renderAll(data);
      return;
    }
    const remSkBtn = e.target.closest("[data-remove-skill]");
    if (remSkBtn) {
      const sid = remSkBtn.getAttribute("data-remove-skill");
      const data = await api(`/api/offered-skills/${encodeURIComponent(sid)}`, { method: "DELETE" });
      renderAll(data);
      return;
    }
    const remEncBtn = e.target.closest("[data-remove-encounter]");
    if (remEncBtn) {
      const eid = remEncBtn.getAttribute("data-remove-encounter");
      const data = await api(`/api/offered-encounters/${encodeURIComponent(eid)}`, { method: "DELETE" });
      renderAll(data);
      return;
    }
    if (e.target.closest("[data-sync-stash]")) {
      const data = await api("/api/sync-stash", { method: "POST" });
      renderAll(data);
      return;
    }
    if (e.target.closest("[data-close-stash-view]")) {
      const data = await api("/api/stash-view", {
        method: "POST",
        body: JSON.stringify({ open: false }),
      });
      renderAll(data);
    }
  });

  // Delegated board & stash actions
  document.addEventListener("click", async (e) => {
    const delSkill = e.target.closest("[data-del-skill]");
    if (delSkill) {
      const sid = delSkill.getAttribute("data-del-skill");
      const data = await api(`/api/skills/${encodeURIComponent(sid)}`, { method: "DELETE" });
      renderAll(data);
      return;
    }
    const delOwned = e.target.closest("[data-del-owned]");
    if (delOwned) {
      const iid = delOwned.getAttribute("data-del-owned");
      const data = await api(`/api/owned/${encodeURIComponent(iid)}`, { method: "DELETE" });
      renderAll(data);
      return;
    }
    const mvBtn = e.target.closest("[data-move-section]");
    if (mvBtn) {
      const iid = mvBtn.getAttribute("data-move-section");
      const sec = mvBtn.getAttribute("data-target-section");
      const data = await api(`/api/owned/${encodeURIComponent(iid)}`, {
        method: "PATCH",
        body: JSON.stringify({ section: sec }),
      });
      renderAll(data);
      return;
    }
    const upgBtn = e.target.closest("[data-upgrade-owned]");
    if (upgBtn) {
      const iid = upgBtn.getAttribute("data-upgrade-owned");
      const nxtTier = upgBtn.getAttribute("data-upgrade-tier");
      const data = await api(`/api/owned/${encodeURIComponent(iid)}`, {
        method: "PATCH",
        body: JSON.stringify({ tier: nxtTier }),
      });
      renderAll(data);
      return;
    }
    const thumb = e.target.closest("[data-lightbox-img]");
    if (thumb) {
      $("lightbox-img").src = thumb.getAttribute("data-lightbox-img");
      $("lightbox-title").textContent = thumb.getAttribute("data-lightbox-title") || "Meta Build Bord";
      $("lightbox-caption").textContent = thumb.getAttribute("data-lightbox-caption") || "";
      $("lightbox-dialog").showModal();
    }
  });

  document.addEventListener("change", async (e) => {
    const tierSel = e.target.closest("[data-tier-owned]");
    if (tierSel) {
      const iid = tierSel.getAttribute("data-tier-owned");
      const data = await api(`/api/owned/${encodeURIComponent(iid)}`, {
        method: "PATCH",
        body: JSON.stringify({ tier: tierSel.value }),
      });
      renderAll(data);
      return;
    }
    const enchSel = e.target.closest("[data-enchant-owned]");
    if (enchSel) {
      const iid = enchSel.getAttribute("data-enchant-owned");
      const data = await api(`/api/owned/${encodeURIComponent(iid)}`, {
        method: "PATCH",
        body: JSON.stringify({ enchantment: enchSel.value }),
      });
      renderAll(data);
      return;
    }
    const slotEffSel = e.target.closest("[data-slot-effect]");
    if (slotEffSel) {
      const slot = parseInt(slotEffSel.getAttribute("data-slot-effect"), 10);
      const data = await api("/api/slot-effects", {
        method: "POST",
        body: JSON.stringify({ slot, effect: slotEffSel.value }),
      });
      renderAll(data);
    }
  });

  // Combat log filters & native <details> accordion state sync per modern-web-guidance
  document.querySelectorAll("[data-combat-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      combatFilter = btn.getAttribute("data-combat-filter") || "all";
      lastCombatLogRenderKey = "";
      document.querySelectorAll("[data-combat-filter]").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      if (latestData) renderCombatLog(latestData);
    });
  });

  const applyCombatToggleAll = (sourceBtn, targetList) => {
    const expand = sourceBtn.getAttribute("aria-expanded") !== "true";
    for (const details of targetList.querySelectorAll(":scope > details.fight-item")) {
      details.open = expand;
      const fid = details.getAttribute("data-fight-id");
      if (fid) {
        if (expand) openFightIds.add(fid);
        else openFightIds.delete(fid);
      }
    }
    sourceBtn.setAttribute("aria-expanded", expand ? "true" : "false");
  };

  if (Object.hasOwn(HTMLButtonElement.prototype, "commandForElement")) {
    document.addEventListener(
      "command",
      (event) => {
        if (event.command !== "--toggle-all") return;
        applyCombatToggleAll(event.source, event.target);
      },
      { capture: true }
    );
  } else {
    const toggleAllBtn = $("btn-toggle-all-fights");
    if (toggleAllBtn) {
      toggleAllBtn.addEventListener("click", () => {
        const listEl = $("combat-fights-list");
        if (listEl) applyCombatToggleAll(toggleAllBtn, listEl);
      });
    }
  }

  document.addEventListener(
    "toggle",
    (event) => {
      const det = event.target;
      if (!det.matches || !det.matches("#combat-fights-list > details.fight-item")) return;
      const fid = det.getAttribute("data-fight-id");
      if (fid) {
        if (det.open) openFightIds.add(fid);
        else openFightIds.delete(fid);
      }
      const listEl = det.parentElement;
      const btn = $("btn-toggle-all-fights");
      if (btn && listEl) {
        const items = listEl.querySelectorAll(":scope > details.fight-item");
        btn.setAttribute(
          "aria-expanded",
          items.length > 0 && Array.prototype.every.call(items, (d) => d.open) ? "true" : "false"
        );
      }
    },
    { capture: true }
  );

  // Gevechtslog vergrote kaart-hover preview (hover/focus, WCAG 1.4.13)
  const combatSectionEl = $("combat-log-section");
  const combatPreviewEl = $("combat-card-preview");
  if (combatSectionEl && combatPreviewEl) {
    combatSectionEl.addEventListener("pointerover", (e) => {
      const row = e.target.closest(".has-card-preview");
      if (row) showCombatPreview(row);
    });
    combatSectionEl.addEventListener("pointerout", (e) => {
      const row = e.target.closest(".has-card-preview");
      if (!row) return;
      const related = e.relatedTarget;
      if (related && (row.contains(related) || combatPreviewEl.contains(related))) return;
      scheduleHideCombatPreview();
    });
    combatSectionEl.addEventListener("focusin", (e) => {
      const row = e.target.closest(".has-card-preview");
      if (row) showCombatPreview(row);
    });
    combatSectionEl.addEventListener("focusout", (e) => {
      const row = e.target.closest(".has-card-preview");
      if (!row) return;
      const related = e.relatedTarget;
      if (related && (row.contains(related) || combatPreviewEl.contains(related))) return;
      scheduleHideCombatPreview();
    });
    combatPreviewEl.addEventListener("pointerenter", () => {
      clearTimeout(combatPreviewHideTimer);
      combatPreviewHideTimer = null;
    });
    combatPreviewEl.addEventListener("pointerleave", (e) => {
      const related = e.relatedTarget;
      if (related && related.closest && related.closest(".has-card-preview")) return;
      scheduleHideCombatPreview();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") hideCombatPreview();
    });
    window.addEventListener(
      "scroll",
      () => {
        if (activeCombatPreviewTrigger) {
          positionCombatPreview(activeCombatPreviewTrigger, combatPreviewEl);
        }
      },
      { passive: true }
    );
  }

  // Native <dialog> handling per modern-web-guidance
  const settingsDialog = $("settings-dialog");
  const lightboxDialog = $("lightbox-dialog");

  $("btn-settings").addEventListener("click", () => {
    if (latestData) renderSettingsDebug(latestData);
    settingsDialog.showModal();
  });

  const langSwitcher = $("lang-switcher");
  if (langSwitcher) {
    langSwitcher.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-lang]");
      if (!btn) return;
      const lang = btn.getAttribute("data-lang");
      if (!lang || (window.I18n && window.I18n.getLanguage() === lang)) return;
      if (window.I18n) window.I18n.setLanguage(lang);
      try {
        const data = await api("/api/settings/language", {
          method: "POST",
          body: JSON.stringify({ language: lang }),
        });
        renderAll(data);
      } catch (err) {
        console.error("Taalwissel mislukt", err);
      }
    });
  }

  if (window.I18n) {
    renderLanguageSwitcher(window.I18n.getLanguage());
    window.I18n.onChange((lang) => {
      renderLanguageSwitcher(lang);
      window.I18n.applyDom();
      if (latestData) {
        lastCombatLogRenderKey = "";
        renderAll(latestData);
      }
    });
  }

  for (const dlg of [settingsDialog, lightboxDialog]) {
    dlg.addEventListener("close", () => {
      dlg.returnValue = "";
    });
  }

  if (!("closedBy" in HTMLDialogElement.prototype)) {
    const outside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = outside(e, dialog);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && outside(e, dialog)) dialog.close();
      });
    }
  }

  // WebSocket live sync
  function connectWs() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        renderAll(data);
      } catch (err) {
        console.error("WS parse error", err);
      }
    };
    ws.onclose = () => {
      setTimeout(connectWs, 1500);
    };
  }

  api("/api/state").then(renderAll).catch(console.error);
  connectWs();
})();
