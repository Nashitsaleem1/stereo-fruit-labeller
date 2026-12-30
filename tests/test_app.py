"""Tests for the labelling tool. Run from the labeltool folder:  python -m unittest discover -s tests -v"""
import csv
import json
import math
import os
import shutil
import sys
import tempfile
import time
import unittest

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as A          # noqa: E402
import manage as M       # noqa: E402

E1 = dict(cx=100, cy=80, rx=20, ry=15, angle=0.3)
E2 = dict(cx=60, cy=90, rx=20, ry=15, angle=0)


class ToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "labels.db")
        con = A.connect(self.db)
        self.admin = A.add_user(con, "admin", "admin-pass-1", is_admin=True)
        self.ann1 = A.add_user(con, "ann1", "ann1-pass-1", "Annotator One", "GTU")
        self.ann2 = A.add_user(con, "ann2", "ann2-pass-1", "Annotator Two", "NUST")
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        rows = []
        for i, t in enumerate(["2026-01-20 13:00:00", "2026-01-25 13:00:00", "2026-01-30 13:00:00"]):
            for side in ("left", "right"):
                Image.new("RGB", (200, 150), (40 * i, 100, 50)).save(os.path.join(src, f"{i}_{side}.jpg"))
            rows.append(dict(left_time=t, left_path=os.path.join(src, f"{i}_left.jpg"),
                             right_path=os.path.join(src, f"{i}_right.jpg")))
        self.assertEqual(M.import_pairs(con, rows, os.path.join(self.tmp, "images")), 3)
        self.assertEqual(M.import_pairs(con, rows, os.path.join(self.tmp, "images")), 0)   # no duplicates
        self.pairs = [r["id"] for r in con.execute("SELECT id FROM pairs ORDER BY taken_at")]
        con.close()
        self.app = A.create_app(self.db)
        self.app.testing = True

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def client(self, user=None, pw=None):
        c = self.app.test_client()
        if user:
            r = c.post("/api/login", json=dict(username=user, password=pw))
            self.assertEqual(r.status_code, 200, r.get_json())
        return c

    def assign_all(self, per=2):
        a = self.client("admin", "admin-pass-1")
        self.assertEqual(a.post("/api/admin/assign", json=dict(per_pair=per)).status_code, 200)
        return a

    def test_login(self):
        c = self.app.test_client()
        self.assertEqual(c.post("/api/login", json=dict(username="ann1", password="wrong-pass")).status_code, 401)
        self.assertEqual(c.get("/api/tasks").status_code, 401)
        c = self.client("ann1", "ann1-pass-1")
        self.assertEqual(c.get("/api/me").get_json()["username"], "ann1")
        c.post("/api/logout", json={})
        self.assertEqual(c.get("/api/me").status_code, 401)

    def test_admin_only(self):
        c = self.client("ann1", "ann1-pass-1")
        self.assertEqual(c.get("/api/admin/users").status_code, 403)
        self.assertEqual(c.get("/api/admin/export").status_code, 403)
        self.assertEqual(c.post("/api/admin/assign", json={}).status_code, 403)

    def test_form_posts_rejected(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        r = c.put(f"/api/pairs/{self.pairs[0]}/marks", data="marks=[]",
                  content_type="application/x-www-form-urlencoded")
        self.assertEqual(r.status_code, 415)

    def test_assign_two_per_pair(self):
        self.assign_all(2)
        for u, pw in (("ann1", "ann1-pass-1"), ("ann2", "ann2-pass-1")):
            self.assertEqual(len(self.client(u, pw).get("/api/tasks").get_json()), 3)

    def test_unassigned_pair_hidden(self):
        a = self.client("admin", "admin-pass-1")
        a.post("/api/admin/assign", json=dict(user_ids=[self.ann1]))
        c = self.client("ann2", "ann2-pass-1")
        self.assertEqual(c.get(f"/api/pairs/{self.pairs[0]}").status_code, 404)
        self.assertEqual(c.get(f"/img/{self.pairs[0]}/left").status_code, 404)
        self.assertEqual(c.put(f"/api/pairs/{self.pairs[0]}/marks", json=dict(marks=[])).status_code, 404)
        self.assertEqual(self.client("ann1", "ann1-pass-1").get(f"/img/{self.pairs[0]}/left").status_code, 200)

    def test_light_screen_copies_and_prefetch(self):
        """The page gets a lighter copy of each image (same pixel size, fewer bytes); ?full=1 gives the original,
        which is never changed; each pair lists the next ones so the page can load their images early."""
        import io
        import random
        con = A.connect(self.db)
        name = con.execute("SELECT left_file FROM pairs WHERE id = ?", (self.pairs[0],)).fetchone()[0]
        con.close()
        img_dir = os.path.join(self.tmp, "images")
        rnd = random.Random(1)                                   # a detailed photo-like image, saved at high quality
        noisy = Image.new("RGB", (640, 480))
        noisy.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(640 * 480)])
        noisy.save(os.path.join(img_dir, name), quality=97)
        before = open(os.path.join(img_dir, name), "rb").read()
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        light = c.get(f"/img/{self.pairs[0]}/left")
        full = c.get(f"/img/{self.pairs[0]}/left?full=1")
        self.assertEqual((light.status_code, full.status_code), (200, 200))
        self.assertEqual(full.data, before)                                                   # the original
        self.assertLess(len(light.data), 0.8 * len(full.data))                                # lighter
        self.assertEqual(Image.open(io.BytesIO(light.data)).size, (640, 480))                 # same pixels
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "web", name)))                  # made once, kept
        self.assertEqual(open(os.path.join(img_dir, name), "rb").read(), before)              # original untouched
        light.close(); full.close()
        self.assertEqual(c.get(f"/api/pairs/{self.pairs[0]}").get_json()["ahead"], self.pairs[1:3])
        self.assertEqual(c.get(f"/api/pairs/{self.pairs[2]}").get_json()["ahead"], [])
        # a broken image still falls back to the original file (so the error shows, nothing crashes)
        open(os.path.join(img_dir, name), "wb").write(b"not a jpeg")
        os.utime(os.path.join(img_dir, name), (time.time() + 5, time.time() + 5))             # newer than the copy
        r = c.get(f"/img/{self.pairs[0]}/left")
        self.assertEqual((r.status_code, r.data), (200, b"not a jpeg"))
        r.close()

    def demo_files(self):
        import io
        def img(size=(64, 48)):
            b = io.BytesIO(); Image.new("RGB", size, (90, 120, 60)).save(b, "JPEG"); b.seek(0)
            return b
        return dict(left=(img(), "a.jpg"), right=(img(), "b.jpg"), calibration=(io.BytesIO(b"{}"), "c.json"))

    def test_server_keeps_the_proxys_headers(self):
        """Behind a proxy, each visitor must keep their own address (limits are per address)."""
        import serve
        from unittest import mock
        for env, clear in (("1", False), ("0", True)):
            with mock.patch.dict(os.environ, LABELTOOL_BEHIND_PROXY=env), mock.patch.dict("sys.modules", waitress=mock.MagicMock()), \
                    mock.patch("sys.argv", ["serve.py"]), mock.patch.object(serve.A, "create_app"):
                serve.main()
                w = sys.modules["waitress"].serve
            self.assertEqual(w.call_args.kwargs["clear_untrusted_proxy_headers"], clear)

    def test_leaderboard(self):
        """Only pairs with real work count; names are hidden until shown; admins can leave someone out or switch it off."""
        import leaderboard as L
        a = self.assign_all(2)
        c1, c2 = self.client("ann1", "ann1-pass-1"), self.client("ann2", "ann2-pass-1")

        def finish(c, pid, ms):
            self.assertEqual(c.post(f"/api/pairs/{pid}/time", json=dict(active_ms=ms)).status_code, 200)
            self.assertEqual(c.post(f"/api/pairs/{pid}/status", json=dict(status="done")).status_code, 200)
        self.assertIsNone(c1.get("/api/leaderboard").get_json()["week"]["rank"])
        for p in self.pairs:
            finish(c1, p, 1000)                                    # clicked through: nothing counts
        finish(c2, self.pairs[0], 20000)
        r = c1.get("/api/leaderboard").get_json()
        self.assertEqual((r["me"]["quick"], r["me"]["total"], r["week"]["rank"], r["week"]["gap"]), (3, 0, None, 2))
        self.assertEqual([t["quick"] for t in c1.get("/api/tasks").get_json()], [True] * 3)
        self.assertEqual(r["week"]["rows"], [dict(rank=1, n=1, me=False, name=None)])
        self.assertNotIn("ann2", json.dumps(r)); self.assertNotIn("Annotator Two", json.dumps(r))
        self.assertEqual(r["team"], dict(done=1, pairs=3))
        self.assertEqual(c2.put("/api/leaderboard/name", json=dict(show=True)).status_code, 200)
        self.assertEqual(c2.put("/api/leaderboard/name", json=dict(show="yes")).status_code, 400)
        self.assertEqual(c1.get("/api/leaderboard").get_json()["week"]["rows"][0]["name"], "Annotator T.")
        c1.post(f"/api/pairs/{self.pairs[0]}/time", json=dict(active_ms=15000))         # looked again: now it counts
        r = c1.get("/api/leaderboard").get_json()
        self.assertEqual((r["me"]["quick"], r["week"]["rank"], r["week"]["tied"], r["me"]["streak"]), (2, 1, True, 1))
        # admin side
        self.assertEqual(c1.get("/api/admin/leaderboard").status_code, 403)
        self.assertEqual(c1.put(f"/api/admin/leaderboard/{self.ann2}", json=dict(hidden=True)).status_code, 403)
        self.assertEqual(a.get("/api/leaderboard").status_code, 403)
        self.assertEqual({x["user"]: x["quick"] for x in a.get("/api/admin/leaderboard").get_json()["rows"]}, dict(ann1=2, ann2=0))
        self.assertEqual(a.put(f"/api/admin/leaderboard/{self.ann2}", json=dict(hidden=True)).status_code, 200)
        self.assertEqual(c2.get("/api/leaderboard").get_json(), dict(on=False))
        self.assertEqual(c1.get("/api/leaderboard").get_json()["week"]["people"], 1)
        self.assertEqual(a.put("/api/admin/leaderboard", json=dict(on=False)).status_code, 200)
        self.assertEqual(c1.get("/api/leaderboard").get_json(), dict(on=False))
        # an old pair finished again does not count for this week
        con = A.connect(self.db)
        now = time.time()
        con.execute("INSERT INTO events (user_id, pair_id, kind, at, detail) VALUES (?, ?, 'status', ?, 'done')",
                    (self.ann1, self.pairs[0], now - 15 * 86400))
        p = next(x for x in L.standings(con, now) if x["id"] == self.ann1)
        con.close()
        self.assertEqual((p["week"], p["total"]), (0, 1))
        # Monday 28 Dec 2026 00:30 in Turkey is still Sunday in UTC
        self.assertEqual(L.week_start(L.day_of(1798407000)), L.day_of(1798407000))
        self.assertEqual(L.streak({10, 9, 8, 6}, 11), 3)
        self.assertEqual(L.streak({8}, 11), 0)

    def test_ai_suggestions(self):
        """Admins only at first (a setting opens it to everyone); the answer is kept per pair; graders see only their
        own pairs; accepted suggestions are saved as ordinary fruit with origin "ai" and counted under Timing."""
        import suggest as SG
        root = os.path.join(self.tmp, "demo", "pipeline")
        os.makedirs(root)
        for n in ("tomato_measure_auto.py", "stereo_measure.py", "best.pt"):
            open(os.path.join(root, n), "w").close()
        os.utime(os.path.join(root, "best.pt"), (time.time() - 100, time.time() - 100))
        fake = os.path.join(self.tmp, "fake"); os.makedirs(fake)      # stands in for suggest_run.py (no model needed)
        with open(os.path.join(fake, "suggest_run.py"), "w") as f:
            f.write("import sys, os, json\nl, r, out = sys.argv[2:5]\n"
                    "assert os.path.isfile(l) and os.path.isfile(r) and l != r\n"
                    "assert not any(k.startswith('LABELTOOL_SMTP') for k in os.environ)\n"
                    "e = dict(cx=100, cy=80, rx=20, ry=15, angle=0.3)\n"
                    "json.dump(dict(width=200, height=150, fruit=[dict(cls='semi-ripe', conf=0.9, left=e, right=e)]),"
                    " open(out + '/result.json', 'w'))\n")
        old, SG.HERE = SG.HERE, fake
        os.environ["LABELTOOL_SMTP_PASSWORD"] = "secret"
        try:
            a = self.client("admin", "admin-pass-1")
            a.post("/api/admin/assign", json=dict(user_ids=[self.ann1, self.admin]))
            g = self.client("ann1", "ann1-pass-1")
            pid = self.pairs[0]
            self.assertEqual(a.get("/api/admin/ai-suggest").get_json(), dict(mode="admin", ready=True))
            self.assertFalse(g.get(f"/api/pairs/{pid}").get_json()["ai_suggest"])        # graders: not yet
            self.assertEqual(g.post(f"/api/pairs/{pid}/suggest", json={}).status_code, 403)
            self.assertTrue(a.get(f"/api/pairs/{pid}").get_json()["ai_suggest"])
            self.assertEqual(a.get(f"/api/pairs/{pid}/suggest").get_json(), dict(state="none"))
            r = a.post(f"/api/pairs/{pid}/suggest", json={})
            self.assertEqual(r.status_code, 200, r.get_json())
            for _ in range(100):
                j = a.get(f"/api/pairs/{pid}/suggest").get_json()
                if j["state"] in ("done", "failed"):
                    break
                time.sleep(0.1)
            self.assertEqual(j["state"], "done", j)
            self.assertEqual(j["result"]["fruit"][0]["cls"], "semi-ripe")
            self.assertEqual(a.post(f"/api/pairs/{pid}/suggest", json={}).get_json()["state"], "done")   # kept
            self.assertTrue(os.path.isfile(os.path.join(self.tmp, "suggest", f"{pid}.json")))
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "suggest", "jobs", str(pid))))
            # a newer model: the kept answer no longer counts
            os.utime(os.path.join(root, "best.pt"), (time.time() + 100, time.time() + 100))
            self.assertEqual(a.get(f"/api/pairs/{pid}/suggest").get_json(), dict(state="none"))
            # the setting: admins only change it; "all" opens it to graders, still only on their own pairs
            self.assertEqual(g.put("/api/admin/ai-suggest", json=dict(mode="all")).status_code, 403)
            self.assertEqual(a.put("/api/admin/ai-suggest", json=dict(mode="everyone")).status_code, 400)
            self.assertEqual(a.put("/api/admin/ai-suggest", json=dict(mode="all")).get_json()["mode"], "all")
            self.assertTrue(g.get(f"/api/pairs/{pid}").get_json()["ai_suggest"])
            self.assertEqual(g.get(f"/api/pairs/{pid}/suggest").status_code, 200)
            self.assertEqual(self.client("ann2", "ann2-pass-1").get(f"/api/pairs/{pid}/suggest").status_code, 404)
            a.put("/api/admin/ai-suggest", json=dict(mode="off"))
            self.assertFalse(a.get(f"/api/pairs/{pid}").get_json()["ai_suggest"])
            self.assertEqual(a.post(f"/api/pairs/{pid}/suggest", json={}).status_code, 403)
            # an accepted suggestion is an ordinary fruit, remembered as coming from the AI
            m = dict(fruit_id="F01", ripeness="semi-ripe", left=E1, right=E1, origin="ai")
            self.assertEqual(g.put(f"/api/pairs/{pid}/marks", json=dict(marks=[m])).status_code, 200)
            self.assertEqual(g.get(f"/api/pairs/{pid}").get_json()["marks"][0]["origin"], "ai")
            g.post(f"/api/pairs/{pid}/open", json={})
            t = a.get("/api/admin/timing").get_json()
            self.assertEqual([(s["user"], s["fruit"], s["from_ai"]) for s in t["summary"]], [("ann1", 1, 1)])
        finally:
            SG.HERE = old
            os.environ.pop("LABELTOOL_SMTP_PASSWORD", None)

    def test_ai_join_left_and_right(self):
        """The same tomato sits to the left in the right image (by its disparity) and at about the same height."""
        import suggest_run as R
        def f(cx, cy, r, cls="unripe"):
            return dict(e=dict(cx=cx, cy=cy, rx=r, ry=r, angle=0), cls=cls)
        left = [f(900, 300, 40), f(1500, 320, 45), f(1200, 900, 30), f(2000, 1500, 50), f(100, 500, 40)]
        # disparities 450, 470, 800 (a nearer plant), 460; the last left fruit is outside the right camera's view
        right = [f(1030, 310, 44), f(450, 305, 41), f(400, 895, 31), f(1540, 1510, 52), f(2400, 100, 30)]
        pairs = sorted(R.join(left, right, 2592))
        self.assertEqual(pairs, [(0, 1), (1, 0), (2, 2), (3, 3)])
        self.assertEqual(R.join([], right, 2592), [])

    def test_demo_is_off_without_the_pipeline(self):
        c = self.client("ann1", "ann1-pass-1")
        self.assertFalse(c.get("/api/me").get_json()["demo"])
        self.assertEqual(c.post("/api/demo/run", data=dict(example="x"), headers={"X-Demo": "1"}).status_code, 503)

    def test_demo_run(self):
        """Uploads are checked, a run belongs to one person, and the uploaded files are gone afterwards."""
        import demo as D
        root = os.path.join(self.tmp, "demo")
        os.makedirs(os.path.join(root, "pipeline"))
        for n in ("tomato_measure_auto.py", "stereo_measure.py", "best.pt"):
            open(os.path.join(root, "pipeline", n), "w").close()
        fake = os.path.join(self.tmp, "fake"); os.makedirs(fake)     # stands in for demo_run.py (no model needed)
        with open(os.path.join(fake, "demo_run.py"), "w") as f:
            f.write("import sys, os, json\nj = sys.argv[2]\n"
                    "assert os.path.exists(j + '/left.jpg') and os.path.exists(j + '/calibration.json')\n"
                    "assert not any(k.startswith('LABELTOOL_SMTP') for k in os.environ)\n"
                    "json.dump({'found': 3}, open(j + '/result.json', 'w'))\n"
                    "[open(j + '/' + s + '_rect.jpg', 'w').write('x') for s in ('left', 'right')]\n")
        old, D.HERE = D.HERE, fake
        os.environ["LABELTOOL_SMTP_PASSWORD"] = "secret"
        try:
            h = {"X-Demo": "1"}
            c = self.client("ann1", "ann1-pass-1")
            self.assertTrue(c.get("/api/me").get_json()["demo"])
            self.assertEqual(c.post("/api/demo/run", data=self.demo_files()).status_code, 415)        # from another site
            for k, bad in (("left", None), ("right", (open(__file__, "rb"), "x.jpg")), ("calibration", (open(__file__, "rb"), "x.exe"))):
                f = self.demo_files(); f.pop(k)
                if bad:
                    f[k] = bad
                self.assertEqual(c.post("/api/demo/run", data=f, headers=h).status_code, 400, k)
            self.assertEqual(c.post("/api/demo/run", data=dict(example="../x"), headers=h).status_code, 404)
            r = c.post("/api/demo/run", data=self.demo_files(), headers=h)
            self.assertEqual(r.status_code, 200, r.get_json())
            job = r.get_json()["job"]
            for _ in range(100):
                j = c.get(f"/api/demo/jobs/{job}").get_json()
                if j["state"] in ("done", "failed"):
                    break
                time.sleep(0.1)
            self.assertEqual((j["state"], j.get("result")), ("done", {"found": 3}))
            self.assertEqual(sorted(os.listdir(os.path.join(root, "jobs", job))), ["left_rect.jpg", "result.json", "right_rect.jpg"])
            other = self.client("ann2", "ann2-pass-1")
            self.assertEqual(other.get(f"/api/demo/jobs/{job}").status_code, 404)
            self.assertEqual(other.get(f"/api/demo/jobs/{job}/left.jpg").status_code, 404)
            self.assertEqual(c.get("/api/demo/examples/..%2fpipeline/best.pt").status_code, 404)
            # no account needed: a visitor sees their own run, another visitor does not
            v = self.app.test_client()
            self.assertEqual((v.get("/demo").status_code, v.get("/api/demo").status_code), (200, 200))
            r = v.post("/api/demo/run", data=self.demo_files(), headers=h)
            self.assertEqual(r.status_code, 200, r.get_json())
            job = r.get_json()["job"]
            self.assertEqual(v.get(f"/api/demo/jobs/{job}").status_code, 200)
            self.assertEqual(self.app.test_client().get(f"/api/demo/jobs/{job}").status_code, 404)
            self.assertEqual(c.get(f"/api/demo/jobs/{job}").status_code, 404)
            self.assertEqual(v.get("/api/me").status_code, 401)         # the rest of the tool stays closed
            while v.get(f"/api/demo/jobs/{job}").get_json()["state"] not in ("done", "failed"):
                time.sleep(0.1)
            self.assertEqual(v.get("/api/demo/pictures/../pipeline/best.pt").status_code, 404)
            self.assertEqual(v.get("/api/demo/pictures/best.pt").status_code, 404)
            page = v.get("/demo").get_data(as_text=True)                # link previews: full addresses
            self.assertIn('content="http://localhost/api/demo/examples/t12/thumb.jpg"', page)
            self.assertNotIn("%ORIGIN%", page)
            # large bodies stay refused everywhere else
            self.assertEqual(c.post("/api/account/password", data=b"x" * (2 * 1024 * 1024),
                                    content_type="application/json").status_code in (400, 413, 415), True)
        finally:
            D.HERE = old
            del os.environ["LABELTOOL_SMTP_PASSWORD"]

    def test_save_and_reload(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        marks = [dict(fruit_id="F01", ripeness="unripe", hidden=False, left=E1, right=E2),
                 dict(fruit_id="F02", ripeness="fully-ripe", hidden=True, left=E2, right=None)]
        r = c.put(f"/api/pairs/{self.pairs[0]}/marks", json=dict(marks=marks))
        self.assertEqual(r.get_json()["saved"], 2)
        got = c.get(f"/api/pairs/{self.pairs[0]}").get_json()
        self.assertEqual([m["fruit_id"] for m in got["marks"]], ["F01", "F02"])
        self.assertEqual(got["marks"][0]["left"], {k: float(v) for k, v in E1.items()})
        self.assertIsNone(got["marks"][1]["right"])
        # the other annotator sees nothing of it
        other = self.client("ann2", "ann2-pass-1").get(f"/api/pairs/{self.pairs[0]}").get_json()
        self.assertEqual(other["marks"], [])

    def test_bad_marks_rejected(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        bad = [
            [dict(fruit_id="F01", ripeness="green", left=E1)],
            [dict(fruit_id="", ripeness="unripe", left=E1)],
            [dict(fruit_id="F01", ripeness="unripe", left=E1), dict(fruit_id="F01", ripeness="unripe", left=E2)],
            [dict(fruit_id="F01", ripeness="unripe", left=dict(cx=1, cy=1, rx=-5, ry=2, angle=0))],
            [dict(fruit_id="F01", ripeness="unripe", left=dict(cx="x", cy=1, rx=5, ry=2, angle=0))],
            "not a list",
        ]
        for b in bad:
            self.assertEqual(c.put(f"/api/pairs/{self.pairs[0]}/marks", json=dict(marks=b)).status_code, 400, b)

    def test_previous_day_and_known_ids(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        c.put(f"/api/pairs/{self.pairs[0]}/marks",
              json=dict(marks=[dict(fruit_id="F07", ripeness="semi-ripe", left=E1, right=E2)]))
        third = c.get(f"/api/pairs/{self.pairs[2]}").get_json()   # second pair is empty, so first is "previous"
        self.assertEqual(third["previous"]["id"], self.pairs[0])
        self.assertEqual(third["known_ids"], ["F07"])
        self.assertEqual(third["prev_id"], self.pairs[1])
        self.assertIsNone(third["next_id"])

    def test_status(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        self.assertEqual(c.post(f"/api/pairs/{self.pairs[0]}/status", json=dict(status="done")).status_code, 200)
        self.assertEqual(c.post(f"/api/pairs/{self.pairs[0]}/status", json=dict(status="maybe")).status_code, 400)
        self.assertEqual(c.get("/api/tasks").get_json()[0]["status"], "done")

    def test_coco_export(self):
        a = self.assign_all()
        self.client("ann1", "ann1-pass-1").put(f"/api/pairs/{self.pairs[0]}/marks", json=dict(
            marks=[dict(fruit_id="F01", ripeness="unripe", left=E1, right=E2),
                   dict(fruit_id="F02", ripeness="fully-ripe", left=E2)]))
        self.client("ann2", "ann2-pass-1").put(f"/api/pairs/{self.pairs[0]}/marks", json=dict(
            marks=[dict(fruit_id="A1", ripeness="semi-ripe", left=E1)]))
        coco = a.get("/api/admin/export").get_json()
        self.assertEqual(len(coco["images"]), 6)
        self.assertEqual(len(coco["annotations"]), 4)
        self.assertEqual([c["name"] for c in coco["categories"]], A.RIPENESS + A.LEAF_HEALTH_DEFAULT)
        self.assertEqual({c["supercategory"] for c in coco["categories"][3:]}, {"leaf"})
        f01 = [x for x in coco["annotations"] if x["attributes"]["fruit_id"] == "F01"]
        self.assertEqual(len(f01), 2)
        self.assertEqual(f01[0]["attributes"]["stereo_partner"], f01[1]["id"])
        self.assertAlmostEqual(f01[0]["area"], 3.14159 * 20 * 15, places=0)
        bx, by, bw, bh = f01[0]["bbox"]
        self.assertTrue(80 - 20 <= bx < 100 and 60 - 20 <= by < 80 and bw > 30 and bh > 25)
        one = a.get("/api/admin/export?user=ann2").get_json()
        self.assertEqual(len(one["annotations"]), 1)
        self.assertEqual(one["annotations"][0]["attributes"]["annotator"], "ann2")
        json.dumps(coco)

    def test_colour_saved_per_pair(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        url = f"/api/pairs/{self.pairs[0]}/colour"
        self.assertIsNone(c.get(f"/api/pairs/{self.pairs[0]}").get_json()["colour"])        # never adjusted
        setting = dict(mode="pick", bright=40, points=dict(left=[10, 20], right=None))
        self.assertEqual(c.put(url, json=setting).status_code, 200)
        self.assertEqual(c.get(f"/api/pairs/{self.pairs[0]}").get_json()["colour"],
                         dict(mode="pick", bright=40, points=dict(left=[10.0, 20.0], right=None)))
        self.assertIsNone(c.get(f"/api/pairs/{self.pairs[1]}").get_json()["colour"])        # other pairs untouched
        self.assertIsNone(self.client("ann2", "ann2-pass-1").get(f"/api/pairs/{self.pairs[0]}").get_json()["colour"])
        for bad in (dict(mode="sepia"), dict(bright=500), dict(points=dict(left=[999, 5]))):
            self.assertEqual(c.put(url, json=bad).status_code, 400, bad)
        c.put(url, json=dict(mode="none", bright=0))                                           # back to original
        self.assertIsNone(c.get(f"/api/pairs/{self.pairs[0]}").get_json()["colour"])

    def test_copy_colour_from_previous_pair(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        p0, p1, p2 = self.pairs
        self.assertIsNone(c.get(f"/api/pairs/{p1}").get_json()["prev_colour"])                 # nothing adjusted yet
        c.put(f"/api/pairs/{p0}/colour", json=dict(mode="auto", bright=25))
        pc = c.get(f"/api/pairs/{p1}").get_json()["prev_colour"]
        self.assertEqual((pc["id"], pc["colour"]["mode"], pc["colour"]["bright"], pc["just_before"]), (p0, "auto", 25, True))
        pc = c.get(f"/api/pairs/{p2}").get_json()["prev_colour"]                               # p1 untouched: skips back
        self.assertEqual((pc["id"], pc["just_before"]), (p0, False))
        c.put(f"/api/pairs/{p1}/colour", json=dict(mode="none", bright=-30))                   # nearer one wins
        self.assertEqual(c.get(f"/api/pairs/{p2}").get_json()["prev_colour"]["colour"]["bright"], -30)
        self.assertIsNone(c.get(f"/api/pairs/{p0}").get_json()["prev_colour"])                 # first pair: none
        self.assertIsNone(self.client("ann2", "ann2-pass-1").get(f"/api/pairs/{p1}").get_json()["prev_colour"])  # own only

    def test_copy_colour_from_last_edited(self):
        self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        p0, p1, p2 = self.pairs
        self.assertIsNone(c.get(f"/api/pairs/{p0}").get_json()["last_colour"])
        c.put(f"/api/pairs/{p2}/colour", json=dict(mode="auto", bright=10))          # the latest pair first...
        time.sleep(0.01)
        c.put(f"/api/pairs/{p0}/colour", json=dict(mode="none", bright=40))          # ...then the earliest one
        lc = c.get(f"/api/pairs/{p1}").get_json()["last_colour"]
        self.assertEqual((lc["id"], lc["colour"]["bright"]), (p0, 40))               # by when it was set, not the date
        self.assertEqual(c.get(f"/api/pairs/{p0}").get_json()["last_colour"]["id"], p2)   # never the pair itself
        time.sleep(0.01)
        c.put(f"/api/pairs/{p0}/colour", json=dict(mode="none", bright=0))           # reset: does not count
        self.assertEqual(c.get(f"/api/pairs/{p1}").get_json()["last_colour"]["id"], p2)
        self.assertIsNone(self.client("ann2", "ann2-pass-1").get(f"/api/pairs/{p1}").get_json()["last_colour"])

    def test_occlusion_levels(self):
        a = self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        url = f"/api/pairs/{self.pairs[0]}/marks"
        marks = [dict(fruit_id="F01", ripeness="unripe", occlusion=0, left=E1),
                 dict(fruit_id="F02", ripeness="unripe", occlusion=2, left=E2),
                 dict(fruit_id="F03", ripeness="unripe", hidden=True, left=E1)]     # old client: tick only
        self.assertEqual(c.put(url, json=dict(marks=marks)).status_code, 200)
        got = {m["fruit_id"]: m for m in c.get(f"/api/pairs/{self.pairs[0]}").get_json()["marks"]}
        self.assertEqual([got[f]["occlusion"] for f in ("F01", "F02", "F03")], [0, 2, 1])
        self.assertEqual([got[f]["hidden"] for f in ("F01", "F02", "F03")], [False, True, True])
        self.assertEqual(c.put(url, json=dict(marks=[dict(fruit_id="F09", ripeness="unripe", occlusion=3,
                                                          left=E1)])).status_code, 400)
        occ = {x["attributes"]["fruit_id"]: x["attributes"]["occlusion"] for x in a.get("/api/admin/export").get_json()["annotations"]}
        self.assertEqual(occ, {"F01": "none", "F02": "more_than_half", "F03": "less_than_half"})

    def test_unchecked_copy(self):
        a = self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        pid = self.pairs[0]
        url = f"/api/pairs/{pid}/marks"
        B = dict(cx=100, cy=80, w=40, h=20, angle=0.1)
        # drawn left, copied to the right and not checked yet; a flag for a missing side is dropped
        marks = [dict(fruit_id="F01", ripeness="unripe", left=E1, right=E1, unchecked="right"),
                 dict(fruit_id="F02", ripeness="unripe", left=E2, unchecked="right")]
        leaves = [dict(leaf_id="L01", health=A.LEAF_HEALTH_DEFAULT[0], left=B, right=B, unchecked="left")]
        self.assertEqual(c.put(url, json=dict(marks=marks, leaves=leaves)).status_code, 200)
        got = c.get(f"/api/pairs/{pid}").get_json()
        self.assertEqual({m["fruit_id"]: m["unchecked"] for m in got["marks"]}, {"F01": "right", "F02": None})
        self.assertEqual(got["leaves"][0]["unchecked"], "left")
        flags = {(x["attributes"].get("fruit_id") or x["attributes"].get("leaf_id"), x["attributes"]["side"]):
                 x["attributes"]["unchecked_copy"] for x in a.get("/api/admin/export").get_json()["annotations"]}
        self.assertEqual(flags, {("F01", "left"): False, ("F01", "right"): True, ("F02", "left"): False,
                                 ("L01", "left"): True, ("L01", "right"): False})
        # "It fits" alone (same shapes) is a change and is logged
        marks[0]["unchecked"] = None
        r = c.put(url, json=dict(marks=marks, leaves=leaves)).get_json()
        self.assertEqual(r["changes"], 1)
        self.assertIsNone(c.get(f"/api/pairs/{pid}").get_json()["marks"][0]["unchecked"])
        rows = a.get("/api/admin/log").get_json()["rows"]
        self.assertTrue(any("right copy checked" in json.dumps(r) for r in rows))

    def test_skip_unusable(self):
        a = self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        url = f"/api/pairs/{self.pairs[0]}/status"
        self.assertEqual(c.post(url, json=dict(status="skipped")).status_code, 400)                  # no reason
        self.assertEqual(c.post(url, json=dict(status="skipped", reason="other")).status_code, 400)  # other needs a note
        self.assertEqual(c.post(url, json=dict(status="skipped", reason="washed_out")).status_code, 200)
        t = c.get("/api/tasks").get_json()[0]
        self.assertEqual((t["status"], t["reason"]), ("skipped", "washed out"))
        # a skipped pair is not used as "previous day"
        c.put(f"/api/pairs/{self.pairs[0]}/marks", json=dict(marks=[dict(fruit_id="F01", ripeness="unripe", left=E1)]))
        self.assertIsNone(c.get(f"/api/pairs/{self.pairs[1]}").get_json()["previous"])
        coco = a.get("/api/admin/export").get_json()
        first = [im for im in coco["images"] if im["pair_key"].startswith("2026-01-20")]
        self.assertEqual(first[0]["skipped_by"], [dict(annotator="ann1", reason="washed_out", note=None)])
        prog = a.get("/api/admin/progress").get_json()[0]
        self.assertEqual(prog["annotators"][0]["reason"], "washed out")
        # undo
        self.assertEqual(c.post(url, json=dict(status="todo")).status_code, 200)
        self.assertIsNone(c.get("/api/tasks").get_json()[0]["reason"])
        # admin removes the pair for everyone, then puts it back
        self.assertEqual(c.post(f"/api/admin/pairs/{self.pairs[0]}/exclude", json={}).status_code, 403)
        a.post(f"/api/admin/pairs/{self.pairs[0]}/exclude", json=dict(excluded=True))
        self.assertEqual(len(c.get("/api/tasks").get_json()), 2)
        self.assertEqual(c.get(f"/api/pairs/{self.pairs[0]}").status_code, 404)
        a.post(f"/api/admin/pairs/{self.pairs[0]}/exclude", json=dict(excluded=False))
        self.assertEqual(len(c.get("/api/tasks").get_json()), 3)

    def test_old_database_gets_new_columns(self):
        import sqlite3
        path = os.path.join(self.tmp, "old.db")
        con = sqlite3.connect(path)
        con.executescript("CREATE TABLE marks (id INTEGER PRIMARY KEY, user_id INTEGER, pair_id INTEGER, fruit_id TEXT,"
                          " ripeness TEXT, hidden INTEGER, left_json TEXT, right_json TEXT, updated REAL);"
                          "INSERT INTO marks (user_id, pair_id, fruit_id, ripeness, hidden) VALUES (1, 1, 'F01', 'unripe', 1);"
                          "CREATE TABLE assignments (user_id INTEGER, pair_id INTEGER, status TEXT, updated REAL);"
                          "CREATE TABLE pairs (id INTEGER PRIMARY KEY, key TEXT, taken_at TEXT, period TEXT, left_file TEXT,"
                          " right_file TEXT, width INTEGER, height INTEGER, rectified INTEGER, source_left TEXT,"
                          " source_right TEXT);")
        con.close()
        con = A.connect(path)
        self.assertIn("reason", {r["name"] for r in con.execute("PRAGMA table_info(assignments)")})
        self.assertIn("excluded", {r["name"] for r in con.execute("PRAGMA table_info(pairs)")})
        self.assertEqual(con.execute("SELECT occlusion FROM marks").fetchone()[0], 1)   # old tick -> < half
        con.close()

    REQ = dict(name="Ayse Volunteer", email="ayse@example.org", institution="GTU", country="Turkey",
               background="student", experience="none", consent_data=True)

    def test_request_waits_then_approve(self):
        anon = self.app.test_client()
        self.assertEqual(anon.post("/api/signup", json=self.REQ).status_code, 403)          # requests closed by default
        a = self.client("admin", "admin-pass-1")
        a.post("/api/admin/signup", json=dict(open=True))
        for bad in (dict(self.REQ, email="not-an-email"), dict(self.REQ, consent_data=False),
                    dict(self.REQ, background="wizard"), dict(self.REQ, country="")):
            self.assertEqual(anon.post("/api/signup", json=bad).status_code, 400, bad)
        r = anon.post("/api/signup", json=self.REQ)
        self.assertEqual(r.get_json()["status"], "pending")
        self.assertNotIn("key", r.get_json())
        self.assertEqual(anon.get("/api/me").status_code, 401)                               # not signed in
        self.assertEqual(anon.post("/api/signup", json=self.REQ).status_code, 400)          # same email again
        users = a.get("/api/admin/users").get_json()
        req = next(u for u in users if u["email"] == "ayse@example.org")
        self.assertEqual((req["status"], req["institution"], req["experience"]), ("pending", "GTU", "none"))
        self.assertTrue(req["username"].startswith("a"))                                   # neutral id, not the email
        key = a.post(f"/api/admin/users/{req['id']}/approve", json=dict(role="grader")).get_json()["key"]
        c = self.app.test_client()
        self.assertEqual(c.post("/api/login", json=dict(key="tl-wrong")).status_code, 401)
        me = c.post("/api/login", json=dict(key=key)).get_json()
        self.assertEqual(me["role"], "grader")
        self.assertEqual(c.get("/api/me").get_json()["username"], req["username"])

    def mail_env(self):
        import mailer
        env = dict(LABELTOOL_SMTP_HOST="test", LABELTOOL_ADMIN_EMAIL="boss@example.org",
                   LABELTOOL_PUBLIC_URL="https://labels.example.org")
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        mailer.outbox.clear()

        def restore():
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.addCleanup(restore)
        return mailer.outbox

    def test_email_link_approves_a_request(self):
        outbox = self.mail_env()
        a = self.client("admin", "admin-pass-1")
        a.post("/api/admin/signup", json=dict(open=True))
        anon = self.app.test_client()
        anon.post("/api/signup", json=dict(self.REQ, password="tomato-garden-9"))
        self.assertEqual(len(outbox), 1)
        m = outbox[0]
        self.assertEqual((m["To"], m["Reply-To"]), ("boss@example.org", "ayse@example.org"))
        body = m.get_content()
        self.assertIn("Ayse Volunteer", body)
        self.assertIn("GTU", body)
        link = next(w for w in body.split() if "/decide/" in w)
        self.assertTrue(link.startswith("https://labels.example.org/decide/"))
        token = link.rsplit("/", 1)[1]
        self.assertEqual(anon.get("/decide/" + token).status_code, 200)                    # the page, no login needed
        info = anon.get("/api/decide/" + token).get_json()
        self.assertEqual((info["name"], info["status"]), ("Ayse Volunteer", "pending"))
        # a changed or made-up link does nothing; a link cannot make an admin; a GET never decides
        uid, exp, sig = token.split("-")
        for bad in (f"{int(uid) + 1}-{exp}-{sig}", f"{uid}-{int(exp) + 1}-{sig}", f"{uid}-{exp}-{'0' * 40}", "x"):
            self.assertEqual(anon.post("/api/decide/" + bad, json=dict(action="approve")).status_code, 404, bad)
        self.assertEqual(anon.post("/api/decide/" + token, json=dict(action="approve", role="admin")).status_code, 400)
        self.assertEqual(anon.post("/api/decide/" + token, data="action=approve").status_code, 415)  # no plain forms
        self.assertEqual(anon.get("/api/decide/" + token).get_json()["status"], "pending")
        r = anon.post("/api/decide/" + token, json=dict(action="approve", role="grader"))
        self.assertEqual(r.get_json(), dict(ok=True, status="active", role="grader", emailed=True))
        self.assertNotIn("key", r.get_json())                                               # no key on this page
        self.assertEqual(anon.post("/api/decide/" + token, json=dict(action="reject")).status_code, 409)  # only once
        self.assertEqual(len(outbox), 2)
        self.assertEqual(outbox[1]["To"], "ayse@example.org")
        self.assertIn("approved", outbox[1].get_content())
        self.assertIn("onaylandı", outbox[1].get_content())                                 # Turkish too
        self.assertIn("https://labels.example.org/login", outbox[1].get_content())
        c = self.app.test_client()                                                          # signs in with own password
        self.assertEqual(c.post("/api/login", json=dict(username="ayse@example.org", password="tomato-garden-9")).status_code, 200)

    def test_forgotten_password_by_email(self):
        outbox = self.mail_env()
        con = A.connect(self.app.config["DB_PATH"])
        con.execute("UPDATE users SET email = 'g1@example.org' WHERE username = 'ann1'")
        con.commit()
        old = self.client("ann1", "ann1-pass-1")
        anon = self.app.test_client()
        ask = lambda e: anon.post("/api/reset/request", json=dict(email=e))
        self.assertEqual(anon.get("/reset").status_code, 200)
        self.assertEqual(ask("nope").status_code, 400)
        r = ask("stranger@example.org")
        self.assertEqual((r.status_code, r.get_json(), len(outbox)), (200, dict(ok=True), 0))   # same answer, no mail
        r = ask(" G1@Example.org ")
        self.assertEqual((r.status_code, r.get_json(), len(outbox)), (200, dict(ok=True), 1))
        self.assertEqual(outbox[0]["To"], "g1@example.org")
        link = next(w for w in outbox[0].get_content().split() if "/reset#" in w)
        self.assertTrue(link.startswith("https://labels.example.org/reset#"))
        token = link.split("#")[1]
        uid, exp, sig = token.split("-")
        setpw = lambda t, p: anon.post("/api/reset/set", json=dict(token=t, password=p))
        for bad in (f"{int(uid) + 1}-{exp}-{sig}", f"{uid}-{int(exp) + 9}-{sig}", f"{uid}-{exp}-{'0' * 64}",
                    f"{uid}-{exp}-\u00e9", "x", "", None, "\u00b2-1-a"):
            self.assertEqual(setpw(bad, "new-garden-22").status_code, 404, bad)
        self.assertEqual(anon.post("/api/reset/check", json=dict(token=token)).get_json(), dict(email="g1@example.org"))
        self.assertEqual(setpw(token, "short").status_code, 400)
        self.assertEqual(setpw(token, "g1@example.org").status_code, 400)
        real = time.time
        try:                                                                        # an hour later: expired
            time.time = lambda: real() + 3700
            self.assertEqual(setpw(token, "new-garden-22").status_code, 404)
        finally:
            time.time = real
        self.assertEqual(old.get("/api/me").status_code, 200)                       # nothing changed so far
        self.assertEqual(setpw(token, "new-garden-22").status_code, 200)
        self.assertIn("changed", outbox[-1].get_content())
        self.assertEqual(old.get("/api/me").status_code, 401)                       # signed out everywhere
        self.assertEqual(setpw(token, "other-garden-33").status_code, 404)          # works once
        login = lambda p: anon.post("/api/login", json=dict(username="g1@example.org", password=p)).status_code
        self.assertEqual((login("ann1-pass-1"), login("new-garden-22")), (401, 200))
        # a switched-off account gets no email and its open link is dead; three requests an hour per address
        ask("g1@example.org")
        token = outbox[-1].get_content().split("/reset#")[1].split()[0]
        con.execute("UPDATE users SET status = 'disabled' WHERE username = 'ann1'")
        con.commit()
        n = len(outbox)
        self.assertEqual(setpw(token, "other-garden-33").status_code, 404)
        self.assertEqual((ask("g1@example.org").status_code, len(outbox)), (200, n))
        self.assertEqual(ask("g1@example.org").status_code, 429)
        con.close()

    def test_forgotten_password_needs_email_set_up(self):
        r = self.app.test_client().post("/api/reset/request", json=dict(email="g1@example.org"))
        self.assertEqual(r.status_code, 503)

    def test_email_link_rejects_and_expires(self):
        outbox = self.mail_env()
        a = self.client("admin", "admin-pass-1")
        a.post("/api/admin/signup", json=dict(open=True))
        anon = self.app.test_client()
        anon.post("/api/signup", json=dict(self.REQ, password="tomato-garden-9"))
        token = next(w for w in outbox[0].get_content().split() if "/decide/" in w).rsplit("/", 1)[1]
        real_time = time.time
        try:                                                                                # 15 days later: expired
            time.time = lambda: real_time() + 15 * 86400
            self.assertEqual(anon.post("/api/decide/" + token, json=dict(action="reject")).status_code, 404)
        finally:
            time.time = real_time
        self.assertEqual(anon.post("/api/decide/" + token, json=dict(action="reject")).get_json()["status"], "rejected")
        self.assertIn("not approved", outbox[-1].get_content())
        self.assertEqual(outbox[-1]["Reply-To"], "boss@example.org")

    def test_no_mail_without_settings(self):
        import mailer
        for k in ("LABELTOOL_SMTP_HOST", "LABELTOOL_SMTP_USER", "LABELTOOL_SMTP_PASSWORD"):
            self.assertIsNone(os.environ.get(k), k)
        self.assertFalse(mailer.configured())
        a = self.client("admin", "admin-pass-1")
        a.post("/api/admin/signup", json=dict(open=True))
        self.assertEqual(self.app.test_client().post("/api/signup", json=self.REQ).get_json()["status"], "pending")

    def test_invite_code_approves_at_once(self):
        a = self.client("admin", "admin-pass-1")
        self.assertEqual(a.post("/api/admin/signup", json=dict(open=True, code="abc")).status_code, 400)
        a.post("/api/admin/signup", json=dict(open=True, code="gtu-nust-26"))
        anon = self.app.test_client()
        wrong = anon.post("/api/signup", json=dict(self.REQ, email="x@example.org", code="nope")).get_json()
        self.assertEqual((wrong["status"], wrong["code_ok"]), ("pending", False))             # wrong code: waits
        r = anon.post("/api/signup", json=dict(self.REQ, code="gtu-nust-26", role="admin")).get_json()
        self.assertEqual((r["status"], r["role"]), ("active", "grader"))                     # never admin by request
        self.assertTrue(r["key"].startswith("tl-"))
        self.assertEqual(anon.get("/api/me").get_json()["role"], "grader")                   # signed in straight away
        self.assertEqual(self.app.test_client().post("/api/login", json=dict(key=r["key"])).status_code, 200)

    def test_passwords_for_members(self):
        a = self.client("admin", "admin-pass-1")
        a.post("/api/admin/signup", json=dict(open=True))
        anon = self.app.test_client()
        self.assertEqual(anon.post("/api/signup", json=dict(self.REQ, password="short")).status_code, 400)
        self.assertEqual(anon.post("/api/signup", json=dict(self.REQ, password="ayse@example.org")).status_code, 400)
        anon.post("/api/signup", json=dict(self.REQ, password="tomato-garden-9"))
        uid = next(u["id"] for u in a.get("/api/admin/users").get_json() if u["email"] == "ayse@example.org")
        login = lambda who, pw: self.app.test_client().post("/api/login", json=dict(username=who, password=pw))
        self.assertEqual(login("ayse@example.org", "tomato-garden-9").status_code, 403)      # still waiting
        key = a.post(f"/api/admin/users/{uid}/approve", json=dict(role="grader")).get_json()["key"]
        r = login("Ayse@Example.org", "tomato-garden-9")                                    # email, any case
        self.assertEqual((r.status_code, r.get_json()["has_password"]), (200, True))
        self.assertEqual(login("ayse@example.org", "wrong-password").get_json()["error"], "wrong email or password")
        # signed in with the password: changing it needs the current one
        c = self.app.test_client()
        c.post("/api/login", json=dict(username="ayse@example.org", password="tomato-garden-9"))
        me = c.get("/api/me").get_json()
        self.assertEqual((me["has_password"], me["signed_in_with"], me["email"]), (True, "password", "ayse@example.org"))
        self.assertEqual(c.post("/api/account/password", json=dict(password="new-pass-123")).status_code, 400)
        self.assertEqual(c.post("/api/account/password", json=dict(password="new-pass-123", current_password="tomato-garden-9")).status_code, 200)
        self.assertEqual(login("ayse@example.org", "new-pass-123").status_code, 200)
        # forgotten password: the admin makes a new key; signed in with it, a new password needs no old one
        key2 = a.post(f"/api/admin/users/{uid}/key", json={}).get_json()["key"]
        self.assertEqual(self.app.test_client().post("/api/login", json=dict(key=key)).status_code, 401)  # old key gone
        k = self.app.test_client()
        self.assertEqual(k.post("/api/login", json=dict(key=key2)).get_json()["has_password"], True)
        self.assertEqual(k.post("/api/account/password", json=dict(password="third-pass-456")).status_code, 200)
        self.assertEqual(login("ayse@example.org", "third-pass-456").status_code, 200)
        # someone added by the admin has only a key until they choose a password
        r = a.post("/api/admin/users", json=dict(name="Key Only", email="k@example.org")).get_json()
        k2 = self.app.test_client()
        self.assertEqual(k2.post("/api/login", json=dict(key=r["key"])).get_json()["has_password"], False)
        self.assertEqual(k2.post("/api/account/password", json=dict(password="chosen-pass-1")).status_code, 200)
        self.assertEqual(login("k@example.org", "chosen-pass-1").status_code, 200)
        kinds = [e["kind"] for e in a.get("/api/admin/log").get_json()["rows"]]
        self.assertIn("password_set", kinds); self.assertIn("password_changed", kinds)

    def test_reject_disable_and_new_key(self):
        a = self.client("admin", "admin-pass-1")
        a.post("/api/admin/signup", json=dict(open=True))
        anon = self.app.test_client()
        anon.post("/api/signup", json=self.REQ)
        uid = next(u["id"] for u in a.get("/api/admin/users").get_json() if u["email"] == "ayse@example.org")
        a.post(f"/api/admin/users/{uid}/reject", json={})
        self.assertEqual(a.post(f"/api/admin/users/{uid}/approve", json={}).status_code, 400)  # no longer pending
        # admin adds someone directly
        r = a.post("/api/admin/users", json=dict(name="Sup Ervisor", email="sup@example.org", role="supervisor")).get_json()
        sup = self.app.test_client()
        sup.post("/api/login", json=dict(key=r["key"]))
        self.assertEqual(sup.get("/api/me").get_json()["role"], "supervisor")
        # a new key ends the old one and its sessions
        new = a.post(f"/api/admin/users/{r['id']}/key", json={}).get_json()["key"]
        self.assertEqual(sup.get("/api/me").status_code, 401)
        self.assertEqual(self.app.test_client().post("/api/login", json=dict(key=r["key"])).status_code, 401)
        self.assertEqual(self.app.test_client().post("/api/login", json=dict(key=new)).status_code, 200)
        # switching off
        a.post(f"/api/admin/users/{r['id']}/status", json=dict(status="disabled"))
        res = self.app.test_client().post("/api/login", json=dict(key=new))
        self.assertEqual(res.status_code, 403)
        self.assertIn("switched off", res.get_json()["error"])
        self.assertEqual(a.post(f"/api/admin/users/{self.admin}/status", json=dict(status="disabled")).status_code, 400)
        self.assertEqual(a.post(f"/api/admin/users/{self.admin}/role", json=dict(role="grader")).status_code, 400)

    def test_supervisor_reads_but_does_not_manage(self):
        a = self.assign_all()
        key = a.post("/api/admin/users", json=dict(name="S", email="s@example.org", role="supervisor")).get_json()["key"]
        sup = self.app.test_client()
        sup.post("/api/login", json=dict(key=key))
        self.assertEqual(sup.get("/api/admin/progress").status_code, 200)
        self.assertEqual(sup.get("/api/admin/export").status_code, 200)
        self.assertEqual(sup.get(f"/img/{self.pairs[0]}/left").status_code, 200)
        for path in ("/api/admin/users", "/api/admin/signup"):
            self.assertEqual(sup.get(path).status_code, 403, path)
        self.assertEqual(sup.post("/api/admin/assign", json={}).status_code, 403)
        self.assertEqual(sup.post("/api/admin/users", json=dict(name="X", email="x@example.org")).status_code, 403)
        self.assertEqual(len(sup.get("/api/tasks").get_json()), 0)    # supervisors are not given pairs to grade
        self.assertNotIn("s@example.org", json.dumps(sup.get("/api/admin/export").get_json()))

    def test_graders_cannot_see_each_other(self):
        self.assign_all()
        c1, c2 = self.client("ann1", "ann1-pass-1"), self.client("ann2", "ann2-pass-1")
        c1.put(f"/api/pairs/{self.pairs[0]}/marks", json=dict(marks=[dict(fruit_id="F01", ripeness="unripe", left=E1)]))
        p2 = c2.get(f"/api/pairs/{self.pairs[0]}").get_json()
        self.assertEqual((p2["marks"], p2["known_ids"], p2["previous"]), ([], [], None))
        self.assertEqual(c2.get("/api/tasks").get_json()[0]["fruit"], 0)
        self.assertEqual(c2.get("/api/admin/export").status_code, 403)
        self.assertEqual(c2.get("/api/admin/progress").status_code, 403)

    def test_change_log(self):
        import sqlite3
        a = self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        url = f"/api/pairs/{self.pairs[0]}/marks"
        save = lambda marks: c.put(url, json=dict(marks=marks)).get_json()
        f1 = dict(fruit_id="F01", ripeness="unripe", occlusion=0, left=E1)
        self.assertEqual(save([f1])["changes"], 1)                                      # drawn
        self.assertEqual(save([f1])["changes"], 0)                                      # same again: nothing logged
        moved = dict(f1, left=dict(E1, cx=130), ripeness="semi-ripe", occlusion=2, right=E2)
        self.assertEqual(save([moved])["changes"], 1)
        self.assertEqual(save([dict(moved, fruit_id="F09")])["changes"], 1)            # rename, not delete + add
        self.assertEqual(save([])["changes"], 1)                                        # deleted
        log = a.get("/api/admin/log?user=ann1").get_json()["rows"]
        marks = [r for r in log if r["kind"].startswith("mark_")]
        self.assertEqual([r["kind"] for r in marks], ["mark_delete", "mark_rename", "mark_change", "mark_add"])
        change = marks[2]
        for words in ("left moved", "right drawn", "ripeness unripe → semi-ripe", "not hidden → > half hidden"):
            self.assertIn(words, change["detail"])
        self.assertEqual(change["before"]["left"]["cx"], 100.0)
        self.assertEqual(change["after"]["left"]["cx"], 130.0)
        self.assertEqual(marks[1]["detail"], "ID F01 → F09")
        self.assertEqual(marks[0]["before"]["fruit_id"], "F09")                         # what was deleted is kept
        # skip and colour are logged too
        c.post(f"/api/pairs/{self.pairs[0]}/status", json=dict(status="skipped", reason="too_dark"))
        c.put(f"/api/pairs/{self.pairs[0]}/colour", json=dict(mode="auto", bright=20))
        kinds = [r["kind"] for r in a.get("/api/admin/log?user=ann1").get_json()["rows"]]
        self.assertEqual(kinds[:2], ["colour", "status"])
        # filters, CSV, and who may read it
        self.assertTrue(all(r["kind"] == "mark_add" for r in a.get("/api/admin/log?kind=mark_add").get_json()["rows"]))
        csv_text = a.get("/api/admin/log.csv?user=ann1").get_data(as_text=True)
        self.assertTrue(csv_text.startswith("id,at,time,user,role,pair,kind,fruit_id,detail,before,after"))
        self.assertIn("mark_rename", csv_text)
        self.assertEqual(c.get("/api/admin/log").status_code, 403)                      # graders cannot read it
        # the database refuses to change or delete the log
        con = sqlite3.connect(self.db)
        for sql in ("UPDATE events SET detail = 'x'", "DELETE FROM events"):
            with self.assertRaises(sqlite3.DatabaseError):
                con.execute(sql)
        con.close()

    def test_timing(self):
        a = self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        pid = self.pairs[0]
        self.assertEqual(self.client("ann2", "ann2-pass-1").post(f"/api/pairs/{pid + 99}/open", json={}).status_code, 404)
        c.post(f"/api/pairs/{pid}/open", json={})
        c.post(f"/api/pairs/{pid}/open", json={})
        self.assertEqual(c.post(f"/api/pairs/{pid}/time", json=dict(active_ms=30000)).status_code, 200)
        self.assertEqual(c.post(f"/api/pairs/{pid}/time", json=dict(active_ms=45000)).status_code, 200)
        self.assertEqual(c.post(f"/api/pairs/{pid}/time", json=dict(active_ms=10**7)).status_code, 400)   # too much at once
        self.assertEqual(c.post(f"/api/pairs/{pid}/time", json=dict(active_ms=-5)).status_code, 400)
        url = f"/api/pairs/{pid}/marks"
        c.put(url, json=dict(marks=[dict(fruit_id="F01", ripeness="unripe", left=E1, origin="drawn", draw_ms=2400),
                                    dict(fruit_id="F02", ripeness="unripe", left=E2, origin="copied")]))
        first = {m["fruit_id"]: m for m in c.get(f"/api/pairs/{pid}").get_json()["marks"]}
        made = first["F01"]["created_at"]
        self.assertEqual((first["F01"]["draw_ms"], first["F02"]["origin"]), (2400, "copied"))
        import time as _t
        _t.sleep(0.05)
        # moved later and renamed: the first-drawn time stays
        c.put(url, json=dict(marks=[dict(first["F01"], left=dict(E1, cx=140), edit_ms=900), first["F02"]]))
        c.put(url, json=dict(marks=[dict(first["F01"], fruit_id="F05", left=dict(E1, cx=140), edit_ms=900), first["F02"]]))
        later = {m["fruit_id"]: m for m in c.get(f"/api/pairs/{pid}").get_json()["marks"]}
        self.assertEqual(later["F05"]["created_at"], made)
        self.assertEqual(later["F05"]["edit_ms"], 900)
        c.post(f"/api/pairs/{pid}/status", json=dict(status="done"))
        t = a.get("/api/admin/timing").get_json()
        row = next(r for r in t["rows"] if r["username"] == "ann1")
        self.assertEqual((row["opens"], row["active_ms"], row["fruit"], row["copied"], row["draw_ms"]), (2, 75000, 2, 1, 2400))
        self.assertIsNotNone(row["first_opened"]); self.assertIsNotNone(row["done_at"])
        s = next(x for x in t["summary"] if x["user"] == "ann1")
        self.assertEqual((s["done"], s["median_s_per_done_pair"], s["mean_draw_s_per_drawn_fruit"]), (1, 75.0, 2.4))
        self.assertIn("active_ms", a.get("/api/admin/timing.csv").get_data(as_text=True).splitlines()[0])
        self.assertEqual(c.get("/api/admin/timing").status_code, 403)
        ann = [x for x in a.get("/api/admin/export").get_json()["annotations"] if x["attributes"]["fruit_id"] == "F05"]
        self.assertEqual((ann[0]["attributes"]["draw_ms"], ann[0]["attributes"]["origin"]), (2400, "drawn"))

    def test_review_and_agreement(self):
        con = A.connect(self.db)
        A.add_user(con, "ann3", "ann3-pass-1", "Annotator Three", "NUST")
        con.close()
        a = self.assign_all(3)
        pid = self.pairs[0]
        near = dict(E1, cx=E1["cx"] + 2)                       # same fruit, drawn a little differently
        hidden = dict(cx=160, cy=40, rx=12, ry=10, angle=0)    # a well-hidden fruit only one grader found
        plan = {"ann1": [dict(fruit_id="F01", ripeness="unripe", left=E1, right=E2),
                         dict(fruit_id="F02", ripeness="unripe", occlusion=2, left=hidden)],
                "ann2": [dict(fruit_id="A1", ripeness="unripe", left=near, right=E2)],
                "ann3": [dict(fruit_id="X", ripeness="semi-ripe", left=E1, right=E2)]}
        for u, marks in plan.items():
            c = self.client(u, f"{u}-pass-1")
            c.put(f"/api/pairs/{pid}/marks", json=dict(marks=marks))
            c.post(f"/api/pairs/{pid}/status", json=dict(status="done"))
        # review: admin and supervisor see everyone, graders cannot
        rv = a.get(f"/api/review/{pid}").get_json()
        self.assertEqual({g["username"]: len(g["marks"]) for g in rv["graders"]}, {"ann1": 2, "ann2": 1, "ann3": 1})
        self.assertEqual(self.client("ann1", "ann1-pass-1").get(f"/api/review/{pid}").status_code, 403)
        # agreement
        s = a.get("/api/admin/agreement").get_json()
        sm = s["summary"]
        self.assertEqual(sm["images_compared"], 2)               # left and right of the one finished pair
        self.assertEqual((sm["fruits"], sm["found_by_all"], sm["found_by_one"]), (3, 2, 1))
        self.assertEqual(sm["by_hidden_level"]["more_than_half"]["found_by_all"], 0)
        self.assertEqual(sm["matched_grader_pairs"], 6)          # 3 grader pairs x 2 cameras
        self.assertAlmostEqual(sm["ripeness_agreement"], 2 / 6, places=3)
        left = next(im for im in s["images"] if im["side"] == "left")
        self.assertEqual((left["fruits"], left["missed_by_someone"]), (2, 1))
        self.assertEqual(left["counts"], {"ann1": 2, "ann2": 1, "ann3": 1})
        csv_text = a.get("/api/admin/agreement.csv").get_data(as_text=True)
        self.assertIn("more_than_half", csv_text)
        self.assertEqual(len(csv_text.strip().splitlines()), 1 + 3)

    def test_leaf_agreement(self):
        import agreement as G
        con = A.connect(self.db)
        A.add_user(con, "ann3", "ann3-pass-1", "Annotator Three", "NUST")
        con.close()
        a = self.assign_all(3)
        pid = self.pairs[0]
        box = dict(cx=50, cy=60, w=40, h=16, angle=0.4)
        same_turned = dict(box, w=16, h=40, angle=0.4 + math.pi / 2)    # the same rectangle described the other way
        plan = {"ann1": [dict(leaf_id="L01", health="healthy", left=box),
                         dict(leaf_id="L02", health="dead", left=dict(cx=150, cy=30, w=20, h=10, angle=0))],
                "ann2": [dict(leaf_id="L1", health="disease starting", left=dict(box, cx=52, angle=0.5))],
                "ann3": [dict(leaf_id="X", health="healthy", left=same_turned)]}
        for u, leaves in plan.items():
            c = self.client(u, f"{u}-pass-1")
            self.assertEqual(c.put(f"/api/pairs/{pid}/marks", json=dict(marks=[], leaves=leaves)).status_code, 200)
            c.post(f"/api/pairs/{pid}/status", json=dict(status="done"))
        L = a.get("/api/admin/agreement").get_json()["leaves"]
        s = L["summary"]
        self.assertEqual((s["images_compared"], s["leaves"], s["found_by_all"], s["found_by_one"]), (2, 2, 1, 1))
        self.assertEqual(s["matched_grader_pairs"], 3)
        self.assertAlmostEqual(s["health_agreement"], 1 / 3, places=3)
        self.assertEqual(s["health_within_one_step"], 1.0)
        self.assertAlmostEqual(s["angle_difference_deg"], 2 * math.degrees(0.1) / 3, delta=0.2)
        self.assertEqual(s["by_health"], [                                          # mildest first
            dict(health="disease starting", leaves=1, found_by_all=1, mean_share_of_graders_who_found_it=1.0),
            dict(health="dead", leaves=1, found_by_all=0, mean_share_of_graders_who_found_it=round(1 / 3, 3))])
        left = next(im for im in L["images"] if im["side"] == "left")
        self.assertEqual((left["leaves"], left["missed_by_someone"]), (2, 1))
        csv_text = a.get("/api/admin/leaf-agreement.csv").get_data(as_text=True)
        self.assertIn("worst_health", csv_text.splitlines()[0])
        self.assertEqual(len(csv_text.strip().splitlines()), 1 + 2)
        self.assertEqual(self.client("ann1", "ann1-pass-1").get("/api/admin/leaf-agreement.csv").status_code, 403)
        # the shape maths on its own
        self.assertGreater(G.iou(box, same_turned), 0.97)
        self.assertEqual(G.iou(box, dict(box, cx=500)), 0.0)
        x0, y0, x1, y1 = G.bbox(dict(cx=0, cy=0, w=4, h=2, angle=math.pi / 2))
        self.assertAlmostEqual(x1 - x0, 2); self.assertAlmostEqual(y1 - y0, 4)
        cls = ["healthy", "disease starting", "dead"]
        self.assertEqual(G.weighted_kappa([("healthy", "healthy"), ("dead", "dead")], cls), 1.0)
        near = G.weighted_kappa([("healthy", "disease starting"), ("dead", "dead"), ("healthy", "healthy")], cls)
        far = G.weighted_kappa([("healthy", "dead"), ("dead", "dead"), ("healthy", "healthy")], cls)
        self.assertGreater(near, far)

    def test_internet_hardening(self):
        c = self.app.test_client()
        h = c.get("/login").headers
        self.assertEqual(h["X-Frame-Options"], "DENY")
        self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])
        self.assertEqual(c.get("/healthz").get_json(), dict(ok=True))
        big = "x" * (2 * 1024 * 1024)
        self.assertEqual(c.post("/api/login", data=big, content_type="application/json").status_code, 413)
        import time as _t
        sleep, _t.sleep = _t.sleep, lambda s: None          # skip the half-second pause after each wrong key
        try:
            for _ in range(30):
                self.assertEqual(c.post("/api/login", json=dict(key="tl-guess")).status_code, 401)
            self.assertEqual(c.post("/api/login", json=dict(key="tl-guess")).status_code, 429)  # blocked for 15 min
            self.assertEqual(c.post("/api/login", json=dict(username="ann1", password="ann1-pass-1")).status_code, 429)
        finally:
            _t.sleep = sleep

    def test_manage_backup_and_keys(self):
        import io
        import contextlib
        import sqlite3
        con = A.connect(self.db)
        out = M.backup(con, os.path.join(self.tmp, "backups"), keep=2)
        check = sqlite3.connect(out)
        self.assertEqual(check.execute("SELECT COUNT(*) FROM pairs").fetchone()[0], 3)
        check.close()
        for _ in range(3):
            import time as _t; _t.sleep(1.05)
            M.backup(con, os.path.join(self.tmp, "backups"), keep=2)
        self.assertEqual(len(os.listdir(os.path.join(self.tmp, "backups"))), 2)        # only the newest kept
        uid = A.add_member(con, "Admin Two", "a2@example.org", "admin")
        key = A.issue_key(con, uid)
        con.commit(); con.close()
        self.assertEqual(self.app.test_client().post("/api/login", json=dict(key=key)).get_json()["role"], "admin")

    def test_leaves(self):
        a = self.assign_all()
        c = self.client("ann1", "ann1-pass-1")
        pid = self.pairs[0]
        url = f"/api/pairs/{pid}/marks"
        box = dict(cx=50, cy=60, w=40, h=16, angle=0.4)
        fruit = [dict(fruit_id="F01", ripeness="unripe", left=E1)]
        leaf = dict(leaf_id="L01", health="disease starting", left=box, right=dict(box, cx=45), origin="drawn", draw_ms=1500)
        for bad in ([dict(leaf, health="purple")], [dict(leaf, left=dict(box, w=-3))], [leaf, leaf]):
            self.assertEqual(c.put(url, json=dict(marks=fruit, leaves=bad)).status_code, 400, bad)
        r = c.put(url, json=dict(marks=fruit, leaves=[leaf])).get_json()
        self.assertEqual((r["leaves"], r["changes"]), (1, 2))                                   # fruit drawn + leaf drawn
        got = c.get(f"/api/pairs/{pid}").get_json()
        self.assertEqual(got["leaves"][0]["left"], {k: float(v) for k, v in box.items()})
        self.assertEqual((got["leaves"][0]["health"], got["leaves"][0]["draw_ms"]), ("disease starting", 1500))
        self.assertEqual(got["leaf_classes"], A.LEAF_HEALTH_DEFAULT)
        # an older page that sends only fruit leaves the leaves alone
        c.put(url, json=dict(marks=fruit + [dict(fruit_id="F02", ripeness="unripe", left=E2)]))
        self.assertEqual(len(c.get(f"/api/pairs/{pid}").get_json()["leaves"]), 1)
        # turn, change health, rename: logged as leaf changes
        c.put(url, json=dict(marks=fruit, leaves=[dict(leaf, left=dict(box, angle=1.0), health="dead")]))
        c.put(url, json=dict(marks=fruit, leaves=[dict(leaf, leaf_id="L07", left=dict(box, angle=1.0), health="dead")]))
        log = [r for r in a.get("/api/admin/log?user=ann1").get_json()["rows"] if r["kind"].startswith("leaf_")]
        self.assertEqual([r["kind"] for r in log], ["leaf_rename", "leaf_change", "leaf_add"])
        self.assertIn("left turned", log[1]["detail"]); self.assertIn("health disease starting → dead", log[1]["detail"])
        # the next pair offers them from the previous day, and knows the leaf IDs
        nxt = c.get(f"/api/pairs/{self.pairs[1]}").get_json()
        self.assertEqual(nxt["previous"]["leaves"][0]["leaf_id"], "L07")
        self.assertEqual(nxt["known_leaf_ids"], ["L07"])
        self.assertEqual(c.get("/api/tasks").get_json()[0]["leaves"], 1)
        # review and export
        rv = a.get(f"/api/review/{pid}").get_json()
        self.assertEqual(next(g for g in rv["graders"] if g["username"] == "ann1")["leaves"][0]["leaf_id"], "L07")
        coco = a.get("/api/admin/export").get_json()
        leaves = [x for x in coco["annotations"] if x["attributes"].get("kind") == "leaf"]
        self.assertEqual(len(leaves), 2)                                                        # left and right
        self.assertEqual(leaves[0]["attributes"]["stereo_partner"], leaves[1]["id"])
        cat = {x["id"]: x["name"] for x in coco["categories"]}
        self.assertEqual(cat[leaves[0]["category_id"]], "dead")
        self.assertEqual(len(leaves[0]["segmentation"][0]), 8)                                 # four corners
        self.assertAlmostEqual(leaves[0]["area"], 40 * 16)
        # health classes: the admin can change them, but not drop one in use
        self.assertEqual(c.post("/api/admin/leaf-classes", json=dict(classes=["x"])).status_code, 403)
        bad = a.post("/api/admin/leaf-classes", json=dict(classes=["healthy", "yellowing"]))
        self.assertEqual(bad.status_code, 400); self.assertIn("dead", bad.get_json()["error"])
        ok = a.post("/api/admin/leaf-classes", json=dict(classes=["healthy", "yellowing", "spots", "dead"]))
        self.assertEqual(ok.get_json()["classes"], ["healthy", "yellowing", "spots", "dead"])
        self.assertEqual(c.get(f"/api/pairs/{pid}").get_json()["leaf_classes"], ["healthy", "yellowing", "spots", "dead"])

    def test_pages_load(self):
        c = self.client("ann1", "ann1-pass-1")
        for p in ("/login", "/signup", "/tasks", "/label", "/admin", "/review", "/guide", "/account", "/static/label.js", "/static/style.css", "/static/theme.js",
                  "/static/i18n.js", "/static/i18n-tr.js"):
            r = c.get(p)
            self.assertEqual(r.status_code, 200, p)
            self.assertEqual(r.headers.get("Cache-Control"), "no-cache", p)   # never an old copy after an update
            if p.endswith(".html") or not p.startswith("/static"):
                self.assertIn(b"/static/i18n.js", r.data, p)                  # every page can switch to Turkish

    def test_turkish_dictionary_covers_the_pages(self):
        """Every Turkish entry belongs to text that is still on a page, and the student screens are fully covered."""
        import re
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "i18n")
        rows = {str(r["id"]): r for r in json.load(open(os.path.join(here, "strings.json"), encoding="utf-8"))}
        tr = {}
        for f in os.listdir(here):
            if f.startswith("tr_") and f.endswith(".json"):
                tr.update(json.load(open(os.path.join(here, f), encoding="utf-8")))
        self.assertFalse([i for i in tr if i not in rows], "translations for text that no longer exists")
        for f in ("login.html", "signup.html", "account.html"):
            missing = [r["key"] for r in rows.values() if r["files"][0] == f and r["kind"] != "pat" and str(r["id"]) not in tr
                       and re.search(r"[a-z]{3} [a-z]{3}", r["key"]) and not re.search(r"[;{}]|^(btn|callout|pill)", r["key"])]
            self.assertEqual(missing, [], f)


if __name__ == "__main__":
    unittest.main()
