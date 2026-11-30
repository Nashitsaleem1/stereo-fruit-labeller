"""Linking: one global ID per tomato across pairs, batches and people, with no manual linking.

    python manage.py link            (or the admin API POST /api/admin/link)

Labellers keep fruit IDs only inside their own batch; this module joins everything into tracks (T0001, T0002, ...).

1. Per pair, the outlines of different graders are merged by overlap (as in the agreement analysis) into one
   "instance" per tomato. Outlines copied from the other image and never checked are not used for position.
2. Per camera period, instances are linked through time. Evidence:
     strong  position (centre distance in fruit radii) and stereo shift (right minus left centre: a depth proxy)
     weak    size, ripeness going backwards, the same grader keeping the same ID (only lowers the cost)
   Nothing weak can forbid a link. A tomato may be missing for up to MAX_GAP_H hours (hidden, skipped, night).
3. When two links are about equally good the tool does not guess: the tomato starts a new track, flagged "split".
4. Per track, ripeness should only go forward. The most likely forward-only sequence is computed (the fewest
   changes); labels that disagree are flagged, and the corrected value is given next to the original, which is kept.
   Sizes far from the track's median are flagged too.
Results go to the `links` table (rebuilt on each run) and into the export.
"""
import datetime as dt
import json
import math
import time

import agreement as AG

RIPENESS = AG.RIPENESS
MAX_GAP_H = 12          # longest time a tomato may be unseen and keep its ID
GATE = 1.2              # a link needs the centres within this many fruit radii (same side)
GATE_SAME_ID = 2.0      # ... or this many when the same grader kept the same ID
MARGIN = 0.25           # if the best assignment without this link costs less than this more, the link is ambiguous
UNMATCHED = 1.0         # cost of a track not continuing in a frame, and of a tomato starting a new track
SIZE_LIMITS = (0.6, 1.67)

SCHEMA = """
CREATE TABLE IF NOT EXISTS links (
  user_id INTEGER NOT NULL, pair_id INTEGER NOT NULL, fruit_id TEXT NOT NULL, track_id TEXT NOT NULL,
  confidence REAL, flags TEXT, ripeness_track TEXT, PRIMARY KEY (user_id, pair_id, fruit_id));
CREATE TABLE IF NOT EXISTS link_runs (id INTEGER PRIMARY KEY, at REAL, summary TEXT);
CREATE TABLE IF NOT EXISTS link_checks (
  id INTEGER PRIMARY KEY, made_at REAL, track_id TEXT, confidence REAL, side TEXT,
  pair_a INTEGER, a_cx REAL, a_cy REAL, a_r REAL, pair_b INTEGER, b_cx REAL, b_cy REAL, b_r REAL,
  answer TEXT, checked_by INTEGER, checked_at REAL);
"""


def _hours(t):
    t = t.strip().replace("T", " ")
    return dt.datetime.fromisoformat(t[:16] if len(t) >= 16 else t[:10]).timestamp() / 3600


def _circle(e):
    return dict(cx=e["cx"], cy=e["cy"], r=math.sqrt(max(e["rx"], 1e-6) * max(e["ry"], 1e-6)))


def _mean(cs):
    cs = [c for c in cs if c]
    if not cs:
        return None
    return dict(cx=sum(c["cx"] for c in cs) / len(cs), cy=sum(c["cy"] for c in cs) / len(cs),
                r=sum(c["r"] for c in cs) / len(cs))


# ---------------------------------------------------------------- 1. one instance per tomato per pair
def observations(con, done_only=True):
    """Every fruit outline set: (user, pair, fruit) with its pair's period and time."""
    q = ("SELECT m.user_id, u.username, m.pair_id, m.fruit_id, m.ripeness, m.occlusion, m.left_json, m.right_json, "
         "m.unchecked, p.source, p.period, p.taken_at FROM marks m JOIN users u ON u.id = m.user_id "
         "JOIN pairs p ON p.id = m.pair_id JOIN assignments a ON a.user_id = m.user_id AND a.pair_id = m.pair_id "
         "WHERE p.excluded = 0 AND a.status " + ("= 'done'" if done_only else "!= 'skipped'"))
    out = []
    for r in con.execute(q):
        ob = dict(user_id=r[0], user=r[1], pair_id=r[2], fruit_id=r[3], ripeness=r[4], occlusion=r[5],
                  source=r[9], period=r[10], taken_at=r[11])
        for side, col in (("left", 6), ("right", 7)):
            e = json.loads(r[col]) if r[col] else None
            ob[side + "_e"] = e
            ob[side] = _circle(e) if e and r[8] != side else None     # an unchecked copy says nothing about position
        if ob["left"] or ob["right"]:
            out.append(ob)
    return out


def instances(obs):
    """Merge the graders' outlines on one pair: union-find over best-overlap matches between graders."""
    by_user = {}
    for i, o in enumerate(obs):
        by_user.setdefault(o["user_id"], []).append(i)
    parent = list(range(len(obs)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    users = sorted(by_user)
    for a in range(len(users)):
        for b in range(a + 1, len(users)):
            cand = []
            for i in by_user[users[a]]:
                for j in by_user[users[b]]:
                    v = max([AG.iou(obs[i][s + "_e"], obs[j][s + "_e"]) for s in ("left", "right")
                             if obs[i][s] and obs[j][s]] or [0])
                    if v >= AG.MATCH_IOU:
                        cand.append((v, i, j))
            used = set()
            for v, i, j in sorted(cand, reverse=True):
                if i in used or j in used:
                    continue
                used |= {i, j}
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(obs)):
        groups.setdefault(find(i), []).append(obs[i])
    out = []
    for g in groups.values():
        votes = sorted(RIPENESS.index(o["ripeness"]) for o in g if o["ripeness"] in RIPENESS)
        out.append(dict(obs=g, left=_mean([o["left"] for o in g]), right=_mean([o["right"] for o in g]),
                        ripe=votes[(len(votes) - 1) // 2] if votes else None,   # median (lower on a tie)
                        ids={(o["user_id"], o["fruit_id"]) for o in g}))
    return out


# ---------------------------------------------------------------- 2. linking through time
def cost(tr, inst, gap_h):
    """Cost of continuing track tr with instance inst, or None when it is not a possible link."""
    last = tr["last"]
    same_id = bool(last["ids"] & inst["ids"])
    ds, rs = [], []
    for s in ("left", "right"):
        a, b = last[s], inst[s]
        if a and b:
            r = (a["r"] + b["r"]) / 2
            ds.append(math.hypot(a["cx"] - b["cx"], a["cy"] - b["cy"]) / r)
            rs.append(abs(math.log(b["r"] / a["r"])))
    if not ds:
        return None
    pos = sum(ds) / len(ds)
    if pos > (GATE_SAME_ID if same_id else GATE):
        return None
    c = pos
    if last["left"] and last["right"] and inst["left"] and inst["right"]:             # depth: stereo shift
        r = (last["left"]["r"] + inst["left"]["r"]) / 2
        c += 0.5 * abs((last["right"]["cx"] - last["left"]["cx"]) - (inst["right"]["cx"] - inst["left"]["cx"])) / r
    size = sum(rs) / len(rs)
    c += 0.5 * size + (1.0 if size > math.log(1.8) else 0)                             # weak: size
    if inst["ripe"] is not None and tr["max_ripe"] is not None and inst["ripe"] < tr["max_ripe"]:
        c += 0.3 * (tr["max_ripe"] - inst["ripe"])                                     # weak: ripeness back
    c += 0.03 * gap_h
    if same_id:
        c -= 0.5                                                                       # the grader kept its ID
    return max(c, 0.0)


def assign(c, n, m):
    """Minimum-cost assignment of n rows to m columns (Hungarian method); c[i][j] may be None (not allowed).
    A row or column may also stay unmatched at cost UNMATCHED. Returns (total cost, {row: column})."""
    size = n + m
    BIG = 1e6
    a = [[0.0] * (size + 1) for _ in range(size + 1)]
    for i in range(size):
        for j in range(size):
            if i < n and j < m:
                v = c[i][j]
                a[i + 1][j + 1] = BIG if v is None else v
            elif i < n or j < m:
                a[i + 1][j + 1] = UNMATCHED if (i < n and j == m + i) or (j < m and i == n + j) else BIG
            else:
                a[i + 1][j + 1] = 0.0
    u, v, p, way = [0.0] * (size + 1), [0.0] * (size + 1), [0] * (size + 1), [0] * (size + 1)
    for i in range(1, size + 1):
        p[0], j0 = i, 0
        minv, used = [math.inf] * (size + 1), [False] * (size + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], math.inf, 0
            for j in range(1, size + 1):
                if not used[j]:
                    cur = a[i0][j] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(size + 1):
                if used[j]:
                    u[p[j]] += delta; v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]; p[j0] = p[j1]; j0 = j1
            if j0 == 0:
                break
    rows = {p[j] - 1: j - 1 for j in range(1, size + 1)}
    match = {i: j for i, j in rows.items() if i < n and j < m and c[i][j] is not None}
    total = sum(a[i + 1][rows[i] + 1] for i in range(size))
    return total, match


def track_period(frames):
    """frames: [(hours, pair_id, [instances])] in time order. Returns the tracks: list of
    dict(steps=[(pair_id, instance, confidence)], flags=set()). Each frame is linked to the open tracks by the
    cheapest overall assignment; a link is kept only if the best assignment without it is clearly worse."""
    tracks, active = [], []
    for h, pid, insts in frames:
        live = [t for t in active if h - t["h"] <= MAX_GAP_H]
        c = [[cost(t, inst, h - t["h"]) for inst in insts] for t in live]
        total, match = assign(c, len(live), len(insts))
        linked = set()
        for ti, ii in match.items():
            v = c[ti][ii]
            c2 = [row[:] for row in c]
            c2[ti][ii] = None
            delta = assign(c2, len(live), len(insts))[0] - total
            t = live[ti]
            if delta < MARGIN:                # another way of linking is about as good: do not guess
                t["flags"].add("split")
                insts[ii]["split"] = True
                continue
            conf = math.exp(-v) * min(1.0, delta / (2 * MARGIN))
            t["steps"].append((pid, insts[ii], round(conf, 3)))
            t["last"], t["h"] = insts[ii], h
            if insts[ii]["ripe"] is not None:
                t["max_ripe"] = max(t["max_ripe"] if t["max_ripe"] is not None else -1, insts[ii]["ripe"])
            linked.add(ii)
        for ii, inst in enumerate(insts):
            if ii in linked:
                continue
            t = dict(steps=[(pid, inst, None)], last=inst, h=h, max_ripe=inst["ripe"],
                     flags={"split"} if inst.get("split") else set())
            tracks.append(t)
            active.append(t)
        active = [t for t in active if h - t["h"] <= MAX_GAP_H]
    return tracks


# ---------------------------------------------------------------- 3. ripeness and size along a track
def forward_only(values):
    """The non-decreasing sequence over 0..len(RIPENESS)-1 with the fewest changes from values (None = unknown)."""
    k = len(RIPENESS)
    INF = math.inf
    best = [0] * k
    back = []
    for v in values:
        cur, arg = [INF] * k, [0] * k
        run, run_arg = INF, 0
        for lvl in range(k):
            if best[lvl] < run:
                run, run_arg = best[lvl], lvl
            cur[lvl] = run + (0 if v is None or v == lvl else 1)
            arg[lvl] = run_arg
        back.append(arg)
        best = cur
    lvl = min(range(k), key=lambda x: (best[x], x))
    out = []
    for arg in reversed(back):
        out.append(lvl)
        lvl = arg[lvl]
    return list(reversed(out))


# ---------------------------------------------------------------- the whole run
def run(con, done_only=True):
    con.executescript(SCHEMA)
    obs = observations(con, done_only)
    periods = {}
    for o in obs:
        periods.setdefault((o["source"], o["period"]), {}).setdefault((o["taken_at"], o["pair_id"]), []).append(o)
    all_tracks = []
    n_inst = 0
    for key in sorted(periods, key=lambda k: (str(k[0]), str(k[1]))):
        frames = []
        for (taken, pid), os_ in sorted(periods[key].items()):
            ins = instances(os_)
            n_inst += len(ins)
            frames.append((_hours(taken), pid, ins))
        for t in track_period(frames):
            t["start"] = next(f[0] for f in frames if f[1] == t["steps"][0][0])
            all_tracks.append(t)
    all_tracks.sort(key=lambda t: t["start"])
    rows, n_ripe, n_size, per_user = [], 0, 0, {}
    for k, t in enumerate(all_tracks, 1):
        tid = f"T{k:04d}"
        fixed = forward_only([inst["ripe"] for _, inst, _ in t["steps"]])
        radii = sorted(inst["left"]["r"] if inst["left"] else inst["right"]["r"] for _, inst, _ in t["steps"])
        med = radii[len(radii) // 2]
        for (pid, inst, conf), fx in zip(t["steps"], fixed):
            r = inst["left"]["r"] if inst["left"] else inst["right"]["r"]
            size_flag = not (SIZE_LIMITS[0] <= r / med <= SIZE_LIMITS[1])
            for o in inst["obs"]:
                flags = sorted(t["flags"])
                if o["ripeness"] in RIPENESS and RIPENESS.index(o["ripeness"]) != fx:
                    flags.append("ripeness_disagrees_with_track")
                    n_ripe += 1
                if size_flag:
                    flags.append("size_jump")
                    n_size += 1
                u = per_user.setdefault(o["user"], dict(outlines=0, ripeness_flags=0))
                u["outlines"] += 1
                u["ripeness_flags"] += "ripeness_disagrees_with_track" in flags
                rows.append((o["user_id"], pid, o["fruit_id"], tid, conf, json.dumps(flags), RIPENESS[fx]))
    confs = [r[4] for r in rows if r[4] is not None]
    summary = dict(at=time.time(), outlines=len(rows), instances=n_inst, tracks=len(all_tracks),
                   tracks_split=sum("split" in t["flags"] for t in all_tracks),
                   tracks_single=sum(len(t["steps"]) == 1 for t in all_tracks),
                   links=sum(len(t["steps"]) - 1 for t in all_tracks),
                   mean_confidence=round(sum(confs) / len(confs), 3) if confs else None,
                   ripeness_flags=n_ripe, size_flags=n_size,
                   per_user=[dict(user=u, **v) for u, v in sorted(per_user.items())])
    with con:
        con.execute("DELETE FROM links")
        con.executemany("INSERT OR REPLACE INTO links (user_id, pair_id, fruit_id, track_id, confidence, flags, "
                        "ripeness_track) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        con.execute("INSERT INTO link_runs (at, summary) VALUES (?, ?)", (summary["at"], json.dumps(summary)))
    return summary


def last_summary(con):
    con.executescript(SCHEMA)
    r = con.execute("SELECT summary FROM link_runs ORDER BY id DESC LIMIT 1").fetchone()
    return json.loads(r[0]) if r else None


# ---------------------------------------------------------------- reading the tracks back (Tracks tab)
def tracks(con):
    """Every tomato from the last run: its sightings in time order, each with one centre and radius (the mean of the
    graders' checked outlines, left image when there is one), ripeness labels, the track's ripeness and flags."""
    con.executescript(SCHEMA)
    rows = con.execute(
        "SELECT l.track_id, l.pair_id, l.confidence, l.flags, l.ripeness_track, m.fruit_id, m.ripeness, m.left_json, "
        "m.right_json, m.unchecked, u.username, p.taken_at, p.period FROM links l "
        "JOIN marks m ON m.user_id = l.user_id AND m.pair_id = l.pair_id AND m.fruit_id = l.fruit_id "
        "JOIN users u ON u.id = l.user_id JOIN pairs p ON p.id = l.pair_id ORDER BY l.track_id, p.taken_at").fetchall()
    out = {}
    for r in rows:
        t = out.setdefault(r["track_id"], dict(track_id=r["track_id"], period=r["period"], steps={}))
        st = t["steps"].setdefault(r["pair_id"], dict(pair_id=r["pair_id"], taken_at=r["taken_at"], confidence=r["confidence"],
                                                      ripeness_track=r["ripeness_track"], ripeness=[], graders=[],
                                                      flags=set(), _c={"left": [], "right": []}))
        st["ripeness"].append(r["ripeness"])
        st["graders"].append(dict(user=r["username"], fruit_id=r["fruit_id"]))
        st["flags"] |= set(json.loads(r["flags"] or "[]"))
        for side, col in (("left", "left_json"), ("right", "right_json")):
            if r[col] and r["unchecked"] != side:
                st["_c"][side].append(_circle(json.loads(r[col])))
    result = []
    for t in out.values():
        steps = []
        for st in t["steps"].values():
            side = "left" if st["_c"]["left"] else "right"
            c = _mean(st.pop("_c")[side]) or dict(cx=0, cy=0, r=0)
            st.update(side=side, cx=round(c["cx"], 1), cy=round(c["cy"], 1), r=round(c["r"], 1), flags=sorted(st["flags"]))
            steps.append(st)
        steps.sort(key=lambda x: x["taken_at"])
        flags = sorted({f for st in steps for f in st["flags"]})
        result.append(dict(track_id=t["track_id"], period=t["period"], start=steps[0]["taken_at"],
                           end=steps[-1]["taken_at"], sightings=len(steps), flags=flags, steps=steps))
    result.sort(key=lambda t: t["track_id"])
    return result


# ---------------------------------------------------------------- the accuracy check: a random sample of links
def make_sample(con, n=100, seed=None):
    """Add up to n links (two consecutive sightings of one tomato) drawn at random from the last run, for a person to
    judge same / different. Stored with the pairs and positions, so answers survive later runs."""
    import random
    links = []
    for t in tracks(con):
        for a, b in zip(t["steps"], t["steps"][1:]):
            links.append((t["track_id"], b["confidence"], a, b))
    have = {(r["pair_a"], r["pair_b"], round(r["a_cx"]), round(r["a_cy"])) for r in con.execute("SELECT * FROM link_checks")}
    links = [x for x in links if (x[2]["pair_id"], x[3]["pair_id"], round(x[2]["cx"]), round(x[2]["cy"])) not in have]
    random.Random(seed).shuffle(links)
    now = time.time()
    rows = [(now, tid, conf, a["side"] + "/" + b["side"], a["pair_id"], a["cx"], a["cy"], a["r"], b["pair_id"], b["cx"], b["cy"], b["r"])
            for tid, conf, a, b in links[:n]]
    with con:
        con.executemany("INSERT INTO link_checks (made_at, track_id, confidence, side, pair_a, a_cx, a_cy, a_r, pair_b, "
                        "b_cx, b_cy, b_r) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def wilson(k, n, z=1.96):
    """95 % confidence interval of a proportion k/n."""
    if n == 0:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)


def check_state(con):
    con.executescript(SCHEMA)
    rows = [dict(r) for r in con.execute("SELECT * FROM link_checks ORDER BY id")]
    ans = [r for r in rows if r["answer"]]
    same = sum(r["answer"] == "same" for r in ans)
    diff = sum(r["answer"] == "different" for r in ans)
    lo, hi = wilson(same, same + diff)
    nxt = next((r for r in rows if not r["answer"]), None)
    if nxt:
        times = {r["id"]: r["taken_at"] for r in con.execute("SELECT id, taken_at FROM pairs WHERE id IN (?, ?)",
                                                              (nxt["pair_a"], nxt["pair_b"]))}
        nxt.update(taken_a=times.get(nxt["pair_a"]), taken_b=times.get(nxt["pair_b"]))
    return dict(total=len(rows), answered=len(ans), same=same, different=diff,
                unsure=sum(r["answer"] == "unsure" for r in ans),
                accuracy=round(same / (same + diff), 3) if same + diff else None, ci_low=lo, ci_high=hi, next=nxt)


def answer(con, cid, value, uid):
    if value not in ("same", "different", "unsure"):
        raise ValueError("answer must be same, different or unsure")
    with con:
        n = con.execute("UPDATE link_checks SET answer = ?, checked_by = ?, checked_at = ? WHERE id = ?",
                        (value, uid, time.time(), cid)).rowcount
    if not n:
        raise KeyError(cid)
