(() => {
  const $ = (id) => document.getElementById(id);

  let latestData = null;
  let activeTab = "choices";
  let boardMode = "opt"; // "opt" | "cur"
  let statsMode = "latest"; // "latest" | "run"
  let lastCombatId = "";
  let lastCombatPhase = "";
  let inFight = false;
  let autoTabInitialized = false;
  let lastBattleRenderKey = "";
  let lastStatsRenderKey = "";
  let isCollapsed = false;
  let expandedHeight = 740;
  let lastSyncedCollapsedHeight = 0;
  let pywebviewApiReady = Boolean(
    window.pywebview &&
    window.pywebview.api &&
    typeof window.pywebview.api.move_window === "function"
  );
  let lastChoiceSignature = "";
  let editingEnchantInstanceId = null;
  let activeTooltipTrigger = null;
  let tooltipHideTimer = null;
  let ws = null;
  let reconnectDelay = 800;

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
    "Ethereal",
    "Mystical",
    "Tiny",
  ];

  function enchBadgeHtml(ench) {
    if (!ench) return "";
    return `<span class="ench-badge ench-${escapeHtml(ench)}">🔮 ${escapeHtml(ench)}</span>`;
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
      throw new Error(await res.text());
    }
    return res.json();
  }

  function hasPyWebView() {
    return (
      pywebviewApiReady &&
      Boolean(window.pywebview && window.pywebview.api)
    );
  }

  function verdictClass(v) {
    if (v === "Beste keuze" || v === "Beste upgrade") return "verdict-best";
    if (v === "Sterke optie" || v === "Sterke upgrade") return "verdict-strong";
    if (v === "Situationeel" || v === "Goede optie") return "verdict-situational";
    return "verdict-skip";
  }

  function encounterKindLabel(e) {
    if (e.is_skill_vendor) return "Skill-shop";
    if (e.is_shop) return "Winkel";
    if (e.is_upgrade_or_enchant || e.card_type === "TCardEncounterPedestal") return "Pedestal";
    if (e.card_type === "TCardEncounterCombat") return "Gevecht";
    if (e.card_type === "TCardEncounterStep") return "Event-keuze";
    return "Event";
  }

  function setTab(tabName, fromUser = false) {
    activeTab = tabName;
    document.querySelectorAll(".tab").forEach((btn) => {
      const isSel = btn.dataset.tab === tabName;
      btn.classList.toggle("active", isSel);
      btn.setAttribute("aria-selected", isSel ? "true" : "false");
      btn.toggleAttribute("focusgroupstart", isSel);
    });
    document.querySelectorAll(".tab-pane").forEach((pane) => {
      const show = pane.id === `pane-${tabName}`;
      pane.hidden = !show;
      pane.classList.toggle("active", show);
      if (show) pane.setAttribute("tabindex", "0");
      else pane.removeAttribute("tabindex");
    });
  }

  function measureCollapsedHeight() {
    const hdr = $("drag-header");
    if (!hdr) return 64;
    const h = Math.ceil(hdr.getBoundingClientRect().height + 2);
    return Math.max(36, Math.min(160, h));
  }

  function renderHeader(data) {
    const st = data.state || {};
    const sys = data.system || {};
    const mono = sys.mono || {};

    $("hero-name").textContent = st.hero ? st.hero : "Geen hero";

    const dot = $("status-dot");
    const pill = $("capture-pill");
    let level = "info";
    let label = "Handmatig";
    if (st.mono_active || mono.is_live) {
      level = "good";
      label = "Direct Memory";
    } else if (mono.enabled && mono.state === "hooks_active") {
      level = "info";
      label = "Memory klaar";
    } else if (mono.enabled && mono.state && mono.state !== "disabled") {
      level = mono.level || "info";
      label = mono.label || "Wacht op spel";
    } else if (st.log_active) {
      level = "good";
      label = "Live log";
    } else if (st.source === "prev") {
      level = "info";
      label = "Vorige run";
    }
    dot.className = `brand-dot ${level}`;
    pill.className = `pill ${level}`;
    pill.textContent = label;

    const hourTxt = st.hour ? ` · u${st.hour}` : "";
    $("hud-day").textContent = `Dag ${st.day || 1}${hourTxt}`;

    const boardUsed = (st.board || []).reduce((acc, it) => acc + (it.slots || 1), 0);
    const maxSlots = st.max_board_slots || 4;
    $("hud-slots").textContent = `${boardUsed}/${maxSlots} slots`;

    const goldEl = $("hud-gold");
    if (st.gold !== null && st.gold !== undefined) {
      goldEl.hidden = false;
      goldEl.textContent = `💰 ${st.gold}`;
    } else {
      goldEl.hidden = true;
    }

    const hpEl = $("hud-hp");
    if (st.health !== null && st.health !== undefined) {
      hpEl.hidden = false;
      const maxTxt = st.health_max ? `/${st.health_max}` : "";
      hpEl.textContent = `❤️ ${st.health}${maxTxt}`;
    } else {
      hpEl.hidden = true;
    }

    const presEl = $("hud-prestige");
    if (st.prestige !== null && st.prestige !== undefined) {
      presEl.hidden = false;
      presEl.textContent = `👑 ${st.prestige}`;
    } else {
      presEl.hidden = true;
    }

    const recEl = $("hud-record");
    if (st.mono_active || st.victories > 0 || st.defeats > 0) {
      recEl.hidden = false;
      recEl.textContent = `🏆 ${st.victories || 0}-${st.defeats || 0}`;
    } else {
      recEl.hidden = true;
    }

    if (
      isCollapsed &&
      hasPyWebView() &&
      typeof window.pywebview.api.sync_collapsed_height === "function"
    ) {
      const targetH = measureCollapsedHeight();
      if (targetH !== lastSyncedCollapsedHeight) {
        lastSyncedCollapsedHeight = targetH;
        window.pywebview.api.sync_collapsed_height(targetH).catch(() => {});
      }
    }
  }

  function renderChoices(data) {
    const st = data.state || {};
    const cctx = st.choice_context || {};
    const itemRecs = data.recommendations || [];
    const skillRecs = data.skill_recommendations || [];
    const encRecs = data.encounter_recommendations || [];
    const upgAdvice = data.upgrade_advice || {};
    const upgRecs = upgAdvice.active ? upgAdvice.recommendations || [] : [];
    const totalChoices =
      itemRecs.length + skillRecs.length + encRecs.length + (upgAdvice.active ? Math.max(1, upgRecs.length) : 0);

    const badge = $("choices-badge");
    if (totalChoices > 0) {
      badge.hidden = false;
      badge.textContent = String(totalChoices);
    } else {
      badge.hidden = true;
    }

    $("choice-context-label").textContent =
      cctx.label || (st.stash_open ? "Stash geopend" : "Wachten op winkel, skill of event...");

    const rerollEl = $("reroll-chip");
    if (st.reroll_cost !== null && st.reroll_cost !== undefined) {
      rerollEl.hidden = false;
      const remTxt =
        st.rerolls_remaining !== null && st.rerolls_remaining !== undefined
          ? ` (${st.rerolls_remaining}x)`
          : "";
      rerollEl.textContent = `🎲 ${st.reroll_cost}g${remTxt}`;
    } else {
      rerollEl.hidden = true;
    }

    const list = $("choices-list");
    if (!totalChoices) {
      list.innerHTML = `<div class="empty-box">
        Geen actieve winkel- of eventkeuzes.<br>
        ${st.mono_active ? "Keuzes verschijnen automatisch zodra je een shop/event opent." : "Druk op <kbd>F8</kbd> of zoek hierboven."}
      </div>`;
      return;
    }

    const renderUpgradeSectionHtml = () => {
      if (!upgAdvice.active) return "";
      const isTransform = upgAdvice.mode === "transform";
      const headLabel = upgAdvice.label || "Upgrade een item";
      const trigTitle = upgAdvice.trigger_title ? `${escapeHtml(upgAdvice.trigger_title)} · ` : "";
      let sec = `<div class="section-sep">${isTransform ? "🔀 Transform-Advies" : "⚒️ Upgrade-Advies"}: ${trigTitle}${escapeHtml(headLabel)}</div>`;
      if (upgAdvice.is_leftmost) {
        sec += `<div class="upgrade-tip-banner">↔️ Sleep het gekozen item eerst meest links op je bord!</div>`;
      }
      if (!upgRecs.length) {
        sec += `<div class="empty-box">Geen geschikt item in bezit gevonden voor deze ${isTransform ? "transform" : "upgrade"}.</div>`;
        return sec;
      }
      sec += upgRecs
        .slice(0, 4)
        .map((u) => {
          const isBest = u.rank === 1 && u.score >= 55;
          const locLbl = u.section === "Player" ? "Op bord" : "In stash";
          const diffs = (u.stat_changes || [])
            .map((d) => `<span class="upgrade-diff-chip">${escapeHtml(d)}</span>`)
            .join("");
          const reasons = (u.reasons || []).slice(0, 2).map((rs) => `<li>${escapeHtml(rs)}</li>`).join("");
          return `<article class="card ${isBest ? "best" : ""}">
            <div class="card-top">
              <div class="card-left">
                <img class="card-art slots-${u.slots || 1}" src="/api/icons/${encodeURIComponent(u.template_id)}?v=3" alt="">
                <div class="card-title-wrap">
                  <div class="card-title">#${u.rank} ${escapeHtml(u.title)}</div>
                  <div class="card-meta"><span class="upgrade-tier-badge">${isTransform ? `🔀 ${escapeHtml(u.current_tier)}` : `${escapeHtml(u.current_tier)} → ${escapeHtml(u.next_tier)}`}</span>${escapeHtml(locLbl)}</div>
                </div>
              </div>
              <span class="verdict-pill ${verdictClass(u.verdict)}">${escapeHtml(u.verdict)}</span>
            </div>
            <div class="score-row">
              <div class="bar-bg"><div class="bar-fill" style="width:${u.score}%"></div></div>
              <span class="score-txt">${u.score}</span>
            </div>
            ${diffs ? `<div class="upgrade-diff-row">${diffs}</div>` : ""}
            ${reasons ? `<ul class="reasons-mini">${reasons}</ul>` : ""}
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
      html += `<div class="section-sep">${allSteps ? "Event-keuzes" : "Shops &amp; Encounters"}</div>`;
      html += encRecs
        .map((e) => {
          const isBest = e.rank === 1 && e.score >= 55;
          const reasons = (e.reasons || []).slice(0, 2).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
          const desc = (e.description || "").trim();
          const showDesc = desc && desc !== ((e.reasons || [])[0] || "").trim();
          const icon = e.is_skill_vendor ? "✨" : e.is_shop ? "🛒" : e.is_upgrade_or_enchant ? "⚒️" : "🎭";
          const bu = e.best_upgrade;
          const upgHint = bu
            ? bu.mode === "transform"
              ? `<div class="enc-upgrade-hint">🔀 Transform-tip: <strong>${escapeHtml(bu.title)}</strong> (${escapeHtml(bu.current_tier)})</div>`
              : `<div class="enc-upgrade-hint">⚒️ Upgrade-tip: <strong>${escapeHtml(bu.title)}</strong> (${escapeHtml(bu.current_tier)} → ${escapeHtml(bu.next_tier)})</div>`
            : "";
          return `<article class="card ${isBest ? "best" : ""}">
            <div class="card-top">
              <div class="card-left">
                <div class="enc-icon">${icon}</div>
                <div class="card-title-wrap">
                  <div class="card-title">#${e.rank} ${escapeHtml(e.title)}</div>
                  <div class="card-meta">${escapeHtml((e.focus_tags || []).slice(0, 3).join(" · ") || (e.focus_sizes || []).join(" · ") || encounterKindLabel(e))}</div>
                </div>
              </div>
              <span class="verdict-pill ${verdictClass(e.verdict)}">${escapeHtml(e.verdict)}</span>
            </div>
            <div class="score-row">
              <div class="bar-bg"><div class="bar-fill" style="width:${e.score}%"></div></div>
              <span class="score-txt">${e.score}</span>
            </div>
            ${upgHint}
            ${showDesc ? `<div class="card-desc">${escapeHtml(desc)}</div>` : ""}
            ${reasons ? `<ul class="reasons-mini">${reasons}</ul>` : ""}
          </article>`;
        })
        .join("");
    }

    if (upgAdvice.active && upgAdvice.trigger_source !== "pedestal") {
      html += renderUpgradeSectionHtml();
    }

    if (skillRecs.length) {
      html += `<div class="section-sep">Aangeboden Skills</div>`;
      html += skillRecs
        .map((s) => {
          const isBest = s.rank === 1 && s.score >= 55;
          const reasons = (s.reasons || []).slice(0, 2).map((r) => `<li>${escapeHtml(r)}</li>`).join("");
          return `<article class="card ${isBest ? "best" : ""}">
            <div class="card-top">
              <div class="card-left">
                <img class="card-art skill" src="/api/skill-icons/${encodeURIComponent(s.template_id)}" alt="">
                <div class="card-title-wrap">
                  <div class="card-title">#${s.rank} ${escapeHtml(s.title)}</div>
                  <div class="card-meta">${escapeHtml(s.starting_tier || "Bronze")}${s.synergy_delta > 0 ? ` · +${s.synergy_delta} bord` : ""}</div>
                </div>
              </div>
              <span class="verdict-pill ${verdictClass(s.verdict)}">${escapeHtml(s.verdict)}</span>
            </div>
            <div class="score-row">
              <div class="bar-bg"><div class="bar-fill" style="width:${s.score}%"></div></div>
              <span class="score-txt">${s.score}</span>
            </div>
            ${reasons ? `<ul class="reasons-mini">${reasons}</ul>` : ""}
            <div class="card-actions">
              <button type="button" class="btn-mini btn-accent" data-pick-skill="${escapeHtml(s.template_id)}">+ Kies</button>
              <button type="button" class="btn-mini" data-del-skill="${escapeHtml(s.template_id)}">✕</button>
            </div>
          </article>`;
        })
        .join("");
    }

    if (itemRecs.length) {
      if (encRecs.length || skillRecs.length) {
        html += `<div class="section-sep">Aangeboden Items</div>`;
      }
      html += itemRecs
        .map((r) => {
          const isBest = r.rank === 1 && r.score >= 55;
          const reasons = (r.reasons || []).slice(0, 2).map((rs) => `<li>${escapeHtml(rs)}</li>`).join("");
          const deltaTxt = r.synergy_delta > 0 ? ` · +${r.synergy_delta} bord` : "";
          return `<article class="card ${isBest ? "best" : ""}">
            <div class="card-top">
              <div class="card-left">
                <img class="card-art slots-${r.slots || 1}" src="/api/icons/${encodeURIComponent(r.template_id)}?v=3" alt="">
                <div class="card-title-wrap">
                  <div class="card-title">#${r.rank} ${escapeHtml(r.title)}</div>
                  <div class="card-meta">${enchBadgeHtml(r.enchantment)}${escapeHtml(r.size)} (${r.slots}s)${deltaTxt}</div>
                </div>
              </div>
              <span class="verdict-pill ${verdictClass(r.verdict)}">${escapeHtml(r.verdict)}</span>
            </div>
            <div class="score-row">
              <div class="bar-bg"><div class="bar-fill" style="width:${r.score}%"></div></div>
              <span class="score-txt">${r.score}</span>
            </div>
            ${reasons ? `<ul class="reasons-mini">${reasons}</ul>` : ""}
            <div class="card-actions">
              <button type="button" class="btn-mini btn-accent" data-buy-item="${escapeHtml(r.template_id)}">Koop ✓</button>
              <button type="button" class="btn-mini" data-del-item="${escapeHtml(r.template_id)}">✕</button>
            </div>
          </article>`;
        })
        .join("");
    }

    list.innerHTML = html;
  }

  function positionBoardTooltip(triggerEl, tipEl) {
    const rect = triggerEl.getBoundingClientRect();
    const tipRect = tipEl.getBoundingClientRect();
    const margin = 8;
    let left = rect.left + (rect.width - tipRect.width) / 2;
    left = Math.max(margin, Math.min(left, window.innerWidth - tipRect.width - margin));
    let top = rect.top - tipRect.height - 6;
    if (top < margin) {
      top = Math.min(window.innerHeight - tipRect.height - margin, rect.bottom + 6);
    }
    tipEl.style.left = `${Math.round(left)}px`;
    tipEl.style.top = `${Math.round(top)}px`;
  }

  function showBoardTooltip(triggerEl) {
    const tipEl = $("board-card-tooltip");
    if (!tipEl || !triggerEl) return;
    clearTimeout(tooltipHideTimer);
    tooltipHideTimer = null;

    if (activeTooltipTrigger && activeTooltipTrigger !== triggerEl) {
      activeTooltipTrigger.removeAttribute("aria-describedby");
    }

    const title = triggerEl.dataset.tooltipTitle || "";
    const meta = triggerEl.dataset.tooltipMeta || "";
    if (!title) return;

    tipEl.innerHTML = `${escapeHtml(title)}${
      meta ? `<span class="board-tooltip-meta">${escapeHtml(meta)}</span>` : ""
    }`;

    if (typeof tipEl.showPopover === "function") {
      try {
        if (!tipEl.matches(":popover-open")) {
          tipEl.showPopover();
        }
      } catch (_) {
        tipEl.classList.add("is-open");
      }
    } else {
      tipEl.classList.add("is-open");
    }

    positionBoardTooltip(triggerEl, tipEl);
    triggerEl.setAttribute("aria-describedby", "board-card-tooltip");
    activeTooltipTrigger = triggerEl;
  }

  function hideBoardTooltip() {
    clearTimeout(tooltipHideTimer);
    tooltipHideTimer = null;
    if (activeTooltipTrigger) {
      activeTooltipTrigger.removeAttribute("aria-describedby");
      activeTooltipTrigger = null;
    }
    const tipEl = $("board-card-tooltip");
    if (!tipEl) return;
    if (typeof tipEl.hidePopover === "function") {
      try {
        if (tipEl.matches(":popover-open")) {
          tipEl.hidePopover();
        }
      } catch (_) {}
    }
    tipEl.classList.remove("is-open");
  }

  function scheduleHideBoardTooltip() {
    clearTimeout(tooltipHideTimer);
    tooltipHideTimer = setTimeout(hideBoardTooltip, 80);
  }

  function renderBoard(data) {
    const st = data.state || {};
    const opt = data.optimization || {};
    const maxSlots = Math.max(1, Math.min(10, st.max_board_slots || 4));
    const lockedSide = Math.max(0, Math.floor((10 - maxSlots) / 2));
    const activeStart = lockedSide;
    const activeEnd = activeStart + maxSlots;

    const badge = $("board-badge");
    badge.hidden = !opt.has_changes;

    const delta = Number(opt.score_delta || 0);
    const curScore = Number(opt.current_score || 0);
    const optScore = Number(opt.score || 0);
    $("board-score-pill").textContent =
      boardMode === "opt"
        ? `Beste: ${optScore.toFixed(1)}${delta > 0 ? ` (+${delta.toFixed(1)})` : ""}`
        : `Huidig: ${curScore.toFixed(1)}`;

    $("btn-apply-opt").hidden = !(opt.has_changes && !st.mono_active);

    const swapBox = $("swap-box");
    const swaps = opt.swap_suggestions || [];
    if (swaps.length) {
      swapBox.hidden = false;
      swapBox.innerHTML = swaps.map((s) => `<div>⇄ ${escapeHtml(s)}</div>`).join("");
    } else {
      swapBox.hidden = true;
    }

    const fromStashSet = new Set(opt.from_stash_ids || []);
    const items =
      boardMode === "opt" ? opt.recommended_board || [] : st.board || [];

    const bySlot = new Map();
    if (boardMode === "opt") {
      let cursor = activeStart;
      for (const it of items) {
        const span = Math.max(1, Math.min(maxSlots, it.slots || 1));
        const localStart = Number.isInteger(it.slot_start) ? it.slot_start : -1;
        const start =
          localStart >= 0 && localStart + span <= maxSlots
            ? activeStart + localStart
            : cursor;
        bySlot.set(start, { ...it, _span: span, _start: start });
        cursor = Math.max(cursor, start + span);
      }
    } else {
      const fitsRange = (minSlot, maxSlot) => {
        const used = new Set();
        for (const it of items) {
          const span = Math.max(1, Math.min(maxSlots, it.slots || 1));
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
      const useLocalOffset = !useDirectGlobal && fitsRange(0, maxSlots);
      let cursor = activeStart;
      for (const it of items) {
        const span = Math.max(1, Math.min(maxSlots, it.slots || 1));
        let start = cursor;
        if (useDirectGlobal) {
          start = it.socket;
        } else if (useLocalOffset) {
          start = activeStart + it.socket;
        }
        bySlot.set(start, { ...it, _span: span, _start: start });
        cursor = Math.max(cursor, start + span);
      }
    }

    let slotsHtml = "";
    for (let s = 0; s < 10; ) {
      const placed = bySlot.get(s);
      if (placed) {
        const span = Math.min(placed._span, 10 - s);
        const isFromStash = boardMode === "opt" && fromStashSet.has(placed.instance_id);
        const ench = placed.enchantment || "";
        const enchCls = ench ? ` has-ench ench-${escapeHtml(ench)}` : "";
        const enchTag = ench ? `<span class="slot-ench-tag">🔮 ${escapeHtml(ench)}</span>` : "";
        const metaText = `${placed.tier || ""}${ench ? ` · 🔮 ${ench}` : ""}`;
        const fullLabel = `${placed.title || ""}${metaText ? ` (${metaText})` : ""}`;
        slotsHtml += `<button type="button" class="slot-item ${isFromStash ? "from-stash" : ""}${enchCls}" data-edit-ench="${escapeHtml(placed.instance_id)}" data-tooltip-title="${escapeHtml(placed.title)}" data-tooltip-meta="${escapeHtml(metaText)}" aria-label="${escapeHtml(fullLabel)}" style="grid-column: span ${span}">
          <span class="slot-num">${s + 1}</span>
          ${enchTag}
          <img src="/api/icons/${encodeURIComponent(placed.template_id)}?v=3" alt="">
        </button>`;
        s += span;
      } else {
        const isLocked = s < activeStart || s >= activeEnd;
        slotsHtml += `<div class="slot-cell ${isLocked ? "locked" : ""}">
          <span class="slot-num">${s + 1}</span>
        </div>`;
        s += 1;
      }
    }
    const miniBoardEl = $("mini-board");
    miniBoardEl.innerHTML = slotsHtml;

    const hovered = miniBoardEl.querySelector(".slot-item:hover, .slot-item:focus-visible");
    if (hovered) {
      showBoardTooltip(hovered);
    } else {
      hideBoardTooltip();
    }

    const expList = $("explanations-list");
    const exps = (opt.explanations || []).slice(0, 5);
    expList.innerHTML = exps.length
      ? exps.map((line) => `<li>${escapeHtml(line)}</li>`).join("")
      : `<li>Voeg items toe om synergieën te zien.</li>`;

    const stashItems = boardMode === "opt" ? opt.recommended_stash || [] : st.stash || [];
    const stashBlock = $("stash-block");
    if (stashItems.length) {
      stashBlock.hidden = false;
      $("stash-count").textContent = String(stashItems.length);
      $("stash-chips").innerHTML = stashItems
        .map(
          (it) => {
            const ench = it.enchantment ? ` <span class="ench-badge ench-${escapeHtml(it.enchantment)}">🔮 ${escapeHtml(it.enchantment)}</span>` : "";
            return `<span class="chip clickable ${fromStashSet.has(it.instance_id) ? "rec" : ""}" data-edit-ench="${escapeHtml(it.instance_id)}">${escapeHtml(it.title)}${ench}</span>`;
          }
        )
        .join("");
    } else {
      stashBlock.hidden = true;
    }

    renderEnchantEditor(st);

    const skills = st.skills || [];
    const skillsBlock = $("skills-block");
    if (skills.length) {
      skillsBlock.hidden = false;
      $("skills-count").textContent = String(skills.length);
      $("skills-chips").innerHTML = skills
        .map((sk) => {
          const resolved = sk.resolved !== false;
          const label = resolved ? sk.title : "Onbekende skill";
          const tip = resolved
            ? ((sk.tooltips && sk.tooltips.length) ? sk.tooltips.join(" | ") : sk.title)
            : (sk.instance_id || sk.title || "Onbekende skill");
          return `<span class="chip" title="${escapeHtml(tip)}">${escapeHtml(label)}</span>`;
        })
        .join("");
    } else {
      skillsBlock.hidden = true;
    }
  }

  function renderEnchantEditor(st) {
    const editor = $("ench-editor");
    if (!editor) return;
    if (!editingEnchantInstanceId) {
      editor.hidden = true;
      return;
    }
    const allOwned = [...(st.board || []), ...(st.stash || [])];
    const item = allOwned.find((it) => it.instance_id === editingEnchantInstanceId);
    if (!item) {
      editingEnchantInstanceId = null;
      editor.hidden = true;
      return;
    }
    editor.hidden = false;
    $("ench-editor-title").textContent = `🔮 ${item.title}`;
    const cur = item.enchantment || "";
    const avail = item.available_enchantments && typeof item.available_enchantments === "object"
      ? Object.keys(item.available_enchantments)
      : [];
    const opts = avail.length
      ? ["", ...ENCHANTMENTS.slice(1).filter((e) => avail.includes(e) || cur === e)]
      : ENCHANTMENTS;
    $("ench-editor-select").innerHTML = opts
      .map((e) => `<option value="${escapeHtml(e)}" ${cur === e ? "selected" : ""}>${e || "Geen enchant"}</option>`)
      .join("");
  }

  function renderBuilds(data) {
    const st = data.state || {};
    $("builds-hero-label").textContent = st.hero
      ? `Meta builds voor ${st.hero}`
      : "Live 10-win meta builds";

    const builds = (data.matched_builds || []).slice(0, 6);
    const list = $("builds-list");
    if (!builds.length) {
      list.innerHTML = `<div class="empty-box">Geen meta builds geladen. Klik op Vernieuw.</div>`;
      return;
    }

    list.innerHTML = builds
      .map((b) => {
        const matched = (b.matched || []).slice(0, 4).map((m) => m.title);
        const missing = (b.missing || []).slice(0, 4).map((m) => m.title);
        const buildUrl = (b.url || "").trim();
        const titleTxt = escapeHtml(b.title || b.archetype || "Build");
        const titleHtml = buildUrl
          ? `<a class="card-title build-title-link" href="${escapeHtml(buildUrl)}" data-open-url="${escapeHtml(buildUrl)}" target="_blank" rel="noopener">${titleTxt}</a>`
          : `<div class="card-title">${titleTxt}</div>`;
        return `<article class="card ${b.match_pct >= 50 ? "best" : ""}">
          <div class="card-top">
            <div class="card-title-wrap">
              ${titleHtml}
              <div class="card-meta">${escapeHtml(b.hero || "")} · ${b.match_count}/${b.total_items} items</div>
            </div>
            <span class="verdict-pill ${b.match_pct >= 50 ? "verdict-best" : "verdict-strong"}">${b.match_pct}%</span>
          </div>
          <div class="score-row">
            <div class="bar-bg"><div class="bar-fill" style="width:${b.match_pct}%"></div></div>
          </div>
          ${matched.length ? `<div class="build-matched">Heb: ${escapeHtml(matched.join(", "))}</div>` : ""}
          ${
            missing.length
              ? `<div class="build-missing">Mist: ${escapeHtml(missing.join(", "))}</div>`
              : `<div class="build-missing" style="color:var(--good)">Compleet!</div>`
          }
          ${
            buildUrl
              ? `<div class="build-foot"><a class="build-link" href="${escapeHtml(buildUrl)}" data-open-url="${escapeHtml(buildUrl)}" target="_blank" rel="noopener">Bekijk build ↗</a></div>`
              : ""
          }
        </article>`;
      })
      .join("");
  }

  function fmtNum(n) {
    return Number(n || 0).toLocaleString("nl-NL");
  }

  function statPillsHtml(c) {
    const out = [];
    if (c.damage > 0) out.push(`<span class="sp-pill sp-dmg">⚔️ ${fmtNum(c.damage)}</span>`);
    if (c.burn > 0) out.push(`<span class="sp-pill sp-burn">🔥 ${fmtNum(c.burn)}</span>`);
    if (c.poison > 0) out.push(`<span class="sp-pill sp-poison">☠️ ${fmtNum(c.poison)}</span>`);
    if (c.heal > 0) out.push(`<span class="sp-pill sp-heal">💚 ${fmtNum(c.heal)}</span>`);
    if (c.regen > 0) out.push(`<span class="sp-pill sp-heal">🌿 ${fmtNum(c.regen)}</span>`);
    if (c.shield > 0) out.push(`<span class="sp-pill sp-shield">🛡️ ${fmtNum(c.shield)}</span>`);
    if (c.haste > 0) out.push(`<span class="sp-pill sp-util">⚡ Haste ${c.haste}</span>`);
    if (c.slow > 0) out.push(`<span class="sp-pill sp-util">🕸️ Slow ${c.slow}</span>`);
    if (c.freeze > 0) out.push(`<span class="sp-pill sp-util">❄️ Freeze ${c.freeze}</span>`);
    if (c.uses > 0) out.push(`<span class="sp-pill">${c.uses}x gebruikt</span>`);
    return out.join("");
  }

  function dmgMixBarHtml(t) {
    const total = (t.damage || 0) + (t.burn || 0) + (t.poison || 0) + (t.sandstorm || 0);
    if (total <= 0) return "";
    const pct = (v) => ((100 * (v || 0)) / total).toFixed(1);
    return `<div class="dmg-mix-bar" title="Damage ${fmtNum(t.damage)} · Burn ${fmtNum(t.burn)} · Poison ${fmtNum(t.poison)} · Sandstorm ${fmtNum(t.sandstorm)}">
      ${t.damage > 0 ? `<div class="dmg-seg-dmg" style="width:${pct(t.damage)}%"></div>` : ""}
      ${t.burn > 0 ? `<div class="dmg-seg-burn" style="width:${pct(t.burn)}%"></div>` : ""}
      ${t.poison > 0 ? `<div class="dmg-seg-poison" style="width:${pct(t.poison)}%"></div>` : ""}
      ${t.sandstorm > 0 ? `<div class="dmg-seg-sand" style="width:${pct(t.sandstorm)}%"></div>` : ""}
    </div>`;
  }

  function renderBattleTimelineSvg(fight) {
    const tl = (fight && fight.timeline) || [];
    if (tl.length < 2) return "";
    const W = 360;
    const H = 104;
    const padL = 8;
    const padR = 8;
    const padT = 8;
    const padB = 18;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxT = Math.max(0.5, Number(tl[tl.length - 1].t || fight.duration_s || 1));
    let maxVal = Math.max(
      1,
      Number(fight.player_health_max || 0),
      Number(fight.opponent_health_max || 0)
    );
    for (const pt of tl) {
      maxVal = Math.max(
        maxVal,
        Number(pt.p_hp || 0),
        Number(pt.o_hp || 0),
        Number(pt.p_sh || 0),
        Number(pt.o_sh || 0)
      );
    }
    const sx = (t) => (padL + (Math.max(0, t) / maxT) * plotW).toFixed(1);
    const sy = (v) => (padT + plotH - (Math.max(0, v) / maxVal) * plotH).toFixed(1);
    const pathFor = (key) => {
      let d = "";
      for (const pt of tl) {
        const val = pt[key];
        if (val === null || val === undefined) continue;
        d += `${d ? "L" : "M"}${sx(pt.t || 0)},${sy(val)} `;
      }
      return d.trim();
    };
    const pHpPath = pathFor("p_hp");
    const oHpPath = pathFor("o_hp");
    const pShPath = pathFor("p_sh");
    const oShPath = pathFor("o_sh");
    const sandLine =
      fight.sandstorm_s !== null && fight.sandstorm_s !== undefined
        ? `<line x1="${sx(fight.sandstorm_s)}" y1="${padT}" x2="${sx(fight.sandstorm_s)}" y2="${H - padB}" stroke="#eab308" stroke-width="1" stroke-dasharray="3 3"/>`
        : "";
    return `<div class="battle-timeline-box">
      <svg class="battle-svg" viewBox="0 0 ${W} ${H}" aria-label="HP en Shield timeline">
        <line x1="${padL}" y1="${H - padB}" x2="${W - padR}" y2="${H - padB}" stroke="rgba(255,255,255,0.12)" stroke-width="1"/>
        ${sandLine}
        ${pShPath ? `<path d="${pShPath}" fill="none" stroke="#38bdf8" stroke-width="1.4" stroke-dasharray="3 2" opacity="0.85"/>` : ""}
        ${oShPath ? `<path d="${oShPath}" fill="none" stroke="#f59e0b" stroke-width="1.4" stroke-dasharray="3 2" opacity="0.85"/>` : ""}
        ${oHpPath ? `<path d="${oHpPath}" fill="none" stroke="#f26d78" stroke-width="2"/>` : ""}
        ${pHpPath ? `<path d="${pHpPath}" fill="none" stroke="#3fd17a" stroke-width="2"/>` : ""}
        <text x="${padL}" y="${H - 4}" fill="#8e9cb2" font-size="9">0s</text>
        <text x="${W - padR}" y="${H - 4}" text-anchor="end" fill="#8e9cb2" font-size="9">${maxT.toFixed(1)}s</text>
      </svg>
      <div class="battle-legend">
        <span>💚 Jij HP</span>
        <span>❤️ Tegenstander HP</span>
        <span>🛡️ Shield (gestippeld)</span>
      </div>
    </div>`;
  }

  function renderBattleSideCards(cards, emptyText) {
    if (!cards || !cards.length) {
      return `<div class="empty-box">${escapeHtml(emptyText)}</div>`;
    }
    const maxImpact = Math.max(1, ...cards.map((c) => c.impact || 0));
    return cards
      .map((c) => {
        const isSkill = c.card_type === "Skill";
        const pctBar = Math.round((100 * (c.impact || 0)) / maxImpact);
        const iconPath = isSkill
          ? `/api/skill-icons/${encodeURIComponent(c.template_id)}`
          : `/api/icons/${encodeURIComponent(c.template_id)}?v=3`;
        const iconHtml = c.template_id
          ? `<img class="${isSkill ? "battle-card-icon-skill" : ""}" src="${iconPath}" alt="" onerror="this.style.display='none'">`
          : "";
        const pills = statPillsHtml(c);
        return `<div class="stat-card-row">
          <div class="stat-card-top">
            <div class="stat-card-left">
              ${iconHtml}
              <span class="stat-card-title">${escapeHtml(c.title)}</span>
            </div>
            <span class="stat-card-share">${c.share_pct ? `${c.share_pct}%` : `${c.uses || 0}x`}</span>
          </div>
          ${pctBar > 0 ? `<div class="bar-bg" style="margin-top:4px;height:4px"><div class="bar-fill" style="width:${pctBar}%"></div></div>` : ""}
          ${pills ? `<div class="stat-pills-row">${pills}</div>` : ""}
        </div>`;
      })
      .join("");
  }

  function h2hRowHtml(label, pVal, oVal, pText, oText) {
    const pNum = Math.max(0, Number(pVal || 0));
    const oNum = Math.max(0, Number(oVal || 0));
    const tot = pNum + oNum;
    const pPct = tot > 0 ? Math.round((100 * pNum) / tot) : 50;
    const oPct = tot > 0 ? 100 - pPct : 50;
    return `<div class="battle-h2h-row">
      <div class="battle-h2h-top">
        <span style="color:var(--good);font-weight:700">${escapeHtml(pText)}</span>
        <span class="battle-h2h-lbl">${escapeHtml(label)}</span>
        <span style="color:var(--bad);font-weight:700">${escapeHtml(oText)}</span>
      </div>
      <div class="battle-h2h-bar">
        <div class="battle-h2h-p" style="width:${pPct}%"></div>
        <div class="battle-h2h-o" style="width:${oPct}%"></div>
      </div>
    </div>`;
  }

  function renderBattle(data) {
    const st = data.state || {};
    const combat = data.combat || {};
    const latest = combat.latest || null;
    const isCombatPhase = st.phase === "CombatState" || st.phase === "PVPCombatState";

    const battleBadge = $("battle-badge");
    if (battleBadge) {
      battleBadge.hidden = !isCombatPhase;
    }

    const latestId = latest ? String(latest.id || "") : "";

    const box = $("battle-content");
    if (!box) return;

    const latestMatchesRound =
      Boolean(latest) &&
      (!isCombatPhase ||
        (Number(latest.day || 0) === Number(st.day || 0) &&
          Number(latest.hour ?? -1) === Number(st.hour ?? -1)));

    const historyLen = (combat.history || []).length;
    const combatVersion = combat.version ?? historyLen;
    let battleKey = "";
    if (isCombatPhase && !latestMatchesRound) {
      const boardSig = (st.board || [])
        .map((it) => `${it.instance_id || it.template_id}:${it.tier || ""}`)
        .join(",");
      const skillSig = (st.skills || [])
        .map((sk) => sk.instance_id || sk.template_id || "")
        .join(",");
      const encTitleKey = (st.current_encounter && st.current_encounter.title) || "";
      battleKey = `live|${st.phase}|${st.day || 1}|${st.hour || 0}|${st.hero || ""}|${st.health ?? ""}|${st.health_max ?? ""}|${encTitleKey}|${boardSig}|${skillSig}`;
    } else {
      battleKey = `post|${combatVersion}|${historyLen}|${latestId}|${isCombatPhase ? 1 : 0}|${latestMatchesRound ? 1 : 0}|${st.hero || ""}`;
    }
    if (battleKey === lastBattleRenderKey) return;
    lastBattleRenderKey = battleKey;

    if (isCombatPhase && !latestMatchesRound) {
      const encTitle =
        (st.current_encounter && st.current_encounter.title) ||
        (st.phase === "PVPCombatState" ? "PvP Tegenstander" : "Gevecht");
      const boardItems = st.board || [];
      const skillItems = st.skills || [];
      let html = `
        <div class="stats-banner">
          <div>
            <div class="stats-banner-title">⚔️ ${escapeHtml(encTitle)}</div>
            <div class="stats-banner-sub">Dag ${st.day || 1}${st.hour ? ` · u${st.hour}` : ""} · ${st.hero || "Hero"}${st.health ? ` · ❤️ ${st.health}/${st.health_max || st.health}` : ""}</div>
          </div>
          <span class="battle-live-pill">● LIVE</span>
        </div>
        <div class="empty-box">Combat-simulatie wordt verwerkt... Live damage, burn, heal &amp; tegenstander-kaarten verschijnen zo.</div>
      `;
      if (boardItems.length) {
        html += `<div class="section-sep">Jouw actieve bord (${boardItems.length})</div>`;
        html += boardItems
          .map((it) => `<div class="stat-card-row">
            <div class="stat-card-top">
              <div class="stat-card-left">
                <img src="/api/icons/${encodeURIComponent(it.template_id)}?v=3" alt="" onerror="this.style.display='none'">
                <span class="stat-card-title">${escapeHtml(it.title)}</span>
              </div>
              <span class="stat-card-share">${escapeHtml(it.tier || "")}</span>
            </div>
          </div>`)
          .join("");
      }
      if (skillItems.length) {
        html += `<div class="section-sep">Jouw skills (${skillItems.length})</div>`;
        html += skillItems
          .map((sk) => `<div class="stat-card-row">
            <div class="stat-card-top">
              <div class="stat-card-left">
                <img class="battle-card-icon-skill" src="/api/skill-icons/${encodeURIComponent(sk.template_id)}" alt="" onerror="this.style.display='none'">
                <span class="stat-card-title">${escapeHtml(sk.title)}</span>
              </div>
            </div>
          </div>`)
          .join("");
      }
      box.innerHTML = html;
      return;
    }

    if (!latest) {
      box.innerHTML = `<div class="empty-box">Nog geen actieve battle.<br>Zodra een PvP- of PvE-gevecht start verschijnen hier beide kanten, HP-verloop, en live stats.</div>`;
      return;
    }

    const p = latest.player_totals || {};
    const o = latest.opponent_totals || {};
    const tl = latest.timeline || [];
    const lastPt = tl.length ? tl[tl.length - 1] : null;
    const sandTxt =
      latest.sandstorm_s !== null && latest.sandstorm_s !== undefined
        ? ` · 🌪️ ${latest.sandstorm_s}s`
        : "";
    const statusPill = isCombatPhase
      ? `<span class="battle-live-pill">● LIVE</span>`
      : `<span class="battle-live-pill idle">${latest.won ? "🏆 WINST" : "💀 VERLIES"}</span>`;
    const pHpSub = lastPt && lastPt.p_hp !== null && lastPt.p_hp !== undefined
      ? `Eind-HP ${fmtNum(lastPt.p_hp)}/${fmtNum(latest.player_health_max || 0)}`
      : `Max HP ${fmtNum(latest.player_health_max || 0)}`;
    const oHpSub = lastPt && lastPt.o_hp !== null && lastPt.o_hp !== undefined
      ? `Eind-HP ${fmtNum(lastPt.o_hp)}/${fmtNum(latest.opponent_health_max || 0)}`
      : `Max HP ${fmtNum(latest.opponent_health_max || 0)}`;

    const html = `
      <div class="stats-banner ${latest.won ? "won" : "lost"}">
        <div>
          <div class="stats-banner-title">⚔️ vs ${escapeHtml(latest.opponent_name || "Tegenstander")}</div>
          <div class="stats-banner-sub">Dag ${latest.day || 1}${latest.hour ? ` · u${latest.hour}` : ""} · ${escapeHtml(latest.combat_type || "PVE")} · ⏱️ ${latest.duration_s || 0}s${sandTxt}</div>
        </div>
        ${statusPill}
      </div>

      <div class="battle-vs-card">
        <div class="battle-vs-head">
          <span>Jij (${escapeHtml(latest.player_hero || st.hero || "Jij")}) · ${pHpSub}</span>
          <span>${escapeHtml(latest.opponent_hero || "Tegenstander")} · ${oHpSub}</span>
        </div>
        ${h2hRowHtml("Totale Damage", p.total_damage, o.total_damage, `${fmtNum(p.total_damage)} (${p.dps || 0}/s)`, `${fmtNum(o.total_damage)} (${o.dps || 0}/s)`)}
        ${h2hRowHtml("Direct / Burn / Poison", (p.damage || 0) + (p.burn || 0) + (p.poison || 0), (o.damage || 0) + (o.burn || 0) + (o.poison || 0), `${fmtNum(p.damage)} / 🔥${fmtNum(p.burn)} / ☠️${fmtNum(p.poison)}`, `${fmtNum(o.damage)} / 🔥${fmtNum(o.burn)} / ☠️${fmtNum(o.poison)}`)}
        ${h2hRowHtml("Heal+Regen & Shield", (p.total_heal || 0) + (p.shield || 0), (o.total_heal || 0) + (o.shield || 0), `💚${fmtNum(p.total_heal)} · 🛡️${fmtNum(p.shield)}`, `💚${fmtNum(o.total_heal)} · 🛡️${fmtNum(o.shield)}`)}
        ${h2hRowHtml("Crits & Tempo", (p.crits || 0) + (p.haste || 0) + (p.slow || 0), (o.crits || 0) + (o.haste || 0) + (o.slow || 0), `${p.crits || 0} crit · ⚡${p.haste || 0} · 🕸️${p.slow || 0}`, `${o.crits || 0} crit · ⚡${o.haste || 0} · 🕸️${o.slow || 0}`)}
      </div>

      ${renderBattleTimelineSvg(latest)}

      <div class="battle-side-hdr">
        <span class="section-sep">Tegenstander Kaarten &amp; Skills (${(latest.opponent_cards || []).length})</span>
        <button type="button" class="btn-mini" data-open-combat-log="1" title="Open gedetailleerde log op de website">↗ Log</button>
      </div>
      ${renderBattleSideCards(latest.opponent_cards, "Geen actieve tegenstander-kaarten geregistreerd.")}

      <div class="section-sep">Jouw Kaarten &amp; Skills (${(latest.player_cards || []).length})</div>
      ${renderBattleSideCards(latest.player_cards, "Geen actieve speler-kaarten geregistreerd.")}
    `;

    box.innerHTML = html;
  }

  function renderStats(data) {
    const st = data.state || {};
    const combat = data.combat || {};
    const latest = combat.latest || null;
    const history = combat.history || [];
    const ms = combat.match_stats || {};

    const badge = $("stats-badge");
    const isCombatPhase = st.phase === "CombatState" || st.phase === "PVPCombatState";
    if (history.length > 0) {
      badge.hidden = false;
      badge.textContent = String(history.length);
    } else {
      badge.hidden = true;
    }

    $("stats-summary-pill").textContent = history.length
      ? `${ms.wins || 0}-${ms.losses || 0} (${ms.win_rate_pct || 0}%)`
      : "0 gevechten";

    const box = $("stats-content");
    const statsKey = `${statsMode}|${combat.version ?? history.length}|${history.length}|${latest ? latest.id || "" : ""}|${isCombatPhase ? 1 : 0}`;
    if (statsKey === lastStatsRenderKey) return;
    lastStatsRenderKey = statsKey;

    if (!history.length) {
      box.innerHTML = `<div class="empty-box">
        ${isCombatPhase
          ? "⚔️ Gevecht is bezig — statistieken verschijnen zodra de combat-simulatie binnenkomt."
          : "Nog geen gevechtsstatistieken in deze run.<br>Zodra een gevecht begint verschijnen hier damage, burn, poison, heal, shield en DPS."}
      </div>`;
      return;
    }

    if (statsMode === "latest" && latest) {
      const p = latest.player_totals || {};
      const o = latest.opponent_totals || {};
      const cards = (latest.player_cards || []).slice(0, 8);
      const maxImpact = Math.max(1, ...cards.map((c) => c.impact || 0));
      const sandTxt = latest.sandstorm_s !== null && latest.sandstorm_s !== undefined ? ` · 🌪️ ${latest.sandstorm_s}s` : "";

      let html = `
        <div class="stats-banner ${latest.won ? "won" : "lost"}">
          <div>
            <div class="stats-banner-title">${latest.won ? "🏆 Winst" : "💀 Verlies"} vs ${escapeHtml(latest.opponent_name || "Tegenstander")}</div>
            <div class="stats-banner-sub">Dag ${latest.day || 1} · ${escapeHtml(latest.combat_type || "PVE")} · ⏱️ ${latest.duration_s || 0}s · ${p.dps || 0} DPS${sandTxt}</div>
          </div>
          <span class="verdict-pill ${latest.won ? "verdict-best" : "verdict-skip"}">${latest.won ? "WIN" : "LOSS"}</span>
        </div>

        <div class="stats-kpi-grid">
          <div class="stat-tile" style="--stat-color:#ef4444">
            <div class="stat-tile-lbl">Totale Damage</div>
            <div class="stat-tile-val">${fmtNum(p.total_damage)}</div>
            <div class="stat-tile-sub">Direct ${fmtNum(p.damage)} · ${p.dps || 0}/s</div>
          </div>
          <div class="stat-tile" style="--stat-color:#f97316">
            <div class="stat-tile-lbl">Burn</div>
            <div class="stat-tile-val">${fmtNum(p.burn)}</div>
            <div class="stat-tile-sub">Poison: ${fmtNum(p.poison)}</div>
          </div>
          <div class="stat-tile" style="--stat-color:#22c55e">
            <div class="stat-tile-lbl">Heal / Regen</div>
            <div class="stat-tile-val">${fmtNum(p.total_heal)}</div>
            <div class="stat-tile-sub">Heal ${fmtNum(p.heal)} · Reg ${fmtNum(p.regen)}</div>
          </div>
          <div class="stat-tile" style="--stat-color:#38bdf8">
            <div class="stat-tile-lbl">Shield</div>
            <div class="stat-tile-val">${fmtNum(p.shield)}</div>
            <div class="stat-tile-sub">Opgevangen: ${fmtNum(p.shield_absorbed)}</div>
          </div>
          <div class="stat-tile" style="--stat-color:#eab308">
            <div class="stat-tile-lbl">Crits / Uses</div>
            <div class="stat-tile-val">${fmtNum(p.crits)} / ${fmtNum(p.uses)}</div>
            <div class="stat-tile-sub">Haste ${fmtNum(p.haste)} · Slow ${fmtNum(p.slow)}</div>
          </div>
          <div class="stat-tile" style="--stat-color:#a855f7">
            <div class="stat-tile-lbl">Tegenstander</div>
            <div class="stat-tile-val">${fmtNum(o.total_damage)}</div>
            <div class="stat-tile-sub">Heal ${fmtNum(o.total_heal)} · Sh ${fmtNum(o.shield)}</div>
          </div>
        </div>
        ${dmgMixBarHtml(p)}
      `;

      if (cards.length) {
        html += `<div class="section-sep">Impact per kaart &amp; skill</div>`;
        html += cards
          .map((c) => {
            const pctBar = Math.round((100 * (c.impact || 0)) / maxImpact);
            const iconPath = c.card_type === "Skill"
              ? `/api/skill-icons/${encodeURIComponent(c.template_id)}`
              : `/api/icons/${encodeURIComponent(c.template_id)}?v=3`;
            const iconHtml = c.template_id
              ? `<img src="${iconPath}" alt="" onerror="this.style.display='none'">`
              : "";
            const pills = statPillsHtml(c);
            return `<div class="stat-card-row">
              <div class="stat-card-top">
                <div class="stat-card-left">
                  ${iconHtml}
                  <span class="stat-card-title">${escapeHtml(c.title)}</span>
                </div>
                <span class="stat-card-share">${c.share_pct ? `${c.share_pct}%` : `${c.uses || 0}x`}</span>
              </div>
              ${pctBar > 0 ? `<div class="bar-bg" style="margin-top:4px;height:4px"><div class="bar-fill" style="width:${pctBar}%"></div></div>` : ""}
              ${pills ? `<div class="stat-pills-row">${pills}</div>` : ""}
            </div>`;
          })
          .join("");
      }

      html += `<div class="opp-summary-row">
        <span><strong>Tegenstander (${escapeHtml(latest.opponent_name || "-")}):</strong> ${fmtNum(o.total_damage)} dmg (${o.dps || 0}/s)</span>
        <span>🔥 ${fmtNum(o.burn)} · ☠️ ${fmtNum(o.poison)} · 💚 ${fmtNum(o.total_heal)} · 🛡️ ${fmtNum(o.shield)}</span>
      </div>`;

      box.innerHTML = html;
      return;
    }

    // "run" mode
    const topCards = (ms.top_cards || []).slice(0, 6);
    const maxCardImpact = Math.max(1, ...topCards.map((c) => c.impact || 0));
    let html = `
      <div class="stats-banner ${ms.win_rate_pct >= 50 ? "won" : "lost"}">
        <div>
          <div class="stats-banner-title">Run Totaal (${ms.fights || 0} gevechten)</div>
          <div class="stats-banner-sub">PvP ${ms.pvp_wins || 0}-${ms.pvp_losses || 0} · PvE ${ms.pve_wins || 0}-${ms.pve_losses || 0} · Gem. ${ms.avg_dps || 0} DPS</div>
        </div>
        <span class="verdict-pill ${ms.win_rate_pct >= 50 ? "verdict-best" : "verdict-skip"}">${ms.win_rate_pct || 0}% WR</span>
      </div>

      <div class="stats-kpi-grid">
        <div class="stat-tile" style="--stat-color:#ef4444">
          <div class="stat-tile-lbl">Totale Damage</div>
          <div class="stat-tile-val">${fmtNum(ms.total_damage)}</div>
          <div class="stat-tile-sub">Pieke DPS: ${ms.best_dps || 0}/s</div>
        </div>
        <div class="stat-tile" style="--stat-color:#f97316">
          <div class="stat-tile-lbl">Burn + Poison</div>
          <div class="stat-tile-val">${fmtNum((ms.burn || 0) + (ms.poison || 0))}</div>
          <div class="stat-tile-sub">🔥 ${fmtNum(ms.burn)} · ☠️ ${fmtNum(ms.poison)}</div>
        </div>
        <div class="stat-tile" style="--stat-color:#22c55e">
          <div class="stat-tile-lbl">Heal + Regen</div>
          <div class="stat-tile-val">${fmtNum(ms.total_heal)}</div>
          <div class="stat-tile-sub">🛡️ Shield: ${fmtNum(ms.shield)}</div>
        </div>
      </div>
      ${dmgMixBarHtml(ms)}
    `;

    if (topCards.length) {
      html += `<div class="section-sep">Top MVP Kaarten (hele run)</div>`;
      html += topCards
        .map((c) => {
          const pctBar = Math.round((100 * (c.impact || 0)) / maxCardImpact);
          const iconPath = c.card_type === "Skill"
            ? `/api/skill-icons/${encodeURIComponent(c.template_id)}`
            : `/api/icons/${encodeURIComponent(c.template_id)}?v=3`;
          const iconHtml = c.template_id
            ? `<img src="${iconPath}" alt="" onerror="this.style.display='none'">`
            : "";
          return `<div class="stat-card-row">
            <div class="stat-card-top">
              <div class="stat-card-left">
                ${iconHtml}
                <span class="stat-card-title">${escapeHtml(c.title)}</span>
              </div>
              <span class="stat-card-share">${fmtNum(c.impact)} (${c.fights}x)</span>
            </div>
            <div class="bar-bg" style="margin-top:4px;height:4px"><div class="bar-fill" style="width:${pctBar}%"></div></div>
          </div>`;
        })
        .join("");
    }

    html += `<div class="section-sep">Recente gevechten</div>`;
    html += history
      .slice()
      .reverse()
      .slice(0, 6)
      .map((f) => {
        const pt = f.player_totals || {};
        return `<div class="fight-mini-row">
          <span>${f.won ? "🏆" : "💀"} Dag ${f.day} · ${escapeHtml(f.opponent_name || "")}</span>
          <span style="color:var(--muted);font-variant-numeric:tabular-nums">${fmtNum(pt.total_damage)} dmg · ${f.duration_s}s</span>
        </div>`;
      })
      .join("");

    box.innerHTML = html;
  }

  function renderLanguageButton(lang) {
    const btn = $("btn-lang");
    if (!btn) return;
    const active = lang || (window.I18n ? window.I18n.getLanguage() : "nl");
    btn.textContent = active.toUpperCase();
    btn.dataset.lang = active;
    if (window.I18n) {
      const title = window.I18n.t("lang.switch_title");
      btn.title = title;
      btn.setAttribute("aria-label", title);
    }
  }

  function choiceSignature(data) {
    const upgAdvice = data.upgrade_advice || {};
    const upgRecs = upgAdvice.active ? upgAdvice.recommendations || [] : [];
    return [
      ...(data.recommendations || []).map((r) => r.template_id),
      ...(data.skill_recommendations || []).map((s) => s.template_id),
      ...(data.encounter_recommendations || []).map((e) => e.template_id),
      ...(upgAdvice.active
        ? [`upg:${upgAdvice.trigger_title || ""}:${upgRecs.slice(0, 3).map((u) => u.instance_id).join(",")}`]
        : []),
    ].join("|");
  }

  // Detecteert fase-overgangen (keuze → choices, combat start → battle,
  // combat einde → stats). Er wordt alleen bij een overgang geswitcht, dus een
  // handmatige tabklik blijft staan tot de volgende overgang. Per payload hooguit
  // één switch; een nieuwe keuze wint.
  function autoSwitchTabs(data) {
    const st = data.state || {};
    const latest = (data.combat || {}).latest || null;
    const latestId = latest ? String(latest.id || "") : "";
    const phase = st.phase || "";
    const isCombatPhase = phase === "CombatState" || phase === "PVPCombatState";
    const sig = choiceSignature(data);

    let target = null;
    if (autoTabInitialized) {
      if (isCombatPhase && phase !== lastCombatPhase) {
        target = "battle";
        inFight = true;
      } else if (inFight && !isCombatPhase) {
        // Fase verlaat combat: gevecht voorbij.
        target = "stats";
        inFight = false;
      } else if (!inFight && !isCombatPhase && latestId && latestId !== lastCombatId) {
        // Nieuw gevechtsresultaat zonder (gedetecteerde) combat-fase, bv. log-fallback.
        target = "stats";
      }
      if (sig && sig !== lastChoiceSignature) target = "choices";
    } else {
      inFight = isCombatPhase;
      autoTabInitialized = true;
    }

    lastCombatPhase = phase;
    lastCombatId = latestId;
    lastChoiceSignature = sig;
    if (target && target !== activeTab) setTab(target, false);
  }

  function renderAll(data) {
    latestData = data;
    if (window.I18n) {
      const langChanged = window.I18n.syncFromPayload(data, { notify: false });
      if (langChanged) {
        lastBattleRenderKey = "";
        lastStatsRenderKey = "";
        window.I18n.applyDom();
      }
      renderLanguageButton(window.I18n.getLanguage());
    }
    autoSwitchTabs(data);
    renderHeader(data);
    renderChoices(data);
    renderBattle(data);
    renderBoard(data);
    renderBuilds(data);
    renderStats(data);
  }

  function applyCollapsedClass(collapsed) {
    isCollapsed = Boolean(collapsed);
    document.documentElement.classList.toggle("is-collapsed", isCollapsed);
    $("shell").classList.toggle("collapsed", isCollapsed);
    $("btn-collapse").textContent = isCollapsed ? "▴" : "▾";
  }

  function setupWindowControls() {
    const header = $("drag-header");
    const grip = $("resize-grip");

    let pointerDown = false;
    let activeAction = null; // "drag" | "resize" | null
    let dragStartX = 0;
    let dragStartY = 0;
    let winStartX = 0;
    let winStartY = 0;
    let resStartX = 0;
    let resStartY = 0;
    let resW = 410;
    let resH = 740;
    let curX = 24;
    let curY = 24;
    let curW = window.outerWidth || 410;

    let pendingMove = null;
    let moveRafId = 0;
    let moveInFlight = false;

    let pendingResize = null;
    let resizeRafId = 0;
    let resizeInFlight = false;

    function scheduleMove(x, y) {
      pendingMove = { x, y };
      curX = x;
      curY = y;
      if (!moveRafId && !moveInFlight) {
        moveRafId = requestAnimationFrame(flushMove);
      }
    }

    async function flushMove() {
      moveRafId = 0;
      if (moveInFlight || !pendingMove || !hasPyWebView()) return;
      const target = pendingMove;
      pendingMove = null;
      moveInFlight = true;
      try {
        await window.pywebview.api.move_window(target.x, target.y);
      } catch (err) {
        console.error("move_window failed", err);
      } finally {
        moveInFlight = false;
        if (pendingMove && activeAction === "drag") {
          if (!moveRafId) moveRafId = requestAnimationFrame(flushMove);
        }
      }
    }

    function scheduleResize(w, h) {
      pendingResize = { w, h };
      curW = w;
      expandedHeight = h;
      if (!resizeRafId && !resizeInFlight) {
        resizeRafId = requestAnimationFrame(flushResize);
      }
    }

    async function flushResize() {
      resizeRafId = 0;
      if (resizeInFlight || !pendingResize || !hasPyWebView()) return;
      const target = pendingResize;
      pendingResize = null;
      resizeInFlight = true;
      try {
        await window.pywebview.api.resize_window(target.w, target.h);
      } catch (err) {
        console.error("resize_window failed", err);
      } finally {
        resizeInFlight = false;
        if (pendingResize && activeAction === "resize") {
          if (!resizeRafId) resizeRafId = requestAnimationFrame(flushResize);
        }
      }
    }

    header.addEventListener("mousedown", async (e) => {
      if (e.button !== 0 || e.target.closest("[data-no-drag='true']")) return;
      if (!hasPyWebView()) return;
      pointerDown = true;
      activeAction = null;
      dragStartX = e.screenX;
      dragStartY = e.screenY;
      try {
        const st = await window.pywebview.api.get_window_state();
        if (!pointerDown) return;
        winStartX = st.x;
        winStartY = st.y;
        curX = st.x;
        curY = st.y;
        curW = st.width;
        if (!isCollapsed && st.expanded_height >= 320) {
          expandedHeight = st.expanded_height;
        }
        activeAction = "drag";
      } catch (_) {
        if (!pointerDown) return;
        winStartX = window.screenX;
        winStartY = window.screenY;
        curX = winStartX;
        curY = winStartY;
        activeAction = "drag";
      }
    });

    grip.addEventListener("mousedown", async (e) => {
      if (e.button !== 0 || !hasPyWebView() || isCollapsed) return;
      e.preventDefault();
      pointerDown = true;
      activeAction = null;
      resStartX = e.screenX;
      resStartY = e.screenY;
      try {
        const st = await window.pywebview.api.get_window_state();
        if (!pointerDown) return;
        curX = st.x;
        curY = st.y;
        resW = st.width;
        resH = st.height;
        curW = resW;
        activeAction = "resize";
      } catch (_) {
        if (!pointerDown) return;
        resW = window.innerWidth;
        resH = window.innerHeight;
        curW = resW;
        activeAction = "resize";
      }
    });

    window.addEventListener("mousemove", (e) => {
      if (!pointerDown || !hasPyWebView()) return;
      if (activeAction === "drag") {
        const nx = winStartX + (e.screenX - dragStartX);
        const ny = winStartY + (e.screenY - dragStartY);
        scheduleMove(nx, ny);
      } else if (activeAction === "resize") {
        const nw = Math.max(300, resW + (e.screenX - resStartX));
        const nh = Math.max(320, resH + (e.screenY - resStartY));
        scheduleResize(nw, nh);
      }
    });

    async function finishPointerAction() {
      const wasAction = activeAction;
      pointerDown = false;
      activeAction = null;
      if (!wasAction || !hasPyWebView()) return;

      if (wasAction === "drag") {
        if (pendingMove) {
          await flushMove();
        }
        try {
          await window.pywebview.api.save_geometry(curX, curY, curW, expandedHeight);
        } catch (err) {
          console.error("save_geometry failed", err);
        }
      } else if (wasAction === "resize") {
        if (pendingResize) {
          await flushResize();
        }
        try {
          await window.pywebview.api.save_geometry(curX, curY, curW, expandedHeight);
        } catch (err) {
          console.error("save_geometry failed", err);
        }
      }
    }

    window.addEventListener("mouseup", finishPointerAction);
    window.addEventListener("blur", finishPointerAction);

    window.addEventListener("pywebviewready", async () => {
      pywebviewApiReady = Boolean(
        window.pywebview &&
        window.pywebview.api &&
        typeof window.pywebview.api.move_window === "function"
      );
      if (!hasPyWebView()) return;
      try {
        const st = await window.pywebview.api.get_window_state();
        curX = st.x;
        curY = st.y;
        curW = st.width;
        expandedHeight = st.expanded_height || 740;
        applyCollapsedClass(st.collapsed);
        if (st.collapsed) {
          requestAnimationFrame(() => {
            const ch = measureCollapsedHeight();
            lastSyncedCollapsedHeight = ch;
            window.pywebview.api.set_collapsed(true, expandedHeight, ch).catch(() => {});
          });
        }
      } catch (err) {
        console.error("get_window_state failed", err);
      }
    });
  }

  function setupInteractions() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => setTab(btn.dataset.tab, true));
    });

    const tabsBar = $("tabs-bar");
    if (tabsBar) {
      tabsBar.addEventListener("keydown", (e) => {
        const tabs = Array.from(tabsBar.querySelectorAll('[role="tab"]'));
        if (!tabs.length) return;
        const idx = tabs.indexOf(document.activeElement);
        if (idx === -1) return;
        let nextIdx = -1;
        if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
        else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === "Home") nextIdx = 0;
        else if (e.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx >= 0) {
          e.preventDefault();
          tabs[nextIdx].focus();
          setTab(tabs[nextIdx].dataset.tab, true);
        }
      });
    }

    const battleContent = $("battle-content");
    if (battleContent) {
      battleContent.addEventListener("click", (e) => {
        if (!e.target.closest("[data-open-combat-log]")) return;
        const targetUrl = `${location.origin}/#combat-log-section`;
        if (hasPyWebView() && typeof window.pywebview.api.open_url === "function") {
          window.pywebview.api.open_url(targetUrl).catch(() => window.open(targetUrl, "_blank", "noopener"));
        } else {
          window.open(targetUrl, "_blank", "noopener");
        }
      });
    }

    const langBtn = $("btn-lang");
    if (langBtn) {
      langBtn.addEventListener("click", async () => {
        const cur = window.I18n ? window.I18n.getLanguage() : "nl";
        const next = cur === "nl" ? "en" : "nl";
        if (window.I18n) window.I18n.setLanguage(next);
        try {
          const data = await api("/api/settings/language", {
            method: "POST",
            body: JSON.stringify({ language: next }),
          });
          renderAll(data);
        } catch (err) {
          console.error("Language switch failed", err);
        }
      });
    }

    if (window.I18n) {
      renderLanguageButton(window.I18n.getLanguage());
      window.I18n.onChange((lang) => {
        renderLanguageButton(lang);
        window.I18n.applyDom();
        if (latestData) {
          lastBattleRenderKey = "";
          lastStatsRenderKey = "";
          renderAll(latestData);
        }
      });
    }

    $("btn-scan").addEventListener("click", () =>
      api("/api/scan", { method: "POST" })
        .then((r) => r.payload && renderAll(r.payload))
        .catch(console.error)
    );

    $("btn-dashboard").addEventListener("click", () => {
      if (hasPyWebView()) {
        window.pywebview.api.open_dashboard().catch(console.error);
      } else {
        window.open("/", "_blank");
      }
    });

    $("btn-collapse").addEventListener("click", async () => {
      const next = !isCollapsed;
      if (!isCollapsed && window.innerHeight >= 320) {
        expandedHeight = window.innerHeight;
      }
      applyCollapsedClass(next);
      const collapsedH = next ? measureCollapsedHeight() : null;
      lastSyncedCollapsedHeight = collapsedH || 0;
      if (hasPyWebView()) {
        try {
          await window.pywebview.api.set_collapsed(next, expandedHeight, collapsedH);
        } catch (err) {
          console.error("set_collapsed failed", err);
        }
      }
    });

    const shellEl = $("shell");
    if (shellEl) {
      shellEl.addEventListener("mouseenter", () => {
        if (isCollapsed && hasPyWebView() && typeof window.pywebview.api.set_opacity === "function") {
          window.pywebview.api.set_opacity(0.94).catch(() => {});
        }
      });
      shellEl.addEventListener("mouseleave", () => {
        if (isCollapsed && hasPyWebView() && typeof window.pywebview.api.set_opacity === "function") {
          window.pywebview.api.set_opacity(0.58).catch(() => {});
        }
      });
    }

    $("btn-quit").addEventListener("click", () => {
      if (hasPyWebView()) {
        window.pywebview.api.request_shutdown().catch(console.error);
      } else {
        api("/api/control/shutdown", { method: "POST" }).catch(console.error);
      }
    });

    $("btn-clear-offers").addEventListener("click", () =>
      api("/api/offers", { method: "DELETE" }).then(renderAll).catch(console.error)
    );

    $("btn-mode-opt").addEventListener("click", () => {
      boardMode = "opt";
      $("btn-mode-opt").classList.add("active");
      $("btn-mode-cur").classList.remove("active");
      if (latestData) renderBoard(latestData);
    });

    $("btn-mode-cur").addEventListener("click", () => {
      boardMode = "cur";
      $("btn-mode-cur").classList.add("active");
      $("btn-mode-opt").classList.remove("active");
      if (latestData) renderBoard(latestData);
    });

    $("btn-apply-opt").addEventListener("click", () =>
      api("/api/apply-optimization", { method: "POST" }).then(renderAll).catch(console.error)
    );

    $("btn-stats-latest").addEventListener("click", () => {
      statsMode = "latest";
      lastStatsRenderKey = "";
      $("btn-stats-latest").classList.add("active");
      $("btn-stats-run").classList.remove("active");
      if (latestData) renderStats(latestData);
    });

    $("btn-stats-run").addEventListener("click", () => {
      statsMode = "run";
      lastStatsRenderKey = "";
      $("btn-stats-run").classList.add("active");
      $("btn-stats-latest").classList.remove("active");
      if (latestData) renderStats(latestData);
    });

    $("btn-open-combat-log").addEventListener("click", () => {
      const targetUrl = `${location.origin}/#combat-log-section`;
      if (hasPyWebView() && typeof window.pywebview.api.open_url === "function") {
        window.pywebview.api.open_url(targetUrl).catch(() => window.open(targetUrl, "_blank", "noopener"));
      } else if (hasPyWebView() && typeof window.pywebview.api.open_dashboard === "function") {
        window.pywebview.api.open_dashboard().catch(console.error);
      } else {
        window.open(targetUrl, "_blank", "noopener");
      }
    });

    $("btn-refresh-builds").addEventListener("click", () =>
      api("/api/builds/refresh", { method: "POST" })
        .then(() => api("/api/state").then(renderAll))
        .catch(console.error)
    );

    $("builds-list").addEventListener("click", (e) => {
      const link = e.target.closest("[data-open-url]");
      if (!link) return;
      const url = link.dataset.openUrl || link.getAttribute("href");
      if (!url) return;
      e.preventDefault();
      if (hasPyWebView() && typeof window.pywebview.api.open_url === "function") {
        window.pywebview.api.open_url(url).catch(() => window.open(url, "_blank", "noopener"));
      } else {
        window.open(url, "_blank", "noopener");
      }
    });

    $("pane-board").addEventListener("click", (e) => {
      const target = e.target.closest("[data-edit-ench]");
      if (!target) return;
      const iid = target.dataset.editEnch;
      editingEnchantInstanceId = editingEnchantInstanceId === iid ? null : iid;
      if (latestData && latestData.state) {
        renderEnchantEditor(latestData.state);
      }
    });

    const miniBoardEl = $("mini-board");
    const boardTipEl = $("board-card-tooltip");
    if (miniBoardEl && boardTipEl) {
      miniBoardEl.addEventListener("pointerover", (e) => {
        const item = e.target.closest(".slot-item");
        if (item) showBoardTooltip(item);
      });
      miniBoardEl.addEventListener("pointerout", (e) => {
        const item = e.target.closest(".slot-item");
        if (!item) return;
        const related = e.relatedTarget;
        if (related && (item.contains(related) || boardTipEl.contains(related))) return;
        scheduleHideBoardTooltip();
      });
      miniBoardEl.addEventListener("focusin", (e) => {
        const item = e.target.closest(".slot-item");
        if (item) showBoardTooltip(item);
      });
      miniBoardEl.addEventListener("focusout", (e) => {
        const item = e.target.closest(".slot-item");
        if (!item) return;
        const related = e.relatedTarget;
        if (related && (item.contains(related) || boardTipEl.contains(related))) return;
        scheduleHideBoardTooltip();
      });
      boardTipEl.addEventListener("pointerenter", () => {
        clearTimeout(tooltipHideTimer);
        tooltipHideTimer = null;
      });
      boardTipEl.addEventListener("pointerleave", (e) => {
        const related = e.relatedTarget;
        if (related && related.closest && related.closest(".slot-item")) return;
        scheduleHideBoardTooltip();
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") hideBoardTooltip();
      });
    }

    $("ench-editor-select").addEventListener("change", (e) => {
      if (!editingEnchantInstanceId) return;
      api(`/api/owned/${encodeURIComponent(editingEnchantInstanceId)}`, {
        method: "PATCH",
        body: JSON.stringify({ enchantment: e.target.value }),
      })
        .then(renderAll)
        .catch(console.error);
    });

    $("ench-editor-close").addEventListener("click", () => {
      editingEnchantInstanceId = null;
      $("ench-editor").hidden = true;
    });

    $("choices-list").addEventListener("click", (e) => {
      const buyBtn = e.target.closest("[data-buy-item]");
      if (buyBtn) {
        api(`/api/offers/${encodeURIComponent(buyBtn.dataset.buyItem)}/buy`, { method: "POST" })
          .then(renderAll)
          .catch(console.error);
        return;
      }
      const delItem = e.target.closest("[data-del-item]");
      if (delItem) {
        api(`/api/offers/${encodeURIComponent(delItem.dataset.delItem)}`, { method: "DELETE" })
          .then(renderAll)
          .catch(console.error);
        return;
      }
      const pickSkill = e.target.closest("[data-pick-skill]");
      if (pickSkill) {
        api(`/api/offered-skills/${encodeURIComponent(pickSkill.dataset.pickSkill)}/pick`, { method: "POST" })
          .then(renderAll)
          .catch(console.error);
        return;
      }
      const delSkill = e.target.closest("[data-del-skill]");
      if (delSkill) {
        api(`/api/offered-skills/${encodeURIComponent(delSkill.dataset.delSkill)}`, { method: "DELETE" })
          .then(renderAll)
          .catch(console.error);
      }
    });

    // Quick autocomplete search
    const input = $("offer-search");
    const sugBox = $("offer-suggestions");
    let timer = null;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (!q) {
        sugBox.hidden = true;
        return;
      }
      timer = setTimeout(async () => {
        try {
          const hero = (latestData && latestData.state && latestData.state.hero) || "";
          const rows = await api(`/api/choices/search?q=${encodeURIComponent(q)}&hero=${encodeURIComponent(hero)}&limit=10`);
          if (!rows.length) {
            sugBox.hidden = true;
            return;
          }
          sugBox.innerHTML = rows
            .map(
              (r) =>
                `<li data-kind="${escapeHtml(r.kind)}" data-tid="${escapeHtml(r.id)}">
                  <span>${escapeHtml(r.title)}</span>
                  <span class="sug-sub">${escapeHtml(r.kind)}</span>
                </li>`
            )
            .join("");
          sugBox.hidden = false;
        } catch (err) {
          console.error(err);
        }
      }, 150);
    });

    sugBox.addEventListener("click", async (e) => {
      const li = e.target.closest("li[data-tid]");
      if (!li) return;
      const tid = li.dataset.tid;
      const kind = li.dataset.kind;
      input.value = "";
      sugBox.hidden = true;
      try {
        if (kind === "skill") {
          renderAll(await api("/api/offered-skills", { method: "POST", body: JSON.stringify({ template_id: tid }) }));
        } else if (kind === "encounter") {
          renderAll(await api("/api/offered-encounters", { method: "POST", body: JSON.stringify({ template_id: tid }) }));
        } else {
          renderAll(await api("/api/offers", { method: "POST", body: JSON.stringify({ template_id: tid }) }));
        }
      } catch (err) {
        console.error(err);
      }
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".autocomplete-wrap")) {
        sugBox.hidden = true;
      }
    });
  }

  function connectWs() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);
    ws.onopen = () => {
      reconnectDelay = 800;
    };
    ws.onmessage = (evt) => {
      try {
        renderAll(JSON.parse(evt.data));
      } catch (_) {}
    };
    ws.onclose = () => {
      setTimeout(connectWs, reconnectDelay);
      reconnectDelay = Math.min(5000, reconnectDelay * 1.5);
    };
  }

  setupWindowControls();
  setupInteractions();
  api("/api/state").then(renderAll).catch(() => {});
  connectWs();
})();
