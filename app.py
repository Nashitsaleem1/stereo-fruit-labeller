#!/usr/bin/env python3
"""Stereo fruit labelling tool (v1).

A small web app for marking tomato fruit on stereo pairs: an ellipse per fruit in the left and the right image,
ripeness, "partly hidden", and a fruit ID that stays the same across days. Several annotators per pair; export to
COCO JSON. Flask + SQLite, Python standard library otherwise.

    python app.py                     # serves on http://127.0.0.1:8000
    LABELTOOL_DATA=/srv/labels python app.py --host 0.0.0.0 --port 8000

Data folder (LABELTOOL_DATA, default ./data): labels.db and images/. Put it behind HTTPS before exposing it; set
LABELTOOL_SECURE_COOKIE=1 there.
"""
import argparse
import functools
import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import time

from flask import Flask, abort, g, jsonify, redirect, request, send_file, send_from_directory

import batches as B
import demo
import link as LK
import mailer
import leaderboard
import pwreset
import suggest

HERE = os.path.dirname(os.path.abspath(__file__))
RIPENESS = ["unripe", "semi-ripe", "fully-ripe"]
SESSION_DAYS = 14
MAX_MARKS = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT, institution TEXT,
  pw_hash TEXT NOT NULL, pw_salt TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, created REAL);
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS pairs (
  id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, taken_at TEXT NOT NULL, period TEXT,
  left_file TEXT NOT NULL, right_file TEXT NOT NULL, width INTEGER, height INTEGER,
  rectified INTEGER NOT NULL DEFAULT 0, source_left TEXT, source_right TEXT);
CREATE TABLE IF NOT EXISTS assignments (
  user_id INTEGER NOT NULL, pair_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'todo', updated REAL,
  PRIMARY KEY (user_id, pair_id));
CREATE TABLE IF NOT EXISTS marks (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, pair_id INTEGER NOT NULL, fruit_id TEXT NOT NULL,
  ripeness TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0, left_json TEXT, right_json TEXT, updated REAL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, user_id INTEGER, pair_id INTEGER, kind TEXT, at REAL, detail TEXT);
CREATE INDEX IF NOT EXISTS marks_up ON marks(user_id, pair_id);
CREATE TABLE IF NOT EXISTS leaves (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, pair_id INTEGER NOT NULL, leaf_id TEXT NOT NULL,
  health TEXT NOT NULL, left_json TEXT, right_json TEXT, updated REAL, created_at REAL,
  draw_ms INTEGER NOT NULL DEFAULT 0, edit_ms INTEGER NOT NULL DEFAULT 0, origin TEXT);
CREATE INDEX IF NOT EXISTS leaves_up ON leaves(user_id, pair_id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""
SKIP_REASONS = {"washed_out": "washed out", "too_dark": "too dark", "blurry": "blurry",
                "person": "person in view", "camera_moved": "camera moved", "other": "other"}
MIGRATIONS = [("assignments", "reason", "TEXT"), ("assignments", "note", "TEXT"),
              ("pairs", "excluded", "INTEGER NOT NULL DEFAULT 0"),
              ("marks", "occlusion", "INTEGER NOT NULL DEFAULT 0"),
              ("assignments", "colour", "TEXT"),   # the annotator's display settings for that pair
              # accounts: role, request/approval state, secret key (stored as a hash), request form answers
              ("users", "role", "TEXT"), ("users", "status", "TEXT NOT NULL DEFAULT 'active'"),
              ("users", "email", "TEXT"), ("users", "key_hash", "TEXT"), ("users", "country", "TEXT"),
              ("users", "background", "TEXT"), ("users", "experience", "TEXT"),
              ("users", "consent_data", "INTEGER NOT NULL DEFAULT 0"), ("users", "consent_ack", "INTEGER NOT NULL DEFAULT 0"),
              ("users", "requested", "REAL"), ("users", "approved", "REAL"), ("users", "approved_by", "INTEGER"),
              # change log: which fruit, and the mark before and after the change
              ("events", "fruit_id", "TEXT"), ("events", "before_json", "TEXT"), ("events", "after_json", "TEXT"),
              # timing per image (this grader) and per fruit
              ("assignments", "first_opened", "REAL"), ("assignments", "opens", "INTEGER NOT NULL DEFAULT 0"),
              ("assignments", "active_ms", "INTEGER NOT NULL DEFAULT 0"), ("assignments", "done_at", "REAL"),
              ("marks", "created_at", "REAL"), ("marks", "draw_ms", "INTEGER NOT NULL DEFAULT 0"),
              ("marks", "edit_ms", "INTEGER NOT NULL DEFAULT 0"), ("marks", "origin", "TEXT"),
              # how a session was opened ("key" or "password"): signing in with a key may set a new password
              ("sessions", "via", "TEXT"),
              # which recording the pair comes from (dec_mar, oct_week, autumn), for batches
              ("pairs", "source", "TEXT"),
              # a view copied from the other image when drawn and not yet moved or checked ("left"/"right")
              ("marks", "unchecked", "TEXT"), ("leaves", "unchecked", "TEXT"),
              # leaderboard: show my name to other labellers (their choice); left out by an admin
              ("users", "board_name", "INTEGER NOT NULL DEFAULT 0"),
              ("users", "board_hidden", "INTEGER NOT NULL DEFAULT 0")]
MAX_MS = 10 * 60 * 1000          # one drawing or editing gesture longer than 10 min is not believable
MAX_ACTIVE_STEP = 120 * 1000     # the page reports active time at least every 30 s; more than 2 min at once is refused

# the change log can only grow: SQLite itself refuses to change or delete a row
LOG_GUARD = """
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
  BEGIN SELECT RAISE(ABORT, 'the change log cannot be edited'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
  BEGIN SELECT RAISE(ABORT, 'the change log cannot be deleted'); END;
"""


def mark_changes(old, new):
    """Compare one annotator's marks on a pair before and after a save.
    Returns (kind, fruit_id, before, after, summary) for every fruit that was added, changed, renamed or deleted."""
    def shape(m):
        return (m.get("left"), m.get("right"))

    def ell(a, b, side):
        if a is None and b is None:
            return []
        if a is None:
            return [f"{side} drawn"]
        if b is None:
            return [f"{side} removed"]
        out = []
        if math.hypot(a["cx"] - b["cx"], a["cy"] - b["cy"]) > 0.5:
            out.append(f"{side} moved")
        if abs(a["rx"] - b["rx"]) > 0.5 or abs(a["ry"] - b["ry"]) > 0.5:
            out.append(f"{side} resized")
        if abs(a["angle"] - b["angle"]) > 0.01:
            out.append(f"{side} turned")
        return out

    o, n = {m["fruit_id"]: m for m in old}, {m["fruit_id"]: m for m in new}
    gone, added = [f for f in o if f not in n], [f for f in n if f not in o]
    out = []
    for f in list(gone):                       # same shapes under a new ID: a rename, not delete + add
        twin = next((a for a in added if shape(n[a]) == shape(o[f])), None)
        if twin:
            gone.remove(f); added.remove(twin)
            out.append(("mark_rename", twin, o[f], n[twin], f"ID {f} → {twin}"))
    for f in gone:
        out.append(("mark_delete", f, o[f], None, "deleted"))
    for f in added:
        out.append(("mark_add", f, None, n[f], "drawn"))
    occ = ("not hidden", "< half hidden", "> half hidden")
    for f in (f for f in n if f in o):
        a, b = o[f], n[f]
        what = ell(a.get("left"), b.get("left"), "left") + ell(a.get("right"), b.get("right"), "right")
        if a["ripeness"] != b["ripeness"]:
            what.append(f"ripeness {a['ripeness']} → {b['ripeness']}")
        if a.get("occlusion", 0) != b.get("occlusion", 0):
            what.append(f"{occ[a.get('occlusion', 0)]} → {occ[b.get('occlusion', 0)]}")
        if a.get("unchecked") != b.get("unchecked"):
            what.append(f"{a['unchecked']} copy checked" if a.get("unchecked") else f"{b['unchecked']} copied from the other image")
        if what:
            out.append(("mark_change", f, a, b, ", ".join(what)))
    return out
ROLES = ("admin", "supervisor", "grader")
BACKGROUNDS = ("student", "researcher", "agronomist", "other")
EXPERIENCE = ("none", "some", "a lot")
# how much of the fruit is hidden; the ellipse is always the whole fruit as the annotator judges it
OCCLUSION = ["none", "less_than_half", "more_than_half"]
USERNAME_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


# ---------------------------------------------------------------- storage

def data_dir():
    return os.path.abspath(os.environ.get("LABELTOOL_DATA", os.path.join(HERE, "data")))


def connect(path=None):
    path = path or os.path.join(data_dir(), "labels.db")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    con.executescript(B.SCHEMA)
    con.executescript(LK.SCHEMA)
    for table, col, decl in MIGRATIONS:          # add columns to databases made by an older version
        if col not in {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            if (table, col) == ("marks", "occlusion"):   # the old single tick becomes "less than half"
                con.execute("UPDATE marks SET occlusion = 1 WHERE hidden = 1")
    con.execute("UPDATE users SET role = CASE WHEN is_admin = 1 THEN 'admin' ELSE 'grader' END WHERE role IS NULL")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_key ON users(key_hash)")
    con.execute("CREATE INDEX IF NOT EXISTS events_at ON events(at)")
    con.executescript(LOG_GUARD)
    con.commit()
    return con


def new_key():
    """A secret login key: long and random, so a fast hash is enough to store it."""
    return "tl-" + secrets.token_urlsafe(24)


def key_hash(key):
    return hashlib.sha256(key.strip().encode()).hexdigest()


def issue_key(con, user_id):
    """Give the user a new key (the old one stops working) and return it. It is shown once and not stored."""
    key = new_key()
    con.execute("UPDATE users SET key_hash = ? WHERE id = ?", (key_hash(key), user_id))
    con.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    return key


def add_member(con, name, email, role="grader", status="active", **info):
    """An account that signs in with a secret key. The username is a neutral id (a007), so exports and the paper
    never show names or emails."""
    if role not in ROLES:
        raise ValueError("role must be admin, supervisor or grader")
    tmp = "new-" + secrets.token_hex(6)
    con.execute("INSERT INTO users (username, name, email, institution, country, background, experience, consent_data, "
                "consent_ack, pw_hash, pw_salt, is_admin, role, status, created, requested) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?, ?, ?)",
                (tmp, name, email.lower(), info.get("institution", ""), info.get("country", ""),
                 info.get("background", ""), info.get("experience", ""), int(bool(info.get("consent_data"))),
                 int(bool(info.get("consent_ack"))), int(role == "admin"), role, status, time.time(), time.time()))
    uid = con.execute("SELECT id FROM users WHERE username = ?", (tmp,)).fetchone()["id"]
    con.execute("UPDATE users SET username = ? WHERE id = ?", (f"a{uid:03d}", uid))
    return uid


EMAIL_OK = __import__("re").compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

PREFETCH_PAIRS = 2    # the label page loads the next pairs' images in the background while one is worked on
WEB_QUALITY = 80      # JPEG quality of the screen copies; at 2x zoom it looks the same as the original


def web_copy(img_dir, name):
    """Path of the lighter screen copy of an image in img_dir (made once, kept in <data>/web/), or None if it
    cannot be made. Same width and height as the original, so every mark stays in the same pixel place."""
    src = os.path.join(img_dir, name)
    dst = os.path.join(os.path.dirname(os.path.abspath(img_dir)), "web", name)
    try:
        if os.path.isfile(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            return dst
        from PIL import Image
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = f"{dst}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        with Image.open(src) as im:
            im.convert("RGB").save(tmp, "JPEG", quality=WEB_QUALITY, optimize=True, progressive=True)
        if os.path.getsize(tmp) >= os.path.getsize(src):        # already small: keep the original
            os.remove(tmp)
            return None
        os.replace(tmp, dst)
        return dst
    except Exception:          # a broken or missing file: fall back to the original (or its 404)
        try:
            os.remove(tmp)
        except Exception:
            pass
        return None


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()
    return h, salt


def password_problem(password, user=None):
    """Why a new password is not acceptable, or None."""
    if not isinstance(password, str) or len(password) < 8:
        return "the password needs at least 8 characters"
    if len(password) > 200:
        return "the password is too long"
    if user and password.strip().lower() in {(user.get("username") or "").lower(), (user.get("email") or "").lower()}:
        return "the password cannot be your username or email"
    return None


def set_password(con, user_id, password):
    h, salt = hash_password(password)
    con.execute("UPDATE users SET pw_hash = ?, pw_salt = ? WHERE id = ?", (h, salt, user_id))


def get_setting(con, key, default=None):
    r = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(con, key, value):
    con.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value))
    con.commit()


def add_user(con, username, password, name="", institution="", is_admin=False):
    if not (3 <= len(username) <= 32) or not set(username) <= USERNAME_OK:
        raise ValueError("username must be 3 to 32 letters, digits, dots, dashes or underscores")
    if len(password) < 8:
        raise ValueError("password must have at least 8 characters")
    h, s = hash_password(password)
    con.execute("INSERT INTO users (username, name, institution, pw_hash, pw_salt, is_admin, role, status, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                (username, name, institution, h, s, int(is_admin), "admin" if is_admin else "grader", time.time()))
    con.commit()
    return con.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()["id"]


def assign(con, user_id, pair_ids):
    con.executemany("INSERT OR IGNORE INTO assignments (user_id, pair_id, updated) VALUES (?, ?, ?)",
                    [(user_id, p, time.time()) for p in pair_ids])
    con.commit()


# ---------------------------------------------------------------- validation

def clean_ellipse(e, w, h):
    if e is None:
        return None
    try:
        out = {k: float(e[k]) for k in ("cx", "cy", "rx", "ry", "angle")}
    except (KeyError, TypeError, ValueError):
        raise ValueError("ellipse needs cx, cy, rx, ry, angle")
    if not all(math.isfinite(v) for v in out.values()):
        raise ValueError("ellipse values must be finite")
    if not (0 < out["rx"] <= max(w, h) and 0 < out["ry"] <= max(w, h)):
        raise ValueError("ellipse radii out of range")
    if not (-w <= out["cx"] <= 2 * w and -h <= out["cy"] <= 2 * h):
        raise ValueError("ellipse centre out of range")
    return out


def clean_colour(raw, w, h):
    """Display settings for one pair: white balance mode, brightness, white-card points. Display only."""
    if not isinstance(raw, dict):
        raise ValueError("colour must be an object")
    mode = raw.get("mode", "none")
    if mode not in ("none", "auto", "pick"):
        raise ValueError("mode must be none, auto or pick")
    try:
        bright = int(raw.get("bright", 0))
    except (TypeError, ValueError):
        raise ValueError("bright must be a number")
    if not -100 <= bright <= 100:
        raise ValueError("bright must be between -100 and 100")
    points = {}
    for side in ("left", "right"):
        p = (raw.get("points") or {}).get(side)
        if p is None:
            points[side] = None
            continue
        try:
            x, y = float(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            raise ValueError("points must be [x, y]")
        if not (0 <= x <= w and 0 <= y <= h):
            raise ValueError("point outside the image")
        points[side] = [round(x, 1), round(y, 1)]
    return dict(mode=mode, bright=bright, points=points)


def clean_marks(raw, w, h):
    if not isinstance(raw, list) or len(raw) > MAX_MARKS:
        raise ValueError("marks must be a list")
    out, seen = [], set()
    for m in raw:
        if not isinstance(m, dict):
            raise ValueError("each mark must be an object")
        fid = str(m.get("fruit_id", "")).strip()
        if not fid or len(fid) > 16:
            raise ValueError("fruit_id must be 1 to 16 characters")
        if fid in seen:
            raise ValueError(f"fruit_id {fid} used twice in this pair")
        seen.add(fid)
        if m.get("ripeness") not in RIPENESS:
            raise ValueError("ripeness must be one of " + ", ".join(RIPENESS))
        occ = m.get("occlusion", 1 if m.get("hidden") else 0)
        if occ not in (0, 1, 2):
            raise ValueError("occlusion must be 0 (none), 1 (less than half) or 2 (more than half)")
        left, right = clean_ellipse(m.get("left"), w, h), clean_ellipse(m.get("right"), w, h)
        if left is None and right is None:
            continue
        timing = {}
        for k in ("draw_ms", "edit_ms"):
            try:
                timing[k] = max(0, min(int(m.get(k) or 0), MAX_MS * 20))
            except (TypeError, ValueError):
                raise ValueError(f"{k} must be a number of milliseconds")
        origin = m.get("origin") if m.get("origin") in ("drawn", "copied", "ai") else None
        unchecked = m.get("unchecked") if m.get("unchecked") in ("left", "right") else None
        if unchecked and (left if unchecked == "left" else right) is None:
            unchecked = None
        out.append(dict(fruit_id=fid, ripeness=m["ripeness"], occlusion=occ, hidden=occ > 0, left=left, right=right,
                        origin=origin, unchecked=unchecked, **timing))
    return out


# ---------------------------------------------------------------- leaves (rotated boxes with a health score)
# A leaf box is 5 numbers: centre cx, cy, width w, height h (pixels) and angle (radians), in each image.
LEAF_HEALTH_DEFAULT = ["healthy", "disease starting", "dead"]   # placeholder until the plant expert's classes; editable by admin


def leaf_classes(con):
    v = get_setting(con, "leaf_classes")
    return json.loads(v) if v else list(LEAF_HEALTH_DEFAULT)


def clean_box(b, w, h):
    if b is None:
        return None
    try:
        out = {k: float(b[k]) for k in ("cx", "cy", "w", "h", "angle")}
    except (KeyError, TypeError, ValueError):
        raise ValueError("a leaf box needs cx, cy, w, h, angle")
    if not all(math.isfinite(v) for v in out.values()):
        raise ValueError("leaf box values must be finite")
    if not (0 < out["w"] <= 2 * max(w, h) and 0 < out["h"] <= 2 * max(w, h)):
        raise ValueError("leaf box size out of range")
    if not (-w <= out["cx"] <= 2 * w and -h <= out["cy"] <= 2 * h):
        raise ValueError("leaf box centre out of range")
    return out


def clean_leaves(raw, w, h, classes):
    if not isinstance(raw, list) or len(raw) > MAX_MARKS:
        raise ValueError("leaves must be a list")
    out, seen = [], set()
    for m in raw:
        if not isinstance(m, dict):
            raise ValueError("each leaf must be an object")
        lid = str(m.get("leaf_id", "")).strip()
        if not lid or len(lid) > 16:
            raise ValueError("leaf_id must be 1 to 16 characters")
        if lid in seen:
            raise ValueError(f"leaf_id {lid} used twice in this pair")
        seen.add(lid)
        if m.get("health") not in classes:
            raise ValueError("health must be one of " + ", ".join(classes))
        left, right = clean_box(m.get("left"), w, h), clean_box(m.get("right"), w, h)
        if left is None and right is None:
            continue
        timing = {}
        for k in ("draw_ms", "edit_ms"):
            try:
                timing[k] = max(0, min(int(m.get(k) or 0), MAX_MS * 20))
            except (TypeError, ValueError):
                raise ValueError(f"{k} must be a number of milliseconds")
        origin = m.get("origin") if m.get("origin") in ("drawn", "copied") else None
        unchecked = m.get("unchecked") if m.get("unchecked") in ("left", "right") else None
        if unchecked and (left if unchecked == "left" else right) is None:
            unchecked = None
        out.append(dict(leaf_id=lid, health=m["health"], left=left, right=right, origin=origin, unchecked=unchecked,
                        **timing))
    return out


def leaf_changes(old, new):
    """Like mark_changes, for leaf boxes: (kind, leaf_id, before, after, summary) per changed leaf."""
    def geo(a, b, side):
        if a is None and b is None:
            return []
        if a is None:
            return [f"{side} drawn"]
        if b is None:
            return [f"{side} removed"]
        out = []
        if math.hypot(a["cx"] - b["cx"], a["cy"] - b["cy"]) > 0.5:
            out.append(f"{side} moved")
        if abs(a["w"] - b["w"]) > 0.5 or abs(a["h"] - b["h"]) > 0.5:
            out.append(f"{side} resized")
        if abs(a["angle"] - b["angle"]) > 0.01:
            out.append(f"{side} turned")
        return out

    o, n = {m["leaf_id"]: m for m in old}, {m["leaf_id"]: m for m in new}
    gone, added = [f for f in o if f not in n], [f for f in n if f not in o]
    out = []
    for f in list(gone):
        twin = next((a for a in added if (n[a].get("left"), n[a].get("right")) == (o[f].get("left"), o[f].get("right"))), None)
        if twin:
            gone.remove(f); added.remove(twin)
            out.append(("leaf_rename", twin, o[f], n[twin], f"ID {f} → {twin}"))
    out += [("leaf_delete", f, o[f], None, "deleted") for f in gone]
    out += [("leaf_add", f, None, n[f], "drawn") for f in added]
    for f in (f for f in n if f in o):
        a, b = o[f], n[f]
        what = geo(a.get("left"), b.get("left"), "left") + geo(a.get("right"), b.get("right"), "right")
        if a["health"] != b["health"]:
            what.append(f"health {a['health']} → {b['health']}")
        if a.get("unchecked") != b.get("unchecked"):
            what.append(f"{a['unchecked']} copy checked" if a.get("unchecked") else f"{b['unchecked']} copied from the other image")
        if what:
            out.append(("leaf_change", f, a, b, ", ".join(what)))
    return out


def box_corners(b):
    c, s = math.cos(b["angle"]), math.sin(b["angle"])
    pts = []
    for u, v in ((1, 1), (1, -1), (-1, -1), (-1, 1)):
        x, y = u * b["w"] / 2, v * b["h"] / 2
        pts += [round(b["cx"] + x * c - y * s, 2), round(b["cy"] + x * s + y * c, 2)]
    return pts


# ---------------------------------------------------------------- COCO export

def ellipse_polygon(e, n=36):
    c, s = math.cos(e["angle"]), math.sin(e["angle"])
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        x, y = e["rx"] * math.cos(t), e["ry"] * math.sin(t)
        pts += [round(e["cx"] + x * c - y * s, 2), round(e["cy"] + x * s + y * c, 2)]
    return pts


def link_attrs(r):
    """The linking run's view of one outline set: its tomato (track) ID, how sure the link is, flags and the
    track's ripeness (forward-only); the annotator's own labels are never changed."""
    if r is None:
        return {}
    return dict(track_id=r["track_id"], link_confidence=r["confidence"], link_flags=json.loads(r["flags"] or "[]"),
                ripeness_track=r["ripeness_track"])


def build_coco(con, user_ids=None):
    users = {r["id"]: dict(r) for r in con.execute("SELECT id, username, name, institution FROM users")}
    pairs = list(con.execute("SELECT * FROM pairs ORDER BY taken_at"))
    q = "SELECT * FROM marks"
    args = ()
    if user_ids:
        q += " WHERE user_id IN (%s)" % ",".join("?" * len(user_ids))
        args = tuple(user_ids)
    marks = list(con.execute(q + " ORDER BY pair_id, user_id, fruit_id", args))
    # global tomato IDs from the last linking run (link.py); empty until it has run
    links = {(r["user_id"], r["pair_id"], r["fruit_id"]): r for r in con.execute("SELECT * FROM links")}
    images, img_id = [], {}
    for p in pairs:
        for side in ("left", "right"):
            img_id[(p["id"], side)] = len(images) + 1
            images.append(dict(id=len(images) + 1, file_name=p[f"{side}_file"], width=p["width"], height=p["height"],
                               pair_key=p["key"], side=side, taken_at=p["taken_at"], period=p["period"],
                               rectified=bool(p["rectified"])))
    skips = {}
    for r in con.execute("SELECT a.pair_id, a.user_id, u.username, a.reason, a.note FROM assignments a "
                         "JOIN users u ON u.id = a.user_id WHERE a.status = 'skipped'"):
        if not user_ids or r["user_id"] in user_ids:
            skips.setdefault(r["pair_id"], []).append(dict(annotator=r["username"], reason=r["reason"], note=r["note"]))
    for im in images:
        pid = next(p["id"] for p in pairs if p["key"] == im["pair_key"])
        im["excluded"] = bool(next(p["excluded"] for p in pairs if p["id"] == pid))
        im["skipped_by"] = skips.get(pid, [])
    classes = leaf_classes(con)
    cats = [dict(id=i + 1, name=r, supercategory="tomato") for i, r in enumerate(RIPENESS)]
    cats += [dict(id=len(RIPENESS) + i + 1, name=c, supercategory="leaf") for i, c in enumerate(classes)]
    anns = []
    for m in marks:
        ids = {}
        for side in ("left", "right"):
            e = json.loads(m[f"{side}_json"]) if m[f"{side}_json"] else None
            if e is None:
                continue
            poly = ellipse_polygon(e)
            xs, ys = poly[0::2], poly[1::2]
            ann = dict(id=len(anns) + 1, image_id=img_id[(m["pair_id"], side)],
                       category_id=RIPENESS.index(m["ripeness"]) + 1,
                       bbox=[round(min(xs), 2), round(min(ys), 2), round(max(xs) - min(xs), 2), round(max(ys) - min(ys), 2)],
                       segmentation=[poly], area=round(math.pi * e["rx"] * e["ry"], 2), iscrowd=0,
                       attributes=dict(fruit_id=m["fruit_id"], hidden=bool(m["hidden"]),
                                       occlusion=OCCLUSION[m["occlusion"]], ellipse=e, side=side,
                                       created_at=m["created_at"], draw_ms=m["draw_ms"], edit_ms=m["edit_ms"],
                                       origin=m["origin"], unchecked_copy=m["unchecked"] == side,
                                       annotator=users.get(m["user_id"], {}).get("username"),
                                       **link_attrs(links.get((m["user_id"], m["pair_id"], m["fruit_id"])))))
            anns.append(ann)
            ids[side] = ann["id"]
        if len(ids) == 2:
            anns[ids["left"] - 1]["attributes"]["stereo_partner"] = ids["right"]
            anns[ids["right"] - 1]["attributes"]["stereo_partner"] = ids["left"]
    lq = "SELECT * FROM leaves" + (" WHERE user_id IN (%s)" % ",".join("?" * len(user_ids)) if user_ids else "")
    for m in con.execute(lq + " ORDER BY pair_id, user_id, leaf_id", tuple(user_ids or ())):
        ids = {}
        for side in ("left", "right"):
            b = json.loads(m[f"{side}_json"]) if m[f"{side}_json"] else None
            if b is None:
                continue
            poly = box_corners(b)
            xs, ys = poly[0::2], poly[1::2]
            cat = len(RIPENESS) + 1 + (classes.index(m["health"]) if m["health"] in classes else len(classes))
            ann = dict(id=len(anns) + 1, image_id=img_id[(m["pair_id"], side)], category_id=cat,
                       bbox=[round(min(xs), 2), round(min(ys), 2), round(max(xs) - min(xs), 2), round(max(ys) - min(ys), 2)],
                       segmentation=[poly], area=round(b["w"] * b["h"], 2), iscrowd=0,
                       attributes=dict(kind="leaf", leaf_id=m["leaf_id"], health=m["health"], rbox=b, side=side,
                                       created_at=m["created_at"], draw_ms=m["draw_ms"], edit_ms=m["edit_ms"],
                                       origin=m["origin"], unchecked_copy=m["unchecked"] == side,
                                       annotator=users.get(m["user_id"], {}).get("username")))
            anns.append(ann)
            ids[side] = ann["id"]
        if len(ids) == 2:
            anns[ids["left"] - 1]["attributes"]["stereo_partner"] = ids["right"]
            anns[ids["right"] - 1]["attributes"]["stereo_partner"] = ids["left"]
    return dict(info=dict(description="Stereo tomato labels", version="1", date_created=time.strftime("%Y-%m-%d")),
                images=images, categories=cats, annotations=anns,
                annotators=[dict(username=u["username"], institution=u["institution"]) for u in users.values()
                            if not user_ids or u["id"] in user_ids])


# ---------------------------------------------------------------- web app

class Limiter:
    """Counts failures per client address in memory (lost on restart, which is fine for this purpose)."""
    def __init__(self):
        self.hits = {}

    def hit(self, what, who):
        self.hits.setdefault((what, who), []).append(time.time())

    def blocked(self, what, who, limit=10, window=900):
        now = time.time()
        recent = [t for t in self.hits.get((what, who), []) if now - t < window]
        self.hits[(what, who)] = recent
        return len(recent) >= limit


def create_app(db_path=None):
    app = Flask(__name__, static_folder=None)
    app.config["DB_PATH"] = db_path or os.path.join(data_dir(), "labels.db")
    app.config["IMG_DIR"] = os.path.join(os.path.dirname(app.config["DB_PATH"]), "images")
    secure = os.environ.get("LABELTOOL_SECURE_COOKIE") == "1"
    static = os.path.join(HERE, "static")
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024      # no request body bigger than 1 MB (marks are a few KB)
    if os.environ.get("LABELTOOL_BEHIND_PROXY") == "1":
        # behind a reverse proxy (Caddy, nginx): take the client address and https from its headers.
        # Only switch this on behind a proxy, otherwise anyone could fake their address.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    limiter = Limiter()

    def db():
        if "db" not in g:
            g.db = connect(app.config["DB_PATH"])
        return g.db

    @app.after_request
    def no_stale_pages(resp):
        # pages, scripts and API answers: the browser must check for a newer version every time
        # (otherwise it may keep an old label.js after an update); images keep their own cache header
        if not request.path.startswith("/img/"):
            resp.headers["Cache-Control"] = "no-cache"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        if secure:
            resp.headers["Strict-Transport-Security"] = "max-age=31536000"
        return resp

    @app.get("/healthz")
    def healthz():
        """For the server's monitoring: the app answers and the database opens."""
        db().execute("SELECT 1").fetchone()
        return jsonify(ok=True)

    @app.teardown_appcontext
    def close(_):
        c = g.pop("db", None)
        if c is not None:
            c.close()

    def current_user():
        tok = request.cookies.get("lt_session")
        if not tok:
            return None
        r = db().execute("SELECT u.*, s.via AS session_via FROM sessions s JOIN users u ON u.id = s.user_id "
                         "WHERE s.token = ? AND s.expires > ? AND u.status = 'active'", (tok, time.time())).fetchone()
        return dict(r) if r else None

    def login_required(admin=False, roles=None):
        """admin=True: admins only. roles=(...): any of these roles."""
        allowed = ("admin",) if admin else roles

        def deco(f):
            @functools.wraps(f)
            def wrapper(*a, **kw):
                u = current_user()
                if u is None:
                    return jsonify(error="not logged in"), 401
                if allowed and u["role"] not in allowed:
                    return jsonify(error="not allowed for your role"), 403
                g.user = u
                return f(*a, **kw)
            return wrapper
        return deco

    def json_body():
        if not request.is_json:   # also blocks plain cross-site form posts
            abort(415)
        return request.get_json(silent=True) or {}

    def log(kind, pair_id=None, detail=""):
        db().execute("INSERT INTO events (user_id, pair_id, kind, at, detail) VALUES (?, ?, ?, ?, ?)",
                     (g.user["id"] if "user" in g else None, pair_id, kind, time.time(), detail))

    def user_pairs(uid):
        return [dict(r) for r in db().execute(
            "SELECT p.*, a.status, a.reason, a.note, a.colour, a.active_ms FROM assignments a JOIN pairs p ON p.id = a.pair_id "
            "WHERE a.user_id = ? AND p.excluded = 0 ORDER BY p.taken_at", (uid,))]

    def marks_for(uid, pid):
        return [dict(fruit_id=r["fruit_id"], ripeness=r["ripeness"], hidden=bool(r["hidden"]), occlusion=r["occlusion"],
                     left=json.loads(r["left_json"]) if r["left_json"] else None,
                     right=json.loads(r["right_json"]) if r["right_json"] else None,
                     created_at=r["created_at"], draw_ms=r["draw_ms"], edit_ms=r["edit_ms"], origin=r["origin"],
                     unchecked=r["unchecked"])
                for r in db().execute("SELECT * FROM marks WHERE user_id = ? AND pair_id = ? ORDER BY fruit_id",
                                      (uid, pid))]

    def leaves_for(uid, pid):
        return [dict(leaf_id=r["leaf_id"], health=r["health"],
                     left=json.loads(r["left_json"]) if r["left_json"] else None,
                     right=json.loads(r["right_json"]) if r["right_json"] else None,
                     created_at=r["created_at"], draw_ms=r["draw_ms"], edit_ms=r["edit_ms"], origin=r["origin"],
                     unchecked=r["unchecked"])
                for r in db().execute("SELECT * FROM leaves WHERE user_id = ? AND pair_id = ? ORDER BY leaf_id",
                                      (uid, pid))]

    def handover(uid, p):
        """The start of a batch: the marks on the pair just before the batch (same camera period), from whoever
        labelled it, so this grader carries on with the same fruit IDs. In an agreement batch only the IDs and
        centres are given (no outlines, ripeness or health), so the graders still judge everything themselves.
        Never marks of a pair inside the grader's own batch: in an agreement batch those belong to the other graders."""
        b = db().execute("SELECT b.* FROM claims c JOIN batches b ON b.id = c.batch_id JOIN batch_pairs bp "
                         "ON bp.batch_id = b.id WHERE c.user_id = ? AND c.status IN ('open', 'done') AND bp.pair_id = ? "
                         "ORDER BY c.claimed_at DESC LIMIT 1", (uid, p["id"])).fetchone()
        if b is None or b["kind"] == "training":
            return None
        before = db().execute("SELECT * FROM pairs WHERE source IS ? AND period IS ? AND taken_at < ? AND excluded = 0 "
                              "ORDER BY taken_at DESC LIMIT 3", (b["source"], b["period"], b["first_taken"])).fetchall()
        for q in before:
            who = db().execute(
                "SELECT a.user_id FROM assignments a WHERE a.pair_id = ? AND a.user_id != ? AND a.status != 'skipped' "
                "AND (EXISTS (SELECT 1 FROM marks m WHERE m.pair_id = a.pair_id AND m.user_id = a.user_id) OR "
                "     EXISTS (SELECT 1 FROM leaves l WHERE l.pair_id = a.pair_id AND l.user_id = a.user_id)) "
                "ORDER BY a.status = 'done' DESC, (SELECT COUNT(*) FROM marks m WHERE m.pair_id = a.pair_id "
                "AND m.user_id = a.user_id) DESC, a.updated DESC LIMIT 1", (q["id"], uid)).fetchone()
            if who is None:
                continue
            m, lv = marks_for(who["user_id"], q["id"]), leaves_for(who["user_id"], q["id"])
            ids_only = b["kind"] == "agreement"
            if ids_only:
                def centre(e):
                    return dict(cx=e["cx"], cy=e["cy"]) if e else None
                m = [dict(fruit_id=x["fruit_id"], left=centre(x["left"]), right=centre(x["right"])) for x in m]
                lv = [dict(leaf_id=x["leaf_id"], left=centre(x["left"]), right=centre(x["right"])) for x in lv]
            return dict(id=None, taken_at=q["taken_at"], marks=m, leaves=lv, handover=True, ids_only=ids_only)
        return None

    # pages
    @app.get("/")
    def index():
        return redirect("/tasks" if current_user() else "/login")

    for page in ("login", "signup", "tasks", "label", "admin", "review", "guide", "account"):
        app.add_url_rule(f"/{page}", page, functools.partial(send_from_directory, static, f"{page}.html"))

    demo.register(app, current_user, limiter, os.path.join(os.path.dirname(app.config["DB_PATH"]), "demo"), secure)

    def full_images(p, u):
        """The original left and right files of a pair, if this user may see it (as for /img)."""
        if u["role"] not in ("admin", "supervisor") and db().execute(
                "SELECT 1 FROM assignments WHERE pair_id = ? AND user_id = ?", (p["id"], u["id"])).fetchone() is None:
            return None
        return tuple(f if os.path.isabs(f) else os.path.join(app.config["IMG_DIR"], f)
                     for f in (p["left_file"], p["right_file"]))

    leaderboard.register(app, db, login_required, get_setting, set_setting, log)
    suggest.register(app, db, login_required, get_setting, set_setting, log, full_images,
                     os.path.join(os.path.dirname(app.config["DB_PATH"]), "demo"))

    @app.get("/static/<path:name>")
    def static_file(name):
        return send_from_directory(static, name)

    # auth
    STATUS_MSG = {"pending": "your request is waiting for approval", "rejected": "your request was not approved",
                  "disabled": "this account is switched off; ask the admin"}

    @app.post("/api/login")
    def api_login():
        """Sign in with email (or username) and password, or with a secret key."""
        if limiter.blocked("login", request.remote_addr, limit=30):    # 30 wrong tries per address in 15 min
            return jsonify(error="too many wrong attempts; wait 15 minutes"), 429
        b = json_body()
        if b.get("key"):
            r = db().execute("SELECT * FROM users WHERE key_hash = ?", (key_hash(str(b["key"])),)).fetchone()
            bad = "this key is not valid"
        else:
            who = str(b.get("username", "")).strip()
            if "@" in who:     # the same email can belong to an old rejected request: prefer the live account
                r = db().execute("SELECT * FROM users WHERE email = ? ORDER BY (status = 'active') DESC, "
                                 "(status = 'pending') DESC, id DESC LIMIT 1", (who.lower(),)).fetchone()
            else:
                r = db().execute("SELECT * FROM users WHERE username = ?", (who,)).fetchone()
            if r is not None and not (r["pw_hash"] and hmac.compare_digest(
                    hash_password(str(b.get("password", "")), r["pw_salt"])[0], r["pw_hash"])):
                r = None
            bad = "wrong email or password" if "@" in who else "wrong username or password"
        if r is None:
            limiter.hit("login", request.remote_addr)
            time.sleep(0.5)
            return jsonify(error=bad), 401
        if r["status"] != "active":
            return jsonify(error=STATUS_MSG.get(r["status"], "account not active")), 403
        db().execute("INSERT INTO events (user_id, kind, at) VALUES (?, 'login', ?)", (r["id"], time.time()))
        return start_session(r["id"], r["username"], r["role"], via="key" if b.get("key") else "password",
                             has_password=bool(r["pw_hash"]))

    def start_session(user_id, username, role, via="password", **extra):
        tok = secrets.token_urlsafe(32)
        db().execute("INSERT INTO sessions (token, user_id, expires, via) VALUES (?, ?, ?, ?)",
                     (tok, user_id, time.time() + SESSION_DAYS * 86400, via))
        db().commit()
        resp = jsonify(username=username, role=role, is_admin=role == "admin", **extra)
        resp.set_cookie("lt_session", tok, httponly=True, samesite="Lax", secure=secure,
                        max_age=SESSION_DAYS * 86400)
        return resp

    def requests_open():
        return get_setting(db(), "signup_mode", "closed") != "closed"

    # email: the admin gets each request with a link to approve or reject it (see mailer.py)
    DECIDE_DAYS = 14

    def link_secret():
        s = get_setting(db(), "mail_link_secret")
        if not s:
            s = secrets.token_hex(32)
            set_setting(db(), "mail_link_secret", s)
        return s

    pwreset.register(app, db, limiter, static, json_body, link_secret, password_problem, set_password)

    def decide_token(uid):
        exp = int(time.time()) + DECIDE_DAYS * 86400
        msg = f"{uid}-{exp}"
        return msg + "-" + hmac.new(link_secret().encode(), msg.encode(), hashlib.sha256).hexdigest()[:40]

    def decide_target(token):
        """The pending-request user a link points to, or None if the link is wrong or too old."""
        parts = str(token).split("-")
        if len(parts) != 3 or not parts[0].isdigit() or not parts[1].isdigit():
            return None
        msg = f"{parts[0]}-{parts[1]}"
        good = hmac.new(link_secret().encode(), msg.encode(), hashlib.sha256).hexdigest()[:40]
        if not hmac.compare_digest(good, parts[2]) or int(parts[1]) < time.time():
            return None
        return db().execute("SELECT * FROM users WHERE id = ?", (int(parts[0]),)).fetchone()

    def mail_request_to_admin(uid):
        u = db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        url = mailer.public_url()
        mailer.send(
            mailer.admin_email(), f"Access request: {u['name']} ({u['institution']})",
            f"Someone asked to join the tomato labelling tool.\n\n"
            f"  Name:        {u['name']}\n  Email:       {u['email']}\n  Institution: {u['institution']}\n"
            f"  Country:     {u['country']}\n  Background:  {u['background']}\n  Experience:  {u['experience']}\n"
            f"  Thanks by name: {'yes' if u['consent_ack'] else 'no'}\n\n"
            f"Approve or reject:\n{url}/decide/{decide_token(uid)}\n\n"
            f"The link works for {DECIDE_DAYS} days. You can also decide on the admin page: {url}/admin\n"
            f"Reply to this email to write to {u['name']} directly.\n",
            reply_to=u["email"])

    def mail_decision_to_person(uid, approved):
        u = db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        url = mailer.public_url()
        if approved:
            how_en = (f"Sign in at {url}/login with your email and the password you chose." if u["pw_hash"] else
                      "The project team will send you your sign-in key.")
            how_tr = (f"{url}/login adresinden e-postanız ve seçtiğiniz şifreyle giriş yapın." if u["pw_hash"] else
                      "Proje ekibi size giriş anahtarınızı gönderecek.")
            return mailer.send(u["email"], "Your access is approved / Erişiminiz onaylandı",
                        f"Hello {u['name']},\n\nYour access to the tomato labelling tool is approved. {how_en}\n"
                        f"Before you start, please read the guide: {url}/guide\n\n"
                        f"Merhaba {u['name']},\n\nDomates etiketleme aracına erişiminiz onaylandı. {how_tr}\n"
                        f"Başlamadan önce lütfen rehberi okuyun: {url}/guide\n",
                        reply_to=mailer.admin_email())
        else:
            return mailer.send(u["email"], "Your access request / Erişim başvurunuz",
                        f"Hello {u['name']},\n\nYour request for the tomato labelling tool was not approved. "
                        f"If you think this is a mistake, reply to this email.\n\n"
                        f"Merhaba {u['name']},\n\nDomates etiketleme aracı için başvurunuz onaylanmadı. "
                        f"Bir hata olduğunu düşünüyorsanız bu e-postayı yanıtlayın.\n",
                        reply_to=mailer.admin_email())

    def approve_request(uid, role, by=None):
        db().execute("UPDATE users SET status = 'active', role = ?, is_admin = ?, approved = ?, approved_by = ? "
                     "WHERE id = ?", (role, int(role == "admin"), time.time(), by, uid))
        key = issue_key(db(), uid)
        log("approve", None, f"{uid} {role}" + ("" if by else " by email link"))
        db().commit()
        g.emailed = mail_decision_to_person(uid, True)
        return key

    def reject_request(uid, by=None):
        db().execute("UPDATE users SET status = 'rejected' WHERE id = ?", (uid,))
        log("reject", None, str(uid) + ("" if by else " by email link"))
        db().commit()
        g.emailed = mail_decision_to_person(uid, False)

    @app.get("/decide/<token>")
    def decide_page(token):
        return send_from_directory(static, "decide.html")

    @app.get("/api/decide/<token>")
    def api_decide_get(token):
        if limiter.blocked("decide", request.remote_addr, limit=30, window=3600):
            return jsonify(error="too many tries; wait an hour"), 429
        u = decide_target(token)
        if u is None:
            limiter.hit("decide", request.remote_addr)
            return jsonify(error="this link is not valid or has expired; use the admin page"), 404
        return jsonify(name=u["name"], email=u["email"], institution=u["institution"], country=u["country"],
                       background=u["background"], experience=u["experience"], thanks=bool(u["consent_ack"]),
                       requested=u["requested"], status=u["status"], role=u["role"], username=u["username"])

    @app.post("/api/decide/<token>")
    def api_decide_post(token):
        if limiter.blocked("decide", request.remote_addr, limit=30, window=3600):
            return jsonify(error="too many tries; wait an hour"), 429
        b = json_body()
        u = decide_target(token)
        if u is None:
            limiter.hit("decide", request.remote_addr)
            return jsonify(error="this link is not valid or has expired; use the admin page"), 404
        if u["status"] != "pending":
            return jsonify(error=f"already decided: this request is {u['status']}"), 409
        if b.get("action") == "approve":
            role = b.get("role", "grader")
            if role not in ("grader", "supervisor"):      # admins are made on the admin page, never from an email
                return jsonify(error="role must be grader or supervisor"), 400
            approve_request(u["id"], role)
            return jsonify(ok=True, status="active", role=role, emailed=bool(g.emailed))
        if b.get("action") == "reject":
            reject_request(u["id"])
            return jsonify(ok=True, status="rejected", emailed=bool(g.emailed))
        return jsonify(error="action must be approve or reject"), 400

    @app.get("/api/signup")
    def api_signup_open():
        return jsonify(open=requests_open(), backgrounds=BACKGROUNDS, experience=EXPERIENCE)

    @app.post("/api/signup")
    def api_signup():
        """Request an account. With the right invite code it is approved at once and the key is shown;
        without one it waits for the admin."""
        if not requests_open():
            return jsonify(error="requests are closed; ask the project team"), 403
        # many students can share one university address: count only accepted requests, 20 per hour
        if limiter.blocked("request", request.remote_addr, limit=20, window=3600):
            return jsonify(error="too many requests from this network; try again later"), 429
        b = json_body()
        f = {k: str(b.get(k, "")).strip()[:120] for k in ("name", "email", "institution", "country", "background",
                                                          "experience", "code")}
        if not f["name"] or not f["institution"] or not f["country"]:
            return jsonify(error="name, institution and country are needed"), 400
        if not EMAIL_OK.match(f["email"]):
            return jsonify(error="please give a valid email address"), 400
        if f["background"] not in BACKGROUNDS or f["experience"] not in EXPERIENCE:
            return jsonify(error="please choose your background and experience"), 400
        if b.get("consent_data") is not True:
            return jsonify(error="you need to agree that your labels and times may be used"), 400
        pw = b.get("password")
        if pw not in (None, ""):
            bad_pw = password_problem(pw, {"email": f["email"]})
            if bad_pw:
                return jsonify(error=bad_pw), 400
        if db().execute("SELECT 1 FROM users WHERE email = ? AND status IN ('active', 'pending')",
                        (f["email"].lower(),)).fetchone():
            return jsonify(error="there is already an account or request for this email; ask the admin"), 400
        code = get_setting(db(), "signup_code") or ""
        approved = bool(code) and bool(f["code"]) and hmac.compare_digest(f["code"], code)
        if f["code"] and not approved:
            time.sleep(0.5)
        limiter.hit("request", request.remote_addr)
        uid = add_member(db(), f["name"], f["email"], "grader", "active" if approved else "pending",
                         institution=f["institution"], country=f["country"], background=f["background"],
                         experience=f["experience"], consent_data=True, consent_ack=b.get("consent_ack") is True)
        if pw:
            set_password(db(), uid, pw)
        db().execute("INSERT INTO events (user_id, kind, at, detail) VALUES (?, ?, ?, ?)",
                     (uid, "request_approved_by_code" if approved else "request", time.time(), f["institution"]))
        if not approved:
            db().commit()
            mail_request_to_admin(uid)
            return jsonify(status="pending", code_ok=not f["code"])
        key = issue_key(db(), uid)
        db().execute("UPDATE users SET approved = ? WHERE id = ?", (time.time(), uid))
        u = db().execute("SELECT username FROM users WHERE id = ?", (uid,)).fetchone()
        return start_session(uid, u["username"], "grader", via="key", status="active", key=key, has_password=bool(pw))

    @app.post("/api/logout")
    def api_logout():
        u = current_user()
        if u:
            db().execute("INSERT INTO events (user_id, kind, at) VALUES (?, 'logout', ?)", (u["id"], time.time()))
        db().execute("DELETE FROM sessions WHERE token = ?", (request.cookies.get("lt_session", ""),))
        db().commit()
        resp = jsonify(ok=True)
        resp.delete_cookie("lt_session")
        return resp

    @app.get("/api/me")
    @login_required()
    def api_me():
        u = g.user
        return jsonify(username=u["username"], name=u["name"], role=u["role"], is_admin=u["role"] == "admin",
                       email=u["email"], institution=u["institution"], has_password=bool(u["pw_hash"]),
                       signed_in_with=u["session_via"] or "password", demo=app.extensions["demo"].ready())

    @app.post("/api/account/password")
    @login_required()
    def api_set_password():
        """Choose or change your own password. Changing one needs the current password, unless you signed in with
        your secret key (that is how a forgotten password is reset: the admin makes a new key)."""
        u, b = g.user, json_body()
        if u["pw_hash"] and u["session_via"] != "key":
            if limiter.blocked("pwchange", request.remote_addr, limit=10):
                return jsonify(error="too many wrong attempts; wait 15 minutes"), 429
            cur = str(b.get("current_password", ""))
            if not hmac.compare_digest(hash_password(cur, u["pw_salt"])[0], u["pw_hash"]):
                limiter.hit("pwchange", request.remote_addr)
                time.sleep(0.5)
                return jsonify(error="your current password is not right"), 400
        bad = password_problem(b.get("password"), u)
        if bad:
            return jsonify(error=bad), 400
        set_password(db(), u["id"], b["password"])
        log("password_changed" if u["pw_hash"] else "password_set")
        db().commit()
        return jsonify(ok=True)

    # annotator API
    @app.get("/api/tasks")
    @login_required()
    def api_tasks():
        out = []
        for p in user_pairs(g.user["id"]):
            n = db().execute("SELECT COUNT(*) FROM marks WHERE user_id = ? AND pair_id = ?",
                             (g.user["id"], p["id"])).fetchone()[0]
            nl = db().execute("SELECT COUNT(*) FROM leaves WHERE user_id = ? AND pair_id = ?",
                              (g.user["id"], p["id"])).fetchone()[0]
            out.append(dict(id=p["id"], key=p["key"], taken_at=p["taken_at"], period=p["period"],
                            status=p["status"], reason=SKIP_REASONS.get(p["reason"]), fruit=n, leaves=nl,
                            quick=p["status"] == "done" and p["active_ms"] < leaderboard.MIN_ACTIVE_MS))
        return jsonify(out)

    @app.get("/api/pairs/<int:pid>")
    @login_required()
    def api_pair(pid):
        uid = g.user["id"]
        seq = user_pairs(uid)
        idx = next((i for i, p in enumerate(seq) if p["id"] == pid), None)
        if idx is None:
            return jsonify(error="not assigned to you"), 404
        p = seq[idx]
        previous = None
        for q in reversed(seq[:idx]):     # last earlier pair this annotator has marked (skipped ones do not count)
            if q["status"] == "skipped":
                continue
            # only within the same camera period: after a camera move, or in another season, the fruit are elsewhere
            if (q["source"], q["period"]) != (p["source"], p["period"]) and (p["source"] or q["source"]):
                break
            m, lv = marks_for(uid, q["id"]), leaves_for(uid, q["id"])
            if m or lv:
                previous = dict(id=q["id"], taken_at=q["taken_at"], marks=m, leaves=lv)
                break
        hv = handover(uid, p)                 # the batch before this one: used when it is nearer in time than
        if hv and (previous is None or hv["taken_at"] > previous["taken_at"]):   # this grader's own last marks
            previous = hv
        # colour of the nearest earlier pair this annotator adjusted (one press copies it: frames 30 min apart
        # usually need the same correction). A pair reset to the original colours does not count.
        prev_colour = None
        for q in reversed(seq[:idx]):
            if q["source"] != p["source"]:        # another season has other light: don't offer its colour
                break
            c = json.loads(q["colour"]) if q["colour"] else None
            if c and (c.get("mode", "none") != "none" or c.get("bright", 0)):
                prev_colour = dict(id=q["id"], taken_at=q["taken_at"], colour=c, just_before=q is seq[idx - 1])
                break
        # the colour this annotator set most recently, on any other pair (by when they did it, not by date taken):
        # the change log knows when each pair's colour was last changed; its current setting is what gets copied
        last_colour = None
        own = {q["id"]: q for q in seq}
        for r in db().execute("SELECT pair_id, MAX(at) AS at FROM events WHERE user_id = ? AND kind = 'colour' "
                              "AND pair_id != ? GROUP BY pair_id ORDER BY at DESC LIMIT 50", (uid, pid)):
            q = own.get(r["pair_id"])
            c = json.loads(q["colour"]) if q and q["colour"] else None
            if c and (c.get("mode", "none") != "none" or c.get("bright", 0)):
                last_colour = dict(id=q["id"], taken_at=q["taken_at"], colour=c, at=r["at"])
                break
        known = sorted({r["fruit_id"] for r in db().execute("SELECT fruit_id FROM marks WHERE user_id = ?", (uid,))})
        known_leaves = sorted({r["leaf_id"] for r in db().execute("SELECT leaf_id FROM leaves WHERE user_id = ?", (uid,))})
        return jsonify(id=p["id"], key=p["key"], taken_at=p["taken_at"], period=p["period"], width=p["width"],
                       height=p["height"], rectified=bool(p["rectified"]), status=p["status"],
                       colour=json.loads(p["colour"]) if p["colour"] else None,
                       reason=p["reason"], note=p["note"], skip_reasons=list(SKIP_REASONS.items()),  # keeps order
                       prev_id=seq[idx - 1]["id"] if idx > 0 else None,
                       next_id=seq[idx + 1]["id"] if idx + 1 < len(seq) else None,
                       ahead=[q["id"] for q in seq[idx + 1:idx + 1 + PREFETCH_PAIRS]],   # images the page loads early
                       position=idx + 1, total=len(seq), marks=marks_for(uid, pid), previous=previous,
                       prev_colour=prev_colour, last_colour=last_colour,
                       known_ids=known, ripeness=RIPENESS, leaves=leaves_for(uid, pid), known_leaf_ids=known_leaves,
                       leaf_classes=leaf_classes(db()),
                       ai_suggest=suggest.allowed(db(), g.user, app.extensions["suggest"].ready(), get_setting))

    @app.put("/api/pairs/<int:pid>/marks")
    @login_required()
    def api_save(pid):
        uid = g.user["id"]
        p = db().execute("SELECT p.* FROM pairs p JOIN assignments a ON a.pair_id = p.id "
                         "WHERE p.id = ? AND a.user_id = ?", (pid, uid)).fetchone()
        if p is None:
            return jsonify(error="not assigned to you"), 404
        body = json_body()
        old_leaves = leaves_for(uid, pid)
        try:
            marks = clean_marks(body.get("marks"), p["width"], p["height"])
            leaves = (clean_leaves(body["leaves"], p["width"], p["height"], leaf_classes(db()))
                      if "leaves" in body else old_leaves)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        now = time.time()
        lchanges = leaf_changes(old_leaves, leaves)
        lfirst = {m["leaf_id"]: m["created_at"] for m in old_leaves}
        for kind, lid, before, after, _ in lchanges:
            if kind == "leaf_rename":
                lfirst[lid] = before.get("created_at")
        for m in leaves:
            m["created_at"] = lfirst.get(m["leaf_id"]) or now
            m["origin"] = m["origin"] or next((o.get("origin") for o in old_leaves if o["leaf_id"] == m["leaf_id"]), None) or "drawn"
        old = marks_for(uid, pid)
        changes = mark_changes(old, marks)
        first = {m["fruit_id"]: m["created_at"] for m in old}
        for kind, fid, before, after, _ in changes:
            if kind == "mark_rename":
                first[fid] = before.get("created_at")
        for m in marks:
            m["created_at"] = first.get(m["fruit_id"]) or now
            m["origin"] = m["origin"] or next((o.get("origin") for o in old if o["fruit_id"] == m["fruit_id"]), None) or "drawn"
        if not changes and not lchanges:
            return jsonify(ok=True, saved=len(marks), changes=0)   # nothing different: nothing to log
        with db():
            db().executemany(
                "INSERT INTO events (user_id, pair_id, kind, at, detail, fruit_id, before_json, after_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(uid, pid, kind, now, summary, fid, json.dumps(before) if before else None,
                  json.dumps(after) if after else None) for kind, fid, before, after, summary in changes + lchanges])
            db().execute("DELETE FROM leaves WHERE user_id = ? AND pair_id = ?", (uid, pid))
            db().executemany("INSERT INTO leaves (user_id, pair_id, leaf_id, health, left_json, right_json, updated, "
                             "created_at, draw_ms, edit_ms, origin, unchecked) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             [(uid, pid, m["leaf_id"], m["health"], json.dumps(m["left"]) if m["left"] else None,
                               json.dumps(m["right"]) if m["right"] else None, now, m["created_at"], m["draw_ms"],
                               m["edit_ms"], m["origin"], m["unchecked"]) for m in leaves])
            db().execute("DELETE FROM marks WHERE user_id = ? AND pair_id = ?", (uid, pid))
            db().executemany("INSERT INTO marks (user_id, pair_id, fruit_id, ripeness, hidden, occlusion, left_json, "
                             "right_json, updated, created_at, draw_ms, edit_ms, origin, unchecked) "
                             "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             [(uid, pid, m["fruit_id"], m["ripeness"], int(m["hidden"]), m["occlusion"],
                               json.dumps(m["left"]) if m["left"] else None,
                               json.dumps(m["right"]) if m["right"] else None, now,
                               m["created_at"], m["draw_ms"], m["edit_ms"], m["origin"], m["unchecked"]) for m in marks])
            db().execute("UPDATE assignments SET updated = ? WHERE user_id = ? AND pair_id = ?", (now, uid, pid))
        return jsonify(ok=True, saved=len(marks), leaves=len(leaves), changes=len(changes) + len(lchanges))

    @app.put("/api/pairs/<int:pid>/colour")
    @login_required()
    def api_colour(pid):
        """Remember this annotator's brightness and white balance for this pair (display only)."""
        p = db().execute("SELECT p.width, p.height FROM pairs p JOIN assignments a ON a.pair_id = p.id "
                         "WHERE p.id = ? AND a.user_id = ?", (pid, g.user["id"])).fetchone()
        if p is None:
            return jsonify(error="not assigned to you"), 404
        try:
            c = clean_colour(json_body(), p["width"], p["height"])
        except ValueError as e:
            return jsonify(error=str(e)), 400
        stored = None if c["mode"] == "none" and c["bright"] == 0 else json.dumps(c)
        db().execute("UPDATE assignments SET colour = ? WHERE user_id = ? AND pair_id = ?", (stored, g.user["id"], pid))
        db().execute("INSERT INTO events (user_id, pair_id, kind, at, detail, after_json) VALUES (?, ?, 'colour', ?, ?, ?)",
                     (g.user["id"], pid, time.time(), f"{c['mode']}, brightness {c['bright']}", json.dumps(c)))
        db().commit()
        return jsonify(ok=True)

    def my_assignment(pid):
        return db().execute("SELECT * FROM assignments a JOIN pairs p ON p.id = a.pair_id "
                            "WHERE a.pair_id = ? AND a.user_id = ? AND p.excluded = 0", (pid, g.user["id"])).fetchone()

    @app.post("/api/pairs/<int:pid>/open")
    @login_required()
    def api_open(pid):
        """The labelling screen opened this pair: first time and number of openings."""
        a = my_assignment(pid)
        if a is None:
            return jsonify(error="not assigned to you"), 404
        now = time.time()
        db().execute("UPDATE assignments SET first_opened = COALESCE(first_opened, ?), opens = opens + 1 "
                     "WHERE user_id = ? AND pair_id = ?", (now, g.user["id"], pid))
        db().execute("INSERT INTO events (user_id, pair_id, kind, at) VALUES (?, ?, 'open', ?)", (g.user["id"], pid, now))
        db().commit()
        return jsonify(ok=True)

    @app.post("/api/pairs/<int:pid>/time")
    @login_required()
    def api_time(pid):
        """Add active time: the page counts only while it is visible and the grader moved or typed within a minute."""
        if my_assignment(pid) is None:
            return jsonify(error="not assigned to you"), 404
        try:
            ms = int(json_body().get("active_ms", 0))
        except (TypeError, ValueError):
            return jsonify(error="active_ms must be a number"), 400
        if not 0 <= ms <= MAX_ACTIVE_STEP:
            return jsonify(error="active_ms out of range"), 400
        db().execute("UPDATE assignments SET active_ms = active_ms + ? WHERE user_id = ? AND pair_id = ?",
                     (ms, g.user["id"], pid))
        db().commit()
        return jsonify(ok=True)

    def timing_rows():
        """One row per grader and pair: when opened and done, active time, fruit drawn or copied, drawing time."""
        q = ("SELECT u.username, u.role, p.id AS pair_id, p.taken_at, a.status, a.first_opened, a.opens, a.active_ms, "
             "a.done_at, (SELECT COUNT(*) FROM marks m WHERE m.user_id = a.user_id AND m.pair_id = a.pair_id) AS fruit, "
             "(SELECT COUNT(*) FROM marks m WHERE m.user_id = a.user_id AND m.pair_id = a.pair_id "
             " AND m.origin = 'copied') AS copied, "
             "(SELECT COUNT(*) FROM marks m WHERE m.user_id = a.user_id AND m.pair_id = a.pair_id "
             " AND m.origin = 'ai') AS from_ai, "
             "(SELECT COALESCE(SUM(draw_ms), 0) FROM marks m WHERE m.user_id = a.user_id AND m.pair_id = a.pair_id) AS draw_ms, "
             "(SELECT COALESCE(SUM(edit_ms), 0) FROM marks m WHERE m.user_id = a.user_id AND m.pair_id = a.pair_id) AS edit_ms "
             "FROM assignments a JOIN users u ON u.id = a.user_id JOIN pairs p ON p.id = a.pair_id "
             "WHERE a.first_opened IS NOT NULL ORDER BY u.username, p.taken_at")
        return [dict(r) for r in db().execute(q)]

    @app.get("/api/admin/timing")
    @login_required(roles=("admin", "supervisor"))
    def admin_timing():
        import statistics
        rows = timing_rows()
        per = {}
        for r in rows:
            per.setdefault(r["username"], []).append(r)
        summary = []
        for user, rs in per.items():
            done = [r for r in rs if r["status"] == "done"]
            drawn = sum(r["fruit"] - r["copied"] - r["from_ai"] for r in rs)
            summary.append(dict(
                user=user, opened=len(rs), done=len(done), active_min=round(sum(r["active_ms"] for r in rs) / 60000, 1),
                median_s_per_done_pair=round(statistics.median(r["active_ms"] for r in done) / 1000, 1) if done else None,
                fruit=sum(r["fruit"] for r in rs), copied=sum(r["copied"] for r in rs),
                from_ai=sum(r["from_ai"] for r in rs),
                mean_draw_s_per_drawn_fruit=round(sum(r["draw_ms"] for r in rs) / drawn / 1000, 1) if drawn else None))
        return jsonify(summary=summary, rows=rows)

    @app.get("/api/admin/timing.csv")
    @login_required(roles=("admin", "supervisor"))
    def admin_timing_csv():
        import csv
        import io
        rows = timing_rows()
        buf = io.StringIO()
        cols = ["username", "role", "pair_id", "taken_at", "status", "first_opened", "opens", "active_ms", "done_at",
                "fruit", "copied", "from_ai", "draw_ms", "edit_ms"]
        w = csv.writer(buf)
        w.writerow(cols)
        for r in rows:
            w.writerow([r[c] for c in cols])
        resp = app.response_class(buf.getvalue(), mimetype="text/csv")
        resp.headers["Content-Disposition"] = f"attachment; filename=timing_{time.strftime('%Y%m%d_%H%M')}.csv"
        return resp

    @app.post("/api/pairs/<int:pid>/status")
    @login_required()
    def api_status(pid):
        b = json_body()
        st = b.get("status")
        if st not in ("todo", "done", "skipped"):
            return jsonify(error="status must be todo, done or skipped"), 400
        reason = note = None
        if st == "skipped":
            reason = b.get("reason")
            if reason not in SKIP_REASONS:
                return jsonify(error="pick a reason: " + ", ".join(SKIP_REASONS.values())), 400
            note = str(b.get("note", "")).strip()[:200] or None
            if reason == "other" and not note:
                return jsonify(error="say briefly what is wrong with the image"), 400
        if st == "done":
            db().execute("UPDATE assignments SET done_at = ? WHERE user_id = ? AND pair_id = ?",
                         (time.time(), g.user["id"], pid))
        cur = db().execute("UPDATE assignments SET status = ?, reason = ?, note = ?, updated = ? "
                           "WHERE user_id = ? AND pair_id = ?", (st, reason, note, time.time(), g.user["id"], pid))
        if cur.rowcount == 0:
            return jsonify(error="not assigned to you"), 404
        log("status", pid, st + (f":{reason}" if reason else ""))
        B.refresh_done(db(), g.user["id"])
        db().commit()
        return jsonify(ok=True)

    @app.get("/img/<int:pid>/<side>")
    @login_required()
    def api_image(pid, side):
        if side not in ("left", "right"):
            abort(404)
        q = "SELECT p.* FROM pairs p WHERE p.id = ?"
        if g.user["role"] not in ("admin", "supervisor"):
            q = ("SELECT p.* FROM pairs p JOIN assignments a ON a.pair_id = p.id "
                 "WHERE p.id = ? AND a.user_id = %d" % g.user["id"])
        p = db().execute(q, (pid,)).fetchone()
        if p is None:
            abort(404)
        f = p[f"{side}_file"]
        if os.path.isabs(f):
            resp = send_file(f)
        elif request.args.get("full") == "1":
            resp = send_from_directory(app.config["IMG_DIR"], f)
        else:
            # a lighter copy for the screen (same size in pixels, about 40% of the bytes); originals stay untouched
            web = web_copy(app.config["IMG_DIR"], f)
            resp = send_file(web) if web else send_from_directory(app.config["IMG_DIR"], f)
        resp.headers["Cache-Control"] = "private, max-age=604800"
        return resp

    @functools.lru_cache(maxsize=4)
    def opened(path):
        from PIL import Image
        im = Image.open(path)
        im.load()
        return im.convert("RGB")

    @app.get("/img/<int:pid>/<side>/crop")
    @login_required(roles=("admin", "supervisor"))
    def api_crop(pid, side):
        """A small square around one fruit (centre cx, cy and radius r in pixels), its outline drawn as a circle:
        the thumbnails of the Tracks tab and the link check."""
        import io
        from PIL import ImageDraw
        if side not in ("left", "right"):
            abort(404)
        p = db().execute("SELECT * FROM pairs WHERE id = ?", (pid,)).fetchone()
        if p is None:
            abort(404)
        try:
            cx, cy, r = (float(request.args[k]) for k in ("cx", "cy", "r"))
            px = max(32, min(int(request.args.get("px", 128)), 400))
        except (KeyError, ValueError):
            abort(400)
        if not all(math.isfinite(v) for v in (cx, cy, r)) or r <= 0:
            abort(400)
        f = p[f"{side}_file"]
        path = f if os.path.isabs(f) else os.path.join(app.config["IMG_DIR"], f)
        if not os.path.exists(path):
            abort(404)
        half = max(1.6 * r, 24)
        im = opened(path).crop((round(cx - half), round(cy - half), round(cx + half), round(cy + half))).resize((px, px))
        k = px / (2 * half)
        ImageDraw.Draw(im).ellipse((px / 2 - r * k, px / 2 - r * k, px / 2 + r * k, px / 2 + r * k),
                                   outline=(255, 255, 255), width=max(1, px // 64))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
        buf.seek(0)
        resp = send_file(buf, mimetype="image/jpeg")
        resp.headers["Cache-Control"] = "private, max-age=86400"
        return resp

    # admin API
    @app.get("/api/admin/users")
    @login_required(admin=True)
    def admin_users():
        """Everyone, with the request form answers. Emails are shown only here, to admins."""
        rows = db().execute(
            "SELECT u.id, u.username, u.name, u.email, u.institution, u.country, u.background, u.experience, "
            "u.consent_data, u.consent_ack, u.role, u.status, u.requested, u.approved, "
            "(u.key_hash IS NOT NULL) AS has_key, (u.pw_hash != '') AS has_password, "
            "(SELECT COUNT(*) FROM assignments a WHERE a.user_id = u.id) AS assigned, "
            "(SELECT COUNT(*) FROM assignments a WHERE a.user_id = u.id AND a.status = 'done') AS done, "
            "(SELECT COUNT(*) FROM marks m WHERE m.user_id = u.id) AS fruit "
            "FROM users u ORDER BY (u.status = 'pending') DESC, u.id")
        return jsonify([dict(r) for r in rows])

    @app.post("/api/admin/users")
    @login_required(admin=True)
    def admin_add_user():
        """Add a person directly (name, email, role); returns their key, shown once."""
        b = json_body()
        name, email = str(b.get("name", "")).strip()[:120], str(b.get("email", "")).strip()[:120]
        role = b.get("role", "grader")
        if not name or not EMAIL_OK.match(email):
            return jsonify(error="name and a valid email are needed"), 400
        if role not in ROLES:
            return jsonify(error="role must be admin, supervisor or grader"), 400
        if db().execute("SELECT 1 FROM users WHERE email = ? AND status IN ('active', 'pending')",
                        (email.lower(),)).fetchone():
            return jsonify(error="someone with this email already exists"), 400
        uid = add_member(db(), name, email, role, "active", institution=str(b.get("institution", ""))[:120])
        db().execute("UPDATE users SET approved = ?, approved_by = ? WHERE id = ?", (time.time(), g.user["id"], uid))
        key = issue_key(db(), uid)
        log("add_user", None, f"{uid} {role}")
        db().commit()
        return jsonify(id=uid, key=key)

    def target_user(uid):
        r = db().execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if r is None:
            abort(404)
        return r

    @app.post("/api/admin/users/<int:uid>/approve")
    @login_required(admin=True)
    def admin_approve(uid):
        u = target_user(uid)
        role = json_body().get("role", "grader")
        if role not in ROLES:
            return jsonify(error="role must be admin, supervisor or grader"), 400
        if u["status"] != "pending":
            return jsonify(error="this request is not pending"), 400
        return jsonify(ok=True, key=approve_request(uid, role, by=g.user["id"]))

    @app.post("/api/admin/users/<int:uid>/reject")
    @login_required(admin=True)
    def admin_reject(uid):
        if target_user(uid)["status"] != "pending":
            return jsonify(error="this request is not pending"), 400
        reject_request(uid, by=g.user["id"])
        return jsonify(ok=True)

    @app.post("/api/admin/users/<int:uid>/key")
    @login_required(admin=True)
    def admin_new_key(uid):
        """A new key for a lost one; the old key stops working and their sessions end."""
        if target_user(uid)["status"] != "active":
            return jsonify(error="only active accounts get keys"), 400
        key = issue_key(db(), uid)
        log("new_key", None, str(uid))
        db().commit()
        return jsonify(key=key)

    @app.post("/api/admin/users/<int:uid>/status")
    @login_required(admin=True)
    def admin_user_status(uid):
        st = json_body().get("status")
        if st not in ("active", "disabled"):
            return jsonify(error="status must be active or disabled"), 400
        if uid == g.user["id"]:
            return jsonify(error="you cannot switch off your own account"), 400
        if target_user(uid)["status"] not in ("active", "disabled"):
            return jsonify(error="approve or reject the request first"), 400
        db().execute("UPDATE users SET status = ? WHERE id = ?", (st, uid))
        if st == "disabled":
            db().execute("DELETE FROM sessions WHERE user_id = ?", (uid,))
            for c in db().execute("SELECT batch_id FROM claims WHERE user_id = ? AND status = 'open'", (uid,)).fetchall():
                B.release(db(), c["batch_id"], uid, "account switched off")
        log("user_" + st, None, str(uid))
        db().commit()
        return jsonify(ok=True)

    @app.post("/api/admin/users/<int:uid>/role")
    @login_required(admin=True)
    def admin_user_role(uid):
        role = json_body().get("role")
        if role not in ROLES:
            return jsonify(error="role must be admin, supervisor or grader"), 400
        if uid == g.user["id"]:
            return jsonify(error="you cannot change your own role"), 400
        target_user(uid)
        db().execute("UPDATE users SET role = ?, is_admin = ? WHERE id = ?", (role, int(role == "admin"), uid))
        log("role", None, f"{uid} {role}")
        db().commit()
        return jsonify(ok=True)

    @app.get("/api/admin/signup")
    @login_required(admin=True)
    def admin_signup_get():
        return jsonify(open=requests_open(), code=get_setting(db(), "signup_code", ""))

    @app.post("/api/admin/signup")
    @login_required(admin=True)
    def admin_signup_set():
        """Access requests on or off, and the invite code that approves a request at once (empty: none)."""
        b = json_body()
        code = str(b.get("code", "")).strip()
        if code and len(code) < 6:
            return jsonify(error="invite code needs at least 6 characters"), 400
        set_setting(db(), "signup_code", code)
        set_setting(db(), "signup_mode", "open" if b.get("open") else "closed")
        log("requests", None, ("open" if b.get("open") else "closed") + (" with code" if code else ""))
        db().commit()
        return jsonify(open=bool(b.get("open")))

    @app.post("/api/admin/assign")
    @login_required(admin=True)
    def admin_assign():
        """Give every pair to `per_pair` annotators (the least loaded first), or all pairs to `user_ids`."""
        b = json_body()
        pairs = [r["id"] for r in db().execute("SELECT id FROM pairs ORDER BY taken_at")]
        if b.get("user_ids"):
            for uid in b["user_ids"]:
                assign(db(), int(uid), pairs)
        else:
            per = max(1, int(b.get("per_pair", 2)))
            annot = [r["id"] for r in db().execute("SELECT id FROM users WHERE role = 'grader' AND status = 'active'")]
            if not annot:
                return jsonify(error="no active graders yet"), 400
            load = {u: db().execute("SELECT COUNT(*) FROM assignments WHERE user_id = ?", (u,)).fetchone()[0]
                    for u in annot}
            for p in pairs:
                have = {r["user_id"] for r in db().execute("SELECT user_id FROM assignments WHERE pair_id = ?", (p,))}
                for u in sorted((u for u in annot if u not in have), key=lambda u: (load[u], u))[:max(0, per - len(have))]:
                    assign(db(), u, [p])
                    load[u] += 1
        log("assign", None, json.dumps(b))
        db().commit()
        return jsonify(ok=True)

    @app.get("/api/admin/progress")
    @login_required(roles=("admin", "supervisor"))
    def admin_progress():
        out = []
        for p in db().execute("SELECT * FROM pairs ORDER BY taken_at"):
            rows = db().execute("SELECT u.username, u.role, a.status, a.reason, a.note, a.done_at, (SELECT COUNT(*) FROM marks m "
                                "WHERE m.user_id = u.id AND m.pair_id = a.pair_id) AS fruit, (SELECT COUNT(*) FROM leaves l "
                                "WHERE l.user_id = u.id AND l.pair_id = a.pair_id) AS leaves FROM assignments a "
                                "JOIN users u ON u.id = a.user_id WHERE a.pair_id = ?", (p["id"],))
            ann = []
            for r in rows:
                d = dict(r)
                d["reason"] = SKIP_REASONS.get(d["reason"])
                ann.append(d)
            out.append(dict(id=p["id"], key=p["key"], taken_at=p["taken_at"], excluded=bool(p["excluded"]),
                            annotators=ann))
        return jsonify(out)

    LOG_COLS = ("id", "at", "time", "user", "role", "pair", "kind", "fruit_id", "detail", "before", "after")

    def log_rows():
        """Change log, newest first, filtered by ?user= (ID like a007), ?pair= (pair id), ?kind=, ?before_id=."""
        q = ("SELECT e.*, u.username, u.role, p.taken_at FROM events e LEFT JOIN users u ON u.id = e.user_id "
             "LEFT JOIN pairs p ON p.id = e.pair_id WHERE 1 = 1")
        args = []
        if request.args.get("user"):
            q += " AND u.username = ?"; args.append(request.args["user"])
        if request.args.get("pair"):
            q += " AND e.pair_id = ?"; args.append(int(request.args["pair"]))
        if request.args.get("kind"):
            q += " AND e.kind = ?"; args.append(request.args["kind"])
        if request.args.get("before_id"):
            q += " AND e.id < ?"; args.append(int(request.args["before_id"]))
        q += " ORDER BY e.id DESC"
        for r in db().execute(q, args):
            yield dict(id=r["id"], at=r["at"], time=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["at"])),
                       user=r["username"], role=r["role"], pair=r["taken_at"], kind=r["kind"], fruit_id=r["fruit_id"],
                       detail=r["detail"], before=json.loads(r["before_json"]) if r["before_json"] else None,
                       after=json.loads(r["after_json"]) if r["after_json"] else None)

    @app.get("/api/admin/log")
    @login_required(roles=("admin", "supervisor"))
    def admin_log():
        limit = min(int(request.args.get("limit", 100)), 1000)
        rows = []
        for r in log_rows():
            rows.append(r)
            if len(rows) >= limit:
                break
        kinds = [k["kind"] for k in db().execute("SELECT DISTINCT kind FROM events ORDER BY kind")]
        return jsonify(rows=rows, kinds=kinds, more=len(rows) == limit)

    @app.get("/api/admin/log.csv")
    @login_required(roles=("admin", "supervisor"))
    def admin_log_csv():
        import csv
        import io
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(LOG_COLS)
        for r in log_rows():
            w.writerow([r["id"], r["at"], r["time"], r["user"], r["role"], r["pair"], r["kind"], r["fruit_id"],
                        r["detail"], json.dumps(r["before"]) if r["before"] else "",
                        json.dumps(r["after"]) if r["after"] else ""])
        resp = app.response_class(buf.getvalue(), mimetype="text/csv")
        resp.headers["Content-Disposition"] = f"attachment; filename=change_log_{time.strftime('%Y%m%d_%H%M')}.csv"
        return resp

    # review: every grader's marks on one pair, for admins and supervisors (read only)
    @app.get("/api/review/<int:pid>")
    @login_required(roles=("admin", "supervisor"))
    def api_review(pid):
        p = db().execute("SELECT * FROM pairs WHERE id = ?", (pid,)).fetchone()
        if p is None:
            return jsonify(error="no such pair"), 404
        order = [r["id"] for r in db().execute("SELECT id FROM pairs ORDER BY taken_at")]
        i = order.index(pid)
        graders = []
        for a in db().execute("SELECT a.*, u.username, u.role FROM assignments a JOIN users u ON u.id = a.user_id "
                              "WHERE a.pair_id = ? ORDER BY u.username", (pid,)):
            graders.append(dict(username=a["username"], role=a["role"], status=a["status"],
                                reason=SKIP_REASONS.get(a["reason"]), note=a["note"],
                                active_s=round((a["active_ms"] or 0) / 1000), marks=marks_for(a["user_id"], pid),
                                leaves=leaves_for(a["user_id"], pid)))
        return jsonify(id=pid, taken_at=p["taken_at"], width=p["width"], height=p["height"],
                       excluded=bool(p["excluded"]), prev_id=order[i - 1] if i else None,
                       next_id=order[i + 1] if i + 1 < len(order) else None, position=i + 1, total=len(order),
                       graders=graders)

    def agreement_result():
        import agreement
        return agreement.analyse(agreement.images_from_db(db()))

    def leaf_agreement_result():
        import agreement
        return agreement.analyse_leaves(agreement.leaf_images_from_db(db()), leaf_classes(db()))

    @app.get("/api/admin/link")
    @login_required(roles=("admin", "supervisor"))
    def admin_link_summary():
        return jsonify(summary=LK.last_summary(db()))

    @app.post("/api/admin/link")
    @login_required(roles=("admin",))
    def admin_link_run():
        """Rebuild the global tomato IDs from every finished pair (a few seconds)."""
        summary = LK.run(db())
        log("link_run", None, f"{summary['tracks']} tomatoes, {summary['links']} links, "
                              f"{summary['tracks_split']} split")
        return jsonify(summary=summary)

    @app.get("/api/admin/tracks")
    @login_required(roles=("admin", "supervisor"))
    def admin_tracks():
        return jsonify(summary=LK.last_summary(db()), tracks=LK.tracks(db()))

    @app.get("/api/admin/link-check")
    @login_required(roles=("admin", "supervisor"))
    def admin_link_check():
        return jsonify(LK.check_state(db()))

    @app.post("/api/admin/link-check/sample")
    @login_required(roles=("admin",))
    def admin_link_check_sample():
        try:
            n = max(1, min(int(json_body().get("n", 100)), 1000))
        except (TypeError, ValueError):
            return jsonify(error="n must be a number"), 400
        added = LK.make_sample(db(), n)
        log("link_check_sample", None, f"{added} links drawn for checking")
        return jsonify(added=added, **LK.check_state(db()))

    @app.post("/api/admin/link-check/<int:cid>")
    @login_required(roles=("admin",))
    def admin_link_check_answer(cid):
        try:
            LK.answer(db(), cid, json_body().get("answer"), g.user["id"])
        except ValueError as e:
            return jsonify(error=str(e)), 400
        except KeyError:
            return jsonify(error="no such check"), 404
        return jsonify(LK.check_state(db()))

    @app.get("/api/admin/agreement")
    @login_required(roles=("admin", "supervisor"))
    def admin_agreement():
        r, lr = agreement_result(), leaf_agreement_result()
        return jsonify(summary=r["summary"], images=r["images"], leaves=dict(summary=lr["summary"], images=lr["images"]))

    @app.get("/api/admin/leaf-agreement.csv")
    @login_required(roles=("admin", "supervisor"))
    def admin_leaf_agreement_csv():
        """One row per leaf: who found it, out of how many graders, worst health given, health answers, position, size."""
        import csv
        import io
        buf = io.StringIO()
        w = csv.writer(buf)
        cols = ["pair_id", "taken_at", "side", "graders", "found_by", "who", "worst_health", "health", "cx", "cy",
                "long_side_px"]
        w.writerow(cols)
        for f in leaf_agreement_result()["leaves"]:
            w.writerow([" | ".join(f[c]) if isinstance(f[c], list) else f[c] for c in cols])
        resp = app.response_class(buf.getvalue(), mimetype="text/csv")
        resp.headers["Content-Disposition"] = f"attachment; filename=agreement_leaves_{time.strftime('%Y%m%d_%H%M')}.csv"
        return resp

    @app.get("/api/admin/agreement.csv")
    @login_required(roles=("admin", "supervisor"))
    def admin_agreement_csv():
        """One row per fruit: who found it, out of how many graders, hidden level, ripeness answers, position, size."""
        import csv
        import io
        buf = io.StringIO()
        w = csv.writer(buf)
        cols = ["pair_id", "taken_at", "side", "graders", "found_by", "who", "max_occlusion", "ripeness", "cx", "cy",
                "long_axis_px"]
        w.writerow(cols)
        for f in agreement_result()["fruits"]:
            w.writerow([" ".join(f[c]) if isinstance(f[c], list) else f[c] for c in cols])
        resp = app.response_class(buf.getvalue(), mimetype="text/csv")
        resp.headers["Content-Disposition"] = f"attachment; filename=agreement_fruits_{time.strftime('%Y%m%d_%H%M')}.csv"
        return resp

    @app.get("/api/admin/leaf-classes")
    @login_required(roles=("admin", "supervisor"))
    def admin_leaf_classes():
        return jsonify(classes=leaf_classes(db()))

    @app.post("/api/admin/leaf-classes")
    @login_required(admin=True)
    def admin_leaf_classes_set():
        """Set the leaf health classes (in order). A class that leaves already use cannot be removed or renamed."""
        raw = json_body().get("classes")
        if not isinstance(raw, list):
            return jsonify(error="classes must be a list"), 400
        classes = [str(c).strip() for c in raw if str(c).strip()]
        if not 1 <= len(classes) <= 8 or len(set(classes)) != len(classes) or any(len(c) > 30 for c in classes):
            return jsonify(error="1 to 8 different classes, each up to 30 characters"), 400
        used = {r["health"] for r in db().execute("SELECT DISTINCT health FROM leaves")}
        missing = sorted(used - set(classes))
        if missing:
            return jsonify(error="already used by marked leaves, so they must stay: " + ", ".join(missing)), 400
        set_setting(db(), "leaf_classes", json.dumps(classes))
        log("leaf_classes", None, ", ".join(classes))
        db().commit()
        return jsonify(classes=classes)

    # ------------------------------------------------------------ batches
    def batch_view(b, uid):
        n, d = B.progress(db(), b["id"], uid)
        c = db().execute("SELECT * FROM claims WHERE batch_id = ? AND user_id = ?", (b["id"], uid)).fetchone()
        lease = B.setting(db(), "batch_lease_days", 7)
        last = B.last_activity(db(), b["id"], uid)
        return dict(id=b["id"], source=b["source"], period=b["period"], kind=b["kind"], first_taken=b["first_taken"],
                    last_taken=b["last_taken"], pairs=n, done=d, claimed_at=c["claimed_at"] if c else None,
                    lease_ends=last + lease * 86400 if last else None)

    @app.get("/api/batches/mine")
    @login_required()
    def api_my_batches():
        uid = g.user["id"]
        B.expire(db())
        B.refresh_done(db(), uid)
        db().commit()
        cur = B.current(db(), uid)
        done = db().execute("SELECT COUNT(*) FROM claims WHERE user_id = ? AND status = 'done'", (uid,)).fetchone()[0]
        total = db().execute("SELECT COUNT(*) FROM batches").fetchone()[0]
        return jsonify(enabled=total > 0, current=batch_view(cur, uid) if cur else None, done=done,
                       more=bool(total) and B.choose(db(), uid) is not None)

    @app.post("/api/batches/next")
    @login_required()
    def api_next_batch():
        uid = g.user["id"]
        b, new = B.next_for(db(), uid)
        if b is None:
            return jsonify(current=None, message="All batches are taken or done. Thank you! The project team will "
                                                 "add more when there are."), 200
        if new:
            log("batch_claim", None, f"batch {b['id']} ({b['kind']}, {b['first_taken']} to {b['last_taken']})")
            db().commit()
        first = db().execute("SELECT bp.pair_id FROM batch_pairs bp LEFT JOIN assignments a ON a.pair_id = bp.pair_id "
                             "AND a.user_id = ? WHERE bp.batch_id = ? AND COALESCE(a.status, 'todo') = 'todo' "
                             "ORDER BY bp.pos LIMIT 1", (uid, b["id"])).fetchone()
        return jsonify(current=batch_view(b, uid), new=new, first_pair=first["pair_id"] if first else None)

    @app.get("/api/admin/batches")
    @login_required(roles=("admin", "supervisor"))
    def admin_batches():
        rows = B.summary(db())
        db().commit()
        lease = B.setting(db(), "batch_lease_days", 7)
        # estimated finish: remaining pair-labellings x median minutes per done pair / graders active in 14 days
        need = 0
        for b in rows:
            if b["kind"] == "training":
                continue
            want = max(1, b["target"])
            done_claims = sum(c["status"] == "done" for c in b["claims"])
            open_left = sum(c["pairs"] - c["done"] for c in b["claims"] if c["status"] == "open")
            need += max(0, want - done_claims - sum(c["status"] == "open" for c in b["claims"])) * b["size"] + open_left
        times = [r[0] / 60000 for r in db().execute("SELECT active_ms FROM assignments WHERE status = 'done' AND "
                                                     "active_ms > 0")]
        import statistics
        med = statistics.median(times) if times else None
        recent = db().execute("SELECT COUNT(DISTINCT user_id) FROM assignments WHERE updated > ?",
                              (time.time() - 14 * 86400,)).fetchone()[0]
        return jsonify(batches=rows, lease_days=lease, remaining_pair_labellings=need,
                       median_min_per_pair=round(med, 1) if med else None, active_graders_14d=recent,
                       hours_left=round(need * med / 60, 1) if med else None)

    def batch_user(bid):
        b = db().execute("SELECT * FROM batches WHERE id = ?", (bid,)).fetchone()
        name = str(json_body().get("username", ""))
        u = db().execute("SELECT * FROM users WHERE username = ?", (name,)).fetchone()
        if b is None or u is None:
            abort(404)
        return b, u

    @app.post("/api/admin/batches/<int:bid>/release")
    @login_required(admin=True)
    def admin_batch_release(bid):
        b, u = batch_user(bid)
        B.release(db(), bid, u["id"], "taken back by the admin")
        log("batch_release", None, f"batch {bid} from {u['username']}")
        db().commit()
        return jsonify(ok=True)

    @app.post("/api/admin/batches/<int:bid>/give")
    @login_required(admin=True)
    def admin_batch_give(bid):
        b, u = batch_user(bid)
        if u["status"] != "active":
            return jsonify(error="that account is not active"), 400
        with B.LOCK:
            B.claim(db(), bid, u["id"])
        log("batch_give", None, f"batch {bid} to {u['username']}")
        db().commit()
        return jsonify(ok=True)

    @app.post("/api/admin/batches/<int:bid>/kind")
    @login_required(admin=True)
    def admin_batch_kind(bid):
        b = json_body()
        kind, target = b.get("kind"), int(b.get("target") or 0)
        if kind not in B.KINDS:
            return jsonify(error="kind must be normal, agreement or training"), 400
        target = 1 if kind == "normal" else 0 if kind == "training" else max(2, min(10, target or 3))
        if db().execute("UPDATE batches SET kind = ?, target = ? WHERE id = ?", (kind, target, bid)).rowcount == 0:
            abort(404)
        log("batch_kind", None, f"batch {bid}: {kind} x{target}")
        db().commit()
        return jsonify(ok=True)

    @app.post("/api/admin/batch-settings")
    @login_required(admin=True)
    def admin_batch_settings():
        days = int(json_body().get("lease_days", 7))
        if not 1 <= days <= 60:
            return jsonify(error="lease must be 1 to 60 days"), 400
        set_setting(db(), "batch_lease_days", str(days))
        log("batch_settings", None, f"lease {days} days")
        db().commit()
        return jsonify(ok=True, lease_days=days)

    @app.post("/api/admin/pairs/<int:pid>/exclude")
    @login_required(admin=True)
    def admin_exclude(pid):
        """Take a pair out of labelling for everyone (or put it back). Marks already made are kept."""
        ex = bool(json_body().get("excluded", True))
        cur = db().execute("UPDATE pairs SET excluded = ? WHERE id = ?", (int(ex), pid))
        if cur.rowcount == 0:
            return jsonify(error="no such pair"), 404
        log("exclude" if ex else "include", pid)
        db().commit()
        return jsonify(ok=True, excluded=ex)

    @app.get("/api/admin/export")
    @login_required(roles=("admin", "supervisor"))
    def admin_export():
        user = request.args.get("user")
        ids = None
        if user:
            r = db().execute("SELECT id FROM users WHERE username = ?", (user,)).fetchone()
            if r is None:
                return jsonify(error="no such user"), 404
            ids = [r["id"]]
        resp = jsonify(build_coco(db(), ids))
        resp.headers["Content-Disposition"] = f"attachment; filename=labels_{user or 'all'}.json"
        return resp

    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--data", help="data folder (default: LABELTOOL_DATA or ./data)")
    a = ap.parse_args()
    if a.data:
        os.environ["LABELTOOL_DATA"] = a.data
    create_app().run(host=a.host, port=a.port, threaded=True)


if __name__ == "__main__":
    main()
