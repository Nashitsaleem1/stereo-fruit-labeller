#!/usr/bin/env python3
"""AI suggestions for one labelling pair: the paper's detector and ellipse fit on the left and the right photo.
Started by suggest.py as its own process (the same Python as the demo, which has torch and ultralytics).

    python suggest_run.py PIPELINE_DIR LEFT_IMAGE RIGHT_IMAGE OUT_DIR

Writes progress.json while it works, then result.json:
    {width, height, model, fruit: [{class, conf, left: ellipse|None, right: ellipse|None}]}
An ellipse is {cx, cy, rx, ry, angle} in image pixels and radians, the labelling tool's own format.

Each image is searched on its own (the pairs are not rectified). The two lists are then joined: the same tomato
sits a little to the left in the right image (by its disparity, 300-700 px on this rig) and at about the same height.
Nothing here measures depth or size; that is the demo's job.
"""
import json
import math
import os
import sys

import demo_run          # load_tool(): the paper's tool without its desktop window

SIDES = ("left", "right")
NAMES = {"unripe": "unripe", "semi-ripe": "semi-ripe", "semi_ripe": "semi-ripe", "semiripe": "semi-ripe",
         "fully-ripe": "fully-ripe", "fully_ripe": "fully-ripe", "ripe": "fully-ripe", "fullyripe": "fully-ripe"}


def progress(out, **kw):
    tmp = os.path.join(out, "progress.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(kw, f)
    os.replace(tmp, os.path.join(out, "progress.json"))


def ellipse_for(T, cv2, image, box):
    """The paper's GrabCut outline of one detection as an ellipse; the box itself when the outline was rejected."""
    cx, cy, r, method, mask = T.refine_circle(image, box)
    if mask is not None:
        cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if cs:
            c = max(cs, key=cv2.contourArea)
            if len(c) >= 5:
                (ex, ey), (d1, d2), ang = cv2.fitEllipse(c)
                if min(d1, d2) >= 6:
                    return dict(cx=ex, cy=ey, rx=d1 / 2, ry=d2 / 2, angle=math.radians(ang)), method
    x0, y0, x1, y1 = (float(v) for v in box)
    return dict(cx=(x0 + x1) / 2, cy=(y0 + y1) / 2, rx=(x1 - x0) / 2, ry=(y1 - y0) / 2, angle=0.0), "box"


def size(e):
    return math.sqrt(e["rx"] * e["ry"])


def join(left, right, width):
    """Pairs of (left index, right index), each used once; the rest stays on one side only.

    First the usual offset between the cameras is found from the clearest candidates (median of each left fruit's
    best match), then every pair is scored by how far it is from that offset and how different the two sizes are,
    and the best pairs are taken first."""
    def candidates(dx_lo, dx_hi):
        out = []
        for i, a in enumerate(left):
            for j, b in enumerate(right):
                ea, eb = a["e"], b["e"]
                ra, rb = size(ea), size(eb)
                ratio = max(ra, rb) / max(1e-6, min(ra, rb))
                dx, dy = ea["cx"] - eb["cx"], eb["cy"] - ea["cy"]
                if ratio <= 1.6 and dx_lo <= dx <= dx_hi:
                    out.append((i, j, dx, dy, ratio, (ra + rb) / 2))
        return out

    first = candidates(0, 0.6 * width)
    best = {}
    for i, j, dx, dy, ratio, r in first:
        cost = abs(dy) / max(20, r) + abs(math.log(ratio)) * 2
        if i not in best or cost < best[i][0]:
            best[i] = (cost, dx, dy)
    if not best:
        return []
    dxs, dys = sorted(v[1] for v in best.values()), sorted(v[2] for v in best.values())
    mdx, mdy = dxs[len(dxs) // 2], dys[len(dys) // 2]

    scored = []
    for i, j, dx, dy, ratio, r in candidates(mdx - 450, mdx + 450):
        ty = max(25.0, 0.7 * r)
        if abs(dy - mdy) > 2.5 * ty:
            continue
        cost = abs(dy - mdy) / ty + abs(dx - mdx) / 300 + abs(math.log(ratio)) * 3
        if left[i]["cls"] != right[j]["cls"]:
            cost += 0.3
        scored.append((cost, i, j))
    scored.sort()
    used_l, used_r, pairs = set(), set(), []
    for cost, i, j in scored:
        if i in used_l or j in used_r:
            continue
        used_l.add(i); used_r.add(j)
        pairs.append((i, j))
    return pairs


def main(folder, paths, out):
    progress(out, stage="model")
    import cv2
    cv2.setNumThreads(1)
    T = demo_run.load_tool(folder)
    try:
        import torch
        torch.set_num_threads(max(1, int(os.environ.get("LABELTOOL_DEMO_THREADS", "1"))))
    except ImportError:
        pass
    model = T.load_model(os.path.join(folder, "best.pt"))
    cv2.setRNGSeed(0)          # GrabCut starts from random numbers; a fixed start gives the same answer every time

    found, wh = {}, None
    for k, side in enumerate(SIDES):
        image = cv2.imread(paths[side])
        if image is None:
            raise demo_run.DemoError(f"the {side} image could not be read")
        if wh is None:
            wh = (image.shape[1], image.shape[0])
        progress(out, stage="detect", side=side)
        dets = T.detect_tomatoes(model, image)
        found[side] = []
        for n, d in enumerate(dets):
            progress(out, stage="outline", side=side, done=n, total=len(dets))
            e, method = ellipse_for(T, cv2, image, d["box"])
            cls = NAMES.get(str(d["cls_name"]).strip().lower().replace(" ", "-"), "unripe")
            found[side].append(dict(e=e, cls=cls, conf=float(d["det_conf"]), method=method))
        del image

    L, R = found["left"], found["right"]
    pairs = join(L, R, wh[0])
    fruit = []

    def rnd(e):
        return dict(cx=round(e["cx"], 1), cy=round(e["cy"], 1), rx=round(e["rx"], 1), ry=round(e["ry"], 1),
                    angle=round(e["angle"], 4))

    for i, j in pairs:
        a, b = L[i], R[j]
        top = a if a["conf"] >= b["conf"] else b          # the surer of the two views decides the ripeness
        fruit.append(dict(cls=top["cls"], conf=round(max(a["conf"], b["conf"]), 3), left=rnd(a["e"]), right=rnd(b["e"]),
                          outline=[a["method"], b["method"]]))
    paired_l, paired_r = {i for i, _ in pairs}, {j for _, j in pairs}
    for i, a in enumerate(L):
        if i not in paired_l:
            fruit.append(dict(cls=a["cls"], conf=round(a["conf"], 3), left=rnd(a["e"]), right=None, outline=[a["method"], None]))
    for j, b in enumerate(R):
        if j not in paired_r:
            fruit.append(dict(cls=b["cls"], conf=round(b["conf"], 3), left=None, right=rnd(b["e"]), outline=[None, b["method"]]))
    fruit.sort(key=lambda f: ((f["left"] or f["right"])["cy"], (f["left"] or f["right"])["cx"]))

    res = dict(width=wh[0], height=wh[1], model=os.path.basename(folder), fruit=fruit,
               counts=dict(left=len(L), right=len(R), paired=len(pairs)))
    with open(os.path.join(out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f)
    progress(out, stage="done")


if __name__ == "__main__":
    os.environ.update(YOLO_AUTOINSTALL="false", YOLO_OFFLINE="true", MPLBACKEND="Agg")
    try:                     # if memory runs out, Linux stops this run, not the labelling tool
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
    try:
        main(sys.argv[1], dict(left=sys.argv[2], right=sys.argv[3]), sys.argv[4])
    except demo_run.DemoError as e:
        progress(sys.argv[4], error=str(e))
        sys.exit(2)
