"""Linking: global tomato IDs across pairs, batches and people (link.py)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A          # noqa: E402
import link as L         # noqa: E402


def E(cx, cy, r=20):
    return dict(cx=cx, cy=cy, rx=r, ry=r, angle=0)


class LinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.con = A.connect(os.path.join(self.tmp, "labels.db"))
        self.uid = {u: A.add_user(self.con, u, f"{u}-pass-1") for u in ("gra", "grb", "grc")}
        self.pid = {}

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pair(self, hour, period="dec_p1", day=1):
        k = (period, day, hour)
        if k not in self.pid:
            cur = self.con.execute("INSERT INTO pairs (key, taken_at, period, source, left_file, right_file, width, height) "
                                   "VALUES (?, ?, ?, 'dec', 'l.jpg', 'r.jpg', 1000, 800)",
                                   (f"{period}-{day}-{hour}", f"2026-01-{day:02d} {hour:02d}:00", period))
            self.pid[k] = cur.lastrowid
        return self.pid[k]

    def mark(self, user, hour, fid, left, right=None, ripeness="unripe", status="done", **kw):
        pid = self.pair(hour, **kw)
        u = self.uid[user]
        self.con.execute("INSERT OR REPLACE INTO assignments (user_id, pair_id, status) VALUES (?, ?, ?)", (u, pid, status))
        if right is None:
            right = dict(left, cx=left["cx"] - 300)            # the right camera sees it 300 px further left
        self.con.execute("INSERT INTO marks (user_id, pair_id, fruit_id, ripeness, left_json, right_json) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (u, pid, fid, ripeness, json.dumps(left), json.dumps(right)))

    def tracks(self):
        out = {}
        for r in self.con.execute("SELECT l.*, u.username FROM links l JOIN users u ON u.id = l.user_id"):
            out.setdefault(r["track_id"], set()).add((r["username"], r["fruit_id"]))
        return out

    def row(self, user, hour, fid, **kw):
        return self.con.execute("SELECT * FROM links WHERE user_id = ? AND pair_id = ? AND fruit_id = ?",
                                (self.uid[user], self.pair(hour, **kw), fid)).fetchone()

    def test_two_people_two_batches(self):
        # gra labels hours 0-4, grb hours 3-7 with its own IDs; hours 3 and 4 are labelled by both
        for h in range(0, 5):
            self.mark("gra", h, "F01", E(400 + h, 300), ripeness="fully-ripe" if h == 2 else "unripe")  # one slip
            self.mark("gra", h, "F02", E(600, 320 + h))
        for h in range(3, 8):
            if h != 5:                                   # grb missed F05 at 5:00 (hidden): it keeps its ID anyway
                self.mark("grb", h, "F05", E(401 + h, 301))
            self.mark("grb", h, "F06", E(599, 320 + h, 21))
        s = L.run(self.con)
        self.assertEqual(s["tracks"], 2)
        self.assertEqual(s["tracks_split"], 0)
        self.assertEqual(sorted(sorted(t) for t in self.tracks().values()),
                         [[("gra", "F01"), ("grb", "F05")], [("gra", "F02"), ("grb", "F06")]])
        slip = self.row("gra", 2, "F01")
        self.assertEqual(slip["ripeness_track"], "unripe")
        self.assertIn("ripeness_disagrees_with_track", json.loads(slip["flags"]))
        self.assertEqual(s["ripeness_flags"], 1)
        self.assertEqual(json.loads(self.row("grb", 6, "F05")["flags"]), [])
        self.assertGreater(self.row("grb", 6, "F05")["confidence"], 0.5)
        self.assertEqual({u["user"]: u["ripeness_flags"] for u in s["per_user"]}, {"gra": 1, "grb": 0})

    def test_ripening_is_not_an_error(self):
        for h, r in enumerate(["unripe"] * 3 + ["semi-ripe"] * 3 + ["fully-ripe"] * 3):
            self.mark("gra", h, "F01", E(400, 300), ripeness=r)
        s = L.run(self.con)
        self.assertEqual((s["tracks"], s["ripeness_flags"]), (1, 0))

    def test_never_across_periods_or_long_gaps(self):
        self.mark("gra", 0, "F01", E(400, 300))
        self.mark("gra", 1, "F01", E(400, 300), period="dec_p2")      # after a camera move
        self.mark("gra", 2, "F01", E(400, 300), day=2)                 # a day later: picked, a new fruit grew
        s = L.run(self.con)
        self.assertEqual(s["tracks"], 3)

    def test_unclear_choice_splits_instead_of_guessing(self):
        # two touching tomatoes that swap places from one hour to the next: no confident answer exists
        self.mark("gra", 0, "F01", E(400, 300))
        self.mark("gra", 0, "F02", E(430, 300))
        self.mark("grb", 1, "F07", E(415, 300))
        self.mark("grb", 1, "F08", E(416, 300))
        s = L.run(self.con)
        self.assertGreater(s["tracks_split"], 0)
        self.assertEqual(s["links"], 0)

    def test_stereo_depth_separates_neighbours(self):
        # two tomatoes overlapping in the left image but at different depths (different left-right shift)
        for h in range(3):
            self.mark("gra", h, "F01", E(400, 300), right=E(100, 300))
            self.mark("gra", h, "F02", E(410, 300), right=E(160, 300))
        s = L.run(self.con)
        self.assertEqual((s["tracks"], s["tracks_split"]), (2, 0))

    def test_unfinished_pairs_and_export(self):
        self.mark("gra", 0, "F01", E(400, 300))
        self.mark("gra", 1, "F01", E(401, 300), status="todo")
        self.assertEqual(L.run(self.con)["outlines"], 1)
        self.assertEqual(L.run(self.con, done_only=False)["links"], 1)
        coco = A.build_coco(self.con)
        att = coco["annotations"][0]["attributes"]
        self.assertEqual((att["track_id"], att["ripeness_track"], att["link_flags"]), ("T0001", "unripe", []))
        self.assertEqual(L.last_summary(self.con)["tracks"], 1)

    def test_admin_api(self):
        A.add_user(self.con, "boss", "boss-pass-1", is_admin=True)
        self.mark("gra", 0, "F01", E(400, 300))
        self.con.commit()
        app = A.create_app(os.path.join(self.tmp, "labels.db"))
        app.testing = True
        c = app.test_client()
        self.assertEqual(c.post("/api/login", json=dict(username="boss", password="boss-pass-1")).status_code, 200)
        self.assertIsNone(c.get("/api/admin/link").get_json()["summary"])
        self.assertEqual(c.post("/api/admin/link").get_json()["summary"]["tracks"], 1)
        self.assertEqual(c.get("/api/admin/link").get_json()["summary"]["tracks"], 1)
        g = app.test_client()
        g.post("/api/login", json=dict(username="gra", password="gra-pass-1"))
        self.assertEqual(g.post("/api/admin/link").status_code, 403)

    def test_tracks_page_and_link_check(self):
        from PIL import Image
        A.add_user(self.con, "boss", "boss-pass-1", is_admin=True)
        for h in range(4):
            self.mark("gra", h, "F01", E(400 + h, 300))
        self.mark("grb", 3, "F09", E(404, 300), ripeness="fully-ripe")
        self.con.commit()
        L.run(self.con)
        app = A.create_app(os.path.join(self.tmp, "labels.db"))
        app.testing = True
        os.makedirs(app.config["IMG_DIR"], exist_ok=True)
        for f in ("l.jpg", "r.jpg"):
            Image.new("RGB", (1000, 800), (30, 120, 40)).save(os.path.join(app.config["IMG_DIR"], f))
        c = app.test_client()
        c.post("/api/login", json=dict(username="boss", password="boss-pass-1"))
        t = c.get("/api/admin/tracks").get_json()["tracks"]
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]["sightings"], 4)
        last = t[0]["steps"][-1]
        self.assertEqual(sorted(g["user"] for g in last["graders"]), ["gra", "grb"])
        self.assertEqual((last["side"], last["cx"], last["r"]), ("left", 403.5, 20.0))
        r = c.get(f"/img/{last['pair_id']}/left/crop?cx=403&cy=300&r=20&px=96")
        self.assertEqual((r.status_code, r.mimetype), (200, "image/jpeg"))
        self.assertEqual(Image.open(__import__("io").BytesIO(r.data)).size, (96, 96))
        self.assertEqual(c.get(f"/img/{last['pair_id']}/left/crop?cx=x&cy=1&r=2").status_code, 400)
        # the check: 3 links drawn, answered with keys; accuracy with a 95 % range; graders cannot see it
        self.assertEqual(c.post("/api/admin/link-check/sample", json=dict(n=100)).get_json()["added"], 3)
        self.assertEqual(c.post("/api/admin/link-check/sample", json=dict(n=100)).get_json()["added"], 0)  # no repeats
        for v in ("same", "same", "unsure"):
            st = c.get("/api/admin/link-check").get_json()
            st = c.post(f"/api/admin/link-check/{st['next']['id']}", json=dict(answer=v)).get_json()
        self.assertEqual((st["answered"], st["same"], st["accuracy"], st["next"]), (3, 2, 1.0, None))
        self.assertEqual(st["ci_low"], L.wilson(2, 2)[0])
        self.assertEqual(c.post("/api/admin/link-check/1", json=dict(answer="maybe")).status_code, 400)
        g = app.test_client()
        g.post("/api/login", json=dict(username="gra", password="gra-pass-1"))
        self.assertEqual(g.get("/api/admin/tracks").status_code, 403)
        self.assertEqual(g.get(f"/img/{last['pair_id']}/left/crop?cx=403&cy=300&r=20").status_code, 403)

    def test_wilson(self):
        self.assertEqual(L.wilson(0, 0), (None, None))
        lo, hi = L.wilson(98, 100)
        self.assertTrue(0.92 < lo < 0.94 and 0.99 < hi <= 1.0)


if __name__ == "__main__":
    unittest.main()
