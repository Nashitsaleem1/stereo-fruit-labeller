// The demo page: choose an example or upload a pair, run the paper's pipeline on the server, look at every step.
"use strict";
const $ = (id) => document.getElementById(id);
const T = (s) => (window.tr ? window.tr(s) : s);          // for text drawn on the canvas
const UP = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4M7 9l5-5 5 5M4 20h16"/></svg>';
const CLASS_TEXT = { "unripe": "unripe", "semi-ripe": "semi-ripe", "fully-ripe": "fully ripe" };
const STAGES = [["start", "Read the files"], ["model", "Load the ripeness classifier"], ["rectify", "Align the two photos"],
  ["detect", "Find the tomatoes and their ripeness"], ["measure", "Outline each tomato and measure its distance"]];
const TABS = [
  ["pair", "Aligned photos", "The calibration lines the two photos up, so the same point of a tomato lies on the same line in both."],
  ["detect", "Ripeness", "The classifier finds each tomato and says if it is unripe, semi-ripe or fully ripe. The number is how sure it is."],
  ["mask", "Outline and size", "Inside each box, GrabCut separates the tomato from its background. An ellipse is fitted to the outline; its long axis (white line) is the size in pixels."],
  ["depth", "Distance", "Points on the tomato are found again in the right photo. How far they shift gives the distance, and with it the diameter in millimetres."],
];
const S = { pick: null, files: {}, job: null, res: null, ex: null, img: {}, tab: "detect", sel: null, busy: false };

// ---------------------------------------------------------------- choosing
function choose(id) {
  S.pick = id;
  document.querySelectorAll(".pick").forEach((p) => {
    const on = p.dataset.id === id;
    p.classList.toggle("on", on); p.querySelector("button").setAttribute("aria-pressed", String(on));
  });
  $("ownBox").hidden = id !== "own";
  refresh();
}
function refresh() {
  const need = ["left", "right", "calibration"].filter((k) => !S.files[k]);
  const ok = S.pick && (S.pick !== "own" || !need.length);
  $("run").disabled = !ok || S.busy;
  $("runHint").textContent = S.busy ? "" : !S.pick ? "Choose one first." : ok ? "" : "Add both photos and the calibration file.";
}
function drawPicks(examples) {
  const card = (id, pic, title, text, links) => el("div", { class: "pick", "data-id": id },
    el("button", { type: "button", "aria-pressed": "false", on: { click: () => choose(id) } }, pic, el("span", { class: "txt" }, el("b", {}, title), el("span", {}, text))), links);
  const own = el("span", { class: "own" }); own.innerHTML = UP;
  $("picks").replaceChildren(
    ...examples.map((e) => {
      const u = (f) => `/api/demo/examples/${e.id}/${f}`;
      return card(e.id, el("img", { src: u("thumb.jpg"), alt: "" }), e.title, e.text,
        el("div", { class: "files" }, el("span", {}, "Files:"), " ", el("a", { href: u("left.jpg") }, "left"), " · ", el("a", { href: u("right.jpg") }, "right"), " · ", el("a", { href: u("calibration.npz") }, "calibration")));
    }),
    card("own", own, "Your own photos", "Upload a left photo, a right photo and the calibration file of your cameras."));
  const DROPS = [["left", "Left photo", "JPG or PNG", "image/jpeg,image/png"], ["right", "Right photo", "JPG or PNG", "image/jpeg,image/png"],
    ["calibration", "Calibration file", ".npz or .json", ".npz,.json"]];
  $("drops").replaceChildren(...DROPS.map(([k, title, kind, accept]) => {
    const name = el("span", { class: "name muted", "data-no-i18n": true });
    const input = el("input", { type: "file", accept, "aria-label": title });
    const box = el("label", { class: "drop" }, el("b", {}, title), el("span", { class: "muted small" }, kind), name, input);
    const set = (f) => { if (!f) return; S.files[k] = f; name.textContent = f.name; box.classList.add("has"); refresh(); };
    input.onchange = () => set(input.files[0]);
    box.ondragover = (ev) => { ev.preventDefault(); box.classList.add("over"); };
    box.ondragleave = () => box.classList.remove("over");
    box.ondrop = (ev) => { ev.preventDefault(); box.classList.remove("over"); set(ev.dataTransfer.files[0]); };
    return box;
  }));
}

// ---------------------------------------------------------------- running
function showSteps(stage, p) {
  const at = STAGES.findIndex(([k]) => k === stage);
  $("steps").replaceChildren(...STAGES.map(([k, t], i) => el("li", { class: i < at ? "done" : i === at ? "now" : "" }, el("span", {}, t),
    i === at && p && p.total ? el("span", { class: "muted small" }, `${p.done} of ${p.total}`) : null)));
}
function fail(msg) {
  $("progCard").hidden = true; $("fail").hidden = false; $("fail").textContent = msg;
  S.busy = false; refresh();
}
async function run() {
  S.busy = true; refresh();
  $("fail").hidden = true; $("out").hidden = true; $("progCard").hidden = false; $("progTime").textContent = "";
  const form = new FormData();
  if (S.pick === "own") {
    for (const k of ["left", "right", "calibration"]) form.append(k, S.files[k]);
    $("progTitle").textContent = "Uploading";
  } else { form.append("example", S.pick); $("progTitle").textContent = "Starting"; }
  showSteps("", null);
  $("progCard").scrollIntoView({ block: "nearest", behavior: "smooth" });
  let r, d;
  try {
    r = await fetch("/api/demo/run", { method: "POST", body: form, headers: { "X-Demo": "1" } });
    if (r.status === 401) { location.href = "/login"; return; }
    d = await r.json().catch(() => ({}));
  } catch (e) { return fail("The server could not be reached. Check your internet connection."); }
  if (!r.ok) return fail(r.status === 413 ? "The files are too large (45 MB together at most)." : d.error || "The run could not start.");
  S.job = d.job;
  let misses = 0;
  for (;;) {
    await new Promise((ok) => setTimeout(ok, 700));
    let j;
    try { j = await api("/api/demo/jobs/" + S.job); misses = 0; }
    catch (e) { if (++misses < 8) continue; return fail("The connection to the run was lost. Please run it again."); }
    if (j.state === "waiting") { $("progTitle").textContent = "Waiting for other runs"; $("progTime").textContent = `${j.ahead} before you`; continue; }
    if (j.state === "running") {
      $("progTitle").textContent = "Running"; $("progTime").textContent = `${Math.round(j.seconds)} s`;
      showSteps(j.progress.stage || "start", j.progress); continue;
    }
    if (j.state === "failed") return fail(j.error);
    S.res = j.result; S.ex = j.example; S.seconds = j.seconds; S.sel = null;
    break;
  }
  try {
    await Promise.all(["left", "right"].map((s) => new Promise((ok, no) => {
      const im = new Image(); im.onload = ok; im.onerror = no; im.src = `/api/demo/jobs/${S.job}/${s}.jpg`; S.img[s] = im;
    })));
  } catch (e) { return fail("The connection to the run was lost. Please run it again."); }
  $("progCard").hidden = true; $("out").hidden = false; S.busy = false; refresh();
  showResult(); $("out").scrollIntoView({ block: "start", behavior: "smooth" });
}

// ---------------------------------------------------------------- the result
const num = (v, d) => v === null || v === undefined ? "—" : v.toFixed(d);
function truthFruit() {                                       // the tomato of this example that was measured by hand
  const t = S.ex && S.ex.truth;
  if (!t) return null;
  const near = S.res.fruit.map((f) => [Math.hypot(f.cx_px - t.x, f.cy_px - t.y), f]).sort((a, b) => a[0] - b[0])[0];
  return near && near[0] < 30 ? near[1] : null;
}
function why(f) {
  if (f.counted) return ["ok", "Yes"];
  const fl = f.flags || "";
  if (fl.includes("outside-stereo-overlap")) return ["", "No: only the left camera sees it"];
  if (fl.includes("edge-clipped")) return ["", "No: cut off by the photo's edge"];
  if (fl.includes("no-depth")) return ["", "No: its distance could not be measured"];
  if (fl.includes("mask-failed")) return ["", "No: its outline could not be found"];
  if (fl.includes("non-square-box")) return ["", "No: partly hidden or two tomatoes in one"];
  return ["", "No: the distance is uncertain"];
}
function showResult() {
  const R = S.res, tile = (l, v, sub, c) => el("div", { class: "stat " + (c || "") }, el("div", { class: "label" }, l), el("div", { class: "value" }, v), sub ? el("div", { class: "sub" }, sub) : null);
  const ripe = R.mass_by_class["fully-ripe"] || 0;
  $("stats").replaceChildren(
    tile("Possible tomatoes found", String(R.found), "also unsure ones"),
    tile("Measured and counted", String(R.counted)),
    tile("Yield from size", `${Math.round(R.mass_size_g)} g`, R.counted ? `${Math.round(ripe)} g of it fully ripe` : "", "good"),
    tile("Yield from counting only", `${Math.round(R.mass_count_g)} g`, `${R.counted} × ${R.mean_mass_g} g`));
  const notes = R.notes.map((n) => el("div", { class: "callout" }, n));
  if (!R.found) notes.push(el("div", { class: "callout warn" }, "No tomatoes were found in the left photo."));
  else if (!R.counted) notes.push(el("div", { class: "callout warn" }, "Tomatoes were found, but none could be measured. Check that the left and right photos are not swapped and that the calibration file belongs to these cameras."));
  const t = truthFruit();
  if (t && t.diameter_mm) notes.push(el("div", { class: "callout ok" },
    `Tomato ${t.id} was also measured by hand: ${S.ex.truth.width_mm} mm wide with a caliper. The pipeline says ${num(t.diameter_mm, 1)} mm.`,
    S.ex.truth.mass_g ? " " : null,
    S.ex.truth.mass_g ? el("span", {}, `It weighed ${S.ex.truth.mass_g} g on a scale; the estimate is ${num(t.mass_g, 1)} g.`) : null));
  if (S.ex && S.ex.paper) notes.push(el("div", { class: "callout ok" },
    `The paper reports ${S.ex.paper.count} tomatoes and ${S.ex.paper.mass_g} g for this pair. Small differences are normal, because GrabCut starts from random numbers.`));
  $("notes").replaceChildren(...notes);
  $("tabs").replaceChildren(...TABS.map(([k, t2]) => el("button", { type: "button", "data-k": k, on: { click: () => { S.tab = k; paint(); } } }, t2)));
  $("rows").replaceChildren(...R.fruit.map((f) => {
    const [c, text] = why(f);
    const go = () => { S.sel = S.sel === f.id ? null : f.id; if (S.sel && (S.tab === "pair" || S.tab === "detect")) S.tab = "depth"; paint(); if (S.sel) $("views").scrollIntoView({ block: "center", behavior: "smooth" }); };
    return el("tr", { "data-id": f.id, tabindex: "0", on: { click: go, keydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); go(); } } } },
      el("td", {}, String(f.id)),
      el("td", {}, el("span", { class: "sw", style: `background:${RIPE_COLOR[f.class]}` }), el("span", {}, CLASS_TEXT[f.class] || f.class)),
      el("td", { class: "num" }, num(f.depth_m, 2)), el("td", { class: "num" }, num(f.diameter_mm, 1)),
      el("td", { class: "num" }, num(f.mass_g, 0)),
      el("td", {}, el("span", { class: "pill " + c }, text), f.counted && f.outside_fit ? el("span", { class: "muted small", style: "margin-left:6px" }, "mass is a rough estimate") : null));
  }));
  paint();
}

// ---------------------------------------------------------------- drawing
function viewOf(side) {
  const R = S.res, f = S.sel && R.fruit.find((x) => x.id === S.sel);
  if (!f) return { x: 0, y: 0, w: R.width, h: R.height };
  const [x0, y0, x1, y1] = f.box, big = Math.max(x1 - x0, y1 - y0) * 2, h = big, w = big * 4 / 3;
  let x = (x0 + x1) / 2 - w / 2;
  if (side === "right") x -= f.disparity_px || 0;
  return { x, y: (y0 + y1) / 2 - h / 2, w, h };
}
function canvas(side) {
  const c = $(side === "left" ? "cL" : "cR"), v = viewOf(side), cssW = c.clientWidth || 500, dpr = Math.min(2, window.devicePixelRatio || 1);
  c.width = Math.round(cssW * dpr); c.height = Math.round(c.width * v.h / v.w);
  const g = c.getContext("2d"), k = c.width / v.w;
  g.fillStyle = "#111"; g.fillRect(0, 0, c.width, c.height);
  g.setTransform(k, 0, 0, k, -v.x * k, -v.y * k);
  g.drawImage(S.img[side], 0, 0);
  return { g, u: dpr / k, v };                              // u = one screen pixel, in photo pixels
}
function label(g, u, x, y, text, colour) {
  g.font = `600 ${12 * u}px system-ui, sans-serif`;
  const w = g.measureText(text).width + 8 * u;
  g.fillStyle = "rgba(0,0,0,.75)"; g.fillRect(x, y - 17 * u, w, 17 * u);
  g.fillStyle = colour; g.fillRect(x, y - 17 * u, 3 * u, 17 * u);
  g.fillStyle = "#fff"; g.fillText(text, x + 5 * u, y - 4.5 * u);
}
function paint() {
  const R = S.res; if (!R) return;
  const two = S.tab === "pair" || S.tab === "depth";
  $("views").classList.toggle("one", !two); $("figR").hidden = !two; $("whole").hidden = !S.sel;
  document.querySelectorAll("#tabs button").forEach((b) => { b.classList.toggle("on", b.dataset.k === S.tab); b.setAttribute("aria-pressed", String(b.dataset.k === S.tab)); });
  document.querySelectorAll("#rows tr").forEach((r) => r.classList.toggle("sel", Number(r.dataset.id) === S.sel));
  $("tabText").textContent = TABS.find(([k]) => k === S.tab)[2];
  const L = canvas("left"), Q = two ? canvas("right") : null;
  if (S.tab === "pair") {
    for (const { g, u, v } of [L, Q]) {
      g.strokeStyle = "rgba(255,225,60,.85)"; g.lineWidth = 1 * u; g.beginPath();
      for (let i = 1; i < 10; i++) { const y = v.y + v.h * i / 10; g.moveTo(v.x, y); g.lineTo(v.x + v.w, y); }
      g.stroke();
    }
    return;
  }
  const { g, u } = L;
  if (S.tab === "detect") {                                  // the strip only the left camera sees
    g.fillStyle = "rgba(0,0,0,.45)"; g.fillRect(0, 0, R.overlap_x, R.height);
    if (!S.sel) label(g, u, 4 * u, R.height - 6 * u, T("left camera only"), "#999");
  }
  for (const f of R.fruit) {
    const col = RIPE_COLOR[f.class] || "#fff", [x0, y0, x1, y1] = f.box;
    if (S.sel && f.id !== S.sel && S.tab !== "detect") continue;
    g.lineWidth = 2 * u; g.strokeStyle = col;
    if (S.tab === "detect") {
      g.strokeRect(x0, y0, x1 - x0, y1 - y0);
      label(g, u, x0, Math.max(17 * u, y0), S.sel || R.fruit.length < 30 ? `${f.id} · ${Math.round(f.det_conf * 100)} %` : String(f.id), col);
    }
    if (S.tab === "mask") {
      if (f.contour) {
        g.beginPath(); f.contour.forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y)); g.closePath();
        g.globalAlpha = .35; g.fillStyle = col; g.fill(); g.globalAlpha = 1; g.stroke();
      } else g.strokeRect(x0, y0, x1 - x0, y1 - y0);
      if (f.ellipse) {
        const [ex, ey, d1, d2, ang] = f.ellipse, a = ang * Math.PI / 180 + (d2 >= d1 ? Math.PI / 2 : 0), r = Math.max(d1, d2) / 2;
        g.strokeStyle = "#fff"; g.lineWidth = 1.5 * u;
        g.beginPath(); g.ellipse(ex, ey, d1 / 2, d2 / 2, ang * Math.PI / 180, 0, 2 * Math.PI); g.stroke();
        g.beginPath(); g.moveTo(ex - r * Math.cos(a), ey - r * Math.sin(a)); g.lineTo(ex + r * Math.cos(a), ey + r * Math.sin(a)); g.stroke();
      }
      label(g, u, x0, Math.max(17 * u, y0), `${f.id} · ${f.diameter_mm ? num(f.diameter_mm, 0) + " mm" : "—"}`, col);
    }
    if (S.tab === "depth") {
      if (!f.samples.length) { if (S.sel) label(g, u, x0, Math.max(17 * u, y0), `${f.id} · —`, col); continue; }
      const rad = (S.sel ? 4 : 1.8) * u;
      for (const [x, y, d, good] of f.samples) for (const [c, sx] of [[g, x], [Q.g, x - d]]) {
        c.beginPath(); c.arc(sx, y, rad, 0, 2 * Math.PI); c.fillStyle = good ? col : "#bbb"; c.fill();
        c.lineWidth = .8 * u; c.strokeStyle = "#fff"; c.stroke();
      }
      const text = `${f.id} · ${num(f.depth_m, 2)} m`;
      label(g, u, x0, Math.max(17 * u, y0), text, col);
      if (f.disparity_px) label(Q.g, Q.u, x0 - f.disparity_px, Math.max(17 * u, y0), text, col);
    }
  }
}
$("run").onclick = run;
$("whole").onclick = () => { S.sel = null; paint(); };
$("cL").onclick = (ev) => {                                  // click a tomato in the photo to zoom in on it
  if (!S.res || S.sel) return;
  const r = ev.target.getBoundingClientRect(), x = (ev.clientX - r.left) / r.width * S.res.width, y = (ev.clientY - r.top) / r.height * S.res.height;
  const f = S.res.fruit.find(({ box: [x0, y0, x1, y1] }) => x >= x0 && x <= x1 && y >= y0 && y <= y1);
  if (f) { S.sel = f.id; paint(); }
};
window.addEventListener("resize", () => paint());
(async () => {
  const me = await api("/api/me"); appBar(me, "/demo");
  const d = await api("/api/demo");
  if (!d.ready) { $("pickCard").replaceChildren(el("p", { class: "muted" }, "The demo is not set up on this server.")); return; }
  drawPicks(d.examples); refresh();
})();
