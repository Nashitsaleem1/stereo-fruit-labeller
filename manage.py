#!/usr/bin/env python3
r"""Command-line admin for the labelling tool.

    python manage.py add-user USERNAME --name "Full Name" --institution GTU [--admin]   (asks for the password)
    python manage.py import-pairs LIST.csv [--rectified] [--period NAME]
    python manage.py import-batches POOL.csv [--size 30] [--agreement 0.15] [--graders 3] [--link] [--limit N]
                                   [--path-from "E:\Masters AI GTU" --path-to /srv/archive]
    python manage.py export OUT.json [--user USERNAME]
    python manage.py add-admin "Full Name" EMAIL                 (prints a secret key for a new admin)
    python manage.py new-key USERNAME                           (prints a new key; the old one stops working)
    python manage.py backup [--keep 30]                         (safe copy of the database into data/backups/)
    python manage.py link [--unfinished] [--max-gap-hours 12]   (global tomato IDs across batches and people)
    python manage.py web-images                                 (makes the lighter screen copies in data/web/ now)

import-pairs reads a CSV with columns left_path, right_path, left_time (as written by the data paper's
scripts/pick_label_days.py) and copies both images into the data folder, so the server never reads the archive.
import-batches reads the labelling pool (the data paper's scripts/make_label_pool.py: source, period, left_time,
left_path, right_path), imports the pairs and cuts them into batches (see batches.py). Running it again adds only
new pairs. --link reads the images from the archive instead of copying them (for a local copy only; a server needs
the copies). --limit N takes the first N pairs of each source (for a trial). --path-from/--path-to swap the start of
every image path, for a pool made on the PC and imported on the server (Windows back-slashes become slashes).
Uses LABELTOOL_DATA like app.py.
"""
import argparse
import csv
import getpass
import json
import os
import shutil

from PIL import Image

import app as A
import batches as B


def pair_key(row):
    return row["left_time"].strip().replace(" ", "_").replace(":", "-")


def import_pairs(con, rows, img_dir, rectified=False, period=None, link=False):
    os.makedirs(img_dir, exist_ok=True)
    added = 0
    for r in rows:
        t = r["left_time"].strip()
        key = pair_key(r)
        if con.execute("SELECT 1 FROM pairs WHERE key = ?", (key,)).fetchone():
            if r.get("source"):           # an existing pair (for example from the pilot) joins its source and period
                con.execute("UPDATE pairs SET source = COALESCE(source, ?), period = CASE WHEN source IS NULL "
                            "THEN ? ELSE period END WHERE key = ?", (r["source"], r.get("period") or period, key))
            continue
        names = {}
        for side in ("left", "right"):
            src = r[f"{side}_path"]
            if link:
                names[side] = os.path.abspath(src)
            else:
                names[side] = f"{key}_{side[0].upper()}{os.path.splitext(src)[1].lower()}"
                shutil.copyfile(src, os.path.join(img_dir, names[side]))
        with Image.open(src) as im:
            w, h = im.size
        con.execute("INSERT INTO pairs (key, taken_at, period, left_file, right_file, width, height, rectified, "
                    "source_left, source_right, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, t[:16], r.get("period") or period, names["left"], names["right"], w, h, int(rectified),
                     r["left_path"], r["right_path"], r.get("source")))
        added += 1
    con.commit()
    return added


def move_path(path, old, new):
    """Swap the start of a path made on another machine; back-slashes become slashes when the new one uses them."""
    if not path.startswith(old):
        return path
    rest = path[len(old):]
    if "/" in new or not new:
        rest = rest.replace("\\", "/")
    return new.rstrip("/\\") + ("/" if not rest.startswith(("/", "\\")) else "") + rest


def import_batches(con, rows, img_dir, size=30, share=0.15, graders=3, link=False, limit=None):
    """Import the pool and cut it into batches. Returns (pairs added, new batch ids)."""
    if limit:
        per, kept = {}, []
        for r in rows:
            per[r["source"]] = per.get(r["source"], 0) + 1
            if per[r["source"]] <= limit:
                kept.append(r)
        rows = kept
    added = import_pairs(con, rows, img_dir, link=link)
    ids = {r["key"]: r["id"] for r in con.execute("SELECT id, key FROM pairs")}
    groups = {}
    for r in sorted(rows, key=lambda r: (r["source"], r["left_time"])):
        groups.setdefault((r["source"], r["period"]), []).append(ids[pair_key(r)])
    order = sorted(groups.items(), key=lambda kv: (kv[0][0], kv[1][0]))
    new = B.build(con, [(src, per, pids) for (src, per), pids in order], size, share, graders)
    return added, new


def backup(con, folder, keep=30):
    """A consistent copy of the live database (SQLite's backup API: safe while people are labelling).
    Keeps the newest `keep` copies."""
    import sqlite3
    import time
    os.makedirs(folder, exist_ok=True)
    out = os.path.join(folder, time.strftime("labels_%Y%m%d_%H%M%S.db"))
    dst = sqlite3.connect(out)
    con.backup(dst)
    dst.close()
    old = sorted(f for f in os.listdir(folder) if f.startswith("labels_") and f.endswith(".db"))
    for f in old[:-keep] if keep > 0 else []:
        os.remove(os.path.join(folder, f))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("add-user")
    u.add_argument("username")
    u.add_argument("--name", default="")
    u.add_argument("--institution", default="")
    u.add_argument("--admin", action="store_true")
    i = sub.add_parser("import-pairs")
    i.add_argument("csv")
    i.add_argument("--rectified", action="store_true")
    i.add_argument("--period")
    e = sub.add_parser("export")
    e.add_argument("out")
    e.add_argument("--user")
    k = sub.add_parser("add-admin")
    k.add_argument("name")
    k.add_argument("email")
    n = sub.add_parser("new-key")
    n.add_argument("username")
    ib = sub.add_parser("import-batches")
    ib.add_argument("csv")
    ib.add_argument("--size", type=int, default=30)
    ib.add_argument("--agreement", type=float, default=0.15, help="share of batches labelled by several graders")
    ib.add_argument("--graders", type=int, default=3, help="graders per agreement batch")
    ib.add_argument("--link", action="store_true", help="read images from the archive instead of copying them")
    ib.add_argument("--limit", type=int, help="only the first N pairs of each source (a trial)")
    ib.add_argument("--path-from", help=r"start of the image paths in the pool, e.g. 'E:\Masters AI GTU'")
    ib.add_argument("--path-to", help="what it is on this machine, e.g. /srv/archive")
    b = sub.add_parser("backup")
    b.add_argument("--keep", type=int, default=30, help="how many backups to keep (default 30)")
    lk = sub.add_parser("link")
    lk.add_argument("--unfinished", action="store_true", help="also use pairs not marked done yet")
    lk.add_argument("--max-gap-hours", type=float, help="longest time a tomato may be unseen (default 12)")
    sub.add_parser("web-images")
    a = ap.parse_args()

    con = A.connect()
    if a.cmd == "add-user":
        pw = os.environ.get("LABELTOOL_PASSWORD") or getpass.getpass("Password (8+ characters): ")
        uid = A.add_user(con, a.username, pw, a.name, a.institution, a.admin)
        print("added user", a.username, "id", uid)
    elif a.cmd == "import-pairs":
        with open(a.csv, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        n = import_pairs(con, rows, os.path.join(A.data_dir(), "images"), a.rectified, a.period)
        print(f"imported {n} new pairs ({len(rows)} in the list)")
    elif a.cmd == "import-batches":
        with open(a.csv, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if a.path_from is not None:
            rows = [dict(r, left_path=move_path(r["left_path"], a.path_from, a.path_to or ""),
                         right_path=move_path(r["right_path"], a.path_from, a.path_to or "")) for r in rows]
            missing = [r["left_path"] for r in rows if not os.path.exists(r["left_path"])]
            if missing:
                raise SystemExit(f"{len(missing)} images not found after the path change, e.g. {missing[0]}")
        added, new = import_batches(con, rows, os.path.join(A.data_dir(), "images"), a.size, a.agreement, a.graders,
                                    a.link, a.limit)
        kinds = {r["kind"]: r["n"] for r in con.execute("SELECT kind, COUNT(*) AS n FROM batches GROUP BY kind")}
        print(f"imported {added} new pairs; {len(new)} new batches; all batches by kind: {kinds}")
    elif a.cmd == "add-admin":
        uid = A.add_member(con, a.name, a.email, "admin", "active")
        key = A.issue_key(con, uid)
        con.commit()
        print(f"admin {a.name} added. Secret key (shown once, keep it safe):\n{key}")
    elif a.cmd == "new-key":
        r = con.execute("SELECT id, status FROM users WHERE username = ?", (a.username,)).fetchone()
        if r is None or r["status"] != "active":
            raise SystemExit("no active user with that username")
        key = A.issue_key(con, r["id"])
        con.commit()
        print(f"new key for {a.username} (the old one no longer works):\n{key}")
    elif a.cmd == "link":
        import link as LK
        if a.max_gap_hours:
            LK.MAX_GAP_H = a.max_gap_hours
        s = LK.run(con, done_only=not a.unfinished)
        print(f"{s['outlines']} outline sets -> {s['instances']} fruit-in-a-pair -> {s['tracks']} tomatoes "
              f"({s['links']} links, mean confidence {s['mean_confidence']}); {s['tracks_split']} tracks split where "
              f"the choice was unclear, {s['tracks_single']} seen only once; flags: {s['ripeness_flags']} ripeness, "
              f"{s['size_flags']} size")
        for u in s["per_user"]:
            print(f"  {u['user']}: {u['outlines']} outlines, {u['ripeness_flags']} ripeness disagree with the track")
    elif a.cmd == "web-images":
        img_dir = os.path.join(A.data_dir(), "images")
        names = sorted({r[s] for r in con.execute("SELECT left_file, right_file FROM pairs") for s in (0, 1)
                        if r[s] and not os.path.isabs(r[s])})
        made = failed = 0
        for i, name in enumerate(names, 1):
            if A.web_copy(img_dir, name):
                made += 1
            else:
                failed += 1
            if i % 250 == 0:
                print(f"  {i}/{len(names)}", flush=True)
        print(f"{made} screen copies ready in {os.path.join(A.data_dir(), 'web')}; "
              f"{failed} served as the original (missing, broken or already small)")
    elif a.cmd == "backup":
        print("wrote", backup(con, os.path.join(A.data_dir(), "backups"), a.keep))
    elif a.cmd == "export":
        ids = None
        if a.user:
            ids = [con.execute("SELECT id FROM users WHERE username = ?", (a.user,)).fetchone()["id"]]
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(A.build_coco(con, ids), f, indent=1)
        print("wrote", a.out)


if __name__ == "__main__":
    main()
