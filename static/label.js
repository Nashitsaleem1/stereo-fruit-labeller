// Labelling screen: two canvases (left and right image), ellipses per fruit, autosave.
"use strict";

const SIDES = ["left", "right"];
const HANDLE_PX = 7;          // handle radius on screen
const MIN_R = 3;              // smallest radius in image pixels

const S = {
  pair: null, marks: [], ghosts: [], leaves: [], leafGhosts: [], tags: [], leafTags: [], layer: "fruit", sel: -1, active: "left",
  img: {}, view: { left: null, right: null }, drag: null, space: false,
  dirty: false, saving: false, timer: null,
};

const cv = { left: document.getElementById("cv-left"), right: document.getElementById("cv-right") };

// ------------------------------------------------------------ geometry
function toImg(side, sx, sy) { const v = S.view[side]; return [(sx - v.ox) / v.s, (sy - v.oy) / v.s]; }
function toScr(side, x, y) { const v = S.view[side]; return [x * v.s + v.ox, y * v.s + v.oy]; }

function inside(e, x, y) {
  const c = Math.cos(e.angle), s = Math.sin(e.angle);
  const dx = x - e.cx, dy = y - e.cy;
  const u = dx * c + dy * s, w = -dx * s + dy * c;
  return (u * u) / (e.rx * e.rx) + (w * w) / (e.ry * e.ry) <= 1;
}
// eight handles, like a box around the ellipse: (u, w) = position along the long and the short axis
const HANDLE_SPOTS = [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [1, -1], [-1, 1], [-1, -1]];
function spot(e, u, w) {
  const c = Math.cos(e.angle), s = Math.sin(e.angle);
  return [e.cx + u * e.rx * c - w * e.ry * s, e.cy + u * e.rx * s + w * e.ry * c];
}
function handles(e) { return HANDLE_SPOTS.map(([u, w]) => ({ u, w, p: spot(e, u, w) })); }

// drag one handle while the opposite handle stays where it is.
// keep = Shift: keep the proportions (scale evenly, no turning); centre = Alt: scale around the centre instead.
function dragHandle(e, e0, u, w, x, y, turns = true, keep = false, centre = false) {
  const c = Math.cos(e0.angle), s = Math.sin(e0.angle);
  if (keep) {
    const [ax, ay] = centre ? [e0.cx, e0.cy] : spot(e0, -u, -w), [hx, hy] = spot(e0, u, w);
    const v0x = hx - ax, v0y = hy - ay, n = v0x * v0x + v0y * v0y;
    let k = n ? ((x - ax) * v0x + (y - ay) * v0y) / n : 1;
    k = Math.max(k, MIN_R / Math.min(e0.rx, e0.ry));
    e.rx = e0.rx * k; e.ry = e0.ry * k; e.angle = e0.angle;
    e.cx = ax + (e0.cx - ax) * k; e.cy = ay + (e0.cy - ay) * k;
    return;
  }
  if (centre) {
    const dx = x - e0.cx, dy = y - e0.cy;
    e.cx = e0.cx; e.cy = e0.cy;
    if (w === 0 && turns) {               // end of the long axis: resize and turn about the centre
      e.rx = Math.max(MIN_R, Math.hypot(dx, dy));
      e.angle = u > 0 ? Math.atan2(dy, dx) : Math.atan2(-dy, -dx);
      return;
    }
    if (u !== 0) e.rx = Math.max(MIN_R, Math.abs(dx * c + dy * s));
    if (w !== 0) e.ry = Math.max(MIN_R, Math.abs(-dx * s + dy * c));
    return;
  }
  const [fx, fy] = spot(e0, -u, -w), vx = x - fx, vy = y - fy;
  if (w === 0 && !turns) {               // side of a leaf box: longer or shorter only
    const along = vx * c + vy * s;
    e.rx = Math.max(MIN_R, Math.abs(along) / 2);
    const ha = Math.sign(along || u) * e.rx;
    e.cx = fx + ha * c; e.cy = fy + ha * s;
    return;
  }
  if (w === 0) {                         // end of the long axis: resize and turn
    const len = Math.hypot(vx, vy);
    e.rx = Math.max(MIN_R, len / 2);
    e.angle = u > 0 ? Math.atan2(vy, vx) : Math.atan2(-vy, -vx);
    e.cx = (fx + x) / 2; e.cy = (fy + y) / 2;
    return;
  }
  const along = vx * c + vy * s, across = -vx * s + vy * c;
  const a = u === 0 ? 0 : along, b = across;
  if (u !== 0) e.rx = Math.max(MIN_R, Math.abs(a) / 2);
  e.ry = Math.max(MIN_R, Math.abs(b) / 2);
  const ha = u === 0 ? 0 : Math.sign(a || u) * e.rx, hb = Math.sign(b || w) * e.ry;
  e.cx = fx + ha * c - hb * s; e.cy = fy + ha * s + hb * c;
}
// two layers share the editing code: fruit (ellipses) and leaves (rotated boxes). A leaf is held like a fruit
// (fruit_id = its leaf ID, rx/ry = half width/height) and converted to cx, cy, w, h, angle when saved.
const isLeaf = () => S.layer === "leaf";
const M = () => isLeaf() ? S.leaves : S.marks;            // the list being edited
const G = () => isLeaf() ? S.leafGhosts : S.ghosts;       // previous day's marks of that layer
const T = () => isLeaf() ? S.leafTags : S.tags;           // agreement batch: IDs (and centres) from the batch before
// the ID tag whose centre lies inside this new outline (and whose ID is not used yet), if any
function tagFor(side, e) {
  return T().find(t => t[side] && insideShape(e, t[side].cx, t[side].cy, isLeaf()) && !M().some(m => m.fruit_id === t.fruit_id));
}
const HEALTH_COLOURS = ["#009E73", "#E69F00", "#8c5a2b", "#56B4E9", "#CC79A7", "#0072B2", "#D55E00", "#999999"];
function itemColour(m, leaf) {
  if (!leaf) return RIPE_COLOR[m.ripeness];
  const k = S.pair.leaf_classes.indexOf(m.health);
  return HEALTH_COLOURS[(k < 0 ? 7 : k) % HEALTH_COLOURS.length];
}
const box2e = (b) => b ? { cx: b.cx, cy: b.cy, rx: b.w / 2, ry: b.h / 2, angle: b.angle } : null;
const e2box = (e) => e ? { cx: e.cx, cy: e.cy, w: 2 * e.rx, h: 2 * e.ry, angle: e.angle } : null;
function leafIn(l) { return Object.assign({}, l, { fruit_id: l.leaf_id, left: box2e(l.left), right: box2e(l.right) }); }
function leafOut(m) {
  return { leaf_id: m.fruit_id, health: m.health, left: e2box(m.left), right: e2box(m.right),
           origin: m.origin, unchecked: m.unchecked || null, draw_ms: m.draw_ms || 0, edit_ms: m.edit_ms || 0 };
}
function insideShape(e, x, y, leaf) {
  if (!leaf) return inside(e, x, y);
  const c = Math.cos(e.angle), s = Math.sin(e.angle), dx = x - e.cx, dy = y - e.cy;
  return Math.abs(dx * c + dy * s) <= e.rx && Math.abs(-dx * s + dy * c) <= e.ry;
}
// the round "turn" handle of a leaf box, a little beyond the middle of one long side
function turnSpot(side, e) {
  const [x, y] = spot(e, 0, -1), c = Math.cos(e.angle), s = Math.sin(e.angle), d = 22 / S.view[side].s;
  return [x + s * d, y - c * d];
}
function nextId() {
  let n = 0;
  const known = isLeaf() ? S.pair.known_leaf_ids : S.pair.known_ids;
  for (const id of [...known, ...M().map(m => m.fruit_id), ...G().map(m => m.fruit_id), ...T().map(m => m.fruit_id)]) {
    const k = parseInt(String(id).replace(/\D/g, ""), 10);
    if (!isNaN(k)) n = Math.max(n, k);
  }
  return (isLeaf() ? "L" : "F") + String(n + 1).padStart(2, "0");
}
function setLayer(layer) {
  S.layer = layer; S.sel = -1;
  document.getElementById("layerFruit").classList.toggle("on", layer === "fruit");
  document.getElementById("layerLeaf").classList.toggle("on", layer === "leaf");
  document.getElementById("hSelected").textContent = layer === "leaf" ? "Selected leaf" : "Selected fruit";
  document.getElementById("hList").textContent = layer === "leaf" ? "Leaves in this pair" : "Fruit in this pair";
  prevInfo(); panel(); draw();
}

// ------------------------------------------------------------ colour (display only; images and labels unchanged)
// mode: "none" | "auto" (grey world) | "pick" (a white card the annotator clicks; the click points are kept, so the
// same card is reused on the next pair while the camera has not moved). bright: -100..100, applied as a gamma.
const C = { mode: "none", bright: 0, points: { left: null, right: null }, picking: false, gains: {}, disp: {} };

// each pair has its own settings, saved on the server for this annotator: a pair opens the way it was left,
// a pair never adjusted opens with its original colours
function loadColour(saved) {
  Object.assign(C, { mode: "none", bright: 0, points: { left: null, right: null }, picking: false, gains: {}, disp: {} });
  if (saved) Object.assign(C, { mode: saved.mode || "none", bright: saved.bright || 0,
    points: Object.assign({ left: null, right: null }, saved.points || {}) });
  try { sessionStorage.removeItem("lt_colour"); } catch (e) {}
}
let colourSaveTimer = null, colourPending = false;
function colourBody() { return { mode: C.mode, bright: C.bright, points: C.points }; }
async function saveColourNow() {
  clearTimeout(colourSaveTimer);
  if (!colourPending || !S.pair) return;
  colourPending = false;
  try { await api(`/api/pairs/${S.pair.id}/colour`, { method: "PUT", body: colourBody() }); }
  catch (e) { colourPending = true; status("Colour setting not saved: " + e.message, true); }
}
function keepColour() {
  if (!S.pair) return;
  colourPending = true;
  clearTimeout(colourSaveTimer);
  colourSaveTimer = setTimeout(saveColourNow, 400);
}
// leaving the page some other way (Tasks link, closing the tab): send the last change anyway
const ACTIVE = { last: Date.now(), pending: 0, tick: Date.now() };
for (const ev of ["mousemove", "mousedown", "keydown", "wheel", "touchstart"])
  window.addEventListener(ev, () => { ACTIVE.last = Date.now(); }, { passive: true });
setInterval(() => {
  const now = Date.now(), step = Math.min(now - ACTIVE.tick, 10000);
  ACTIVE.tick = now;
  if (S.pair && !document.hidden && now - ACTIVE.last < 60000) ACTIVE.pending += step;
}, 5000);
async function sendActive() {
  if (!S.pair || ACTIVE.pending < 1000) return;
  const ms = Math.min(ACTIVE.pending, 120000);
  ACTIVE.pending -= ms;
  try { await api(`/api/pairs/${S.pair.id}/time`, { method: "POST", body: { active_ms: ms } }); }
  catch (e) { ACTIVE.pending += ms; }
}
setInterval(sendActive, 30000);
window.addEventListener("pagehide", () => {
  if (S.pair && ACTIVE.pending >= 1000)
    fetch(`/api/pairs/${S.pair.id}/time`, { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active_ms: Math.min(ACTIVE.pending, 120000) }) });
});
window.addEventListener("pagehide", () => {
  if (!colourPending || !S.pair) return;
  fetch(`/api/pairs/${S.pair.id}/colour`, { method: "PUT", keepalive: true,
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(colourBody()) });
});

function pixels(side, x0, y0, w, h) {
  const c = document.createElement("canvas");
  c.width = w; c.height = h;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(S.img[side], x0, y0, w, h, 0, 0, w, h);
  return ctx.getImageData(0, 0, w, h).data;
}

function greyWorldGains(side) {
  // "bright pixels" white balance: the brightest 3 % of pixels that are not blown out (wall tiles, card edges,
  // pots) should be neutral. A plain grey-world average is pulled off by the large dark-blue backdrop.
  const im = S.img[side], w = 324, h = Math.round(324 * im.naturalHeight / im.naturalWidth);
  const c = document.createElement("canvas"); c.width = w; c.height = h;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(im, 0, 0, w, h);
  const d = ctx.getImageData(0, 0, w, h).data, px = [];
  for (let i = 0; i < d.length; i += 4) {
    const mx = Math.max(d[i], d[i + 1], d[i + 2]);
    if (mx >= 250 || mx < 20) continue;
    px.push([d[i] + d[i + 1] + d[i + 2], d[i], d[i + 1], d[i + 2]]);
  }
  if (px.length < 50) return [1, 1, 1];
  px.sort((a, b) => b[0] - a[0]);
  const top = px.slice(0, Math.max(20, Math.round(px.length * 0.03))), m = [0, 0, 0];
  for (const p of top) { m[0] += p[1]; m[1] += p[2]; m[2] += p[3]; }
  const mean = m.map(v => v / top.length), avg = (mean[0] + mean[1] + mean[2]) / 3;
  return mean.map(v => Math.min(3, Math.max(0.33, avg / Math.max(v, 1))));
}

function whiteCardGains(side) {
  const p = C.points[side];
  if (!p) return null;
  const r = 12, x0 = Math.max(0, Math.round(p[0] - r)), y0 = Math.max(0, Math.round(p[1] - r));
  const d = pixels(side, x0, y0, 2 * r + 1, 2 * r + 1), sum = [0, 0, 0];
  for (let i = 0; i < d.length; i += 4) { sum[0] += d[i]; sum[1] += d[i + 1]; sum[2] += d[i + 2]; }
  const n = d.length / 4, m = sum.map(s => s / n);
  if (Math.max(...m) > 248) { C.clipped = true; return null; }   // blown out: no colour left to correct from
  return m.map(v => Math.min(4, Math.max(0.25, 230 / Math.max(v, 1))));   // card becomes light neutral grey
}

function rebuildColour(side) {
  const im = S.img[side];
  if (!im || !im.complete || !im.naturalWidth) return;
  let g = [1, 1, 1];
  if (side === "left") C.clipped = false;
  if (C.mode === "auto") g = greyWorldGains(side);
  else if (C.mode === "pick") g = whiteCardGains(side) || greyWorldGains(side);
  C.gains[side] = g;
  if (C.mode === "none" && C.bright === 0) { C.disp[side] = null; return; }
  const gamma = Math.pow(2, -C.bright / 100);          // +100 brightens (gamma 0.5), -100 darkens (gamma 2)
  const lut = [0, 1, 2].map(k => {
    const t = new Uint8ClampedArray(256);
    for (let v = 0; v < 256; v++) t[v] = 255 * Math.pow(Math.min(1, v * g[k] / 255), gamma);
    return t;
  });
  const c = document.createElement("canvas");
  c.width = im.naturalWidth; c.height = im.naturalHeight;
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(im, 0, 0);
  const data = ctx.getImageData(0, 0, c.width, c.height), d = data.data;
  for (let i = 0; i < d.length; i += 4) { d[i] = lut[0][d[i]]; d[i + 1] = lut[1][d[i + 1]]; d[i + 2] = lut[2][d[i + 2]]; }
  ctx.putImageData(data, 0, 0);
  C.disp[side] = c;
}

let colourTimer = null;
function applyColour() {
  clearTimeout(colourTimer);
  colourTimer = setTimeout(() => { SIDES.forEach(rebuildColour); draw(); colourUI(); }, 30);
  keepColour();
}

function colourUI() {
  document.getElementById("wbMode").value = C.mode;
  document.getElementById("bright").value = C.bright;
  document.getElementById("wbPickBtn").hidden = C.mode !== "pick";
  for (const side of SIDES) cv[side].classList.toggle("picking", C.picking);
  const hint = document.getElementById("wbHint");
  if (C.picking) {
    const left = SIDES.filter(s => !C.points[s]);
    hint.textContent = `Click the white paper on the wall in the ${left.join(" and the ")} image.`;
    hint.className = "small";
  } else if (C.mode === "pick" && C.clipped) {
    hint.textContent = "The spot you clicked is pure white (over-exposed), so auto white balance is used there. "
      + "Try a less bright white or grey area with “Pick white again”.";
    hint.className = "small";
  } else {
    hint.textContent = "Only changes what you see; the images and labels stay as they are.";
    hint.className = "muted small";
  }
}

function startPick() { C.points = { left: null, right: null }; C.picking = true; colourUI(); }

function pickAt(side, x, y) {
  C.points[side] = [x, y];
  if (SIDES.every(s => C.points[s])) C.picking = false;
  applyColour();
}

// ------------------------------------------------------------ view
function fit(side) {
  const c = cv[side], r = c.getBoundingClientRect();
  const s = Math.min(r.width / S.pair.width, r.height / S.pair.height);
  S.view[side] = { s, ox: (r.width - S.pair.width * s) / 2, oy: (r.height - S.pair.height * s) / 2 };
}
function fitAll() { SIDES.forEach(fit); draw(); }
function zoom(side, sx, sy, f) {
  const targets = linked() ? SIDES : [side];
  for (const t of targets) {
    const v = S.view[t], [x, y] = toImg(side, sx, sy);
    v.s = Math.min(Math.max(v.s * f, 0.05), 20);
    v.ox = sx - x * v.s; v.oy = sy - y * v.s;
  }
  draw();
}
function pan(side, dx, dy) {
  for (const t of linked() ? SIDES : [side]) { S.view[t].ox += dx; S.view[t].oy += dy; }
  draw();
}
// keep the zoom when moving to the next pair (same camera, same framing)
function keepView() { try { sessionStorage.setItem("lt_view", JSON.stringify(S.view)); } catch (e) {} }
function restoreView() {
  try {
    const v = JSON.parse(sessionStorage.getItem("lt_view"));
    if (v && v.left && v.right) S.view = v;
  } catch (e) {}
}
function linked() { return document.getElementById("linkViews").checked; }

// ------------------------------------------------------------ drawing
function resize() {
  const dpr = window.devicePixelRatio || 1;
  for (const side of SIDES) {
    const c = cv[side], r = c.getBoundingClientRect();
    c.width = Math.round(r.width * dpr); c.height = Math.round(r.height * dpr);
  }
}

function drawEllipse(ctx, side, e, color, opt = {}) {
  const v = S.view[side];
  ctx.save();
  ctx.translate(v.ox, v.oy); ctx.scale(v.s, v.s);
  ctx.beginPath();
  if (opt.box) {
    ctx.translate(e.cx, e.cy); ctx.rotate(e.angle); ctx.rect(-e.rx, -e.ry, 2 * e.rx, 2 * e.ry);
  } else ctx.ellipse(e.cx, e.cy, e.rx, e.ry, e.angle, 0, 2 * Math.PI);
  ctx.restore();
  ctx.lineWidth = opt.width || 2;
  ctx.strokeStyle = color;
  ctx.setLineDash(opt.dash || []);
  ctx.stroke();
  ctx.setLineDash([]);
  if (opt.label) {
    const [x, y] = toScr(side, e.cx, e.cy - e.ry);
    ctx.font = "12px system-ui, sans-serif";
    const w = ctx.measureText(opt.label).width + 6;
    ctx.fillStyle = "rgba(255,255,255,.85)";
    ctx.fillRect(x - w / 2, y - 18, w, 15);
    ctx.fillStyle = "#111";
    ctx.textAlign = "center";
    ctx.fillText(opt.label, x, y - 6);
  }
}

function draw() {
  if (!S.pair) return;
  const dpr = window.devicePixelRatio || 1;
  const ghostsOn = document.getElementById("showGhosts").checked;
  const selMark = M()[S.sel], leaf = isLeaf();
  for (const side of SIDES) {
    const c = cv[side], ctx = c.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, c.width, c.height);
    const v = S.view[side];
    if (S.img[side] && S.img[side].complete) {
      ctx.imageSmoothingEnabled = v.s < 2;
      ctx.drawImage(C.disp[side] || S.img[side], v.ox, v.oy, S.pair.width * v.s, S.pair.height * v.s);
    }
    // the other layer, faint and not editable, for context
    for (const m of (leaf ? S.marks : S.leaves)) {
      if (m[side]) drawEllipse(ctx, side, m[side], "rgba(255,255,255,.35)", { width: 1, box: !leaf });
    }
    if (ghostsOn) for (const gm of G()) {
      if (gm[side] && !M().some(m => m.fruit_id === gm.fruit_id && m[side]))
        drawEllipse(ctx, side, gm[side], "rgba(230,230,230,.9)", { dash: [5, 4], width: 1.5, label: gm.fruit_id, box: leaf });
    }
    if (ghostsOn) for (const t of T()) {        // ID tags: a dot and the ID, no outline
      if (!t[side] || M().some(m => m.fruit_id === t.fruit_id)) continue;
      const [x, y] = toScr(side, t[side].cx, t[side].cy);
      ctx.beginPath(); ctx.arc(x, y, 4, 0, 2 * Math.PI);
      ctx.fillStyle = "rgba(255,255,255,.95)"; ctx.fill(); ctx.lineWidth = 1.5; ctx.strokeStyle = "#111"; ctx.stroke();
      ctx.font = "bold 12px system-ui, sans-serif"; ctx.textAlign = "left";
      const w = ctx.measureText(t.fruit_id).width + 6;
      ctx.fillStyle = "rgba(255,255,255,.85)"; ctx.fillRect(x + 6, y - 8, w, 15);
      ctx.fillStyle = "#111"; ctx.fillText(t.fruit_id, x + 9, y + 4);
    }
    if (!leaf && aiShown()) for (const sg of aiOpen()) {       // AI suggestions: dashed, in the ripeness colour
      if (sg[side]) drawEllipse(ctx, side, sg[side], RIPE_COLOR[sg.cls] || "#fff", { dash: [7, 5], width: 1.5,
        label: `AI ${Math.round(sg.conf * 100)}%` });
    }
    // row guide: only meaningful on rectified pairs
    if (S.pair.rectified && selMark) {
      const other = side === "left" ? "right" : "left";
      const e = selMark[other] || selMark[side];
      if (e) {
        const [, y] = toScr(side, 0, e.cy);
        ctx.strokeStyle = "rgba(0,114,178,.8)"; ctx.lineWidth = 1; ctx.setLineDash([6, 4]);
        ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(c.width, y); ctx.stroke(); ctx.setLineDash([]);
      }
    }
    M().forEach((m, i) => {
      const e = m[side];
      if (!e) return;
      const sel = i === S.sel;
      const guess = m.unchecked === side;          // copied from the other image, not moved or checked yet
      drawEllipse(ctx, side, e, itemColour(m, leaf), { width: sel ? 3 : 2,
        dash: guess ? [2, 5] : leaf ? [] : (OCC_DASH[m.occlusion] || []),
        label: `${m.fruit_id} ${window.tr ? tr(side) : side}`, box: leaf });
      if (sel) {
        // light box through the corner handles, then the handles
        const corners = [[1, 1], [1, -1], [-1, -1], [-1, 1]].map(([u, w]) => toScr(side, ...spot(e, u, w)));
        ctx.beginPath(); corners.forEach(([x, y], k) => k ? ctx.lineTo(x, y) : ctx.moveTo(x, y)); ctx.closePath();
        ctx.setLineDash([3, 3]); ctx.lineWidth = 1; ctx.strokeStyle = "rgba(255,255,255,.7)"; ctx.stroke(); ctx.setLineDash([]);
        for (const hd of handles(e)) {
          const [x, y] = toScr(side, hd.p[0], hd.p[1]), r = HANDLE_PX - 2;
          ctx.beginPath();
          if (hd.u && hd.w) ctx.rect(x - r + 1, y - r + 1, 2 * r - 2, 2 * r - 2);   // corners: squares
          else ctx.arc(x, y, r, 0, 2 * Math.PI);                                 // axis ends: circles
          ctx.fillStyle = hd.w === 0 && !leaf ? "#cfe6f5" : "#fff"; ctx.fill();  // fruit: long-axis ends also turn it
          ctx.lineWidth = 2; ctx.strokeStyle = "#0072B2"; ctx.stroke();
        }
        if (leaf) {                                                            // leaf: a separate turn handle
          const [ex, ey] = toScr(side, ...spot(e, 0, -1)), [tx, ty] = toScr(side, ...turnSpot(side, e));
          ctx.beginPath(); ctx.moveTo(ex, ey); ctx.lineTo(tx, ty); ctx.lineWidth = 1; ctx.strokeStyle = "#0072B2"; ctx.stroke();
          ctx.beginPath(); ctx.arc(tx, ty, HANDLE_PX - 1, 0, 2 * Math.PI);
          ctx.fillStyle = "#cfe6f5"; ctx.fill(); ctx.lineWidth = 2; ctx.stroke();
        }
        const [cx, cy] = toScr(side, e.cx, e.cy);
        ctx.beginPath(); ctx.arc(cx, cy, 2.5, 0, 2 * Math.PI); ctx.fillStyle = "#0072B2"; ctx.fill();
      }
    });
    if (S.drag && S.drag.kind === "draw" && S.drag.side === side) {
      drawEllipse(ctx, side, S.drag.e, "#ffffff", { dash: [4, 3], box: leaf });
    }
  }
  document.getElementById("pane-left").classList.toggle("active", S.active === "left");
  document.getElementById("pane-right").classList.toggle("active", S.active === "right");
}

// ------------------------------------------------------------ side panel
function panel() {
  const list = document.getElementById("fruits");
  list.replaceChildren();
  const leaf = isLeaf();
  M().forEach((m, i) => list.append(el("div", { class: i === S.sel ? "sel" : "", on: { click: () => select(i) } },
    el("span", { class: "dot", style: `background:${itemColour(m, leaf)}` }),
    el("b", {}, m.fruit_id),
    el("span", { class: "muted" }, leaf ? m.health : `${m.ripeness}${OCC_SHORT[m.occlusion] || ""}`),
    el("span", { class: "muted", style: "margin-left:auto" }, (m.left ? (m.unchecked === "left" ? "L?" : "L") : "–") + " " + (m.right ? (m.unchecked === "right" ? "R?" : "R") : "–")))));
  if (!M().length) list.append(el("span", { class: "muted" }, "None yet."));

  const ed = document.getElementById("editor");
  ed.replaceChildren();
  const m = M()[S.sel];
  const what = leaf ? "leaf" : "fruit";
  if (!m) { ed.className = "muted"; ed.textContent = `Click a ${what}, or drag on an image to draw a new one.`; return; }
  ed.className = "";
  const known = leaf ? S.pair.known_leaf_ids : S.pair.known_ids;
  const ids = [...new Set([...known, ...M().map(x => x.fruit_id), ...G().map(x => x.fruit_id), ...T().map(x => x.fruit_id)])].sort();
  const sel = el("select", { on: { change: (ev) => {
    let v = ev.target.value;
    if (v === "__new") v = nextId();
    const j = M().findIndex((x, k) => k !== S.sel && x.fruit_id === v);
    if (j >= 0) {                     // that ID is already here: if it is the other view of the same thing, join them
      if (canJoin(m, M()[j])) joinInto(S.sel, j);
      else { toast(`${v} is already marked in the ${m.left && M()[j].left ? "left" : "right"} image too, so they can't be ` +
                   `the same ${what}. Delete one outline first.`, true); panel(); }
      return;
    }
    m.fruit_id = v; changed();
  } } });
  for (const id of ids) sel.append(el("option", id === m.fruit_id ? { value: id, selected: "" } : { value: id }, id));
  sel.append(el("option", { value: "__new" }, "new ID…"));
  const btns = el("div", { class: "ripe-btns" });
  if (leaf) S.pair.leaf_classes.forEach((h, k) => btns.append(el("button", {
    class: m.health === h ? "on" : "", style: `border-left:6px solid ${HEALTH_COLOURS[k % HEALTH_COLOURS.length]}`,
    on: { click: () => { m.health = h; changed(); } } }, `${k + 1} ${h}`)));
  else S.pair.ripeness.forEach((r, k) => btns.append(el("button", {
    class: m.ripeness === r ? "on" : "", style: `border-left:6px solid ${RIPE_COLOR[r]}`,
    on: { click: () => { m.ripeness = r; changed(); } } }, `${k + 1} ${r}`)));
  const occ = el("div", { class: "ripe-btns" });
  OCC_LABELS.forEach((t, k) => occ.append(el("button", {
    class: m.occlusion === k ? "on" : "", title: OCC_HELP[k],
    on: { click: () => setOcclusion(m, k) } }, t)));
  // marked in one image only, while others are marked only in the other image: offer to join them
  const partners = M().map((x, j) => [x, j]).filter(([x, j]) => j !== S.sel && canJoin(m, x));
  const join = partners.length && !(m.left && m.right) ? el("div", { class: "callout warn", style: "margin:0 0 10px;padding:8px 10px" },
    el("div", { class: "small", style: "margin:0 0 6px" }, `Marked in the ${m.left ? "left" : "right"} image only. Is it the same ${what} as one ` +
      `marked only in the ${m.left ? "right" : "left"} image? Then join them, so it has one ID in both images:`),
    el("div", { class: "ripe-btns" }, ...partners.map(([x, j]) => el("button", { title: `Join with ${x.fruit_id}: one ${what}, both images`,
      on: { click: () => joinInto(S.sel, j) } }, `Same ${what} as ${x.fruit_id}`)))) : null;
  const u = m.unchecked;
  const copyNote = u ? el("div", { class: "callout warn", style: "margin:0 0 10px;padding:8px 10px" },
    el("div", { class: "small", style: "margin:0 0 6px" }, `The ${u} outline (dotted) is a copy from the ${u === "left" ? "right" : "left"} ` +
      `image. Drag it onto the ${what} in the ${u} image and fit its size. If it already fits, press Enter. If the ${what} ` +
      `can't be seen in the ${u} image, delete the copy.`),
    el("div", { class: "ripe-btns" },
      el("button", { title: "The copy is in the right place (Enter)", on: { click: () => acceptCopy(m) } }, "It fits (Enter)"),
      el("button", { title: `Delete the copy in the ${u} image`, on: { click: () => removeEllipse(u) } }, `Delete ${u} copy`))) : null;
  ed.append(...(copyNote ? [copyNote] : []), ...(join ? [join] : []), el("p", { style: "margin:0 0 8px" }, leaf ? "Leaf ID " : "Fruit ID ", sel),
    el("p", { class: "muted", style: "margin:0 0 4px" }, leaf ? "Health (1, 2, 3…)" : "Ripeness (1, 2, 3)"),
    btns,
    ...(leaf ? [] : [el("p", { class: "muted", style: "margin:10px 0 4px" }, "How much is hidden? (H) — always draw the whole fruit"), occ]),
    el("p", { class: "muted" }, `Left: ${m.left ? "marked" : "not marked"} · Right: ${m.right ? "marked" : "not marked"}`),
    el("p", { class: "muted", style: "margin:-4px 0 6px" },
      m.left && m.right ? "" : `To add the ${m.left ? "right" : "left"} view, drag around the ${what} in the ${m.left ? "right" : "left"} image.`),
    toolRow(
      button("Delete left", `Delete the ${what} in the left image (Del)`, () => removeEllipse("left"), !m.left),
      button("Delete right", `Delete the ${what} in the right image (Del)`, () => removeEllipse("right"), !m.right),
      button(leaf ? "Delete leaf" : "Delete fruit", `Delete this ${what} in both images (Shift+Del)`, () => removeFruit(S.sel)),
      button("Deselect", "Deselect (Esc)", () => select(-1))));
}

function select(i) { S.sel = i; panel(); draw(); }

// ---- copying a new outline into the other image
// where the same fruit sits in the other image: the median shift of the items already marked (and checked) in both
function stereoShift(from) {
  const dx = [], dy = [];
  for (const m of M()) {
    if (!m.left || !m.right || m.unchecked) continue;
    dx.push(m.right.cx - m.left.cx); dy.push(m.right.cy - m.left.cy);
  }
  if (!dx.length) return [0, 0];
  const med = (a) => { a.sort((p, q) => p - q); const k = a.length >> 1; return a.length % 2 ? a[k] : (a[k - 1] + a[k]) / 2; };
  const sx = med(dx), sy = med(dy);
  return from === "left" ? [sx, sy] : [-sx, -sy];
}
function placeCopy(item, from, tag) {
  const other = from === "left" ? "right" : "left", e = item[from];
  let [dx, dy] = stereoShift(from);
  if (tag && tag[from] && tag[other]) { dx = tag[other].cx - tag[from].cx; dy = tag[other].cy - tag[from].cy; }   // where the tag says
  const clamp = (v, hi) => Math.min(Math.max(v, 0), hi);
  item[other] = Object.assign({}, e, { cx: clamp(e.cx + dx, S.pair.width), cy: clamp(e.cy + dy, S.pair.height) });
  item.unchecked = other;
}
function acceptCopy(m) { if (m && m.unchecked) { m.unchecked = null; changed(); } }
const autoCopyBox = document.getElementById("autoCopy");
try { if (localStorage.getItem("lt-autocopy") === "off") autoCopyBox.checked = false; } catch (e) { /* default: on */ }
autoCopyBox.addEventListener("change", () => { try { localStorage.setItem("lt-autocopy", autoCopyBox.checked ? "on" : "off"); } catch (e) { /* not remembered */ } });

// two outlines of the same fruit drawn as two fruit (one in each image): they can be joined
function canJoin(a, b) { return !!a && !!b && !(a.left && b.left) && !(a.right && b.right) && !!(a.left || a.right) && !!(b.left || b.right); }
// join item i into item j: j keeps its ID, ripeness or health; gets i's outline; the larger hidden level wins
function joinInto(i, j) {
  const a = M()[i], b = M()[j];
  if (!canJoin(a, b)) return;
  for (const side of SIDES) if (a[side] && !b[side]) b[side] = a[side];
  b.draw_ms = (b.draw_ms || 0) + (a.draw_ms || 0);
  b.edit_ms = (b.edit_ms || 0) + (a.edit_ms || 0);
  if (!isLeaf()) b.occlusion = Math.max(b.occlusion || 0, a.occlusion || 0);
  const lost = isLeaf() ? (a.health !== b.health ? ` (kept ${b.fruit_id}'s health: ${b.health})` : "")
                        : (a.ripeness !== b.ripeness ? ` (kept ${b.fruit_id}'s ripeness: ${b.ripeness})` : "");
  M().splice(i, 1);
  S.sel = M().indexOf(b);
  toast(`Joined: ${a.fruit_id} is now part of ${b.fruit_id}${lost}`);
  changed();
}

// how much of the fruit is hidden by leaves or other fruit; the ellipse is always the whole fruit
const OCC_LABELS = ["Not hidden", "< half hidden", "> half hidden"];
const OCC_SHORT = ["", ", < half hidden", ", > half hidden"];
const OCC_HELP = ["The whole outline is visible",
  "Less than half of the fruit is covered; draw the full fruit",
  "More than half is covered; draw your best guess of the full fruit"];
const OCC_DASH = [[], [8, 4], [3, 4]];
function setOcclusion(m, k) { m.occlusion = k; m.hidden = k > 0; changed(); }
function normalise(m) { if (m.occlusion === undefined || m.occlusion === null) m.occlusion = m.hidden ? 1 : 0; return m; }

function button(text, title, onclick, disabled) {
  const b = el("button", { title, on: { click: onclick } }, text);
  b.disabled = !!disabled;
  return b;
}
function toolRow(...kids) { return el("div", { class: "tools" }, ...kids); }

function zoomCenter(f) {
  const r = cv[S.active].getBoundingClientRect();
  zoom(S.active, r.width / 2, r.height / 2, f);
  keepView();
}
function togglePan() {
  S.panMode = !S.panMode;
  document.getElementById("panBtn").classList.toggle("on", S.panMode);
  for (const side of SIDES) cv[side].classList.toggle("panning", S.panMode);
}
function copyAllGhosts() {
  const copy = (e) => e ? Object.assign({}, e) : null;
  let n = 0;
  for (const g of G()) {
    if (M().some(m => m.fruit_id === g.fruit_id)) continue;
    M().push(copyItem(g));
    n++;
  }
  if (n) changed();
}

// ------------------------------------------------------------ editing
function copyItem(g) {
  const copy = (e) => e ? Object.assign({}, e) : null;
  const base = { fruit_id: g.fruit_id, left: copy(g.left), right: copy(g.right), origin: "copied", draw_ms: 0, edit_ms: 0 };
  return isLeaf() ? Object.assign(base, { health: g.health })
                  : Object.assign(base, { ripeness: g.ripeness, hidden: g.hidden, occlusion: g.occlusion });
}
function changed() { S.dirty = true; panel(); draw(); scheduleSave(); if (AI.state === "done") aiUI(); }
function removeFruit(i) { if (i < 0) return; M().splice(i, 1); S.sel = -1; changed(); }
function removeEllipse(side) {
  const m = M()[S.sel];
  if (!m) return;
  m[side] = null;
  if (m.unchecked === side) m.unchecked = null;
  if (!m.left && !m.right) removeFruit(S.sel); else changed();
}

function hit(side, x, y) {
  const m = M()[S.sel], leaf = isLeaf();
  if (m && m[side]) {
    const v = S.view[side];
    if (leaf) {
      const t = turnSpot(side, m[side]);
      if (Math.hypot((t[0] - x) * v.s, (t[1] - y) * v.s) <= HANDLE_PX + 3) return { kind: "turn", i: S.sel };
    }
    for (const hd of handles(m[side])) {
      if (Math.hypot((hd.p[0] - x) * v.s, (hd.p[1] - y) * v.s) <= HANDLE_PX + 2)
        return { kind: "handle", u: hd.u, w: hd.w, i: S.sel };
    }
  }
  for (let i = M().length - 1; i >= 0; i--) {
    const e = M()[i][side];
    if (e && insideShape(e, x, y, leaf)) return { kind: "move", i };
  }
  if (!leaf && aiShown()) {
    for (const sg of aiOpen()) if (sg[side] && inside(sg[side], x, y)) return { kind: "ai", sg };
  }
  if (document.getElementById("showGhosts").checked) {
    for (const gm of G()) {
      if (gm[side] && insideShape(gm[side], x, y, leaf) && !M().some(m => m.fruit_id === gm.fruit_id)) return { kind: "ghost", g: gm };
    }
  }
  return null;
}

function onDown(side, ev) {
  ev.preventDefault();
  S.active = side;
  const r = cv[side].getBoundingClientRect(), sx = ev.clientX - r.left, sy = ev.clientY - r.top;
  if (ev.button === 2 || ev.button === 1 || S.space || S.panMode) { S.drag = { kind: "pan", side, sx, sy }; return; }
  const [x, y] = toImg(side, sx, sy);
  if (C.picking) {
    if (x >= 0 && y >= 0 && x < S.pair.width && y < S.pair.height) pickAt(side, x, y);
    return;
  }
  const h = hit(side, x, y);
  if (h && h.kind === "ai") { aiAccept([h.sg]); return; }
  if (h && h.kind === "ghost") {
    M().push(copyItem(h.g));
    select(M().length - 1); changed(); return;
  }
  if (h) {
    select(h.i);
    const e = M()[h.i][side];
    S.drag = { kind: h.kind, u: h.u, w: h.w, side, i: h.i, x0: x, y0: y, e0: Object.assign({}, e), t0: performance.now() };
    return;
  }
  S.drag = { kind: "draw", side, x0: x, y0: y, e: { cx: x, cy: y, rx: 0, ry: 0, angle: 0 }, t0: performance.now() };
  draw();
}

function onMove(side, ev) {
  const d = S.drag;
  if (!d) return;
  const r = cv[d.side].getBoundingClientRect(), sx = ev.clientX - r.left, sy = ev.clientY - r.top;
  if (d.kind === "pan") { pan(d.side, sx - d.sx, sy - d.sy); d.sx = sx; d.sy = sy; return; }
  const [x, y] = toImg(d.side, sx, sy);
  const keep = ev.shiftKey, centre = ev.altKey;
  if (centre) ev.preventDefault();
  if (d.kind === "draw") {
    // Shift: a circle (fruit) or square (leaf); Alt: from the centre where the drag started
    let dx = x - d.x0, dy = y - d.y0;
    if (keep) { const m = Math.max(Math.abs(dx), Math.abs(dy)); dx = Math.sign(dx || 1) * m; dy = Math.sign(dy || 1) * m; }
    d.e = centre ? { cx: d.x0, cy: d.y0, rx: Math.abs(dx), ry: Math.abs(dy), angle: 0 }
                 : { cx: d.x0 + dx / 2, cy: d.y0 + dy / 2, rx: Math.abs(dx) / 2, ry: Math.abs(dy) / 2, angle: 0 };
  } else {
    const e = M()[d.i][d.side];
    if (d.kind === "move") {
      // Shift: move only straight across or straight up/down (across = along the stereo row)
      let dx = x - d.x0, dy = y - d.y0;
      if (keep) { if (Math.abs(dx) >= Math.abs(dy)) dy = 0; else dx = 0; }
      e.cx = d.e0.cx + dx; e.cy = d.e0.cy + dy;
    }
    else if (d.kind === "handle") dragHandle(e, d.e0, d.u, d.w, x, y, !isLeaf(), keep, centre);
    else if (d.kind === "turn") {
      e.angle = Math.atan2(y - e.cy, x - e.cx) + Math.PI / 2;
      if (keep) { const step = Math.PI / 12; e.angle = Math.round(e.angle / step) * step; }   // Shift: 15 degree steps
    }
    d.moved = true;
  }
  draw();
}

function onUp() {
  const d = S.drag;
  S.drag = null;
  if (!d) return;
  const took = Math.round(performance.now() - (d.t0 || performance.now()));
  if (d.kind === "draw") {
    if (d.e.rx < MIN_R || d.e.ry < MIN_R) { if (S.sel >= 0) select(-1); else draw(); return; }
    const m = M()[S.sel];
    const overCopy = m && m.unchecked === d.side &&
      (insideShape(m[d.side], d.e.cx, d.e.cy, isLeaf()) || insideShape(d.e, m[d.side].cx, m[d.side].cy, isLeaf()));
    if (m && (!m[d.side] || overCopy)) {   // second view of the selected item (or drawn again over its copy)
      m[d.side] = d.e; m.draw_ms = (m.draw_ms || 0) + took;
      if (m.unchecked === d.side) m.unchecked = null;
    }
    else {
      const tag = tagFor(d.side, d.e);
      const item = { fruit_id: tag ? tag.fruit_id : nextId(), left: null, right: null, origin: "drawn", draw_ms: took, edit_ms: 0 };
      if (isLeaf()) item.health = m ? m.health : S.pair.leaf_classes[0];
      else Object.assign(item, { ripeness: m ? m.ripeness : "unripe", hidden: false, occlusion: 0 });
      item[d.side] = d.e;
      if (autoCopyBox.checked) placeCopy(item, d.side, tag);
      M().push(item);
      S.sel = M().length - 1;
    }
    changed();
  } else if (d.moved) {
    const m = M()[d.i];
    if (m) m.edit_ms = (m.edit_ms || 0) + took;
    if (m && m.unchecked === d.side) m.unchecked = null;
    changed();
  }
  else draw();
}

for (const side of SIDES) {
  const c = cv[side];
  c.addEventListener("mousedown", (ev) => onDown(side, ev));
  c.addEventListener("contextmenu", (ev) => ev.preventDefault());
  c.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const r = c.getBoundingClientRect();
    zoom(side, ev.clientX - r.left, ev.clientY - r.top, ev.deltaY < 0 ? 1.2 : 1 / 1.2);
  }, { passive: false });
  c.addEventListener("mouseenter", () => { if (!S.drag) { S.active = side; draw(); } });
}
window.addEventListener("mousemove", (ev) => onMove(null, ev));
window.addEventListener("mouseup", onUp);
// resize the canvases whenever their box changes (window resize, narrow layout, side panel)
let lastSize = "";
new ResizeObserver(() => {
  if (!S.pair) return;
  const r = cv.left.getBoundingClientRect(), key = `${Math.round(r.width)}x${Math.round(r.height)}`;
  if (key === lastSize) return;
  const first = lastSize === "";
  lastSize = key;
  resize();
  if (first) draw(); else fitAll();
}).observe(document.querySelector(".panes"));

window.addEventListener("keydown", (ev) => {
  if (["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName)) return;
  if (document.getElementById("skipDlg").open) return;
  const keysDlg = document.getElementById("keysDlg");
  if (keysDlg && keysDlg.open) return;
  if (document.body.classList.contains("touring")) return;      // the guided tour is showing
  const m = M()[S.sel];
  const k = ev.key;
  if (k === "?" && keysDlg) { keysDlg.showModal(); return; }
  if (k === " ") { S.space = true; ev.preventDefault(); return; }
  if (k === "Escape" && C.picking) { C.picking = false; if (!(C.points.left && C.points.right)) C.mode = "auto"; applyColour(); }
  else if (k === "Escape") select(-1);
  else if (k === "Enter" && m && m.unchecked) { ev.preventDefault(); acceptCopy(m); }
  else if (k === "f" || k === "F") fitAll();
  else if ((k === "m" || k === "M") && !ev.ctrlKey && !ev.metaKey) togglePan();       // M: move-image mode on / off
  else if (k === "+" || k === "=" || ev.code === "NumpadAdd") { ev.preventDefault(); zoomCenter(1.5); }        // + zoom in
  else if (k === "-" || k === "_" || ev.code === "NumpadSubtract") { ev.preventDefault(); zoomCenter(1 / 1.5); } // - zoom out
  else if (k === "l" || k === "L") setLayer(isLeaf() ? "fruit" : "leaf");
  else if ((k === "i" || k === "I") && S.pair.ai_suggest && !ev.ctrlKey && !ev.metaKey) aiAsk();
  else if ((k === "c" || k === "C") && !ev.ctrlKey && !ev.metaKey) copyColour(ev.shiftKey ? "last" : "prev");
  else if (m && isLeaf() && /^[1-8]$/.test(k) && S.pair.leaf_classes[+k - 1]) { m.health = S.pair.leaf_classes[+k - 1]; changed(); }
  else if (m && !isLeaf() && ["1", "2", "3"].includes(k)) { m.ripeness = S.pair.ripeness[+k - 1]; changed(); }
  else if (m && !isLeaf() && (k === "h" || k === "H")) setOcclusion(m, (m.occlusion + 1) % 3);   // not → < half → > half
  else if (m && (k === "Delete" || k === "Backspace")) { ev.preventDefault(); ev.shiftKey ? removeFruit(S.sel) : removeEllipse(S.active); }
  else if (k === "d" || k === "D") doneNext();
  else if (k === "n" || k === "N") go(S.pair.next_id);
  else if (k === "p" || k === "P") go(S.pair.prev_id);
});
window.addEventListener("keyup", (ev) => { if (ev.key === " ") S.space = false; });

// ------------------------------------------------------------ AI suggestions
// The paper's detector, run on the server for this pair (admins first; the admin page switches it on for everyone).
// Suggestions are only shown, never saved: clicking one (or Accept all) turns it into an ordinary fruit with
// origin "ai", which is then checked and fixed like any other. A suggestion over a fruit already marked is not shown.
const AI = { items: [], state: "idle", timer: null };
const aiShown = () => !!(S.pair && S.pair.ai_suggest && document.getElementById("aiShow").checked);
function aiCovered(sg) {
  return SIDES.some(side => sg[side] && S.marks.some(m => m[side] &&
    (inside(m[side], sg[side].cx, sg[side].cy) || inside(sg[side], m[side].cx, m[side].cy))));
}
function aiOpen() { return AI.items.filter(sg => !sg.taken && !aiCovered(sg)); }
// a fruit ID for an accepted suggestion: the previous day's (or the batch before's) ID of the tomato at that place,
// so the same tomato keeps its ID over time; otherwise the next free ID
function aiId(sg) {
  const used = (id) => S.marks.some(m => m.fruit_id === id);
  for (const side of SIDES) {
    if (!sg[side]) continue;
    const g = S.ghosts.find(g => g[side] && inside(g[side], sg[side].cx, sg[side].cy) && !used(g.fruit_id));
    if (g) return g.fruit_id;
    const t = S.tags.find(t => t[side] && inside(sg[side], t[side].cx, t[side].cy) && !used(t.fruit_id));
    if (t) return t.fruit_id;
  }
  return nextId();
}
function aiAccept(list) {
  if (isLeaf()) setLayer("fruit");
  let last = -1;
  for (const sg of list) {
    const copy = (e) => e ? { cx: e.cx, cy: e.cy, rx: e.rx, ry: e.ry, angle: e.angle } : null;
    const item = { fruit_id: aiId(sg), ripeness: S.pair.ripeness.includes(sg.cls) ? sg.cls : "unripe", hidden: false,
      occlusion: 0, left: copy(sg.left), right: copy(sg.right), origin: "ai", draw_ms: 0, edit_ms: 0 };
    const from = item.left && !item.right ? "left" : item.right && !item.left ? "right" : null;
    if (from && autoCopyBox.checked) placeCopy(item, from);      // seen in one image only: a dotted copy to place
    sg.taken = true;
    aiRemember();
    S.marks.push(item);
    last = S.marks.length - 1;
  }
  if (last >= 0) { S.sel = list.length === 1 ? last : -1; changed(); aiUI(); }
}
// which suggestions this browser has used on this pair, so one accepted and then deleted (a wrong detection)
// does not come back after a reload
const aiKey = () => `lt-ai-${S.pair.id}`;
function aiRemember() {
  try { localStorage.setItem(aiKey(), JSON.stringify(AI.items.map((sg, i) => sg.taken ? i : -1).filter(i => i >= 0))); }
  catch (e) { /* not remembered */ }
}
function aiMsg(t) { document.getElementById("aiInfo").textContent = t; }
function aiUI() {
  const btn = document.getElementById("aiBtn"), all = document.getElementById("aiAllBtn");
  const open = aiOpen(), busy = AI.state === "running";
  btn.disabled = busy;
  btn.textContent = busy ? "AI is looking…" : AI.state === "done" ? "✨ Ask the AI again" : "✨ Ask the AI";
  btn.hidden = AI.state === "done";            // the answer for a pair does not change: no need to ask twice
  all.hidden = !open.length;
  all.textContent = `Accept all ${open.length}`;
  if (AI.state === "done") {
    const both = open.filter(sg => sg.left && sg.right).length;
    aiMsg(!AI.items.length ? "The AI found no tomatoes in this pair."
      : !open.length ? "Every AI suggestion is accepted or already marked."
      : `${open.length} suggestions (${both} in both images): the dashed outlines in the ripeness colour. Click one to ` +
        `accept it, then fix it like your own. Check what is missing: the AI does not find every tomato.`);
  }
}
const AI_STAGE = { model: () => "Starting the AI…", detect: (p) => `Finding tomatoes in the ${p.side} image…`,
  outline: (p) => `Outlining tomatoes in the ${p.side} image: ${p.done + 1} of ${p.total}` };
function aiTake(r, quiet) {
  clearTimeout(AI.timer);
  if (r.state === "done") {
    AI.state = "done";
    let used = [];
    try { used = JSON.parse(localStorage.getItem(aiKey())) || []; } catch (e) { /* none */ }
    AI.items = (r.result.fruit || []).map((f, i) => Object.assign({}, f, { taken: used.includes(i) }));
    aiUI(); draw();
    if (!quiet) toast(`The AI suggests ${aiOpen().length} tomatoes`);
    return;
  }
  if (r.state === "failed") { AI.state = "idle"; aiUI(); aiMsg("The AI could not finish: " + r.error + ". Try again."); return; }
  if (r.state === "none") { AI.state = "idle"; aiUI(); return; }
  AI.state = "running"; aiUI();
  const p = r.progress || {};
  aiMsg(r.state === "waiting" ? "Waiting for the AI to finish another job…" : (AI_STAGE[p.stage] || (() => "The AI is looking…"))(p)
    + (r.seconds ? ` (${Math.round(r.seconds)} s)` : ""));
  const pid = S.pair.id;
  AI.timer = setTimeout(async () => {
    try { if (S.pair.id === pid) aiTake(await api(`/api/pairs/${pid}/suggest`)); }
    catch (e) { AI.state = "idle"; aiUI(); aiMsg(e.message); }
  }, 1500);
}
async function aiAsk() {
  if (AI.state === "running") return;
  if (AI.state === "done") { aiUI(); return; }
  AI.state = "running"; aiUI(); aiMsg("Starting the AI…");
  try { aiTake(await api(`/api/pairs/${S.pair.id}/suggest`, { method: "POST", body: {} })); }
  catch (e) { AI.state = "idle"; aiUI(); aiMsg(e.message); }
}
async function aiStart() {
  if (!S.pair.ai_suggest) return;
  document.getElementById("aiBox").hidden = false;
  document.getElementById("aiBtn").onclick = aiAsk;
  document.getElementById("aiAllBtn").onclick = () => aiAccept(aiOpen());
  document.getElementById("aiShow").onchange = () => { draw(); };
  aiUI();
  try { const r = await api(`/api/pairs/${S.pair.id}/suggest`); if (r.state !== "none") aiTake(r, true); }   // asked before
  catch (e) { /* the button still works */ }
}

// ------------------------------------------------------------ saving and navigation
function status(t, bad) { const s = document.getElementById("save"); s.textContent = t; s.className = bad ? "err" : "muted"; }
function scheduleSave() { status("Unsaved changes"); clearTimeout(S.timer); S.timer = setTimeout(save, 700); }
async function save() {
  if (!S.dirty || S.saving) return;
  S.saving = true; S.dirty = false; status("Saving…");
  try {
    await api(`/api/pairs/${S.pair.id}/marks`, { method: "PUT", body: { marks: S.marks, leaves: S.leaves.map(leafOut) } });
    status("Saved");
  } catch (e) { S.dirty = true; status("Not saved: " + e.message, true); }
  S.saving = false;
  if (S.dirty) scheduleSave();
}
// switching language reloads the page: save everything first
window.ltBeforeLangSwitch = async () => { await flush(); await saveColourNow(); };
async function flush() { clearTimeout(S.timer); while (S.saving) await new Promise(r => setTimeout(r, 50)); await save(); }
// once this pair's images are in, fetch the next pairs' images one after another (never all at once, so they do
// not slow down the pair being worked on); the browser keeps them, so "Done & next" opens without waiting
const PREFETCHED = [];
async function prefetchAhead(ids) {
  for (const id of ids || []) for (const side of SIDES) {
    await new Promise((done) => { const im = new Image(); im.onload = im.onerror = done; im.src = `/img/${id}/${side}`; PREFETCHED.push(im); });
  }
}
async function go(id) {
  if (!id) return;
  await flush(); await saveColourNow(); await sendActive(); ACTIVE.pending = 0; keepView();
  location.href = "/label?pair=" + id;
}
async function doneNext() {
  const open = [...S.marks, ...S.leaves].filter(m => m.unchecked);
  if (open.length && !confirm(`${open.length} copied outline${open.length > 1 ? "s were" : " was"} not moved or checked: ` +
      open.map(m => `${m.fruit_id} ${m.unchecked}`).join(", ") + ".\n\nA copy is only right if the fruit sits at the same " +
      "place in both images. Finish this pair anyway?")) {
    const i = M().findIndex(m => m.unchecked);
    if (i >= 0) select(i);
    return;
  }
  await flush();
  if (S.dirty) return;   // do not leave with unsaved work
  await api(`/api/pairs/${S.pair.id}/status`, { method: "POST", body: { status: "done" } });
  if (S.pair.next_id) go(S.pair.next_id); else location.href = "/tasks";
}
// skipping an unusable pair
function openSkip() {
  const box = document.getElementById("skipReasons");
  box.replaceChildren(...S.pair.skip_reasons.map(([k, v], i) => {
    const r = el("input", { type: "radio", name: "reason", value: k });
    if (S.pair.reason ? k === S.pair.reason : i === 0) r.checked = true;
    return el("label", {}, r, " " + v);
  }));
  document.getElementById("skipNote").value = S.pair.note || "";
  document.getElementById("skipMsg").textContent = "";
  document.getElementById("skipDlg").showModal();
}
document.getElementById("skipForm").addEventListener("submit", async (ev) => {
  if (ev.submitter && ev.submitter.value !== "ok") return;
  ev.preventDefault();
  const reason = (document.querySelector("input[name=reason]:checked") || {}).value;
  try {
    await flush();
    await api(`/api/pairs/${S.pair.id}/status`, { method: "POST",
      body: { status: "skipped", reason, note: document.getElementById("skipNote").value } });
    document.getElementById("skipDlg").close();
    if (S.pair.next_id) go(S.pair.next_id); else location.href = "/tasks";
  } catch (e) { document.getElementById("skipMsg").textContent = e.message; }
});
async function undoSkip() {
  await api(`/api/pairs/${S.pair.id}/status`, { method: "POST", body: { status: "todo" } });
  location.reload();
}
function skipBar() {
  const bar = document.getElementById("skipBar");
  bar.hidden = S.pair.status !== "skipped";
  if (bar.hidden) return;
  const why = (S.pair.skip_reasons.find(([k]) => k === S.pair.reason) || [, "unusable"])[1];
  bar.replaceChildren(el("span", {}, `You skipped this pair as unusable (${why}${S.pair.note ? ": " + S.pair.note : ""}).`),
    el("button", { on: { click: undoSkip } }, "Undo skip"));
}
document.getElementById("skipBtn").onclick = openSkip;

window.addEventListener("beforeunload", (ev) => { if (S.dirty || S.saving) { ev.preventDefault(); ev.returnValue = ""; } });
document.getElementById("prevBtn").onclick = () => go(S.pair.prev_id);
document.getElementById("nextBtn").onclick = () => go(S.pair.next_id);
document.getElementById("doneBtn").onclick = doneNext;
document.getElementById("showGhosts").onchange = draw;
document.getElementById("zoomInBtn").onclick = () => zoomCenter(1.5);
document.getElementById("zoomOutBtn").onclick = () => zoomCenter(1 / 1.5);
document.getElementById("fitBtn").onclick = () => { fitAll(); keepView(); };
document.getElementById("panBtn").onclick = togglePan;
document.getElementById("copyAllBtn").onclick = copyAllGhosts;
document.getElementById("layerFruit").onclick = () => setLayer("fruit");
document.getElementById("layerLeaf").onclick = () => setLayer("leaf");
function prevInfo() {
  const p = S.pair;
  const n = isLeaf() ? S.leafGhosts.length : S.ghosts.length, what = isLeaf() ? "leaves" : "fruit";
  const pv = p.previous;
  document.getElementById("prevInfo").textContent = !pv ? "No earlier pair marked yet."
    : pv.ids_only ? `Start of an agreement batch: the ${T().length} ${what} IDs from the batch before (${pv.taken_at}) are shown ` +
        `as small tags. Draw around a tomato with a tag and it gets that ID. The outline and ${isLeaf() ? "health" : "ripeness"} ` +
        `are your own judgement.`
    : pv.handover ? `Start of your batch: ${n} ${what} marked by the grader of the batch before, on ${pv.taken_at} (grey dashed). ` +
        `Copy them (one click each, or Copy all) to keep the same IDs, then fit them to this pair.`
    : `${n} ${what} marked on ${pv.taken_at} (grey dashed). Click one to copy it with its ID.`;
}
document.getElementById("wbMode").onchange = (ev) => {
  C.mode = ev.target.value;
  if (C.mode === "pick" && !(C.points.left && C.points.right)) startPick(); else C.picking = false;
  applyColour();
};
document.getElementById("wbPickBtn").onclick = () => { startPick(); };
document.getElementById("bright").oninput = (ev) => { C.bright = +ev.target.value; applyColour(); };
// copy a colour setting: "prev" = the nearest earlier pair (by date taken) that was adjusted, since frames 30 min
// apart need the same fix; "last" = the pair whose colour you changed most recently, whatever its date
function copyColour(which = "prev") {
  const pc = S.pair && S.pair[which === "last" ? "last_colour" : "prev_colour"];
  if (!pc) { toast(which === "last" ? "You haven't set a colour on another pair yet." : "No earlier pair has a colour setting yet.", true); return; }
  loadColour(pc.colour);
  applyColour(); colourUI();
  const box = document.getElementById("wbMode").closest("details"); if (box) box.open = true;
  toast(`Colour copied from ${pc.taken_at}`);
}
const colourWords = (c) => ({ auto: "auto white balance", pick: "white card", none: "original colours" }[c.mode] || c.mode)
  + (c.bright ? `, brightness ${c.bright > 0 ? "+" : ""}${c.bright}` : "");
function colourCopyUI() {
  const pc = S.pair && S.pair.prev_colour, lc = S.pair && S.pair.last_colour;
  const b = document.getElementById("colorCopy"), bl = document.getElementById("colorCopyLast");
  if (!b) return;
  b.disabled = !pc;
  if (bl) bl.disabled = !lc;
  const lines = [pc ? `Previous pair: ${colourWords(pc.colour)} (${pc.just_before ? "the one before, " : ""}${pc.taken_at}).`
                    : "Previous pair: no earlier pair has a colour setting yet."];
  if (lc) lines.push(lc.id === (pc && pc.id) ? "Last edited: the same pair."
    : `Last edited: ${colourWords(lc.colour)} (${lc.taken_at}, set ${fmt.ago(lc.at)}).`);
  else lines.push("Last edited: you haven't set a colour on another pair yet.");
  document.getElementById("colorCopyInfo").replaceChildren(...lines.flatMap((t, i) => i ? [el("br"), t] : [t]));
}
document.getElementById("colorCopy").onclick = () => copyColour("prev");
document.getElementById("colorCopyLast").onclick = () => copyColour("last");
document.getElementById("colorReset").onclick = () => {
  C.mode = "none"; C.bright = 0; C.picking = false; applyColour();
};

// ------------------------------------------------------------ start
(async () => {
  const id = new URLSearchParams(location.search).get("pair");
  if (!id) { location.href = "/tasks"; return; }
  try { S.pair = await api("/api/pairs/" + id); }
  catch (e) { document.getElementById("title").textContent = e.message; return; }
  if (!Array.isArray(S.pair.leaf_classes)) {
    // The page was updated but the server program was not restarted: it would silently drop leaves, colour and timing.
    const bar = el("div", { style: "position:fixed;inset:0 0 auto 0;z-index:99;background:#b00020;color:#fff;padding:14px 18px;font-size:15px" },
      el("b", {}, "The labelling server is out of date. "),
      "This page is newer than the program running on the server, so leaves, colour settings and timing would not be saved. " +
      "Restart the server (stop it and run it again), then reload this page with Ctrl+F5. Nothing has been changed.");
    document.body.append(bar);
    S.pair = null;
    return;
  }
  const p = S.pair;
  S.marks = p.marks.map(normalise);
  const tagsOnly = !!(p.previous && p.previous.ids_only);
  S.ghosts = p.previous && !tagsOnly ? p.previous.marks.map(normalise) : [];
  S.leaves = (p.leaves || []).map(leafIn);
  S.leafGhosts = p.previous && !tagsOnly ? (p.previous.leaves || []).map(leafIn) : [];
  S.tags = tagsOnly ? p.previous.marks : [];
  S.leafTags = tagsOnly ? (p.previous.leaves || []).map(l => ({ fruit_id: l.leaf_id, left: l.left, right: l.right })) : [];
  document.title = "Tomato Labels: " + p.taken_at;
  document.getElementById("title").textContent = p.taken_at;
  document.getElementById("pos").textContent = `pair ${p.position} of ${p.total}${p.status === "done" ? " · done" : ""}`;
  skipBar();
  document.getElementById("prevBtn").disabled = !p.prev_id;
  document.getElementById("nextBtn").disabled = !p.next_id;
  document.getElementById("copyAllBtn").disabled = !p.previous || tagsOnly;
  prevInfo();
  resize();
  SIDES.forEach(fit);
  restoreView();
  loadColour(p.colour);
  colourUI();
  colourCopyUI();
  if (p.colour) { const box = document.getElementById("wbMode").closest("details"); if (box) box.open = true; }
  let loaded = 0;
  for (const side of SIDES) {
    const im = new Image();
    im.onload = () => { rebuildColour(side); draw(); if (++loaded === SIDES.length) prefetchAhead(p.ahead); };
    im.src = `/img/${p.id}/${side}`;
    S.img[side] = im;
  }
  panel(); draw(); status(p.marks.length || S.leaves.length ? "Saved" : "");
  aiStart();
  api(`/api/pairs/${p.id}/open`, { method: "POST", body: {} }).catch(() => {});
  ACTIVE.tick = Date.now(); ACTIVE.last = Date.now();
})();
