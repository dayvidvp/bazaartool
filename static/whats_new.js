// Versie/build-badge en "Wat is er nieuw"-venster, gedeeld door dashboard en overlay.
// Elk element met [data-whats-new] toont "v<versie>" en opent bij klik de changelog
// uit GET /api/version (in de actieve taal).
(() => {
  const SEEN_KEY = "bazaar_helper_seen_version";
  const tr = (key, params) => (window.I18n ? window.I18n.t(key, params) : key);
  const lang = () => (window.I18n ? window.I18n.getLanguage() : "nl");

  let info = null;
  let dialog = null;

  function buildLabel(build) {
    return !build || build === "onbekend" ? tr("whatsnew.build_unknown") : build;
  }

  function readSeen() {
    try { return localStorage.getItem(SEEN_KEY) || ""; } catch (_) { return ""; }
  }

  function markSeen() {
    if (!info) return;
    try { localStorage.setItem(SEEN_KEY, info.version); } catch (_) { /* ignore */ }
    updateBadges();
  }

  // Tekst met `code`-stukjes veilig opbouwen (geen innerHTML).
  function richText(parent, text) {
    String(text).split("`").forEach((part, i) => {
      if (!part) return;
      if (i % 2 === 1) {
        const code = document.createElement("code");
        code.textContent = part;
        parent.appendChild(code);
      } else {
        parent.appendChild(document.createTextNode(part));
      }
    });
  }

  function updateBadges() {
    const isNew = !!info && readSeen() !== info.version;
    document.querySelectorAll("[data-whats-new]").forEach((el) => {
      el.textContent = info ? `v${info.version}` : "v…";
      el.title = info
        ? `${tr("whatsnew.version_line", { version: info.version, build: buildLabel(info.build) })} — ${tr("whatsnew.open_title")}`
        : tr("whatsnew.open_title");
      el.setAttribute("aria-label", el.title);
      el.classList.toggle("has-news", isNew);
    });
  }

  function ensureDialog() {
    if (dialog) return dialog;
    dialog = document.createElement("dialog");
    dialog.className = "whats-new-dialog";
    dialog.setAttribute("data-no-drag", "true");
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog) dialog.close();
    });
    document.body.appendChild(dialog);
    return dialog;
  }

  function renderDialog() {
    const dlg = ensureDialog();
    dlg.replaceChildren();

    const head = document.createElement("div");
    head.className = "wn-head";
    const title = document.createElement("h2");
    title.textContent = tr("whatsnew.title");
    const close = document.createElement("button");
    close.type = "button";
    close.className = "wn-close";
    close.textContent = "×";
    close.title = tr("common.close");
    close.setAttribute("aria-label", tr("common.close"));
    close.addEventListener("click", () => dlg.close());
    head.append(title, close);

    const meta = document.createElement("p");
    meta.className = "wn-meta";
    meta.textContent = info
      ? tr("whatsnew.version_line", { version: info.version, build: buildLabel(info.build) })
      : tr("common.loading");

    const body = document.createElement("div");
    body.className = "wn-body";
    const releases = (info && info.changelog) || [];
    if (info && !releases.length) {
      const empty = document.createElement("p");
      empty.className = "wn-empty";
      empty.textContent = tr("whatsnew.empty");
      body.appendChild(empty);
    }
    releases.forEach((rel, idx) => {
      const sec = document.createElement("section");
      sec.className = "wn-release";
      const h = document.createElement("h3");
      h.textContent = `v${rel.version}`;
      if (rel.date) {
        const d = document.createElement("span");
        d.className = "wn-date";
        d.textContent = rel.date;
        h.appendChild(d);
      }
      if (idx === 0 && info && rel.version === info.version) {
        const cur = document.createElement("span");
        cur.className = "wn-current";
        cur.textContent = tr("whatsnew.current");
        h.appendChild(cur);
      }
      sec.appendChild(h);
      (rel.sections || []).forEach((s) => {
        if (s.title) {
          const st = document.createElement("h4");
          st.textContent = s.title;
          sec.appendChild(st);
        }
        const ul = document.createElement("ul");
        (s.items || []).forEach((item) => {
          const li = document.createElement("li");
          richText(li, item);
          ul.appendChild(li);
        });
        sec.appendChild(ul);
      });
      body.appendChild(sec);
    });

    dlg.append(head, meta, body);
  }

  let loadSeq = 0;

  async function load(language) {
    const want = language || lang();
    // Bij snelle taalwissels kunnen antwoorden in andere volgorde binnenkomen:
    // alleen het laatst gestarte verzoek telt.
    const seq = ++loadSeq;
    try {
      const res = await fetch(`/api/version?lang=${encodeURIComponent(want)}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (seq !== loadSeq) return;
      info = { ...data, lang: want };
    } catch (err) {
      if (seq !== loadSeq) return;
      console.warn("[whats-new] versie laden mislukt", err);
    }
    updateBadges();
    if (dialog && dialog.open) renderDialog();
  }

  function open() {
    // Taal kan stil gewijzigd zijn (bv. via de payload van een ander venster).
    if (info && info.lang !== lang()) load(lang());
    renderDialog();
    const dlg = ensureDialog();
    if (!dlg.open) dlg.showModal();
    markSeen();
  }

  function init() {
    document.querySelectorAll("[data-whats-new]").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        open();
      });
    });
    // Gebruik de taal uit het event: tijdens de notify kan getLanguage() nog
    // tijdelijk de oude taal uit een eerdere payload teruggeven.
    if (window.I18n) window.I18n.onChange((l) => load(l));
    load();
  }

  window.WhatsNew = { open, reload: load };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
