// Two languages: English (the source text in the pages) and Turkish (static/i18n-tr.js).
// The page is written in English; in Turkish this script replaces what is shown, also text that the page adds later.
//  - Whole blocks (a paragraph with <b> or <kbd> inside, a list item, a table cell) are looked up by their HTML, so the
//    Turkish word order stays natural: I18N.html["<english html>"] = "<turkish html>".
//  - Single pieces of text, button titles, placeholders: I18N.text["english"] = "turkish".
//  - Text with numbers or names in it: I18N.patterns = [[/^english (\d+)$/, "türkçe $1"], ...].
// Switching language reloads the page (the labelling screen saves first).
(function () {
  const KEY = "lt-lang";
  let lang = null;
  try { lang = localStorage.getItem(KEY); } catch (e) { /* default below */ }
  if (lang !== "en" && lang !== "tr") lang = /^tr\b/i.test(navigator.language || "") ? "tr" : "en";
  window.LANG = lang;
  document.documentElement.lang = lang;

  const D = () => window.I18N_TR || { text: {}, html: {}, patterns: [] };
  // for checking a translation: localStorage "lt-i18n-debug" = "1" collects what had no Turkish in window.I18N_MISSING
  let DEBUG = false;
  try { DEBUG = localStorage.getItem("lt-i18n-debug") === "1"; } catch (e) { /* off */ }
  const MISSING = new Set();
  window.I18N_MISSING = MISSING;
  const norm = (s) => s.replace(/\s+/g, " ").trim();

  // translate one string (also used by scripts for alerts, confirm boxes and the canvas)
  function tr(s) {
    if (lang !== "tr" || s == null) return s;
    const str = String(s), k = norm(str);
    if (!k) return str;
    const d = D();
    let out = d.text[k];
    if (out === undefined) {
      for (const [re, rep] of d.patterns) {
        const m = k.match(re);
        if (!m) continue;
        const r = typeof rep === "function" ? rep(...m.slice(1)) : k.replace(re, rep);
        if (r != null) { out = r; break; }       // a function may say "not mine" with null
      }
    }
    if (out === undefined) { if (DEBUG && /[A-Za-z]{3,}/.test(k)) MISSING.add(k); return str; }
    const lead = str.match(/^\s*/)[0], tail = str.match(/\s*$/)[0];
    return lead + out + tail;
  }
  window.tr = tr;

  const SKIP = new Set(["SCRIPT", "STYLE", "CANVAS", "SVG", "TEXTAREA", "CODE", "PRE"]);
  const INLINE = new Set(["B", "I", "EM", "STRONG", "KBD", "CODE", "A", "SMALL", "BR", "SUP", "SUB", "SPAN", "U"]);
  const ATTRS = ["title", "placeholder", "aria-label", "alt"];
  const done = new WeakSet();

  // a block whose content is text plus simple inline tags: try it as a whole, looked up by its visible text
  function blockKey(el) {
    if (!el.firstChild || el.children.length === 0) return null;
    for (const c of el.querySelectorAll("*")) {
      if (!INLINE.has(c.tagName) || c.id || (c.tagName === "SPAN" && c.className && !/^(muted|small|nowrap)$/.test(c.className))) return null;
    }
    return norm(el.textContent);
  }
  const blockHTML = blockKey;

  function walk(root) {
    if (lang !== "tr" || !root) return;
    if (root.nodeType === 3) { textNode(root); return; }
    if (root.nodeType !== 1 || SKIP.has(root.tagName) || root.closest?.("[data-no-i18n]")) return;
    for (const a of ATTRS) {
      const v = root.getAttribute(a);
      if (v) { const t = tr(v); if (t !== v) root.setAttribute(a, t); }
    }
    if (root.tagName === "INPUT" && /^(submit|button)$/i.test(root.type) && root.value) root.value = tr(root.value);
    const h = blockHTML(root);
    if (h) {
      const t = D().html[h];
      if (t !== undefined && !done.has(root)) { root.innerHTML = t; done.add(root); return; }
    }
    for (const c of [...root.childNodes]) walk(c);
  }
  function textNode(n) {
    const p = n.parentNode;
    if (!p || SKIP.has(p.nodeName) || p.closest?.("[data-no-i18n]")) return;
    const v = n.nodeValue, t = tr(v);
    if (t !== v) n.nodeValue = t;
  }

  function start() {
    if (lang !== "tr") return;
    walk(document.body);
    document.title = tr(document.title);
    new MutationObserver((muts) => {
      for (const m of muts) {
        if (m.type === "characterData") textNode(m.target);
        else if (m.type === "attributes") walk(m.target.nodeType === 1 ? m.target : null);
        else for (const n of m.addedNodes) { walk(n); if (n.nodeType === 1 && n.parentNode && blockHTML(n.parentNode)) walk(n.parentNode); }
      }
    }).observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS });
    const t = document.querySelector("title");
    if (t) new MutationObserver(() => { const v = tr(document.title); if (v !== document.title) document.title = v; })
      .observe(t, { childList: true, characterData: true, subtree: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();

  async function setLang(l) {
    if (l === lang) return;
    try { localStorage.setItem(KEY, l); } catch (e) { /* this page only */ }
    try { if (window.ltBeforeLangSwitch) await window.ltBeforeLangSwitch(); } catch (e) { /* reload anyway */ }
    location.reload();
  }
  window.setLang = setLang;
  // questions and alerts from the pages go through the dictionary too
  if (lang === "tr") {
    const c0 = window.confirm.bind(window), a0 = window.alert.bind(window);
    window.confirm = (m) => c0(tr(m));
    window.alert = (m) => a0(tr(m));
  }

  // the switch: two big buttons, always in the top bar
  window.langSwitch = function (big) {
    const box = document.createElement("span");
    box.className = "lang-switch" + (big ? " big" : "");
    box.setAttribute("data-no-i18n", "");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "Language / Dil");
    for (const [l, name] of [["en", "English"], ["tr", "Türkçe"]]) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = name;
      b.lang = l;
      b.className = l === lang ? "on" : "";
      b.setAttribute("aria-pressed", l === lang ? "true" : "false");
      b.title = l === "tr" ? "Türkçe kullan" : "Use English";
      b.onclick = () => setLang(l);
      box.append(b);
    }
    return box;
  };
})();
