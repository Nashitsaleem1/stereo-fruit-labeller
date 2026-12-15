#!/usr/bin/env python3
"""One demo run: the paper's sizing pipeline on one stereo pair. Started by demo.py as its own process.

    python demo_run.py PIPELINE_DIR JOB_DIR

PIPELINE_DIR holds the paper's own files, unchanged: tomato_measure_auto.py, stereo_measure.py, best.pt.
JOB_DIR holds left.*, right.* and calibration.npz or calibration.json. Written there: progress.json while it works,
then result.json, left_rect.jpg and right_rect.jpg (or progress.json with "error").

All measuring is done by measure_pair() of the paper's tool. This script only listens in on its steps (boxes, masks,
matched points), so the page can show them, and adds the mass model of Section V-D.
"""
import glob
import json
import os
import sys
import zipfile
from unittest import mock

# Section V-D of the paper: m = A * D^B, fitted on the 12 weighed tomatoes (caliper width 33 to 60 mm);
# MEAN_MASS is their mean, which the count-based method uses.
MASS_A, MASS_B = 0.01889, 2.002
MEAN_MASS_G = 40.7
FIT_RANGE_MM = (33, 60)
MAX_NPZ_BYTES = 20 * 1024 * 1024


class DemoError(Exception):
    """A problem with the given files, in words for the person who uploaded them."""


def progress(job, **kw):
    tmp = os.path.join(job, "progress.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(kw, f)
    os.replace(tmp, os.path.join(job, "progress.json"))


def read_calibration(job):
    """Checks the uploaded calibration and writes calibration_ok.npz for the pipeline. Returns its notes."""
    import numpy as np
    npz, js = os.path.join(job, "calibration.npz"), os.path.join(job, "calibration.json")
    try:
        if os.path.exists(js):
            with open(js, encoding="utf-8") as f:
                raw = json.load(f)
            d = {k: np.asarray(v, dtype=float) for k, v in raw.items()
                 if k in ("K1", "D1", "K2", "D2", "R", "T", "image_size",
                          "cam0_matrix", "cam0_dist", "cam1_matrix", "cam1_dist")}
        else:
            with zipfile.ZipFile(npz) as z:
                if sum(i.file_size for i in z.infolist()) > MAX_NPZ_BYTES:
                    raise ValueError("too big")
            with np.load(npz, allow_pickle=False) as z:
                d = {}
                for k in z.files:
                    try:
                        d[k] = z[k]
                    except ValueError:      # an object array: never unpickled, and not needed
                        pass
    except DemoError:
        raise
    except Exception:
        raise DemoError("The calibration file could not be read. Use the .npz from OpenCV calibration, or a .json.")
    if "cam0_matrix" in d:
        d = dict(d, K1=d["cam0_matrix"], D1=d.get("cam0_dist"), K2=d.get("cam1_matrix"), D2=d.get("cam1_dist"))
    need = ("K1", "D1", "K2", "D2", "R", "T", "image_size")
    missing = [k for k in need if d.get(k) is None]
    if missing:
        raise DemoError("The calibration file has no " + ", ".join(missing) + ".")
    try:
        c = {k: np.asarray(d[k], dtype=float) for k in need}
        c = dict(K1=c["K1"].reshape(3, 3), K2=c["K2"].reshape(3, 3), D1=c["D1"].reshape(1, -1), D2=c["D2"].reshape(1, -1),
                 R=c["R"].reshape(3, 3), T=c["T"].reshape(3, 1), image_size=c["image_size"].reshape(2).astype(int))
        ok = all(np.isfinite(v).all() for v in c.values()) and c["K1"][0, 0] > 0 and c["K2"][0, 0] > 0
    except Exception:
        ok = False
    if not ok:
        raise DemoError("The calibration file has values of the wrong shape.")
    notes = []
    base = float(np.linalg.norm(c["T"]))
    if base > 5:             # a baseline of more than 5 m can only be millimetres
        c["T"] = c["T"] / 1000.0
        base /= 1000.0
        notes.append("T in the calibration file looks like millimetres, so it was converted to metres.")
    if not 0.005 < base < 5:
        raise DemoError("The distance between the cameras (T) in the calibration file is not plausible. T must be in metres.")
    if c["T"][0, 0] > 0:
        raise DemoError("In this calibration file the first camera is the right one. Swap the cameras in the file, "
                        "so that K1 and D1 belong to the left image.")
    np.savez(os.path.join(job, "calibration_ok.npz"), **c)
    return c, notes


def load_tool(folder):
    """The paper's tool. Its file also holds a desktop window, whose libraries a server does not have or need."""
    sys.dont_write_bytecode = True
    for m in ("tkinter", "tkinter.filedialog", "tkinter.ttk", "tkinter.messagebox", "matplotlib.backends.backend_tkagg"):
        sys.modules.setdefault(m, mock.MagicMock())
    sys.path.insert(0, folder)
    import tomato_measure_auto
    return tomato_measure_auto


def main(folder, job):
    progress(job, stage="start")
    calib_raw, notes = read_calibration(job)
    import cv2
    import numpy as np
    cv2.setNumThreads(1)
    T = load_tool(folder)

    paths = {s: next(p for p in glob.glob(os.path.join(job, s + ".*"))) for s in ("left", "right")}
    want = tuple(int(v) for v in calib_raw["image_size"])
    for s, p in paths.items():
        im = cv2.imread(p)
        if im is None:
            raise DemoError(f"The {s} image could not be read.")
        have = (im.shape[1], im.shape[0])
        if have != want:
            raise DemoError(f"The {s} image is {have[0]} × {have[1]} pixels, but the calibration is for "
                            f"{want[0]} × {want[1]}. Use the original photos, not resized ones.")
        del im
    calib = T.SM.load_calibration(os.path.join(job, "calibration_ok.npz"))

    # listen in on the tool's own steps; each wrapper calls the original and changes nothing
    seen = []
    rectify, detect, refine, match = T.SM.rectify_pair, T.detect_tomatoes, T.refine_circle, T.disparity_at_point

    def on_rectify(*a, **k):
        progress(job, stage="rectify")
        out = rectify(*a, **k)
        for s, im in zip(("left", "right"), out):
            cv2.imwrite(os.path.join(job, s + "_rect.jpg"), im, [cv2.IMWRITE_JPEG_QUALITY, 82])
        progress(job, stage="detect")
        return out

    def on_detect(*a, **k):
        out = detect(*a, **k)
        progress(job, stage="measure", done=0, total=len(out))
        on_detect.total = len(out)
        return out

    def on_refine(image, box):
        out = refine(image, box)
        rec = dict(box=[round(float(v), 1) for v in box], contour=None, ellipse=None, samples=[])
        if out[4] is not None:
            cs, _ = cv2.findContours(out[4], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            c = max(cs, key=cv2.contourArea)
            rec["contour"] = cv2.approxPolyDP(c, 1.0, True).reshape(-1, 2).tolist()
            if out[3] == "ellipse" and len(c) >= 5:
                (ex, ey), (d1, d2), ang = cv2.fitEllipse(c)
                rec["ellipse"] = [round(v, 1) for v in (ex, ey, d1, d2, ang)]
        seen.append(rec)
        progress(job, stage="measure", done=len(seen), total=on_detect.total)
        return out

    def on_match(g0, g1, px, py, lo, hi):
        d, c, rel = match(g0, g1, px, py, lo, hi)
        if rel != "bad" and d > 0:
            seen[-1]["samples"].append([round(float(px), 1), round(float(py), 1), round(float(d), 1), rel == "good"])
        return d, c, rel

    T.SM.rectify_pair, T.detect_tomatoes, T.refine_circle, T.disparity_at_point = on_rectify, on_detect, on_refine, on_match
    progress(job, stage="model")
    try:
        import torch
        torch.set_num_threads(max(1, int(os.environ.get("LABELTOOL_DEMO_THREADS", "1"))))
    except ImportError:
        pass
    model = T.load_model(os.path.join(folder, "best.pt"))
    cv2.setRNGSeed(0)        # GrabCut starts from random numbers; a fixed start gives the same answer every time
    rect0, _, rows = T.measure_pair(paths["left"], paths["right"], calib, model)

    total = count_total = 0.0
    by_class = {}
    n = 0
    for r, s in zip(rows, seen):
        r.update(s)
        d = r["diameter_mm"]
        r["mass_g"] = round(MASS_A * d ** MASS_B, 1) if d else None
        r["outside_fit"] = bool(d) and not FIT_RANGE_MM[0] <= round(d) <= FIT_RANGE_MM[1]
        r["counted"] = r["reliability"] == "good"         # the rule of the paper's Fig. 8
        if r["counted"]:
            n += 1
            m = MASS_A * d ** MASS_B
            total += m
            by_class[r["class"]] = by_class.get(r["class"], 0) + m
    count_total = n * MEAN_MASS_G
    h, w = rect0.shape[:2]
    out = dict(width=w, height=h, focal_px=round(calib["focal"], 1), baseline_mm=round(calib["baseline"] * 1000, 1),
               overlap_x=round(T.stereo_overlap_x(calib), 1), z_min=T.WORK_Z_MIN, z_max=T.WORK_Z_MAX,
               found=len(rows), counted=n, mass_size_g=round(total, 1), mass_count_g=round(count_total, 1),
               mass_by_class={k: round(v, 1) for k, v in by_class.items()}, mean_mass_g=MEAN_MASS_G,
               fit_range_mm=FIT_RANGE_MM, notes=notes, fruit=rows)
    with open(os.path.join(job, "result.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, default=float)
    progress(job, stage="done")


if __name__ == "__main__":
    os.environ.update(YOLO_AUTOINSTALL="false", YOLO_OFFLINE="true", MPLBACKEND="Agg")
    try:                     # on a small server: if memory runs out, Linux stops this run, not the labelling tool
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
    try:
        main(sys.argv[1], sys.argv[2])
    except DemoError as e:
        progress(sys.argv[2], error=str(e))
        sys.exit(2)
