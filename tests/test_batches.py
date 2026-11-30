"""Batches: building them, handing them out, leases, agreement batches, training, admin controls."""
import os
import shutil
import sys
import tempfile
import time
import unittest

from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A          # noqa: E402
import batches as B      # noqa: E402
import manage as M       # noqa: E402

E1 = dict(cx=50, cy=60, rx=20, ry=15, angle=0)


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = os.path.join(self.tmp, "labels.db")
        con = A.connect(self.db)
        A.add_user(con, "admin", "admin-pass-1", is_admin=True)
        for k in range(1, 6):
            A.add_user(con, f"gr{k}", f"gr{k}-pass-1", f"Grader {k}")
        src = os.path.join(self.tmp, "archive")
        os.makedirs(src)
        self.pool = []
        # source "dec": 9 hourly pairs in one period; source "aut": 5 pairs, a camera move after the 3rd
        for source, n, move in (("dec", 9, None), ("aut", 5, 3)):
            for i in range(n):
                t = f"2026-0{1 if source == 'dec' else 2}-01 {i:02d}:00:00"
                paths = {}
                for side in ("left", "right"):
                    paths[side] = os.path.join(src, f"{source}{i}_{side}.jpg")
                    Image.new("RGB", (200, 150), (10 * i, 90, 40)).save(paths[side])
                period = f"{source}_p{2 if move and i >= move else 1}"
                self.pool.append(dict(source=source, period=period, left_time=t, left_path=paths["left"],
                                      right_path=paths["right"]))
        self.con = con
        self.added, self.new = M.import_batches(con, self.pool, os.path.join(self.tmp, "images"), size=4, share=0.34,
                                                graders=3, link=True)
        self.app = A.create_app(self.db)
        self.app.testing = True

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def client(self, user):
        c = self.app.test_client()
        self.assertEqual(c.post("/api/login", json=dict(username=user, password=f"{user}-pass-1")).status_code, 200)
        return c

    def batches(self):
        return [dict(r) for r in self.con.execute("SELECT * FROM batches ORDER BY source, first_taken")]

    def members(self, bid):
        return [r["pair_id"] for r in self.con.execute("SELECT pair_id FROM batch_pairs WHERE batch_id = ? ORDER BY pos", (bid,))]

    def finish(self, c, bid):
        for pid in self.members(bid):
            c.put(f"/api/pairs/{pid}/marks", json=dict(marks=[dict(fruit_id="F01", ripeness="unripe", left=E1)]))
            self.assertEqual(c.post(f"/api/pairs/{pid}/status", json=dict(status="done")).status_code, 200)

    def test_building(self):
        self.assertEqual(self.added, 14)
        bs = self.batches()
        dec = [b for b in bs if b["source"] == "dec"]
        # 9 pairs, size 4, sharing two pairs: 0-3, 2-5, 4-7, 6-8 (3 pairs: kept, not a short tail)
        self.assertEqual([b["size"] for b in dec], [4, 4, 4, 3])
        for a, b in zip(dec, dec[1:]):
            self.assertEqual(self.members(a["id"])[-2:], self.members(b["id"])[:2])      # two shared pairs
        aut = [b for b in bs if b["source"] == "aut"]
        self.assertEqual({b["period"] for b in aut}, {"aut_p1", "aut_p2"})               # never across a move
        for b in aut:
            self.assertEqual(len({self.con.execute("SELECT period FROM pairs WHERE id = ?", (p,)).fetchone()[0]
                                  for p in self.members(b["id"])}), 1)
        agree = [b for b in bs if b["kind"] == "agreement"]
        self.assertTrue(1 <= len(agree) <= 3)
        self.assertTrue(all(b["target"] == 3 for b in agree))
        # importing again adds nothing
        added, new = M.import_batches(self.con, self.pool, os.path.join(self.tmp, "images"), size=4, link=True)
        self.assertEqual((added, new), (0, []))

    def test_handover_at_batch_start(self):
        dec = [b for b in self.batches() if b["source"] == "dec"]
        for b in dec:
            self.con.execute("UPDATE batches SET kind = 'normal', target = 1 WHERE id = ?", (b["id"],))
        self.con.execute("UPDATE batches SET kind = 'agreement', target = 3 WHERE id = ?", (dec[2]["id"],))
        self.con.commit()
        uid = {r["username"]: r["id"] for r in self.con.execute("SELECT id, username FROM users")}
        E2 = dict(cx=120, cy=70, rx=18, ry=16, angle=0)
        c1 = self.client("gr1")
        B.claim(self.con, dec[0]["id"], uid["gr1"]); self.con.commit()
        for pid in self.members(dec[0]["id"]):
            c1.put(f"/api/pairs/{pid}/marks", json=dict(marks=[dict(fruit_id="F01", ripeness="fully-ripe", left=E1, right=E1),
                                                               dict(fruit_id="F02", ripeness="unripe", left=E2)]))
            c1.post(f"/api/pairs/{pid}/status", json=dict(status="done"))
        # gr2 takes the next normal batch: its first pair shows gr1's marks from the pair before the batch
        c2 = self.client("gr2")
        B.claim(self.con, dec[1]["id"], uid["gr2"]); self.con.commit()
        first = self.members(dec[1]["id"])[0]
        pv = c2.get(f"/api/pairs/{first}").get_json()["previous"]
        self.assertTrue(pv["handover"]); self.assertFalse(pv["ids_only"])
        self.assertEqual([(m["fruit_id"], m["ripeness"], m["left"]["rx"]) for m in pv["marks"]],
                         [("F01", "fully-ripe", 20.0), ("F02", "unripe", 18.0)])
        self.assertLess(pv["taken_at"], c2.get(f"/api/pairs/{first}").get_json()["taken_at"])
        # once gr2 has marked a pair, the next one shows their own marks as usual
        c2.put(f"/api/pairs/{first}/marks", json=dict(marks=[dict(fruit_id="F07", ripeness="fully-ripe", left=E1)]))
        pv = c2.get(f"/api/pairs/{self.members(dec[1]['id'])[1]}").get_json()["previous"]
        self.assertFalse(pv.get("handover")); self.assertEqual([m["fruit_id"] for m in pv["marks"]], ["F07"])
        # agreement batch: IDs and centres only, never outlines or ripeness
        c3, c4 = self.client("gr3"), self.client("gr4")
        for u in ("gr3", "gr4"):
            B.claim(self.con, dec[2]["id"], uid[u])
        self.con.commit()
        agr = self.members(dec[2]["id"])
        pv = c3.get(f"/api/pairs/{agr[0]}").get_json()["previous"]
        self.assertTrue(pv["ids_only"])
        self.assertEqual(pv["marks"], [dict(fruit_id="F01", left=dict(cx=50.0, cy=60.0), right=dict(cx=50.0, cy=60.0)),
                                       dict(fruit_id="F02", left=dict(cx=120.0, cy=70.0), right=None)])
        # another grader's marks inside the same agreement batch are never shown
        for pid in agr[:2]:
            c4.put(f"/api/pairs/{pid}/marks", json=dict(marks=[dict(fruit_id="F09", ripeness="fully-ripe", left=E2)]))
        pv = c3.get(f"/api/pairs/{agr[2]}").get_json()["previous"]
        self.assertEqual({m["fruit_id"] for m in pv["marks"]}, {"F01", "F02"})
        self.assertTrue(pv["ids_only"])
        # training batches get no hand-over
        self.con.execute("UPDATE batches SET kind = 'training', target = 0 WHERE id = ?", (dec[1]["id"],)); self.con.commit()
        self.assertFalse(c2.get(f"/api/pairs/{self.members(dec[1]['id'])[2]}").get_json()["previous"].get("handover"))

    def test_one_open_batch_then_continue(self):
        for b in self.batches():
            self.con.execute("UPDATE batches SET kind = 'normal', target = 1 WHERE id = ?", (b["id"],))
        self.con.commit()
        c = self.client("gr1")
        self.assertEqual(c.get("/api/tasks").get_json(), [])                       # nothing until they ask
        r = c.post("/api/batches/next").get_json()
        first = r["current"]["id"]
        self.assertTrue(r["new"])
        self.assertEqual(r["first_pair"], self.members(first)[0])
        self.assertEqual(len(c.get("/api/tasks").get_json()), len(self.members(first)))
        again = c.post("/api/batches/next").get_json()                              # still the same one
        self.assertEqual((again["current"]["id"], again["new"]), (first, False))
        self.finish(c, first)
        mine = c.get("/api/batches/mine").get_json()
        self.assertEqual((mine["current"], mine["done"]), (None, 1))
        nxt = c.post("/api/batches/next").get_json()["current"]
        b1 = next(b for b in self.batches() if b["id"] == first)
        follow = [b for b in self.batches() if b["source"] == b1["source"] and b["first_taken"] > b1["first_taken"]][0]
        self.assertEqual(nxt["id"], follow["id"])                                   # continues where they left off
        # someone else never gets a normal batch that is taken
        other = self.client("gr2").post("/api/batches/next").get_json()["current"]
        self.assertNotIn(other["id"], (first, nxt["id"]))

    def test_agreement_batches_fill_to_three(self):
        agree = [b for b in self.batches() if b["kind"] == "agreement"][0]
        for b in self.batches():
            if b["id"] != agree["id"]:
                self.con.execute("UPDATE batches SET kind = 'normal', target = 1 WHERE id = ?", (b["id"],))
        self.con.commit()
        got = [self.client(f"gr{k}").post("/api/batches/next").get_json()["current"]["id"] for k in (1, 2, 3, 4)]
        self.assertEqual(got[:3], [agree["id"]] * 3)                                # three graders, independently
        self.assertNotEqual(got[3], agree["id"])                                    # the fourth gets other work

    def test_nothing_left(self):
        n = len(self.batches())
        for k in range(1, 6):
            c = self.client(f"gr{k}")
            for _ in range(n):
                cur = c.post("/api/batches/next").get_json()["current"]
                if cur is None:
                    break
                self.finish(c, cur["id"])
        r = self.client("gr1").post("/api/batches/next").get_json()
        self.assertIsNone(r["current"])
        self.assertIn("Thank you", r["message"])
        state = {b["state"] for b in self.client("admin").get("/api/admin/batches").get_json()["batches"]}
        self.assertEqual(state, {"done"})

    def test_lease_expires_and_keeps_finished_work(self):
        c = self.client("gr1")
        bid = c.post("/api/batches/next").get_json()["current"]["id"]
        pids = self.members(bid)
        c.put(f"/api/pairs/{pids[0]}/marks", json=dict(marks=[dict(fruit_id="F01", ripeness="unripe", left=E1)]))
        c.post(f"/api/pairs/{pids[0]}/status", json=dict(status="done"))
        con = A.connect(self.db)                       # pretend all of that was 8 days ago
        old = time.time() - 8 * 86400
        con.execute("UPDATE claims SET claimed_at = ?", (old,))
        con.execute("UPDATE assignments SET updated = ?, first_opened = ?, done_at = ?", (old, old, old))
        con.execute("UPDATE marks SET updated = ?", (old,))
        con.commit()
        self.assertEqual(B.expire(con), 1)
        left = {r["pair_id"]: r["status"] for r in con.execute("SELECT pair_id, status FROM assignments WHERE user_id = "
                                                               "(SELECT id FROM users WHERE username = 'gr1')")}
        self.assertEqual(left, {pids[0]: "done"})                                   # finished work stays theirs
        con.close()
        self.assertIsNone(c.get("/api/batches/mine").get_json()["current"])
        # the batch is free again for someone else (normal) or still open to graders (agreement)
        rows = {b["id"]: b for b in self.client("admin").get("/api/admin/batches").get_json()["batches"]}
        self.assertEqual(rows[bid]["claims"][0]["status"], "released")

    def test_switching_off_releases(self):
        c = self.client("gr1")
        bid = c.post("/api/batches/next").get_json()["current"]["id"]
        a = self.client("admin")
        uid = next(u["id"] for u in a.get("/api/admin/users").get_json() if u["username"] == "gr1")
        a.post(f"/api/admin/users/{uid}/status", json=dict(status="disabled"))
        rows = {b["id"]: b for b in a.get("/api/admin/batches").get_json()["batches"]}
        self.assertEqual(rows[bid]["claims"][0]["released_why"], "account switched off")

    def test_training_first_and_admin_controls(self):
        a = self.client("admin")
        bs = self.batches()
        train = bs[-1]["id"]
        self.assertEqual(self.client("gr1").post(f"/api/admin/batches/{train}/kind", json=dict(kind="training")).status_code, 403)
        self.assertEqual(a.post(f"/api/admin/batches/{train}/kind", json=dict(kind="training")).status_code, 200)
        for k in (1, 2):
            self.assertEqual(self.client(f"gr{k}").post("/api/batches/next").get_json()["current"]["id"], train)
        # give and take back by hand
        other = bs[0]["id"]
        self.assertEqual(a.post(f"/api/admin/batches/{other}/give", json=dict(username="gr5")).status_code, 200)
        self.assertEqual(self.client("gr5").get("/api/batches/mine").get_json()["current"]["id"], other)
        a.post(f"/api/admin/batches/{other}/release", json=dict(username="gr5"))
        self.assertIsNone(self.client("gr5").get("/api/batches/mine").get_json()["current"])
        self.assertEqual(self.client("gr5").get("/api/tasks").get_json(), [])        # untouched pairs went back
        s = a.get("/api/admin/batches").get_json()
        self.assertEqual(s["lease_days"], 7)
        self.assertEqual(a.post("/api/admin/batch-settings", json=dict(lease_days=0)).status_code, 400)
        self.assertEqual(a.post("/api/admin/batch-settings", json=dict(lease_days=10)).get_json()["lease_days"], 10)
        self.assertEqual(self.client("gr1").get("/api/admin/batches").status_code, 403)

    def test_previous_day_stays_within_a_camera_period(self):
        a = self.client("admin")
        aut = [b for b in self.batches() if b["source"] == "aut"]
        for b in aut:
            a.post(f"/api/admin/batches/{b['id']}/give", json=dict(username="gr1"))
        c = self.client("gr1")
        p1 = [x for b in aut if b["period"] == "aut_p1" for x in self.members(b["id"])]
        p2 = [x for b in aut if b["period"] == "aut_p2" for x in self.members(b["id"])]
        c.put(f"/api/pairs/{p1[0]}/marks", json=dict(marks=[dict(fruit_id="F01", ripeness="unripe", left=E1)]))
        c.put(f"/api/pairs/{p1[0]}/colour", json=dict(mode="auto", bright=20))
        self.assertEqual(c.get(f"/api/pairs/{p1[1]}").get_json()["previous"]["id"], p1[0])     # same period: offered
        after_move = c.get(f"/api/pairs/{p2[0]}").get_json()
        self.assertIsNone(after_move["previous"])                                               # after a move: not
        self.assertIsNotNone(after_move["prev_colour"])                                         # colour: same season

    def test_linked_images_are_served(self):
        c = self.client("gr1")
        bid = c.post("/api/batches/next").get_json()["current"]["id"]
        self.assertEqual(c.get(f"/img/{self.members(bid)[0]}/left").status_code, 200)


if __name__ == "__main__":
    unittest.main()
