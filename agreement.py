"""How much do graders agree? Matches each grader's fruit on the same image and reports what they found and missed.

For every pair and camera (left, right), every two graders who finished the pair are compared:
- two marks are the same fruit when their ellipses overlap by IoU >= MATCH_IOU (best overlaps first);
- matched marks are joined into one "fruit" across all graders; each fruit records which graders found it,
  their ripeness and hidden-level answers, and the largest hidden level anyone gave.

Results:
- detection: pairwise F1 = 2 x matched / (marks of A + marks of B), averaged over grader pairs and images;
- found-by: for each fruit, how many of the graders found it; split by hidden level (are hidden fruit missed more?);
- outline: mean IoU of matched marks; size: difference of the long axis (2 x rx) relative to its mean;
- ripeness: percent agreement and Cohen's kappa over all matched grader pairs (pooled);
- hidden level: percent agreement over matched grader pairs.
Leaves (analyse_leaves) are compared the same way with rotated boxes: detection F1, box IoU, long-side difference,
angle difference, and health agreement (exact, within one step, Cohen's kappa and linear-weighted kappa, since the
health classes are ordered), plus how often leaves of each health class were found by everyone.
Plain Python on purpose: the tool needs nothing beyond Flask and Pillow.
"""
import itertools
import json
import math
import statistics

MATCH_IOU = 0.3
GRID = 48                       # sampling grid for the overlap of two ellipses
RIPENESS = ["unripe", "semi-ripe", "fully-ripe"]
OCC = ["none", "less_than_half", "more_than_half"]


def bbox(e):
    """Axis-aligned bounds of an ellipse (cx, cy, rx, ry, angle) or a rotated leaf box (cx, cy, w, h, angle)."""
    c, s = math.cos(e["angle"]), math.sin(e["angle"])
    if "w" in e:
        hw = abs(e["w"] / 2 * c) + abs(e["h"] / 2 * s)
        hh = abs(e["w"] / 2 * s) + abs(e["h"] / 2 * c)
    else:
        hw = math.hypot(e["rx"] * c, e["ry"] * s)
        hh = math.hypot(e["rx"] * s, e["ry"] * c)
    return e["cx"] - hw, e["cy"] - hh, e["cx"] + hw, e["cy"] + hh


def inside(e, x, y):
    c, s = math.cos(e["angle"]), math.sin(e["angle"])
    dx, dy = x - e["cx"], y - e["cy"]
    u, w = dx * c + dy * s, -dx * s + dy * c
    if "w" in e:
        return abs(u) <= e["w"] / 2 and abs(w) <= e["h"] / 2
    return (u / e["rx"]) ** 2 + (w / e["ry"]) ** 2 <= 1


def iou(a, b):
    ax0, ay0, ax1, ay1 = bbox(a)
    bx0, by0, bx1, by1 = bbox(b)
    if ax1 < bx0 or bx1 < ax0 or ay1 < by0 or by1 < ay0:
        return 0.0
    x0, y0, x1, y1 = min(ax0, bx0), min(ay0, by0), max(ax1, bx1), max(ay1, by1)
    inter = union = 0
    for i in range(GRID):
        x = x0 + (i + 0.5) * (x1 - x0) / GRID
        for j in range(GRID):
            y = y0 + (j + 0.5) * (y1 - y0) / GRID
            ia, ib = inside(a, x, y), inside(b, x, y)
            inter += ia and ib
            union += ia or ib
    return inter / union if union else 0.0


def match(A, B):
    """Greedy best-overlap matching of two graders' ellipses: list of (index in A, index in B, IoU)."""
    cand = sorted(((iou(a["e"], b["e"]), i, j) for i, a in enumerate(A) for j, b in enumerate(B)), reverse=True)
    used_a, used_b, out = set(), set(), []
    for v, i, j in cand:
        if v < MATCH_IOU:
            break
        if i not in used_a and j not in used_b:
            used_a.add(i); used_b.add(j); out.append((i, j, v))
    return out


def kappa(pairs, cats):
    """Cohen's kappa over pooled (label of one grader, label of the other) pairs; both directions count."""
    if not pairs:
        return None
    n = len(pairs)
    po = sum(a == b for a, b in pairs) / n
    marg = {c: (sum(a == c for a, _ in pairs) + sum(b == c for _, b in pairs)) / (2 * n) for c in cats}
    pe = sum(v * v for v in marg.values())
    return round((po - pe) / (1 - pe), 3) if pe < 1 else 1.0


def weighted_kappa(pairs, cats):
    """Linear-weighted Cohen's kappa for ordered classes (healthy < ... < dead): a one-step disagreement counts
    as partly right. Pooled over both directions like kappa(); labels not in cats are left out."""
    k = len(cats)
    idx = {c: i for i, c in enumerate(cats)}
    pairs = [(idx[a], idx[b]) for a, b in pairs if a in idx and b in idx]
    if not pairs or k < 2:
        return None
    n = len(pairs)
    wt = lambda i, j: 1 - abs(i - j) / (k - 1)
    po = sum(wt(a, b) for a, b in pairs) / n
    marg = [(sum(a == c for a, _ in pairs) + sum(b == c for _, b in pairs)) / (2 * n) for c in range(k)]
    pe = sum(wt(i, j) * marg[i] * marg[j] for i in range(k) for j in range(k))
    return round((po - pe) / (1 - pe), 3) if pe < 1 else 1.0


def _compare(im):
    """Match every two graders on one image and join the matches into objects across graders (union-find).
    Returns (pair results [(A, B, matches)], per-pair F1 list, groups [[(grader, index), ...]])."""
    names = sorted(im["graders"])
    parent = {(g, k): (g, k) for g in names for k in range(len(im["graders"][g]))}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    results, f1 = [], []
    for ga, gb in itertools.combinations(names, 2):
        A, B = im["graders"][ga], im["graders"][gb]
        m = match(A, B)
        f1.append(2 * len(m) / (len(A) + len(B)) if A or B else 1.0)
        for i, j, _ in m:
            parent[find((ga, i))] = find((gb, j))
        results.append((A, B, m))
    groups = {}
    for node in parent:
        groups.setdefault(find(node), []).append(node)
    return results, f1, list(groups.values())


def _long_side_angle(b):
    """Direction of a box's long side in radians, 0..pi (a box looks the same turned by 180 degrees)."""
    return (b["angle"] + (0 if b["w"] >= b["h"] else math.pi / 2)) % math.pi


def analyse_leaves(images, classes):
    """Same comparison for leaf boxes. images: like analyse(), but each grader's list holds dict(e=box with
    cx, cy, w, h, angle; health; leaf_id). classes: the health classes in order, mildest first."""
    f1s, ious, sizes, turns, health_pairs = [], [], [], [], []
    leaves, per_image = [], []
    rank = {c: i for i, c in enumerate(classes)}
    for im in images:
        names = sorted(im["graders"])
        if len(names) < 2:
            continue
        results, img_f1, groups = _compare(im)
        f1s.extend(img_f1)
        for A, B, m in results:
            for i, j, v in m:
                a, b = A[i]["e"], B[j]["e"]
                ious.append(v)
                la, lb = max(a["w"], a["h"]), max(b["w"], b["h"])
                sizes.append(abs(la - lb) / ((la + lb) / 2))
                d = abs(_long_side_angle(a) - _long_side_angle(b))
                turns.append(math.degrees(min(d, math.pi - d)))
                health_pairs.append((A[i]["health"], B[j]["health"]))
        for nodes in groups:
            found = sorted({g for g, _ in nodes})
            marks = [im["graders"][g][k] for g, k in nodes]
            worst = max((m["health"] for m in marks), key=lambda h: rank.get(h, -1))
            leaves.append(dict(pair_id=im["pair_id"], taken_at=im["taken_at"], side=im["side"],
                               graders=len(names), found_by=len(found), who=found, worst_health=worst,
                               health=[m["health"] for m in marks],
                               cx=round(statistics.mean(m["e"]["cx"] for m in marks), 1),
                               cy=round(statistics.mean(m["e"]["cy"] for m in marks), 1),
                               long_side_px=round(statistics.mean(max(m["e"]["w"], m["e"]["h"]) for m in marks), 1)))
        per_image.append(dict(pair_id=im["pair_id"], taken_at=im["taken_at"], side=im["side"], graders=names,
                              counts={g: len(im["graders"][g]) for g in names},
                              f1=round(statistics.mean(img_f1), 3) if img_f1 else None,
                              leaves=len(groups),
                              missed_by_someone=sum(1 for n in groups if len({g for g, _ in n}) < len(names))))

    by_health = {}
    for f in leaves:
        b = by_health.setdefault(f["worst_health"], dict(leaves=0, found_by_all=0, share_found=[]))
        b["leaves"] += 1
        b["found_by_all"] += f["found_by"] == f["graders"]
        b["share_found"].append(f["found_by"] / f["graders"])
    for b in by_health.values():
        b["mean_share_of_graders_who_found_it"] = round(statistics.mean(b.pop("share_found")), 3)
    hp = [(a, b) for a, b in health_pairs if a in rank and b in rank]
    summary = dict(
        images_compared=len(per_image),
        leaves=len(leaves),
        found_by_all=sum(f["found_by"] == f["graders"] for f in leaves),
        found_by_one=sum(f["found_by"] == 1 for f in leaves),
        detection_f1=round(statistics.mean(f1s), 3) if f1s else None,
        box_iou=round(statistics.mean(ious), 3) if ious else None,
        size_difference=round(statistics.mean(sizes), 3) if sizes else None,
        angle_difference_deg=round(statistics.mean(turns), 1) if turns else None,
        matched_grader_pairs=len(health_pairs),
        health_agreement=round(sum(a == b for a, b in hp) / len(hp), 3) if hp else None,
        health_within_one_step=round(sum(abs(rank[a] - rank[b]) <= 1 for a, b in hp) / len(hp), 3) if hp else None,
        health_kappa=kappa(hp, classes),
        health_weighted_kappa=weighted_kappa(hp, classes),
        by_health=[dict(health=k, **by_health[k]) for k in sorted(by_health, key=lambda h: rank.get(h, len(rank)))],
        classes=list(classes),
        match_iou=MATCH_IOU)
    return dict(summary=summary, images=per_image, leaves=leaves)


def analyse(images):
    """images: list of dict(pair_id, taken_at, side, graders={username: [mark, ...]}) where a mark has
    e (ellipse), ripeness, occlusion, fruit_id. Only graders who finished the pair are in `graders`."""
    f1s, ious, sizes, rip_pairs, occ_pairs = [], [], [], [], []
    fruits, per_image = [], []
    for im in images:
        names = sorted(im["graders"])
        if len(names) < 2:
            continue
        parent = {(g, k): (g, k) for g in names for k in range(len(im["graders"][g]))}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        img_f1 = []
        for ga, gb in itertools.combinations(names, 2):
            A, B = im["graders"][ga], im["graders"][gb]
            m = match(A, B)
            img_f1.append(2 * len(m) / (len(A) + len(B)) if A or B else 1.0)
            for i, j, v in m:
                parent[find((ga, i))] = find((gb, j))
                ious.append(v)
                a, b = A[i], B[j]
                la, lb = 2 * a["e"]["rx"], 2 * b["e"]["rx"]
                sizes.append(abs(la - lb) / ((la + lb) / 2))
                rip_pairs.append((a["ripeness"], b["ripeness"]))
                occ_pairs.append((a["occlusion"], b["occlusion"]))
        f1s.extend(img_f1)
        groups = {}
        for node in parent:
            groups.setdefault(find(node), []).append(node)
        for nodes in groups.values():
            found = sorted({g for g, _ in nodes})
            marks = [im["graders"][g][k] for g, k in nodes]
            fruits.append(dict(pair_id=im["pair_id"], taken_at=im["taken_at"], side=im["side"],
                               graders=len(names), found_by=len(found), who=found,
                               max_occlusion=OCC[max(m["occlusion"] for m in marks)],
                               ripeness=[m["ripeness"] for m in marks],
                               cx=round(statistics.mean(m["e"]["cx"] for m in marks), 1),
                               cy=round(statistics.mean(m["e"]["cy"] for m in marks), 1),
                               long_axis_px=round(statistics.mean(2 * m["e"]["rx"] for m in marks), 1)))
        per_image.append(dict(pair_id=im["pair_id"], taken_at=im["taken_at"], side=im["side"], graders=names,
                              counts={g: len(im["graders"][g]) for g in names},
                              f1=round(statistics.mean(img_f1), 3) if img_f1 else None,
                              fruits=len(groups),
                              missed_by_someone=sum(1 for n in groups.values() if len({g for g, _ in n}) < len(names))))

    by_occ = {}
    for f in fruits:
        b = by_occ.setdefault(f["max_occlusion"], dict(fruits=0, found_by_all=0, share_found=[]))
        b["fruits"] += 1
        b["found_by_all"] += f["found_by"] == f["graders"]
        b["share_found"].append(f["found_by"] / f["graders"])
    for b in by_occ.values():
        b["mean_share_of_graders_who_found_it"] = round(statistics.mean(b.pop("share_found")), 3)
    summary = dict(
        images_compared=len(per_image),
        fruits=len(fruits),
        found_by_all=sum(f["found_by"] == f["graders"] for f in fruits),
        found_by_one=sum(f["found_by"] == 1 for f in fruits),
        detection_f1=round(statistics.mean(f1s), 3) if f1s else None,
        outline_iou=round(statistics.mean(ious), 3) if ious else None,
        size_difference=round(statistics.mean(sizes), 3) if sizes else None,
        matched_grader_pairs=len(rip_pairs),
        ripeness_agreement=round(sum(a == b for a, b in rip_pairs) / len(rip_pairs), 3) if rip_pairs else None,
        ripeness_kappa=kappa(rip_pairs, RIPENESS),
        hidden_level_agreement=round(sum(a == b for a, b in occ_pairs) / len(occ_pairs), 3) if occ_pairs else None,
        by_hidden_level={k: by_occ[k] for k in OCC if k in by_occ},
        match_iou=MATCH_IOU)
    return dict(summary=summary, images=per_image, fruits=fruits)


def images_from_db(con):
    """Build analyse() input from the tool's database: graders who marked the pair done, each camera separately."""
    done = {}
    for r in con.execute("SELECT a.pair_id, u.username FROM assignments a JOIN users u ON u.id = a.user_id "
                         "JOIN pairs p ON p.id = a.pair_id WHERE a.status = 'done' AND u.role = 'grader' "
                         "AND p.excluded = 0"):
        done.setdefault(r[0], []).append(r[1])
    taken = {r[0]: r[1] for r in con.execute("SELECT id, taken_at FROM pairs")}
    marks = {}
    for r in con.execute("SELECT m.pair_id, u.username, m.fruit_id, m.ripeness, m.occlusion, m.left_json, "
                         "m.right_json FROM marks m JOIN users u ON u.id = m.user_id"):
        marks.setdefault((r[0], r[1]), []).append(r)
    images = []
    for pid, users in sorted(done.items(), key=lambda kv: taken[kv[0]]):
        for side, col in (("left", 5), ("right", 6)):
            graders = {u: [dict(e=json.loads(m[col]), ripeness=m[3], occlusion=m[4], fruit_id=m[2])
                           for m in marks.get((pid, u), []) if m[col]] for u in users}
            images.append(dict(pair_id=pid, taken_at=taken[pid], side=side, graders=graders))
    return images


def leaf_images_from_db(con):
    """analyse_leaves() input: the same finished pairs and graders as images_from_db(), with their leaf boxes."""
    done = {}
    for r in con.execute("SELECT a.pair_id, u.username FROM assignments a JOIN users u ON u.id = a.user_id "
                         "JOIN pairs p ON p.id = a.pair_id WHERE a.status = 'done' AND u.role = 'grader' "
                         "AND p.excluded = 0"):
        done.setdefault(r[0], []).append(r[1])
    taken = {r[0]: r[1] for r in con.execute("SELECT id, taken_at FROM pairs")}
    boxes = {}
    for r in con.execute("SELECT l.pair_id, u.username, l.leaf_id, l.health, l.left_json, l.right_json "
                         "FROM leaves l JOIN users u ON u.id = l.user_id"):
        boxes.setdefault((r[0], r[1]), []).append(r)
    images = []
    for pid, users in sorted(done.items(), key=lambda kv: taken[kv[0]]):
        for side, col in (("left", 4), ("right", 5)):
            graders = {u: [dict(e=json.loads(b[col]), health=b[3], leaf_id=b[2])
                           for b in boxes.get((pid, u), []) if b[col]] for u in users}
            images.append(dict(pair_id=pid, taken_at=taken[pid], side=side, graders=graders))
    return images
