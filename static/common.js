// Small helpers shared by every page: API calls, element building, the top bar, light/dark, toasts.
"use strict";
async function api(path, opts = {}) {
  const o = Object.assign({ headers: {} }, opts);
  if (o.body !== undefined && typeof o.body !== "string") {
    o.body = JSON.stringify(o.body);
    o.headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, o);
  if (r.status === 401 && !path.endsWith("/login")) { location.href = "/login"; throw new Error("not logged in"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(data.error || r.statusText), { status: r.status });
  return data;
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "on") for (const [ev, f] of Object.entries(v)) e.addEventListener(ev, f);
    else if (k === "class") e.className = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat(Infinity)) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}

async function logout() { await api("/api/logout", { method: "POST", body: {} }); location.href = "/login"; }

const RIPE_COLOR = { "unripe": "#009E73", "semi-ripe": "#E69F00", "fully-ripe": "#D55E00" };

// ---------------------------------------------------------------- icons (inline, no downloads)
const ICONS = {
  tomato: '<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="13.5" r="8" fill="#D55E00"/><path d="M12 5.5c-1.6-1.8-3.6-2-5-1.2 1.4.2 2.6 1 3.2 2.2-1.6-.4-3.2 0-4.2 1 1.8-.1 3.4.4 4.6 1.4M12 5.5c1.6-1.8 3.6-2 5-1.2-1.4.2-2.6 1-3.2 2.2 1.6-.4 3.2 0 4.2 1-1.8-.1-3.4.4-4.6 1.4" stroke="#1f7a55" stroke-width="1.6" stroke-linecap="round"/><path d="M12 3v3" stroke="#1f7a55" stroke-width="1.8" stroke-linecap="round"/></svg>',
  sun: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>',
  moon: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>',
  out: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/></svg>',
  home: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6h-6v6H4a1 1 0 0 1-1-1z"/></svg>',
  users: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="8" r="4"/><path d="M2 21c0-3.9 3.1-7 7-7s7 3.1 7 7M16 3.5a4 4 0 0 1 0 9M22 21c0-3-1.8-5.6-4.5-6.6"/></svg>',
  images: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="5" width="9" height="14" rx="2"/><rect x="13" y="5" width="9" height="14" rx="2"/></svg>',
  check: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 11l3 3 8-8"/><path d="M20 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>',
  trophy: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M7 4h10v6a5 5 0 0 1-10 0zM7 6H3v1a4 4 0 0 0 4 4M17 6h4v1a4 4 0 0 1-4 4M12 15v4M8 21h8M10 19h4"/></svg>',
  clock: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
  list: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/></svg>',
  download: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12M7 10l5 5 5-5M4 21h16"/></svg>',
  gear: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/></svg>',
  book: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5z"/><path d="M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5"/></svg>',
  play: '<svg class="i" viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>',
  plus: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
  copy: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  keyboard: '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/></svg>',
};
function icon(name) { const s = el("span", { style: "display:inline-flex" }); s.innerHTML = ICONS[name] || ""; return s; }

// ---------------------------------------------------------------- light / dark
function currentTheme() {
  const t = document.documentElement.getAttribute("data-theme");
  if (t) return t;
  return window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}
function themeButton() {
  const b = el("button", { class: "ghost icon", type: "button" });
  const paint = () => {
    const dark = currentTheme() === "dark";
    b.replaceChildren(icon(dark ? "sun" : "moon"));
    b.title = dark ? "Switch to light mode" : "Switch to dark mode";
    b.setAttribute("aria-label", b.title);
  };
  b.onclick = () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("lt-theme", next); } catch (e) { /* not saved, still switched */ }
    paint();
    document.dispatchEvent(new CustomEvent("themechange"));
  };
  paint();
  return b;
}

// ---------------------------------------------------------------- top bar
const ROLE_NAME = { admin: "Admin", supervisor: "Supervisor", grader: "Grader" };
function navFor(role) {
  if (role === "admin") return [["Dashboard", "/admin"], ["Labelling", "/tasks"], ["Guide", "/guide"]];
  if (role === "supervisor") return [["Dashboard", "/admin"], ["Guide", "/guide"]];
  if (role === "grader") return [["My tasks", "/tasks"], ["Guide", "/guide"]];
  return [["Guide", "/guide"], ["Sign in", "/login"]];
}
function initials(s) { return (s || "?").split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0].toUpperCase()).join(""); }
// Draws the bar into <header id="appbar">. me = the /api/me answer, or null on public pages.
function appBar(me, active) {
  const bar = document.getElementById("appbar");
  if (!bar) return;
  bar.className = "appbar";
  const brand = el("a", { class: "brand", href: me ? (me.role === "grader" ? "/tasks" : "/admin") : "/login" }, icon("tomato"), "Tomato Labels");
  const nav = el("nav", {}, ...navFor(me && me.role).concat(!me || me.demo ? [["Demo", "/demo"]] : []).map(([t, h]) => el("a", { href: h, class: h === active ? "active" : "" }, t)));
  const right = [langSwitch(), themeButton()];
  if (me) {
    right.unshift(el("a", { class: "user-chip", href: "/account", title: `My account: ${me.name || me.username} · ${me.username}` },
      el("span", { class: "avatar" }, initials(me.name || me.username)),
      el("span", { class: "uname" }, me.name || me.username),
      el("span", { class: "pill " + (me.role === "admin" ? "admin" : "") }, ROLE_NAME[me.role] || me.role)));
    right.push(el("button", { class: "ghost icon", title: "Sign out", "aria-label": "Sign out", on: { click: logout } }, icon("out")));
  }
  bar.replaceChildren(brand, nav, el("span", { class: "spacer" }), ...right);
}
// For pages anyone may open (guide, sign in): who is signed in, without sending visitors to /login.
async function whoAmI() {
  try { const r = await fetch("/api/me"); return r.ok ? await r.json() : null; } catch (e) { return null; }
}

// ---------------------------------------------------------------- feedback and formatting
function toast(msg, bad) {
  let box = document.querySelector(".toasts");
  if (!box) { box = el("div", { class: "toasts", role: "status", "aria-live": "polite" }); document.body.append(box); }
  const t = el("div", { class: "toast" + (bad ? " bad" : "") }, msg);
  box.append(t);
  setTimeout(() => t.remove(), bad ? 6000 : 3000);
}
const fmt = {
  when: (t) => t ? new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "",
  ago(t) {
    if (!t) return "";
    const s = Date.now() / 1000 - t;
    if (s < 60) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400) return Math.round(s / 3600) + " h ago";
    return Math.round(s / 86400) + " d ago";
  },
  pc: (x) => x === null || x === undefined ? "—" : Math.round(x * 100) + " %",
  v: (x) => x === null || x === undefined ? "—" : String(x),
};
function copyButton(getText, label = "Copy") {
  const b = el("button", { type: "button" }, icon("copy"), label);
  b.onclick = async () => {
    try { await navigator.clipboard.writeText(getText()); toast("Copied"); } catch (e) { toast("Could not copy: select it and press Ctrl+C", true); }
  };
  return b;
}

// ---------------------------------------------------------------- guided tour
// steps: [{ el: "css selector" (or none for a centred card), title, text, before() }]. The page behind is dimmed,
// the part being explained is cut out of the dimming, and a card says what it is. Next / Back / arrow keys / Esc.
const Tour = {
  steps: [], i: 0, name: "", nodes: null,
  start(name, steps) {
    Tour.name = name; Tour.steps = steps; Tour.i = 0;
    if (!Tour.nodes) {
      const block = el("div", { class: "tour-block" });               // catches clicks so nothing is drawn by accident
      const spot = el("div", { class: "tour-spot" });
      const pop = el("div", { class: "tour-pop", role: "dialog", "aria-modal": "true", "aria-live": "polite" });
      Tour.nodes = { block, spot, pop };
    }
    document.body.append(Tour.nodes.block, Tour.nodes.spot, Tour.nodes.pop);
    document.body.classList.add("touring");
    window.addEventListener("resize", Tour.place); window.addEventListener("scroll", Tour.place, true);
    document.addEventListener("keydown", Tour.key, true);
    Tour.show(0, 1);
  },
  target(s) {
    if (!s.el) return null;
    const t = document.querySelector(s.el);
    if (!t) return null;
    const r = t.getBoundingClientRect();
    return r.width && r.height ? t : null;                             // hidden parts are skipped
  },
  show(i, dir) {
    while (i >= 0 && i < Tour.steps.length) {
      const s = Tour.steps[i];
      if (s.before) s.before();
      if (!s.el || Tour.target(s)) break;
      i += dir;
    }
    if (i < 0) i = 0;
    if (i >= Tour.steps.length) return Tour.end(true);
    Tour.i = i;
    const s = Tour.steps[i], t = Tour.target(s);
    if (t) t.scrollIntoView({ block: "nearest", inline: "nearest" });
    const n = Tour.steps.length, last = i === n - 1;
    const back = el("button", { type: "button", on: { click: () => Tour.show(Tour.i - 1, -1) } }, "Back");
    back.disabled = i === 0;
    const next = el("button", { type: "button", class: "primary", on: { click: () => last ? Tour.end(true) : Tour.show(Tour.i + 1, 1) } },
      last ? "Finish" : "Next →");
    Tour.nodes.pop.replaceChildren(
      el("div", { class: "tour-count" }, `${i + 1} of ${n}`),
      el("div", { class: "tour-dots" }, ...Tour.steps.map((_, k) => el("span", { class: k === i ? "on" : k < i ? "seen" : "" }))),
      el("h3", {}, s.title), el("p", {}, s.text),
      el("div", { class: "tour-actions" }, el("button", { type: "button", class: "ghost", on: { click: () => Tour.end(true) } }, "Skip tour"),
        el("span", { class: "spacer" }), back, next));
    Tour.place();
    next.focus();
  },
  place() {
    if (!Tour.nodes || !Tour.nodes.pop.isConnected) return;
    const s = Tour.steps[Tour.i], t = Tour.target(s), { spot, pop } = Tour.nodes;
    const vw = innerWidth, vh = innerHeight, pad = 6, gap = 12;
    const pw = Math.min(340, vw - 24), ph = pop.offsetHeight || 180;
    let left, top;
    if (!t) {
      Object.assign(spot.style, { left: vw / 2 + "px", top: vh / 2 + "px", width: "0px", height: "0px" });
      left = (vw - pw) / 2; top = Math.max(12, (vh - ph) / 2);
    } else {
      const r = t.getBoundingClientRect();
      const x = Math.max(4, r.left - pad), y = Math.max(4, r.top - pad);
      const w = Math.min(vw - 8, r.right + pad) - x, h = Math.min(vh - 8, r.bottom + pad) - y;
      Object.assign(spot.style, { left: x + "px", top: y + "px", width: w + "px", height: h + "px" });
      if (y + h + gap + ph < vh) { top = y + h + gap; left = x + w / 2 - pw / 2; }               // below
      else if (y - gap - ph > 0) { top = y - gap - ph; left = x + w / 2 - pw / 2; }            // above
      else if (x + w + gap + pw < vw) { left = x + w + gap; top = y + h / 2 - ph / 2; }        // right
      else if (x - gap - pw > 0) { left = x - gap - pw; top = y + h / 2 - ph / 2; }            // left
      else { left = (vw - pw) / 2; top = vh - ph - 16; }                                       // big target: bottom
    }
    pop.style.width = pw + "px";
    pop.style.left = Math.max(12, Math.min(vw - pw - 12, left)) + "px";
    pop.style.top = Math.max(12, Math.min(vh - ph - 12, top)) + "px";
  },
  key(ev) {
    if (!document.body.classList.contains("touring")) return;
    if (ev.key === "Escape") Tour.end(true);
    else if (ev.key === "ArrowRight" || ev.key === "Enter") Tour.i === Tour.steps.length - 1 ? Tour.end(true) : Tour.show(Tour.i + 1, 1);
    else if (ev.key === "ArrowLeft") Tour.show(Tour.i - 1, -1);
    else return;
    ev.preventDefault(); ev.stopPropagation();
  },
  end(seen) {
    if (seen) { try { localStorage.setItem("lt-tour-" + Tour.name, "seen"); } catch (e) { /* asked again next time */ } }
    Object.values(Tour.nodes || {}).forEach(n => n.remove());
    document.body.classList.remove("touring");
    window.removeEventListener("resize", Tour.place); window.removeEventListener("scroll", Tour.place, true);
    document.removeEventListener("keydown", Tour.key, true);
  },
};
// A "Tour" button (put into `slot`, or the top bar) that replays the tour; the first visit starts it by itself.
function setupTour(name, steps, opts = {}) {
  const b = el("button", { type: "button", class: "ghost", title: "A short walk through this page" }, icon("play"), el("span", { class: "hide-narrow" }, "Tour"));
  b.onclick = () => Tour.start(name, steps);
  const bar = document.getElementById("appbar");
  if (opts.slot) opts.slot.replaceWith(b);
  else if (bar) { const sp = bar.querySelector(".spacer"); if (sp) sp.after(b); }
  let seen = null;
  try { seen = localStorage.getItem("lt-tour-" + name); } catch (e) { seen = "seen"; }   // no storage: don't nag
  if (opts.auto !== false && !seen) setTimeout(() => Tour.start(name, steps), opts.delay || 600);
}
