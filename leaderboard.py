"""Leaderboard: each labeller sees where they stand; admins and supervisors see everyone, on the dashboard.

What counts: a pair marked done on which the grader actively worked for at least MIN_ACTIVE_MS. "Done" alone would
reward clicking through copied outlines without looking. A pair finished too quickly is not lost: opening it again and
checking it adds active time, and then it counts. Skipped pairs and pairs removed from labelling do not count.
The week starts on Monday, Turkish time. A pair belongs to the day it was first marked done, so finishing an old pair
again adds nothing to this week.

Only active graders take part. Names: other labellers see a name (first name and initial) only if that person chose to
show it (users.board_name = 1), otherwise "A labeller". An admin can leave someone out (users.board_hidden = 1), for
example a test account, or switch the whole board off for labellers (setting "leaderboard" = "off").
"""
import time

MIN_ACTIVE_MS = 15_000
UTC_OFFSET_S = 3 * 3600          # Turkey, no daylight saving
MILESTONES = (10, 25, 50, 100, 150, 200, 300, 400, 500, 750, 1000, 1500, 2000)
TOP = 10


def day_of(t):
    """Days since 1 Jan 1970 (a Thursday), Turkish time."""
    return int((t + UTC_OFFSET_S) // 86400)


def week_start(today):
    return today - (today + 3) % 7


def short_name(name):
    parts = (name or "").split()
    if not parts:
        return ""
    return parts[0] + (f" {parts[-1][0].upper()}." if len(parts) > 1 else "")


def streak(days, today):
    """Days in a row with a finished pair, up to today (or yesterday: today is not over yet)."""
    d = today if today in days else today - 1
    n = 0
    while d in days:
        n, d = n + 1, d - 1
    return n


def standings(con, now=None):
    """One dict per active grader: week, total, quick (done too fast to count), streak, last, hidden, show_name."""
    today = day_of(now or time.time())
    monday = week_start(today)
    people = {r["id"]: dict(id=r["id"], username=r["username"], name=r["name"], show_name=bool(r["board_name"]),
                            hidden=bool(r["board_hidden"]), week=0, total=0, quick=0, last=None, days=set())
              for r in con.execute("SELECT * FROM users WHERE role = 'grader' AND status = 'active'")}
    q = ("SELECT a.user_id, a.active_ms, COALESCE(e.at, a.done_at, a.updated) AS at FROM assignments a "
         "JOIN pairs p ON p.id = a.pair_id AND p.excluded = 0 "
         "LEFT JOIN (SELECT user_id, pair_id, MIN(at) AS at FROM events WHERE kind = 'status' AND detail = 'done' "
         "GROUP BY user_id, pair_id) e ON e.user_id = a.user_id AND e.pair_id = a.pair_id WHERE a.status = 'done'")
    for r in con.execute(q):
        p = people.get(r["user_id"])
        if p is None:
            continue
        if r["active_ms"] < MIN_ACTIVE_MS:
            p["quick"] += 1
            continue
        p["total"] += 1
        if r["at"]:
            d = day_of(r["at"])
            p["days"].add(d)
            p["week"] += d >= monday
            p["last"] = max(p["last"] or 0, r["at"])
    for p in people.values():
        p["streak"] = streak(p.pop("days"), today)
    return list(people.values())


def ranked(people, key):
    """Visible people with at least one pair, best first; equal counts share a rank."""
    rows = sorted((p for p in people if p[key] and not p["hidden"]), key=lambda p: (-p[key], p["last"] or 0))
    out, rank = [], 0
    for i, p in enumerate(rows):
        if i == 0 or p[key] < rows[i - 1][key]:
            rank = i + 1
        out.append((rank, p))
    return out


def board(people, key, uid):
    """What one labeller may see: the top rows and their own, without ids or hidden names."""
    rows = ranked(people, key)
    mine = next(((r, p) for r, p in rows if p["id"] == uid), None)
    view = [dict(rank=r, n=p[key], me=p["id"] == uid,
                 name=short_name(p["name"]) if p["show_name"] or p["id"] == uid else None)
            for i, (r, p) in enumerate(rows) if i < TOP or p["id"] == uid]
    ahead = [(r, p) for r, p in rows if mine is None or p[key] > mine[1][key]]
    target = ahead[-1] if ahead else None                      # the nearest person in front
    return dict(rows=view, people=len(rows), rank=mine[0] if mine else None,
                tied=bool(mine) and sum(r == mine[0] for r, _ in rows) > 1,
                gap=target[1][key] - (mine[1][key] if mine else 0) + 1 if target else 0)


def team(con):
    all_pairs = con.execute("SELECT COUNT(*) FROM pairs WHERE excluded = 0").fetchone()[0]
    done = con.execute("SELECT COUNT(DISTINCT a.pair_id) FROM assignments a JOIN pairs p ON p.id = a.pair_id "
                       "AND p.excluded = 0 WHERE a.status = 'done' AND a.active_ms >= ?", (MIN_ACTIVE_MS,)).fetchone()[0]
    return dict(done=done, pairs=all_pairs)


def register(app, db, login_required, get_setting, set_setting, log):
    from flask import g, jsonify, request

    def is_on():
        return get_setting(db(), "leaderboard", "on") == "on"

    def body():
        b = request.get_json(silent=True) if request.is_json else None
        return b if isinstance(b, dict) else {}

    @app.get("/api/leaderboard")
    @login_required(roles=("grader",))
    def leaderboard_mine():
        uid = g.user["id"]
        people = standings(db())
        me = next((p for p in people if p["id"] == uid), None)
        if not is_on() or me is None or me["hidden"]:
            return jsonify(on=False)
        nxt = next((m for m in MILESTONES if m > me["total"]), None)
        got = [m for m in MILESTONES if m <= me["total"]]
        return jsonify(on=True, week=board(people, "week", uid), all=board(people, "total", uid), team=team(db()),
                       me=dict(week=me["week"], total=me["total"], quick=me["quick"], streak=me["streak"],
                               show_name=me["show_name"], name=short_name(me["name"]),
                               milestone=got[-1] if got else 0, next_milestone=nxt))

    @app.put("/api/leaderboard/name")
    @login_required(roles=("grader",))
    def leaderboard_name():
        show = body().get("show")
        if not isinstance(show, bool):
            return jsonify(error="show must be true or false"), 400
        db().execute("UPDATE users SET board_name = ? WHERE id = ?", (int(show), g.user["id"]))
        log("setting", None, f"leaderboard name {'shown' if show else 'hidden'}")
        db().commit()
        return jsonify(ok=True, show=show)

    @app.get("/api/admin/leaderboard")
    @login_required(roles=("admin", "supervisor"))
    def leaderboard_admin():
        people = standings(db())
        week = {p["id"]: r for r, p in ranked(people, "week")}
        total = {p["id"]: r for r, p in ranked(people, "total")}
        rows = [dict(id=p["id"], user=p["username"], week=p["week"], total=p["total"], quick=p["quick"],
                     streak=p["streak"], last=p["last"], hidden=p["hidden"], show_name=p["show_name"],
                     week_rank=week.get(p["id"]), total_rank=total.get(p["id"])) for p in people]
        return jsonify(on=is_on(), min_seconds=MIN_ACTIVE_MS // 1000, team=team(db()), rows=rows)

    @app.put("/api/admin/leaderboard")
    @login_required(admin=True)
    def leaderboard_switch():
        on = body().get("on")
        if not isinstance(on, bool):
            return jsonify(error="on must be true or false"), 400
        set_setting(db(), "leaderboard", "on" if on else "off")
        log("setting", None, f"leaderboard={'on' if on else 'off'}")
        db().commit()
        return jsonify(ok=True, on=on)

    @app.put("/api/admin/leaderboard/<int:uid>")
    @login_required(admin=True)
    def leaderboard_hide(uid):
        hidden = body().get("hidden")
        if not isinstance(hidden, bool):
            return jsonify(error="hidden must be true or false"), 400
        u = db().execute("SELECT username FROM users WHERE id = ?", (uid,)).fetchone()
        if u is None:
            return jsonify(error="no such person"), 404
        db().execute("UPDATE users SET board_hidden = ? WHERE id = ?", (int(hidden), uid))
        log("setting", None, f"leaderboard: {u['username']} {'left out' if hidden else 'included'}")
        db().commit()
        return jsonify(ok=True, hidden=hidden)
