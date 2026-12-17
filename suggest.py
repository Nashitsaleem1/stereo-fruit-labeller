"""AI suggestions on the labelling screen: the paper's detector and ellipse fit on one pair, on request.

Who may use it is the setting "ai_suggest": "admin" (the default, for testing), "all" (every signed-in role) or "off".
It needs the demo's pipeline files (<data>/demo/pipeline/) and the demo's Python (LABELTOOL_DEMO_PYTHON).

Each request runs suggest_run.py as its own process, taking turns with the demo runs (one at a time), so it cannot
slow down or crash the labelling. The answer is kept in <data>/suggest/<pair id>.json and given again at once next
time, until the model file changes. Suggestions are never saved as labels: the person accepts each one on the page,
and only then does it become a mark (origin "ai").
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time

from flask import g, jsonify

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT_S = 300
MAX_WAITING = 4
MODES = ("admin", "all", "off")


def allowed(con, user, ready, get_setting):
    if not ready or user is None:
        return False
    mode = get_setting(con, "ai_suggest", "admin")
    return mode == "all" or (mode == "admin" and user["role"] == "admin")


class Suggestions:
    def __init__(self, root, pipeline, turn):
        self.root, self.pipeline, self.turn = root, pipeline, turn
        self.lock, self.jobs = threading.Lock(), {}           # pair id -> {made, started, ended, error}

    def ready(self):
        return all(os.path.isfile(os.path.join(self.pipeline, f))
                   for f in ("tomato_measure_auto.py", "stereo_measure.py", "best.pt"))

    def cached(self, pid):
        path = os.path.join(self.root, f"{pid}.json")
        try:
            if os.path.getmtime(path) >= os.path.getmtime(os.path.join(self.pipeline, "best.pt")):
                with open(path, encoding="utf-8") as f:
                    return json.load(f)
        except (OSError, ValueError):
            pass
        return None

    def start(self, pid, left, right):
        """None if started (or already going), else the reason it cannot start now."""
        with self.lock:
            j = self.jobs.get(pid)
            if j and not j["ended"]:
                return None
            if sum(1 for v in self.jobs.values() if not v["ended"]) >= MAX_WAITING:
                return "the AI is busy with other pairs; try again in a minute"
            self.jobs[pid] = dict(made=time.time(), started=None, ended=None, error=None)
        threading.Thread(target=self._run, args=(pid, left, right), daemon=True).start()
        return None

    def _run(self, pid, left, right):
        job = self.jobs[pid]
        work = os.path.join(self.root, "jobs", str(pid))
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        error = None
        with self.turn:
            job["started"] = time.time()
            cmd = [os.environ.get("LABELTOOL_DEMO_PYTHON") or sys.executable, os.path.join(HERE, "suggest_run.py"),
                   self.pipeline, left, right, work]
            if os.name == "posix":
                cmd = ["nice", "-n", "15"] + cmd
            env = {k: v for k, v in os.environ.items() if not k.startswith("LABELTOOL_SMTP")}
            try:
                with open(os.path.join(work, "log.txt"), "w") as out:
                    code = subprocess.run(cmd, stdout=out, stderr=out, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S,
                                          env=env, cwd=HERE).returncode
                res = os.path.join(work, "result.json")
                if code == 0 and os.path.isfile(res):
                    os.replace(res, os.path.join(self.root, f"{pid}.json"))
                else:
                    error = self.progress(pid).get("error")
                    if not error:
                        with open(os.path.join(work, "log.txt"), errors="replace") as f:
                            print("AI suggestions failed, pair", pid, "exit", code, f.read()[-1500:], flush=True)
                        error = "the AI run stopped unexpectedly"
            except subprocess.TimeoutExpired:
                error = "the AI run took too long and was stopped"
            except Exception as e:
                print("AI suggestions could not start:", e, flush=True)
                error = "the AI run could not start"
        if not error:
            shutil.rmtree(work, ignore_errors=True)
        job["error"], job["ended"] = error, time.time()

    def progress(self, pid):
        try:
            with open(os.path.join(self.root, "jobs", str(pid), "progress.json"), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def state(self, pid):
        res = self.cached(pid)
        if res is not None:
            return dict(state="done", result=res)
        j = self.jobs.get(pid)
        if j is None or (j["ended"] and not j["error"]):      # never asked, or its answer is for an older model
            return dict(state="none")
        if j["ended"]:
            return dict(state="failed", error=j["error"])
        if j["started"] is None:
            return dict(state="waiting")
        return dict(state="running", progress=self.progress(pid), seconds=round(time.time() - j["started"], 1))


def register(app, db, login_required, get_setting, set_setting, log, image_paths, demo_root):
    """image_paths(pair_row, user) -> (left, right) full-size files, or None if this user may not see the pair."""
    demo_jobs = app.extensions["demo"]
    sug = Suggestions(os.path.join(os.path.dirname(demo_root), "suggest"), os.path.join(demo_root, "pipeline"),
                      demo_jobs.turn)
    os.makedirs(sug.root, exist_ok=True)
    app.extensions["suggest"] = sug

    def may():
        return allowed(db(), g.user, sug.ready(), get_setting)

    def pair_files(pid):
        p = db().execute("SELECT * FROM pairs WHERE id = ?", (pid,)).fetchone()
        return image_paths(p, g.user) if p is not None else None

    @app.post("/api/pairs/<int:pid>/suggest")
    @login_required()
    def suggest_start(pid):
        if not may():
            return jsonify(error="AI suggestions are not switched on for you"), 403
        files = pair_files(pid)
        if files is None:
            return jsonify(error="not assigned to you"), 404
        if sug.cached(pid) is None:
            why = sug.start(pid, *files)
            if why:
                return jsonify(error=why), 429
            log("ai_suggest", pid)
            db().commit()
        return jsonify(sug.state(pid))

    @app.get("/api/pairs/<int:pid>/suggest")
    @login_required()
    def suggest_state(pid):
        if not may():
            return jsonify(error="AI suggestions are not switched on for you"), 403
        if pair_files(pid) is None:
            return jsonify(error="not assigned to you"), 404
        return jsonify(sug.state(pid))

    @app.get("/api/admin/ai-suggest")
    @login_required(admin=True)
    def suggest_setting():
        return jsonify(mode=get_setting(db(), "ai_suggest", "admin"), ready=sug.ready())

    @app.put("/api/admin/ai-suggest")
    @login_required(admin=True)
    def suggest_set():
        from flask import request
        b = request.get_json(silent=True) if request.is_json else None
        mode = (b or {}).get("mode")
        if mode not in MODES:
            return jsonify(error="mode must be admin, all or off"), 400
        set_setting(db(), "ai_suggest", mode)
        log("setting", None, f"ai_suggest={mode}")
        db().commit()
        return jsonify(mode=mode, ready=sug.ready())

    return sug
