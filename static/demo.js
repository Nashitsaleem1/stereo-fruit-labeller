// The demo page: choose an example or upload a pair, run the paper's pipeline on the server, then walk through it step by step.
"use strict";
const $ = (id) => document.getElementById(id);
const T = (s) => (window.tr ? window.tr(s) : s);          // for text drawn on the canvas
const UP = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4M7 9l5-5 5 5M4 20h16"/></svg>';
const CLASS_TEXT = { "unripe": "unripe", "semi-ripe": "semi-ripe", "fully-ripe": "fully ripe" };
const CALM = matchMedia("(prefers-reduced-motion: reduce)").matches;
const STAGES = [                                              // what the server is doing, and what that means
  ["start", "Read the files", "First the files are checked: do the photos and the calibration belong together?"],
  ["model", "Load the ripeness classifier", "The classifier is a neural network that learned from labelled photos of tomatoes."],
  ["rectify", "Align the two photos", "No lens is perfect, and no two cameras point exactly the same way. The calibration file describes both errors, so they can be removed."],
  ["detect", "Find the tomatoes and their ripeness", "The network looks at the whole photo at once and marks everything that looks like a tomato."],
  ["measure", "Outline each tomato and measure its distance", "Up to 25 points on each tomato are looked up again in the right photo, one by one."],
];
const STEPS = [
  ["Line up", "First, make the photos agree", "The calibration straightens both photos. Now every tomato sits at the same height in both and only jumps sideways. Watch: near things jump more than far ones."],
  ["Find", "Find every tomato", "A neural network draws a box around each tomato and says how ripe it is. The percentage is how sure it is."],
  ["Outline", "Trace its edge", "Inside the box, the tomato is cut out from its background. An ellipse is fitted to the edge, and its long axis (white line) is the size in pixels."],
  ["Distance", "Measure how far away it is", "The same points are found in both photos. How far they moved gives the distance: a big jump means close, a small jump means far."],
  ["Size", "From pixels to millimetres", "A small tomato nearby and a big one far away can look the same. With the distance known, pixels become millimetres, and the mass follows from the size."],
  ["Yield", "Add up the plant", "Do this for every tomato that both cameras see clearly, add the masses, and you have the yield."],
];
const S = { pick: null, files: {}, job: null, res: null, ex: null, img: {}, busy: false, guess: null, blob: null,
  step: 0, hero: null, view: null, t: 1, mix: 0, playing: !CALM };

// ---------------------------------------------------------------- the two-camera toy
const RIG = { f: 2302.6, b: 0.1565 };                         // the cameras of the 21 October photos
function toy() {
  const Z = Number($("toyZ").value) / 100, jump = RIG.f * RIG.b / Z, k = 170 / 1600, r = Math.max(4, RIG.f * 0.03 / Z * k);
  $("toyDist").textContent = Z.toFixed(2) + " m"; $("toyShift").textContent = Math.round(jump) + " px";
  const x = 110, y = 205 - (Z - 0.3) * 150, cams = [78, 142];
  const fruit = (cx, cy, q) => `<circle cx="${cx}" cy="${cy}" r="${q}" fill="var(--ripe)"/><path d="M${cx - q * .5} ${cy - q * .95}L${cx} ${cy - q * .6}L${cx + q * .5} ${cy - q * .95}" ` +
    `stroke="var(--unripe)" stroke-width="${Math.max(1.5, q * .2)}" fill="none" stroke-linecap="round"/>`;
  const name = (cx, cy, n, fill) => `<text x="${cx}" y="${cy}" text-anchor="middle" font-size="12" font-weight="700" fill="${fill}" data-no-i18n>${n}</text>`;
  const photo = (py, dx, n) => `<rect x="250" y="${py}" width="170" height="104" rx="6" fill="var(--panel-2)" stroke="var(--line)"/>` +
    `<path d="M335 ${py + 8}V${py + 96}" stroke="var(--muted)" stroke-dasharray="3 4" opacity=".6"/><path d="M335 ${py + 52}H${335 + dx}" stroke="var(--accent)" stroke-width="2"/>` +
    fruit(335 + dx, py + 52, r) + name(263, py + 18, n, "var(--muted)");
  $("toy").innerHTML = cams.map((c) => `<path d="M${c} 212L${x} ${y}" stroke="var(--accent)" stroke-width="1.5" stroke-dasharray="5 4"/>`).join("") +
    cams.map((c, i) => `<path d="M${c - 6} 218l2-8h8l2 8z" fill="var(--ink)"/><rect x="${c - 15}" y="217" width="30" height="20" rx="4" fill="var(--ink)"/>` + name(c, 231.5, i + 1, "var(--panel)")).join("") +
    fruit(x, y, 11) + photo(12, jump / 2 * k, 1) + photo(132, -jump / 2 * k, 2);
}
$("toyZ").oninput = toy; toy();

// ---------------------------------------------------------------- two eyes: the finger, and the same plant from both cameras
const E = { right: false, near: true, play: !CALM };
$("finger").innerHTML = '<rect width="440" height="280" fill="var(--panel-2)"/>' +
  '<rect x="90" y="28" width="260" height="150" rx="6" fill="var(--info-soft)" stroke="var(--line)" stroke-width="6"/><circle cx="292" cy="68" r="15" fill="var(--semi)"/>' +
  '<path d="M93 175V142q50-42 100-12t154-14v59z" fill="var(--unripe)" opacity=".55"/><path d="M220 31V175M93 103H347" stroke="var(--line)" stroke-width="5"/>' +
  '<g class="mv" id="fMove"><g class="mv" id="fSize"><path d="M-27 190V-62a27 27 0 0 1 54 0V190z" fill="#d99a6c"/><path d="M-16-50a16 18 0 0 1 32 0v14a16 12 0 0 1-32 0z" fill="#f3cdb0"/><path d="M-18 22q18 8 36 0M-18 32q18 8 36 0" stroke="#b4774b" stroke-width="2.5" fill="none" stroke-linecap="round"/></g></g>' +
  ['eyeL', 'eyeR'].map((id, i) => `<g transform="translate(${22 + i * 40} 24)"><path d="M-17 0q17-17 34 0q-17 17-34 0z" fill="var(--panel)" stroke="var(--ink)" stroke-width="2.5"/><g id="${id}"><circle r="6.5" fill="var(--ink)"/></g><path id="${id}x" d="M-17 0q17 17 34 0" stroke="var(--ink)" stroke-width="2.5" fill="var(--panel-2)"/></g>`).join("");
function eyes() {
  const s = E.near ? 1 : .55, jump = (E.near ? 74 : 20) * (E.right ? -1 : 1);       // the left eye sees the finger further right
  $("fMove").style.transform = `translate(${220 + jump}px,${E.near ? 178 : 206}px)`; $("fSize").style.transform = `scale(${s})`;
  for (const [id, open] of [["eyeL", !E.right], ["eyeR", E.right]]) { $(id).style.display = open ? "" : "none"; $(id + "x").style.display = open ? "none" : ""; }
  $("flip").classList.toggle("right", E.right); $("flipSide").textContent = E.right ? "Right camera" : "Left camera";
  $("flipBtn").textContent = CALM ? "Show the other photo" : E.play ? "Pause" : "Play";
}
const swap = () => { E.right = !E.right; eyes(); };
$("eye").onclick = () => { E.play = false; swap(); };
$("flipBtn").onclick = () => { if (CALM) return swap(); E.play = !E.play; eyes(); };
$("reach").onclick = (ev) => {
  const b = ev.target.closest("button"); if (!b) return;
  E.near = b.dataset.near === "1"; eyes();
  for (const x of $("reach").children) { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", String(x === b)); }
};
setInterval(() => { if (E.play && !document.hidden && scrollY < $("pickCard").offsetTop) swap(); }, 1200);
eyes();
$("guess").oninput = () => { S.guess = Number($("guess").value); $("guessOut").textContent = S.guess + " g"; };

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
  $("fact").textContent = at < 0 ? "" : STAGES[at][2];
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
  S.guess = null; $("guess").value = 500; $("guessOut").textContent = "?";
  if (S.blob) URL.revokeObjectURL(S.blob);
  S.blob = S.pick === "own" ? URL.createObjectURL(S.files.left) : null;
  $("guessImg").src = S.blob || `/api/demo/examples/${S.pick}/thumb.jpg`;
  $("progCard").scrollIntoView({ block: innerWidth <= 600 ? "start" : "nearest", behavior: CALM ? "auto" : "smooth" });
  let r, d;
  try {
    r = await fetch("/api/demo/run", { method: "POST", body: form, headers: { "X-Demo": "1" } });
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
    S.res = j.result; S.ex = j.example; S.seconds = j.seconds;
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
const glideTo = (id) => $(id).scrollIntoView({ block: "start", behavior: CALM ? "auto" : "smooth" });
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
function leadFruit() {                                        // the tomato the story follows
  const t = truthFruit(), best = (l) => l.slice().sort((a, b) => b.det_conf * b.radius_px - a.det_conf * a.radius_px)[0];
  if (t && t.diameter_mm) return t;
  return best(S.res.fruit.filter((f) => f.counted && f.ellipse)) || best(S.res.fruit.filter((f) => f.contour)) || S.res.fruit[0];
}
function tomato(mm, colour) {                                 // drawn to scale: 1.15 px per mm
  const d = mm * 1.15, box = document.createElement("span");
  box.innerHTML = `<svg width="${d}" height="${d}" viewBox="-50 -50 100 100" aria-hidden="true"><circle r="50" fill="${colour}"/>` +
    '<ellipse cx="-18" cy="-16" rx="14" ry="8" fill="#fff" opacity=".28" transform="rotate(-35 -18 -16)"/>' +
    '<path d="M0-40L-22-48M0-40L22-48M0-40L-13-25M0-40L13-25M0-40V-56" stroke="#3d7a3a" stroke-width="7" stroke-linecap="round"/></svg>';
  return box.firstChild;
}
function showResult() {
  const R = S.res, g = Math.round(R.mass_size_g), notes = R.notes.map((n) => el("div", { class: "callout" }, n));
  if (!R.found) notes.push(el("div", { class: "callout warn" }, "No tomatoes were found in the left photo."));
  else if (!R.counted) notes.push(el("div", { class: "callout warn" }, "Tomatoes were found, but none could be measured. Check that the left and right photos are not swapped and that the calibration file belongs to these cameras."));
  $("notes").replaceChildren(...notes);
  $("storyCard").hidden = $("trayCard").hidden = !R.found;
  if (!R.found) return;

  $("total").textContent = `${g} g`;
  $("totalText").textContent = `estimated from ${R.counted} measured tomatoes`;
  $("guessSays").hidden = S.guess === null || !R.counted;
  $("guessSays").textContent = S.guess === null ? "" : `Your guess was ${S.guess} g. The pipeline says ${g} g.`;
  const parts = ["fully-ripe", "semi-ripe", "unripe"].filter((k) => R.mass_by_class[k]);
  $("mix").replaceChildren(...parts.map((k) => el("span", { style: `flex:${R.mass_by_class[k]};background:${RIPE_COLOR[k]}` })));
  $("mixText").replaceChildren(...parts.map((k) => el("span", {}, el("i", { style: `background:${RIPE_COLOR[k]}` }), el("span", {}, CLASS_TEXT[k]), " ",
    el("b", { "data-no-i18n": true }, `${Math.round(R.mass_by_class[k])} g`))));
  const ball = el("span", {});
  ball.innerHTML = '<svg width="46" height="46" viewBox="-50 -50 100 100" aria-hidden="true"><circle r="48" fill="none" stroke="currentColor" stroke-width="3" stroke-dasharray="9 7"/></svg>';
  ball.append(el("span", {}, "table tennis ball"));
  $("tray").replaceChildren(...R.fruit.filter((f) => f.counted).sort((a, b) => b.diameter_mm - a.diameter_mm).map((f) =>
    el("button", { type: "button", "data-id": f.id, title: `Tomato ${f.id}`, on: { click: () => follow(f, 4) } },
      tomato(f.diameter_mm, RIPE_COLOR[f.class]), el("span", { "data-no-i18n": true }, `${num(f.mass_g, 0)} g`))), R.counted ? ball : "");

  $("rail").replaceChildren(...STEPS.map(([t], i) => el("button", { type: "button", "aria-label": t, on: { click: () => go(i) } }, el("span", {}, t))));
  $("rows").replaceChildren(...R.fruit.map((f) => {
    const [c, text] = why(f), pick = () => follow(f, f.contour ? 4 : 1);
    return el("tr", { "data-id": f.id, tabindex: "0", on: { click: pick, keydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); pick(); } } } },
      el("td", {}, String(f.id)),
      el("td", {}, el("span", { class: "sw", style: `background:${RIPE_COLOR[f.class]}` }), el("span", {}, CLASS_TEXT[f.class] || f.class)),
      ...[[f.depth_m, 2, "m"], [f.diameter_mm, 1, "mm"], [f.mass_g, 0, "g"]].map(([v, d, unit]) => el("td", { class: "num", "data-u": v ? unit : null }, num(v, d))),
      el("td", {}, el("span", { class: "pill " + c }, text), f.counted && f.outside_fit ? el("span", { class: "muted small", style: "margin-left:6px" }, "mass is a rough estimate") : null));
  }));
  S.hero = leadFruit(); S.view = null; S.mix = 0; S.playing = !CALM;
  go(0);
}
function follow(f, step) { S.hero = f; go(step); glideTo("storyCard"); }

// ---------------------------------------------------------------- the story: six steps, each with this tomato's own numbers
const zoomed = () => S.step >= 2 && S.step <= 4;
function go(step) {
  S.step = step;
  if (innerWidth <= 600 && $("views").getBoundingClientRect().top < 40) glideTo("storyCard");   // on a phone, keep the photo in view
  const f = S.hero, R = S.res, [, title, text] = STEPS[step], truth = S.ex && S.ex.truth, paper = S.ex && S.ex.paper;
  const rows = [], row = (k, v, res) => rows.push(el("div", { class: res ? "res" : "" }, el("dt", {}, k), el("dd", { "data-no-i18n": true }, v)));
  let sums = [], extra = null;
  if (step === 0) row("Distance between the cameras", `${R.baseline_mm} mm`);
  if (step === 1) { row("Possible tomatoes found", String(R.found)); row("Measured well enough to count", String(R.counted), true); }
  if (step === 2) row("Long axis in the photo", f.contour ? `${Math.round(2 * f.radius_px)} px` : "—", true);
  if (step === 3) {
    row("Jump between the photos", f.depth_m ? `${Math.round(f.disparity_px)} px` : "—");
    row("Distance", f.depth_m ? `${num(f.depth_m, 2)} m` : "—", true);
    if (f.depth_m) sums = [`Z = f · B / d`, `= ${Math.round(R.focal_px)} · ${R.baseline_mm} / ${Math.round(f.disparity_px)} = ${Math.round(f.depth_m * 1000)} mm`];
  }
  if (step === 4) {
    row("Diameter", f.diameter_mm ? `${num(f.diameter_mm, 1)} mm` : "—", true);
    row("Estimated mass", f.mass_g ? `${num(f.mass_g, 0)} g` : "—", true);
    if (f.diameter_mm) sums = [`D = 2r · Z / f = ${Math.round(2 * f.radius_px)} · ${Math.round(f.depth_m * 1000)} / ${Math.round(R.focal_px)}`, `m = 0.0189 · D²`];
    if (truth && f === truthFruit()) extra = el("div", { class: "callout ok" }, el("span", {}, `We also measured this one by hand: ${truth.width_mm} mm with a caliper.`),
      " ", truth.mass_g ? el("span", {}, `On a scale it weighed ${truth.mass_g} g.`) : "");
    else if (!f.counted) extra = el("div", { class: "callout warn" }, el("span", {}, "Counted in the yield?"), " ", el("span", {}, why(f)[1]));
  }
  if (step === 5) {
    row("Yield from size", `${Math.round(R.mass_size_g)} g`, true);
    row("Yield from counting only", `${Math.round(R.mass_count_g)} g`);
    extra = paper ? el("div", { class: "callout ok" }, `The paper reports ${paper.count} tomatoes and ${paper.mass_g} g for this pair. Small differences are normal, because GrabCut starts from random numbers.`)
      : el("p", { class: "muted", style: "font-size:13px" }, "Counting only gives every tomato the same average mass, 40.7 g. Measuring each one takes small and large fruit into account.");
  }
  const last = step === STEPS.length - 1;
  $("say").replaceChildren(...[
    el("div", { class: "kick" }, zoomed() ? `Following tomato ${f.id}` : `Step ${step + 1} of ${STEPS.length}`),
    el("h3", {}, title), el("p", {}, text), el("dl", { class: "nums" }, ...rows),
    sums.length ? el("p", { class: "sum", "data-no-i18n": true }, ...sums.map((s) => el("span", { style: "display:block" }, s))) : null,
    extra,
    el("div", { class: "go" },
      step ? el("button", { type: "button", on: { click: () => go(step - 1) } }, "Back") : el("button", { type: "button", id: "play", on: { click: play } }, "Pause"),
      el("button", { type: "button", class: "primary", on: { click: () => last ? glideTo("trayCard") : go(step + 1) } }, last ? "See the harvest" : "Next")),
  ].filter(Boolean));
  playText();
  [...$("rail").children].forEach((b, i) => {
    b.classList.toggle("on", i === step); b.classList.toggle("past", i < step);
    if (i === step) b.setAttribute("aria-current", "step"); else b.removeAttribute("aria-current");
  });
  for (const b of $("tray").children) b.classList.toggle("on", zoomed() && Number(b.dataset.id) === f.id);
  document.querySelectorAll("#rows tr").forEach((r) => r.classList.toggle("sel", zoomed() && Number(r.dataset.id) === f.id));
  $("views").classList.toggle("one", step !== 3); $("figR").hidden = step !== 3; $("capL").hidden = step === 0;
  move();
}
function play() { if (CALM) S.mix = S.mix ? 0 : 1; else S.playing = !S.playing; playText(); paint(); }
function playText() { const b = $("play"); if (b) b.textContent = CALM ? "Show the other photo" : S.playing ? "Pause" : "Play"; }

// ---------------------------------------------------------------- drawing
function target(side) {                                       // the part of the photo to show: x, y, width, height
  const R = S.res, f = S.hero;
  if (!zoomed()) return [0, 0, R.width, R.height];
  const [x0, y0, x1, y1] = f.box, h = Math.max(x1 - x0, y1 - y0) * 1.9, w = h * 4 / 3;
  return [(x0 + x1) / 2 - w / 2 - (side === "right" ? f.disparity_px || 0 : 0), (y0 + y1) / 2 - h / 2, w, h];
}
let turn = 0;
function move() {                                             // glide to the new view, then draw the step's marks one by one
  const id = ++turn, to = { left: target("left"), right: target("right") }, from = S.view || to, t0 = performance.now();
  const GLIDE = String(from.left) === String(to.left) ? 0 : 700, MARKS = 1100;
  const end = () => { if (id !== turn) return; turn++; S.view = to; S.t = 1; paint(); };
  if (CALM) return end();
  const frame = () => {
    if (id !== turn) return;
    const dt = performance.now() - t0, q = GLIDE ? 1 - (1 - Math.min(1, dt / GLIDE)) ** 3 : 1;
    S.view = {};
    for (const s of ["left", "right"]) S.view[s] = from[s].map((v, i) => v + (to[s][i] - v) * q);
    S.t = Math.max(0, Math.min(1, (dt - GLIDE) / MARKS)); paint();
    if (dt >= GLIDE + MARKS) end(); else requestAnimationFrame(frame);
  };
  frame(); setTimeout(end, GLIDE + MARKS + 400);              // in case the tab is in the background
}
setInterval(() => {                                           // step 1: keep switching between the two photos
  if (!S.res || S.step !== 0 || !S.playing || S.busy || document.hidden || $("out").hidden) return;
  const from = S.mix, to = from > .5 ? 0 : 1, t0 = performance.now();
  const frame = () => {
    if (S.step !== 0 || !S.playing) return;
    const q = Math.min(1, (performance.now() - t0) / 260);
    S.mix = from + (to - from) * q; paint();
    if (q < 1) requestAnimationFrame(frame);
  };
  frame();
}, 1200);
function canvas(side) {
  const c = $(side === "left" ? "cL" : "cR"), [x, y, w, h] = S.view[side], dpr = Math.min(2, window.devicePixelRatio || 1);
  const W = Math.round((c.clientWidth || 500) * dpr), H = Math.round(W * 3 / 4);
  if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
  const g = c.getContext("2d"), k = Math.min(W / w, H / h);
  g.setTransform(1, 0, 0, 1, 0, 0); g.globalAlpha = 1; g.fillStyle = "#111"; g.fillRect(0, 0, W, H);
  g.setTransform(k, 0, 0, k, (W - w * k) / 2 - x * k, (H - h * k) / 2 - y * k);
  g.drawImage(S.img[side], 0, 0);
  return { g, u: dpr / k };                                   // u = one screen pixel, in photo pixels
}
function label(g, u, x, y, text, colour, size = 12) {
  g.font = `600 ${size * u}px system-ui, sans-serif`;
  const w = g.measureText(text).width + 10 * u, h = (size + 6) * u;
  g.fillStyle = "rgba(0,0,0,.78)"; g.fillRect(x, y - h, w, h);
  g.fillStyle = colour; g.fillRect(x, y - h, 3 * u, h);
  g.fillStyle = "#fff"; g.fillText(text, x + 6 * u, y - 5 * u);
}
function trace(g, pts, part) {                                // the first part of a closed line
  g.beginPath();
  pts.slice(0, Math.max(2, Math.ceil(pts.length * part))).forEach(([x, y], i) => i ? g.lineTo(x, y) : g.moveTo(x, y));
  if (part >= 1) g.closePath();
}
function paint() {
  if (!S.res || !S.view || $("out").hidden) return;
  const R = S.res, H = S.hero, t = S.t, step = S.step, { g, u } = canvas("left");
  const small = $("cL").clientWidth < 480;                    // on a phone: smaller labels, and none on the unsure boxes
  const top = (f) => Math.max(19 * u, f.box[1]), boxOf = (f) => [f.box[0], f.box[1], f.box[2] - f.box[0], f.box[3] - f.box[1]];
  const some = (l) => l.sort((a, b) => a.box[0] - b.box[0]).slice(0, Math.ceil(l.length * t));        // from left to right
  if (step === 0) {
    g.globalAlpha = S.mix; g.drawImage(S.img.right, 0, 0); g.globalAlpha = 1;
    g.strokeStyle = "rgba(255,225,60,.6)"; g.lineWidth = u; g.beginPath();
    for (let i = 1; i < 10; i++) { const y = R.height * i / 10; g.moveTo(0, y); g.lineTo(R.width * t, y); }
    g.stroke();
    const right = S.mix > .5;
    label(g, u, 10 * u, 32 * u, T(right ? "Right camera" : "Left camera"), right ? "#56B4E9" : "#F0E442", 14);
  } else if (step === 1) {
    for (const f of some(R.fruit.slice())) {
      const c = RIPE_COLOR[f.class];
      g.globalAlpha = f.det_conf < .25 ? .6 : 1; g.lineWidth = 2 * u; g.strokeStyle = c; g.strokeRect(...boxOf(f));
      if (R.fruit.length < 30 && (!small || f.det_conf >= .6)) label(g, u, f.box[0], top(f), `${Math.round(f.det_conf * 100)} %`, c, small ? 9 : 11);
      g.globalAlpha = 1;
    }
  } else if (step === 5) {
    for (const f of some(R.fruit.filter((x) => x.counted))) {
      const c = RIPE_COLOR[f.class];
      if (f.contour) { trace(g, f.contour, 1); g.globalAlpha = .45; g.fillStyle = c; g.fill(); g.globalAlpha = 1; g.strokeStyle = "#fff"; g.lineWidth = 1.5 * u; g.stroke(); }
      label(g, u, f.box[0], top(f), `${num(f.mass_g, 0)} g`, c, small ? 9 : 12);
    }
  } else if (step === 3) {                                    // the same points in both photos
    const Q = canvas("right"), c = RIPE_COLOR[H.class], both = [[g, u, 0], [Q.g, Q.u, 1]];
    for (const [x, y, d, good] of H.samples.slice(0, Math.ceil(H.samples.length * t))) for (const [p, q, r] of both) {
      p.beginPath(); p.arc(x - d * r, y, 4.5 * q, 0, 2 * Math.PI); p.fillStyle = good ? "#F0E442" : "#bbb"; p.fill();
      p.lineWidth = q; p.strokeStyle = "#000"; p.stroke();
    }
    if (H.depth_m && t > .9) for (const [p, q, r] of both) {
      const x = H.cx_px - H.disparity_px * r;
      label(p, q, x - 34 * q, H.box[1] - 4 * q, `x = ${Math.round(x)} px`, c, 13);
    }
  } else {                                                    // steps 3 and 5: the outline, then its long axis
    const c = RIPE_COLOR[H.class];
    if (!H.contour) { g.strokeStyle = c; g.lineWidth = 2 * u; g.strokeRect(...boxOf(H)); return; }
    const edge = step === 4 ? 1 : Math.min(1, t * 2), axis = step === 4 ? 1 : Math.max(0, t * 2 - 1);
    trace(g, H.contour, edge); g.strokeStyle = c; g.lineWidth = 3 * u; g.stroke();
    if (edge >= 1) { g.globalAlpha = .25; g.fillStyle = c; g.fill(); g.globalAlpha = 1; }
    if (!H.ellipse || !axis) return;
    const [ex, ey, d1, d2, ang] = H.ellipse, tilt = ang * Math.PI / 180, a = tilt + (d2 >= d1 ? Math.PI / 2 : 0), r = Math.max(d1, d2) / 2 * axis;
    const dx = r * Math.cos(a), dy = r * Math.sin(a);
    g.strokeStyle = "#fff"; g.globalAlpha = axis; g.lineWidth = 1.5 * u;
    g.beginPath(); g.ellipse(ex, ey, d1 / 2, d2 / 2, tilt, 0, 2 * Math.PI); g.stroke();
    g.globalAlpha = 1; g.lineWidth = 2.5 * u;
    g.beginPath(); g.moveTo(ex - dx, ey - dy); g.lineTo(ex + dx, ey + dy); g.stroke();
    label(g, u, ex - 34 * u, ey - 14 * u, step === 4 && H.diameter_mm && t > .3 ? `${num(H.diameter_mm, 1)} mm` : `${Math.round(2 * H.radius_px)} px`, c, 17);
  }
}
$("run").onclick = run;
$("cL").onclick = (ev) => {                                   // press a tomato in the whole photo to follow it
  if (!S.res || zoomed()) return;
  const r = ev.target.getBoundingClientRect(), x = (ev.clientX - r.left) / r.width * S.res.width, y = (ev.clientY - r.top) / r.height * S.res.height;
  const f = S.res.fruit.find(({ contour, box: [x0, y0, x1, y1] }) => contour && x >= x0 && x <= x1 && y >= y0 && y <= y1);
  if (f) { S.hero = f; go(2); }
};
let touch = null;                                             // swipe the photo: next or previous step
$("views").addEventListener("touchstart", (ev) => { const t = ev.touches; touch = t.length === 1 ? [t[0].clientX, t[0].clientY] : null; }, { passive: true });
$("views").addEventListener("touchend", (ev) => {
  if (!touch || !S.res) return;
  const dx = ev.changedTouches[0].clientX - touch[0], dy = ev.changedTouches[0].clientY - touch[1], to = S.step + (dx < 0 ? 1 : -1);
  touch = null;
  if (Math.abs(dx) > 50 && Math.abs(dx) > 2 * Math.abs(dy) && to >= 0 && to < STEPS.length) go(to);
}, { passive: true });
window.addEventListener("resize", () => paint());
(async () => {
  appBar(await whoAmI(), "/demo");          // open to everyone, signed in or not
  const d = await api("/api/demo");
  if (!d.ready) { $("pickCard").replaceChildren(el("p", { class: "muted" }, "The demo is not set up on this server.")); return; }
  drawPicks(d.examples); refresh();
})();
