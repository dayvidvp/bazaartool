(() => {
  const STORAGE_KEY = "bazaar_helper_language";
  const SUPPORTED = ["nl", "en"];
  const DEFAULT_LANG = "nl";

  const nl = {
    "lang.label": "Taal",
    "lang.nl": "Nederlands",
    "lang.en": "Engels",
    "lang.switch_title": "Wissel taal (NL / EN)",
    "status.ready": "Klaar",
  };

  const en = {
    "lang.label": "Language",
    "lang.nl": "Dutch",
    "lang.en": "English",
    "lang.switch_title": "Switch language (NL / EN)",
    "status.ready": "Ready",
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
