"""Batches: how work is handed out when many people label.

A batch is a run of consecutive pairs (default 30) from one camera period, so fruit IDs carry over inside it and it
never spans a camera move. Neighbouring batches share OVERLAP pairs (default 2: the last two of one are the first two
of the next), labelled by both graders, so fruit IDs can be linked across batches with certainty.
Where a batch starts, the grader sees the marks of the pair just before it (from whoever labelled it) and copies their
IDs; in an agreement batch only the IDs and positions are shown, so the graders' outlines and ripeness stay their own.

Kinds:
  normal     one grader
  agreement  `target` graders (default 3), independently; about 15 % of batches, spread over the whole season
  training   every new grader does it first (target 0 = no limit)

A grader asks for work ("Get next batch") and holds at most one open batch. The next batch is, in order:
  1. the training batch, if there is one they have not done;
  2. the batch right after their last one (same source), if it is free: they already know those fruit;
  3. an agreement batch that still needs graders and that they have not done, the most-filled first;
  4. a free normal batch from the least-covered month, so coverage grows evenly over the season.
A claim is a lease: with no activity for `lease_days` (default 7) the batch goes back to the pool; finished pairs
stay with the person who did them. Switching someone off releases their open batch at once.
"""
import random
OVERLAP = 2                      # pairs shared by neighbouring batches
import threading
import time

LOCK = threading.Lock()          # one claim at a time, so two people never get the same batch
KINDS = ("normal", "agreement", "training")

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
  id INTEGER PRIMARY KEY, source TEXT, period TEXT, seq INTEGER, kind TEXT NOT NULL DEFAULT 'normal',
  target INTEGER NOT NULL DEFAULT 1, first_taken TEXT, last_taken TEXT, size INTEGER, created REAL);
CREATE TABLE IF NOT EXISTS batch_pairs (
  batch_id INTEGER NOT NULL, pair_id INTEGER NOT NULL, pos INTEGER, PRIMARY KEY (batch_id, pair_id));
CREATE INDEX IF NOT EXISTS batch_pairs_pair ON batch_pairs(pair_id);
CREATE TABLE IF NOT EXISTS claims (
  batch_id INTEGER NOT NULL, user_id INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open',
  claimed_at REAL, done_at REAL, released_at REAL, released_why TEXT, PRIMARY KEY (batch_id, user_id));
"""


def setting(con, key, default):
    r = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return type(default)(r["value"]) if r and r["value"] not in (None, "") else default


# ---------------------------------------------------------------- building batches
def build(con, groups, size=30, share=0.15, graders=3, seed=1, overlap=OVERLAP):
    """groups: [(source, period, [pair ids in time order])]. Cuts each group into batches of `size` that share
    `overlap` pairs with the next, then marks about `share` of all batches as agreement batches, evenly spread in time.
    Pairs already in a batch are left out, so running it again only adds new pairs. Returns new batch ids."""
    taken = {r["pair_id"] for r in con.execute("SELECT pair_id FROM batch_pairs")}
    times = {r["id"]: r["taken_at"] for r in con.execute("SELECT id, taken_at FROM pairs")}
    seq0 = {r["source"]: r["m"] for r in con.execute("SELECT source, MAX(seq) AS m FROM batches GROUP BY source")}
    new = []
    for source, period, ids in groups:
        ids = [i for i in ids if i not in taken]
        if not ids:
            continue
        overlap = max(0, min(overlap, size - 1))
        step = size - overlap
        chunks = [ids[k:k + size] for k in range(0, max(1, len(ids) - overlap), step)]
        if len(chunks) > 1 and len(chunks[-1]) < max(3, size // 3):     # a short tail joins the batch before it
            chunks[-2] = chunks[-2] + chunks[-1][overlap:]
            chunks.pop()
        for ch in chunks:
            seq0[source] = seq0.get(source, 0) + 1
            cur = con.execute("INSERT INTO batches (source, period, seq, kind, target, first_taken, last_taken, size, "
                              "created) VALUES (?, ?, ?, 'normal', 1, ?, ?, ?, ?)",
                              (source, period, seq0[source], times[ch[0]], times[ch[-1]], len(ch), time.time()))
            bid = cur.lastrowid
            con.executemany("INSERT OR IGNORE INTO batch_pairs (batch_id, pair_id, pos) VALUES (?, ?, ?)",
                            [(bid, p, k) for k, p in enumerate(ch)])
            new.append((times[ch[0]], bid))
    # agreement batches: every n-th batch in time order, from a random start, so they cover the whole season
    new.sort()
    if new and share > 0:
        every = max(1, round(1 / share))
        start = random.Random(seed).randrange(every)
        for k, (_, bid) in enumerate(new):
            if k % every == start:
                con.execute("UPDATE batches SET kind = 'agreement', target = ? WHERE id = ?", (graders, bid))
    con.commit()
    return [b for _, b in new]


# ---------------------------------------------------------------- state
def _active_claims(con, bid):
    return [r["user_id"] for r in con.execute("SELECT user_id FROM claims WHERE batch_id = ? AND status IN "
                                               "('open', 'done')", (bid,))]


def available(con, b, uid):
    """Can this user take batch row b now?"""
    users = _active_claims(con, b["id"])
    if uid in users:
        return False
    if b["kind"] == "training":
        return True
    return len(users) < max(1, b["target"])


def last_activity(con, bid, uid):
    r = con.execute(
        "SELECT MAX(x) AS t FROM ("
        " SELECT claimed_at AS x FROM claims WHERE batch_id = :b AND user_id = :u"
        " UNION ALL SELECT MAX(COALESCE(a.updated, 0), COALESCE(a.first_opened, 0), COALESCE(a.done_at, 0))"
        "   FROM assignments a JOIN batch_pairs bp ON bp.pair_id = a.pair_id WHERE bp.batch_id = :b AND a.user_id = :u"
        " UNION ALL SELECT m.updated FROM marks m JOIN batch_pairs bp ON bp.pair_id = m.pair_id"
        "   WHERE bp.batch_id = :b AND m.user_id = :u"
        " UNION ALL SELECT l.updated FROM leaves l JOIN batch_pairs bp ON bp.pair_id = l.pair_id"
        "   WHERE bp.batch_id = :b AND l.user_id = :u)", dict(b=bid, u=uid)).fetchone()
    return r["t"] or 0


def release(con, bid, uid, why):
    """Give a batch back to the pool. Pairs this person finished (or marked anything on) stay theirs; their
    untouched pairs are unassigned, unless another open batch of theirs also holds that pair."""
    con.execute("UPDATE claims SET status = 'released', released_at = ?, released_why = ? "
                "WHERE batch_id = ? AND user_id = ? AND status = 'open'", (time.time(), why, bid, uid))
    con.execute(
        "DELETE FROM assignments WHERE user_id = :u AND status = 'todo' AND pair_id IN "
        " (SELECT pair_id FROM batch_pairs WHERE batch_id = :b)"
        " AND pair_id NOT IN (SELECT bp.pair_id FROM batch_pairs bp JOIN claims c ON c.batch_id = bp.batch_id"
        "   WHERE c.user_id = :u AND c.status IN ('open', 'done') AND bp.batch_id != :b)"
        " AND pair_id NOT IN (SELECT pair_id FROM marks WHERE user_id = :u)"
        " AND pair_id NOT IN (SELECT pair_id FROM leaves WHERE user_id = :u)", dict(u=uid, b=bid))


def expire(con, now=None):
    """Leases: open batches with no activity for lease_days go back to the pool. Returns how many."""
    now = now or time.time()
    days = setting(con, "batch_lease_days", 7)
    n = 0
    for c in con.execute("SELECT batch_id, user_id FROM claims WHERE status = 'open'").fetchall():
        if now - last_activity(con, c["batch_id"], c["user_id"]) > days * 86400:
            release(con, c["batch_id"], c["user_id"], f"no activity for {days} days")
            n += 1
    if n:
        con.commit()
    return n


def refresh_done(con, uid):
    """Mark this user's open batches done when every pair in them is done or skipped (removed pairs do not count)."""
    for c in con.execute("SELECT batch_id FROM claims WHERE user_id = ? AND status = 'open'", (uid,)).fetchall():
        left = con.execute(
            "SELECT COUNT(*) FROM batch_pairs bp JOIN pairs p ON p.id = bp.pair_id "
            "LEFT JOIN assignments a ON a.pair_id = bp.pair_id AND a.user_id = ? "
            "WHERE bp.batch_id = ? AND p.excluded = 0 AND COALESCE(a.status, 'todo') = 'todo'",
            (uid, c["batch_id"])).fetchone()[0]
        if left == 0:
            con.execute("UPDATE claims SET status = 'done', done_at = ? WHERE batch_id = ? AND user_id = ?",
                        (time.time(), c["batch_id"], uid))


def claim(con, bid, uid):
    con.execute("INSERT INTO claims (batch_id, user_id, status, claimed_at) VALUES (?, ?, 'open', ?) "
                "ON CONFLICT(batch_id, user_id) DO UPDATE SET status = 'open', claimed_at = excluded.claimed_at, "
                "done_at = NULL, released_at = NULL, released_why = NULL", (bid, uid, time.time()))
    now = time.time()
    con.execute("INSERT OR IGNORE INTO assignments (user_id, pair_id, updated) "
                "SELECT ?, bp.pair_id, ? FROM batch_pairs bp JOIN pairs p ON p.id = bp.pair_id "
                "WHERE bp.batch_id = ? AND p.excluded = 0", (uid, now, bid))


def current(con, uid):
    r = con.execute("SELECT b.* FROM claims c JOIN batches b ON b.id = c.batch_id WHERE c.user_id = ? AND "
                    "c.status = 'open' ORDER BY c.claimed_at LIMIT 1", (uid,)).fetchone()
    return dict(r) if r else None


def choose(con, uid):
    """The batch this user should get next (a row), or None. Does not claim it."""
    rows = [dict(r) for r in con.execute("SELECT * FROM batches ORDER BY source, first_taken")]
    if not rows:
        return None
    ok = [b for b in rows if available(con, b, uid)]
    # 1. training first
    done_training = {r["batch_id"] for r in con.execute(
        "SELECT c.batch_id FROM claims c JOIN batches b ON b.id = c.batch_id WHERE c.user_id = ? "
        "AND b.kind = 'training' AND c.status IN ('open', 'done')", (uid,))}
    for b in ok:
        if b["kind"] == "training" and b["id"] not in done_training:
            return b
    ok = [b for b in ok if b["kind"] != "training"]
    # 2. continue where they left off
    last = con.execute("SELECT b.* FROM claims c JOIN batches b ON b.id = c.batch_id WHERE c.user_id = ? AND "
                       "b.kind != 'training' ORDER BY c.claimed_at DESC LIMIT 1", (uid,)).fetchone()
    if last:
        later = [b for b in rows if b["source"] == last["source"] and b["first_taken"] > last["first_taken"]]
        if later and later[0] in ok:
            return later[0]
    # 3. agreement batches that still need graders, the most-filled first
    agree = [b for b in ok if b["kind"] == "agreement"]
    if agree:
        return max(agree, key=lambda b: (len(_active_claims(con, b["id"])), -rows.index(b)))
    # 4. a free batch from the least-covered month
    normal = [b for b in ok if b["kind"] == "normal"]
    if not normal:
        return None
    cover = {}
    for b in rows:
        if b["kind"] == "training":
            continue
        k = (b["source"], b["first_taken"][:7])
        c = cover.setdefault(k, [0, 0])
        c[1] += 1
        c[0] += bool(_active_claims(con, b["id"]))
    return min(normal, key=lambda b: (cover[(b["source"], b["first_taken"][:7])][0] /
                                      cover[(b["source"], b["first_taken"][:7])][1], rows.index(b)))


def next_for(con, uid):
    """Give this user their next batch. Returns (batch row, is_new) or (None, False) when nothing is left."""
    with LOCK:
        expire(con)
        refresh_done(con, uid)
        cur = current(con, uid)
        if cur:
            return cur, False
        b = choose(con, uid)
        if b is None:
            con.commit()
            return None, False
        claim(con, b["id"], uid)
        con.commit()
        return b, True


def progress(con, bid, uid):
    r = con.execute(
        "SELECT COUNT(*) AS n, SUM(COALESCE(a.status, 'todo') != 'todo') AS d FROM batch_pairs bp "
        "JOIN pairs p ON p.id = bp.pair_id LEFT JOIN assignments a ON a.pair_id = bp.pair_id AND a.user_id = ? "
        "WHERE bp.batch_id = ? AND p.excluded = 0", (uid, bid)).fetchone()
    return r["n"] or 0, r["d"] or 0


def summary(con):
    """Everything the admin's Batches tab shows."""
    expire(con)
    names = {r["id"]: r["username"] for r in con.execute("SELECT id, username FROM users")}
    out = []
    for b in con.execute("SELECT * FROM batches ORDER BY source, first_taken").fetchall():
        b = dict(b)
        cl = []
        for c in con.execute("SELECT * FROM claims WHERE batch_id = ? ORDER BY claimed_at", (b["id"],)).fetchall():
            n, d = progress(con, b["id"], c["user_id"])
            cl.append(dict(user=names.get(c["user_id"]), user_id=c["user_id"], status=c["status"], pairs=n, done=d,
                           claimed_at=c["claimed_at"], done_at=c["done_at"], released_why=c["released_why"],
                           last_activity=last_activity(con, b["id"], c["user_id"]) if c["status"] == "open" else None))
        active = [c for c in cl if c["status"] in ("open", "done")]
        need = 0 if b["kind"] == "training" else max(1, b["target"])
        b.update(claims=cl, filled=len(active), finished=sum(c["status"] == "done" for c in cl),
                 state=("training" if b["kind"] == "training" else
                        "done" if need and sum(c["status"] == "done" for c in cl) >= need else
                        "in progress" if active else "free"))
        out.append(b)
    return out
