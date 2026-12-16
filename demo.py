"""The demo page's server side: run the paper's pipeline on an example or on uploaded files.

Switched on only if <data>/demo/pipeline/ holds the paper's tool (tomato_measure_auto.py, stereo_measure.py, best.pt);
those files, the example photos and the results live in the private data folder, never in git.
The page is open to everyone, without an account. A visitor without an account gets a random cookie when they start a
run, and only that browser can see the result. Runs are limited per address, and nothing here touches the labels.
Each run is its own process (demo_run.py), one at a time, so it cannot slow down or crash the labelling.
Uploaded files are deleted as soon as the run ends; results after KEEP_S, or when the server restarts.
Environment: LABELTOOL_DEMO_PYTHON = the Python that has torch, ultralytics and opencv (default: this one).
"""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time

from flask import Request, abort, jsonify, request, send_from_directory
from markupsafe import escape
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_UPLOAD = 45 * 1024 * 1024
MAX_PIXELS = 25_000_000
TIMEOUT_S = 300
KEEP_S = 3600
MAX_WAITING = 5
MAX_PER_ADDRESS = 3             # runs waiting or going at once; a university often shares one address
COOKIE = "lt_demo"
PAGE = os.path.join(HERE, "static", "demo.html")
IMAGE_EXT = {"JPEG": ".jpg", "PNG": ".png"}


class DemoRequest(Request):
    """Uploads are allowed on one address only; every other address keeps the app's small limit."""
    @property
    def max_content_length(self):
        return MAX_UPLOAD if self.path == "/api/demo/run" else super().max_content_length


class Jobs:
    def __init__(self, root):
        self.root, self.jobs = root, {}
        self.lock, self.turn = threading.Lock(), threading.Lock()
        self.folder = os.path.join(root, "jobs")

    def ready(self):
        return all(os.path.isfile(os.path.join(self.root, "pipeline", f))
                   for f in ("tomato_measure_auto.py", "stereo_measure.py", "best.pt"))

    def examples(self):
        try:
            with open(os.path.join(self.root, "examples", "examples.json"), encoding="utf-8") as f:
                return json.load(f)
        except OSError:
            return []

    def clean(self):
        now = time.time()
        with self.lock:
            for j in [j for j, v in self.jobs.items() if v["ended"] and now - v["ended"] > KEEP_S]:
                del self.jobs[j]
            known = set(self.jobs)
        if os.path.isdir(self.folder):
            for d in os.listdir(self.folder):
                if d not in known:
                    shutil.rmtree(os.path.join(self.folder, d), ignore_errors=True)

    def reserve(self, uid, address):
        """A new job for this person, or None plus the reason."""
        self.clean()
        with self.lock:
            active = [v for v in self.jobs.values() if not v["ended"]]
            if any(v["user"] == uid for v in active):
                return None, "your last run is still going; wait until it ends"
            if len(active) >= MAX_WAITING or sum(v["address"] == address for v in active) >= MAX_PER_ADDRESS:
                return None, "the demo is busy; try again in a few minutes"
            jid = secrets.token_hex(12)
            self.jobs[jid] = dict(user=uid, address=address, made=time.time(), started=None, ended=None, error=None, example=None)
            path = os.path.join(self.folder, jid)
            os.makedirs(path)
        return jid, path

    def drop(self, jid):
        with self.lock:
            self.jobs.pop(jid, None)
        shutil.rmtree(os.path.join(self.folder, jid), ignore_errors=True)

    def start(self, jid):
        threading.Thread(target=self._run, args=(jid,), daemon=True).start()

    def _run(self, jid):
        job, path = self.jobs[jid], os.path.join(self.folder, jid)
        error = None
        with self.turn:
            job["started"] = time.time()
            cmd = [os.environ.get("LABELTOOL_DEMO_PYTHON") or sys.executable, os.path.join(HERE, "demo_run.py"),
                   os.path.join(self.root, "pipeline"), path]
            if os.name == "posix":
                cmd = ["nice", "-n", "15"] + cmd
            # the mail password and other settings of the web app are not passed on
            env = {k: v for k, v in os.environ.items() if not k.startswith("LABELTOOL_SMTP")}
            try:
                with open(os.path.join(path, "log.txt"), "w") as out:
                    code = subprocess.run(cmd, stdout=out, stderr=out, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S,
                                          env=env).returncode
                if code or not os.path.isfile(os.path.join(path, "result.json")):
                    error = self.progress(jid).get("error")
                    if not error:
                        with open(os.path.join(path, "log.txt"), errors="replace") as f:
                            print("demo run failed, exit", code, f.read()[-1500:], flush=True)
                        error = "The run stopped unexpectedly. Try again; if it happens again, tell the project team."
            except subprocess.TimeoutExpired:
                error = "The run took too long and was stopped."
            except Exception as e:
                print("demo run could not start:", e, flush=True)
                error = "The run stopped unexpectedly. Try again; if it happens again, tell the project team."
        for f in os.listdir(path):          # what was uploaded is not kept
            if f not in ("result.json", "progress.json", "left_rect.jpg", "right_rect.jpg"):
                try:
                    os.remove(os.path.join(path, f))
                except OSError:
                    pass
        job["error"], job["ended"] = error, time.time()

    def progress(self, jid):
        for _ in range(3):
            try:
                with open(os.path.join(self.folder, jid, "progress.json"), encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                time.sleep(0.02)
        return {}


def register(app, current_user, limiter, root, secure):
    app.request_class = DemoRequest
    jobs = Jobs(root)
    app.extensions["demo"] = jobs

    def who():
        """Whose runs these are: the signed-in user, or this browser's demo cookie. None = neither yet."""
        u = current_user()
        if u:
            return f"user {u['id']}"
        c = request.cookies.get(COOKIE, "")
        return f"visitor {c}" if re.fullmatch(r"[0-9a-f]{32}", c) else None

    def mine(jid):
        j = jobs.jobs.get(jid)
        if j is None or j["user"] != who():
            abort(404)
        return j

    def example(eid):
        e = next((e for e in jobs.examples() if e["id"] == eid), None)
        if e is None or not re.fullmatch(r"[a-z0-9_-]+", eid):
            abort(404)
        return e, os.path.join(root, "examples", eid)

    @app.get("/demo")
    def demo_page():
        # link previews (LinkedIn, WhatsApp) need full addresses in the page's head
        with open(PAGE, encoding="utf-8") as f:
            return f.read().replace("%ORIGIN%", str(escape(request.url_root)))

    @app.get("/api/demo")
    def demo_info():
        return jsonify(ready=jobs.ready(), examples=jobs.examples() if jobs.ready() else [])

    @app.get("/api/demo/examples/<eid>/<name>")
    def demo_example_file(eid, name):
        _, folder = example(eid)
        if name not in ("left.jpg", "right.jpg", "calibration.npz", "thumb.jpg"):
            abort(404)
        return send_from_directory(folder, name, as_attachment=name != "thumb.jpg", download_name=f"{eid}_{name}")

    @app.get("/api/demo/pictures/<name>")
    def demo_picture(name):
        if name not in ("pair_left.jpg", "pair_right.jpg", "camera.jpg", "board.jpg"):
            abort(404)
        return send_from_directory(os.path.join(root, "pictures"), name)

    @app.post("/api/demo/run")
    def demo_run():
        # a page of another site cannot send this header, so it cannot start runs in someone's name
        if request.headers.get("X-Demo") != "1":
            abort(415)
        if not jobs.ready():
            return jsonify(error="the demo is not set up on this server"), 503
        if limiter.blocked("demo", request.remote_addr, limit=40, window=3600):
            return jsonify(error="that is many runs in one hour; try again later"), 429
        me, new = who(), None
        if me is None:
            new = secrets.token_hex(16)
            me = f"visitor {new}"
        jid, path = jobs.reserve(me, request.remote_addr)
        if jid is None:
            return jsonify(error=path), 429
        try:
            eid = request.form.get("example")
            if eid:
                e, folder = example(eid)
                for n in ("left.jpg", "right.jpg", "calibration.npz"):
                    shutil.copy(os.path.join(folder, n), os.path.join(path, n))
                jobs.jobs[jid]["example"] = e
            else:
                bad = save_upload(path)
                if bad:
                    jobs.drop(jid)
                    return jsonify(error=bad), 400
        except BaseException:
            jobs.drop(jid)
            raise
        limiter.hit("demo", request.remote_addr)
        jobs.start(jid)
        resp = jsonify(job=jid)
        if new:
            resp.set_cookie(COOKIE, new, httponly=True, samesite="Lax", secure=secure, max_age=24 * 3600)
        return resp

    def save_upload(path):
        for side in ("left", "right"):
            f = request.files.get(side)
            if f is None or not f.filename:
                return f"the {side} image is missing"
            try:
                with Image.open(f.stream) as im:
                    kind, size = im.format, im.size
            except Exception:
                return f"the {side} file is not an image this page can read; use JPG or PNG"
            if kind not in IMAGE_EXT:
                return f"the {side} file is not an image this page can read; use JPG or PNG"
            if size[0] * size[1] > MAX_PIXELS:
                return f"the {side} image is too large (more than 25 megapixels)"
            f.stream.seek(0)
            f.save(os.path.join(path, side + IMAGE_EXT[kind]))
        f = request.files.get("calibration")
        ext = os.path.splitext(f.filename)[1].lower() if f is not None and f.filename else ""
        if not ext:
            return "the calibration file is missing"
        if ext not in (".npz", ".json"):
            return "the calibration file must be .npz or .json"
        f.save(os.path.join(path, "calibration" + ext))
        return None

    @app.get("/api/demo/jobs/<jid>")
    def demo_job(jid):
        j = mine(jid)
        if j["ended"]:
            if j["error"]:
                return jsonify(state="failed", error=j["error"])
            with open(os.path.join(jobs.folder, jid, "result.json"), encoding="utf-8") as f:
                return jsonify(state="done", seconds=round(j["ended"] - j["started"], 1), example=j["example"],
                               result=json.load(f))
        if j["started"] is None:
            ahead = sum(1 for v in list(jobs.jobs.values()) if not v["ended"] and v["made"] < j["made"])
            return jsonify(state="waiting", ahead=ahead)
        return jsonify(state="running", progress=jobs.progress(jid), seconds=round(time.time() - j["started"], 1))

    @app.get("/api/demo/jobs/<jid>/<side>.jpg")
    def demo_job_image(jid, side):
        j = mine(jid)
        if side not in ("left", "right") or not j["ended"]:
            abort(404)
        return send_from_directory(os.path.join(jobs.folder, jid), side + "_rect.jpg")
