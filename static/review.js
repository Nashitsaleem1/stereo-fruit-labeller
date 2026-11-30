// Review screen: every grader's marks on one pair, one colour per grader, read only.
"use strict";
const SIDES = ["left", "right"];
const GRADER_COLOURS = ["#0072B2", "#E69F00", "#009E73", "#CC79A7", "#56B4E9", "#D55E00", "#F0E442", "#ffffff"];
const DASH = [[], [8, 4], [3, 4]];
const R = { pair: null, img: {}, view: {}, on: {}, drag: null };
const cv = { left: document.getElementById("cv-left"), right: document.getElementById("cv-right") };
const $ = (id) => document.getElementById(id);

function fit(side) {
  const r = cv[side].getBoundingClientRect();
  const s = Math.min(r.width / R.pair.width, r.height / R.pair.height);
  R.view[side] = { s, ox: (r.width - R.pair.width * s) / 2, oy: (r.height - R.pair.height * s) / 2 };
}
function resize() {
  const dpr = window.devicePixelRatio || 1;
  for (const side of SIDES) {
    const r = cv[side].getBoundingClientRect();
    cv[side].width = Math.round(r.width * dpr); cv[side].height = Math.round(r.height * dpr);
  }
}
function draw() {
  if (!R.pair) return;
  const dpr = window.devicePixelRatio || 1;
  for (const side of SIDES) {
    const ctx = cv[side].getContext("2d"), v = R.view[side];
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cv[side].width, cv[side].height);
    if (R.img[side] && R.img[side].complete) ctx.drawImage(R.img[side], v.ox, v.oy, R.pair.width * v.s, R.pair.height * v.s);
    R.pair.graders.forEach((g, gi) => {
      if (!R.on[g.username]) return;
      const colour = GRADER_COLOURS[gi % GRADER_COLOURS.length];
      const items = [...($("showFruit").checked ? g.marks.map(m => [m, false]) : []),
                     ...($("showLeaves").checked ? (g.leaves || []).map(l => [l, true]) : [])];
      items.forEach(([m, isBox], mi) => {
        const b = m[side];
        if (!b) return;
        const e = isBox ? { cx: b.cx, cy: b.cy, rx: b.w / 2, ry: b.h / 2, angle: b.angle } : b;
        const below = mi % 2 === 1;     // neighbouring fruit of one grader: labels above and below, so they do not overlap
        ctx.save(); ctx.translate(v.ox, v.oy); ctx.scale(v.s, v.s);
        ctx.beginPath();
        if (isBox) { ctx.translate(e.cx, e.cy); ctx.rotate(e.angle); ctx.rect(-e.rx, -e.ry, 2 * e.rx, 2 * e.ry); }
        else ctx.ellipse(e.cx, e.cy, e.rx, e.ry, e.angle, 0, 2 * Math.PI);
        ctx.restore();
        ctx.setLineDash(isBox ? [] : (DASH[m.occlusion] || [])); ctx.lineWidth = 2; ctx.strokeStyle = colour; ctx.stroke(); ctx.setLineDash([]);
        if ($("showIds").checked) {
          const x = e.cx * v.s + v.ox;
          const t = isBox ? `${g.username}:${m.leaf_id} ${m.health}` : `${g.username}:${m.fruit_id} ${m.ripeness[0].toUpperCase()}`;
          ctx.font = "11px system-ui, sans-serif";
          const w = ctx.measureText(t).width + 6;
          const top = below ? (e.cy + e.ry) * v.s + v.oy + 3 + gi * 13 : (e.cy - e.ry) * v.s + v.oy - 16 - gi * 13;
          ctx.fillStyle = "rgba(255,255,255,.85)"; ctx.fillRect(x - w / 2, top, w, 13);
          ctx.fillStyle = "#111"; ctx.textAlign = "center"; ctx.fillText(t, x, top + 10);
        }
      });
    });
  }
}
function legend() {
  $("graders").replaceChildren(...(R.pair.graders.length ? R.pair.graders.map((g, gi) => {
    const box = el("input", { type: "checkbox" });
    box.checked = !!R.on[g.username];
    box.onchange = () => { R.on[g.username] = box.checked; draw(); };
    const state = g.status === "skipped" ? `skipped: ${g.reason}` : g.status === "done" ? "done" : "not finished";
    const cls = g.status === "skipped" ? "skipped" : g.status === "done" ? "done" : "todo";
    return el("label", { style: "display:flex;gap:8px;align-items:flex-start;padding:6px 0;border-bottom:1px solid var(--line)" }, box,
      el("span", { class: "dot", style: `background:${GRADER_COLOURS[gi % GRADER_COLOURS.length]};outline:1px solid var(--muted);margin-top:5px` }),
      el("span", { style: "flex:1" }, el("b", {}, g.username), " ", el("span", { class: "pill " + cls }, state),
        el("div", { class: "muted small" }, `${g.role} · ${g.marks.length} fruit · ${(g.leaves || []).length} leaves · ${g.active_s} s active`)));
  }) : [el("span", { class: "muted" }, "Nobody is assigned this pair.")]));
}

for (const side of SIDES) {
  const c = cv[side];
  c.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const r = c.getBoundingClientRect(), sx = ev.clientX - r.left, sy = ev.clientY - r.top, f = ev.deltaY < 0 ? 1.2 : 1 / 1.2;
    for (const t of SIDES) {
      const v = R.view[t], x = (sx - v.ox) / v.s, y = (sy - v.oy) / v.s;
      v.s = Math.min(Math.max(v.s * f, 0.05), 20); v.ox = sx - x * v.s; v.oy = sy - y * v.s;
    }
    draw();
  }, { passive: false });
  c.addEventListener("mousedown", (ev) => { R.drag = { x: ev.clientX, y: ev.clientY }; });
}
window.addEventListener("mousemove", (ev) => {
  if (!R.drag) return;
  for (const t of SIDES) { R.view[t].ox += ev.clientX - R.drag.x; R.view[t].oy += ev.clientY - R.drag.y; }
  R.drag = { x: ev.clientX, y: ev.clientY }; draw();
});
window.addEventListener("mouseup", () => { R.drag = null; });
new ResizeObserver(() => { if (R.pair) { resize(); SIDES.forEach(fit); draw(); } }).observe(document.querySelector(".panes"));
$("fitBtn").onclick = () => { SIDES.forEach(fit); draw(); };
$("showIds").onchange = draw;
$("showFruit").onchange = draw;
$("showLeaves").onchange = draw;
const go = (id) => { if (id) location.href = "/review?pair=" + id; };
$("prevBtn").onclick = () => go(R.pair.prev_id);
$("nextBtn").onclick = () => go(R.pair.next_id);
function zoomCentre(f) {
  for (const t of SIDES) {
    const r = cv[t].getBoundingClientRect(), v = R.view[t], sx = r.width / 2, sy = r.height / 2;
    const x = (sx - v.ox) / v.s, y = (sy - v.oy) / v.s;
    v.s = Math.min(Math.max(v.s * f, 0.05), 20); v.ox = sx - x * v.s; v.oy = sy - y * v.s;
  }
  draw();
}
window.addEventListener("keydown", (ev) => {
  if (ev.key === "n") go(R.pair.next_id); if (ev.key === "p") go(R.pair.prev_id);
  if (ev.key === "+" || ev.key === "=" || ev.code === "NumpadAdd") { ev.preventDefault(); zoomCentre(1.5); }
  if (ev.key === "-" || ev.key === "_" || ev.code === "NumpadSubtract") { ev.preventDefault(); zoomCentre(1 / 1.5); }
  if (ev.key === "f" || ev.key === "F") { SIDES.forEach(fit); draw(); }
});

(async () => {
  const id = new URLSearchParams(location.search).get("pair");
  if (!id) { location.href = "/admin"; return; }
  try { R.pair = await api("/api/review/" + id); }
  catch (e) { $("title").textContent = e.message; return; }
  const p = R.pair;
  document.title = "Tomato Labels: Review " + p.taken_at;
  $("title").textContent = p.taken_at;
  $("pos").textContent = `pair ${p.position} of ${p.total}${p.excluded ? " · removed from labelling" : ""}`;
  $("prevBtn").disabled = !p.prev_id; $("nextBtn").disabled = !p.next_id;
  p.graders.forEach(g => { R.on[g.username] = g.role === "grader"; });
  legend();
  resize(); SIDES.forEach(fit);
  for (const side of SIDES) {
    const im = new Image();
    im.onload = draw;
    im.src = `/img/${p.id}/${side}`;
    R.img[side] = im;
  }
  draw();
})();
