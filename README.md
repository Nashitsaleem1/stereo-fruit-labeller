# stereo-fruit-labeller

A web tool for labelling fruit on **stereo image pairs** from a greenhouse time-lapse, built for a tomato dataset
recorded with two cameras over several months. Many volunteers label in parallel in their browser; the tool hands out
the work, keeps one ID per tomato over time, measures agreement between labellers and exports COCO JSON.

Flask + SQLite + plain JavaScript. No build step, no external services: `pip install -r requirements.txt` and run.

## Features
- **Labelling in both images.** Each fruit is an ellipse in the left and the right image under one ID, with ripeness
  (unripe / semi-ripe / fully-ripe) and how much of it is hidden. Leaves are rotated boxes with a health class.
  An outline drawn in one image is copied into the other, shifted like the fruit already marked, so the labeller
  only moves it. Zoom, pan, colour correction per pair, keyboard shortcuts, a guided tour.
- **Accounts and roles.** Labellers, supervisors (read only) and admins; access requests, invite codes, passwords or
  one-time secret keys.
- **Batches.** Labellers press *Get next batch* and receive 30 consecutive pairs from one camera period; neighbouring
  batches share 2 pairs; about 15 % are agreement batches labelled by 3 people independently. Leases return
  abandoned work to the pool.
- **One ID per tomato, without manual linking.** `link.py` joins every labeller's marks into tomato tracks across
  pairs, batches and people (position and stereo depth as strong evidence; size and ripeness only as weak evidence),
  splits instead of guessing, and flags ripeness labels that go against the tomato's own timeline. A built-in check
  of 100 random links gives the linking accuracy with a 95 % range.
- **Quality.** Agreement between labellers (detection F1, outline IoU, Cohen's and weighted kappa), time per labeller
  and per fruit, a change log the database refuses to edit or delete, a read-only review screen.
- **Export.** COCO JSON with stereo partners, tomato (track) IDs, flags and timing; CSV tables.

## Quick start
```
pip install -r requirements.txt
python manage.py add-user admin --name "Admin" --admin       # asks for a password
python manage.py import-pairs pairs.csv                      # see "Importing pairs" below
python app.py                                                # http://127.0.0.1:8000
```
Sign in as admin, add labellers (Dashboard → People) and give out work (Pairs → Assign, or batches below).
For a real deployment (HTTPS, backups, systemd or Docker) see **[DEPLOY.md](DEPLOY.md)** and run `python serve.py`.

### Importing pairs
`pairs.csv` has one row per stereo pair: `left_time` (`YYYY-MM-DD HH:MM`), `left_path`, `right_path`, and optionally
`source` and `period` (a camera period; batches and tracks never cross one). Images are copied into `data/images/`
(`--link` in `import-batches` keeps them in place). For batches: `python manage.py import-batches pool.csv`.

### Where things are
| Path | What |
|---|---|
| `app.py` | the web app: pages, API, database schema and migrations, COCO export |
| `batches.py` | building batches and handing them out |
| `link.py` | linking marks into one ID per tomato, ripeness/size checks, the link accuracy check |
| `agreement.py` | agreement between labellers (fruit and leaves) |
| `manage.py` | command line: users, imports, batches, linking, export, backups |
| `serve.py`, `deploy/`, `Dockerfile` | production server (waitress), Caddy, systemd, Docker |
| `static/` | the pages (labelling, dashboard, guide, ...) in plain HTML/JS/CSS |
| `tests/` | `python -m unittest discover -s tests` |
| `data/` | database, images, backups: **not in git** |

---

The rest of this file is the detailed reference.

## Screens
- **Sign in / Request access**: email (or username) and password; *Sign in with your secret key instead* below it
  (or open `/login?key`). The request form asks the person to choose a password.
- **My account** (click your name, top right): your details; choose or change your password.
- **My tasks** (graders): progress ring, *Continue labelling*, counts, and the pair list with filters (to do, done, skipped).
- **Labelling screen**: both cameras side by side; side panel with the selected fruit, the list, previous day, view and
  colour (folding sections); **Shortcuts** button or `?` shows every key.
- **Dashboard** (admins and supervisors), one tab per job: *Overview* (headline numbers, what needs attention, recent
  activity, progress per grader), *People* (requests, accounts, roles, keys; admin only), *Pairs* (status per grader,
  review, remove; assign for admins), *Agreement* (fruit and leaves), *Timing*, *Change log*, *Export*, *Settings*
  (access requests, invite code, leaf classes; admin only). The address remembers the tab (`/admin#pairs`).
- **Review screen**: every grader's marks on one pair, read only.
- **Guide** (`/guide`, open to everyone): how to label (with drawn examples), how to supervise (what the numbers mean),
  how to run the project, and common questions.
- **Guided tours**: the labelling screen, My tasks and the Dashboard each have a step-by-step tour that dims the page,
  highlights one part at a time and explains it (Next / Back, arrow keys, Esc). It starts by itself on someone's first
  visit; the **Tour** button replays it.
- **Light and dark mode**: the sun / moon button in every top bar; it follows the computer's setting until chosen, then
  remembers the choice in that browser.

## Accounts and roles
- **admin**: everything (people, requests, pairs, export). **supervisor**: sees progress and every grader's marks
  through the export, read only. **grader**: labels their own pairs and never sees anyone else's marks.
- People sign in with their **email and password**. They choose the password on the request form, or the first time
  they sign in with a key (the tool asks). Changing it later needs the current password, except right after signing in
  with a key.
- **Forgotten password**: *Forgot your password?* on the sign-in page emails a link (one hour, works once; needs email
  set up, see `pwreset.py`). Without email, press **New key** for that person.
- Everyone also has a **secret key** (`tl-...`), a backup way in. The server keeps only a hash of it, so
  a key is shown once: when you approve someone, add someone, or press **New key** (the old key then stops working).
  The first admin account can also sign in with username and password.
- **Access requests**: send the link `/signup`. People give name, email, institution, country, background,
  experience and consent. Without a code the request waits under *Access requests waiting*: choose the role and
  press **Approve** (their key appears for you to send) or **Reject**. With the invite code from the admin page
  (or the link with the code built in) they are approved at once and see their key on screen.
- **Approve from your email** (optional): with email set up, each request that waits is emailed to the admin with
  the person's details and a link. The link opens a page with **Approve** (as labeller or supervisor) and **Reject**;
  it needs no sign-in, works once and for 14 days, and cannot make anyone an admin. The person then gets an email
  (English and Turkish) saying they can sign in, or that the request was not approved. Approving on the admin page
  sends the same email. Replying to a request email writes to the person. Set up (in a private env file on the
  server, never in git): `LABELTOOL_SMTP_USER` and `LABELTOOL_SMTP_PASSWORD` (for Gmail an *app password*),
  `LABELTOOL_ADMIN_EMAIL`, `LABELTOOL_PUBLIC_URL`; optional `LABELTOOL_SMTP_HOST` / `LABELTOOL_SMTP_PORT`
  (default `smtp.gmail.com` / 587). Without them nothing is emailed and everything else works as before.
  If the host blocks the mail ports (DigitalOcean does), run `deploy/mail_relay.py` on another machine and set
  `LABELTOOL_SMTP_RELAY_URL` and `LABELTOOL_SMTP_RELAY_KEY` instead of the SMTP user and password.
- **Switch off** stops an account without deleting its marks. Requests can be closed on the admin page.
- Exports and the paper use neutral IDs (`a007`); names and emails stay on the admin page only.

## Leaves
- **Fruit / Leaves** switch at the top of the labelling screen (key **L**). The other layer stays visible, faint.
- A leaf is a **rotated box with 5 numbers**: centre x, centre y, width, height, angle. Drag to draw; the white dots
  resize it (the opposite side stays put); the round dot above it turns it. Mark it in both images like a fruit; leaf
  IDs (L01, …) carry over from the previous day the same way.
- **Health** (keys 1, 2, 3, …): healthy / disease starting / dead for now. The admin page has **Leaf health classes**
  to change them (for example after a plant expert's guidance) without touching code; a class already used cannot be removed.
- Leaves are in the change log (drawn, moved, resized, turned, health changed, renamed, deleted), timing, the review
  screen and the export: one COCO annotation per box and camera, category = health (supercategory `leaf`),
  `attributes.rbox` = the 5 numbers, `segmentation` = the 4 corners, `stereo_partner` = the same leaf in the other image.
- Agreement for leaves: see *Review and agreement* below.

## Change log
Every action is recorded: each fruit drawn, moved, resized, turned, renamed or deleted (with the mark before and
after), ripeness and hidden-level changes, skips, colour settings, sign-ins and admin actions. The database refuses
to change or delete a log entry. Admins and supervisors see it on the admin page (filter by person, pair or action)
and can download it as CSV; graders cannot see it. Saves that change nothing add nothing to the log.

## Batches (many graders)
Work is handed out in **batches** of about 30 consecutive pairs (`batches.py`).
1. Make the pool (one pair per clock hour, day and night, every season, with camera periods):
   `python scripts/scan_autumn.py`, `python scripts/find_camera_moves.py`, `python scripts/make_label_pool.py`
   in the data paper folder.
2. `python manage.py import-batches "../Data journal paper/results/label_pool.csv"` (copies the images; `--link`
   reads them from the archive, for a local copy only; `--size 30 --agreement 0.15 --graders 3` are the defaults).
   Running it again adds only new pairs. Pairs already in the tool (the pilot) join their batch and keep their labels.
3. Graders press **Get next batch** on My tasks. Each holds one open batch. Next comes, in order: the training batch
   (if one is set); the batch right after their last one; an agreement batch that still needs graders (3 each, about
   15 % of batches, spread over the season); a free batch from the least-covered month.
- Batches never span a camera move, and neighbouring batches share **two pairs** (labelled by both graders, about 6 %
  extra work), so fruit IDs can be linked across them with certainty (`batches.OVERLAP`).
- **Hand-over:** on a pair where a grader has no earlier marks of their own, the previous marks come from the pair just
  before their batch, from whoever labelled it, so IDs continue across people. In an agreement batch only the IDs and
  centres are sent (shown as ID tags; drawing around a tag takes its ID), so the three graders still judge outlines and
  ripeness independently. Marks from inside the grader's own batch are never handed over; training batches get none.
- **Lease**: a batch with no work for 7 days (Batches tab: change it) goes back to the pool; finished pairs stay
  with whoever did them. Switching someone off returns their batch at once.
- **Batches tab**: free / in progress / done, agreement batches x of 3, an estimate of the hours left (remaining
  pair labellings x median minutes per pair), and per batch: change its kind, give it to someone, take it back.
- *Previous day* marks are offered only within the same camera period (not across a move or a season).

## Review and agreement
- **Review screen** (`/review?pair=…`, the *review* links on the admin page), for admins and supervisors, read only:
  both images with every grader's marks, one colour per grader, a tick box per grader, each mark labelled
  `grader:fruit ripeness-letter`, line style showing the hidden level.
- **Agreement** (admin page card; `agreement.py`): for pairs that at least two graders marked done, each camera
  separately. Marks of two graders are the same fruit when their outlines overlap by IoU ≥ 0.3 (best overlaps first),
  and matches are joined into one fruit across all graders. Reported: fruit found by everyone and by only one grader,
  detection F1 between graders, outline IoU, size difference of the long axis, ripeness agreement and Cohen's kappa,
  hidden-level agreement, and how often fruit at each hidden level were found by everyone (are hidden fruit missed
  more?). **Download per-fruit CSV**: every fruit with who found it, out of how many graders, hidden level, ripeness
  answers, position and size.
- **Leaves** (same card, same pairs and IoU rule, with the rotated boxes): leaves found by everyone and by only one
  grader, detection F1, box IoU, long-side difference, angle difference in degrees, same health (percent and Cohen's
  kappa), health within one step (percent and linear-weighted kappa, because the classes are ordered from mildest to
  worst in the admin list), and how often leaves of each health class (worst answer) were found by everyone.
  **Download per-leaf CSV** has one row per leaf. Changing the class list changes these numbers, so report them with
  the final classes.

## Timing
- **Per pair and grader:** first opened, how often opened, marked done, and **active time**. The page counts only while
  it is visible and the grader moved, clicked, scrolled or typed in the last minute, so an idle open tab does not count.
- **Per fruit:** when it was first drawn (kept through later edits and renames), drawing time (mouse down to up, both
  images together), adjusting time (moves and resizes), and whether it was drawn or copied from the previous day.
- Admin page **Timing** card: per grader, pairs opened and done, active minutes, median seconds per done pair, fruit,
  copies, and mean drawing seconds per drawn fruit; **Download per-pair CSV** for analysis. The COCO export has
  `created_at`, `draw_ms`, `edit_ms` and `origin` per fruit.

## Labelling (for annotators)
- Work through the pairs in date order.
- Drag on an empty part of an image to draw an ellipse; drag inside to move, drag the white dots to resize and turn.
- A new outline is copied into the other image (dotted; outlines are labelled "F14 left" / "F14 right"), shifted by the median left-right offset of the items
  already marked in both images (no shift for the first one). Moving or resizing it, drawing over it, or **Enter**
  ("It fits") makes it a real outline; **Delete right copy** removes it when the fruit is not visible there. Until then
  it is stored with `unchecked` = that side, exported as `unchecked_copy: true`, and **Done** warns about it. The
  copying can be switched off under *View* (remembered per browser).
- With a fruit selected, drawing on the other image adds that view to the same fruit. If it was drawn as a separate
  fruit (nothing selected), the panel offers **Same fruit as F09** for every fruit marked only in the other image; it
  joins them (the ID, ripeness or health of the chosen one is kept, the larger hidden level wins). Choosing that ID in
  the Fruit ID list joins them too. Two outlines in the same image are never joined.
- **Shift** keeps the shape, like Photoshop: drag with Shift to draw a perfect circle (a square for leaves), Shift on
  a white dot resizes evenly without turning, Shift while moving keeps it straight across or up/down, Shift on the
  leaf turn knob turns in 15° steps. **Alt** resizes or draws from the centre. Shift+Alt together: even, from the centre.
- Grey dashed marks are your marks from the previous pair: click one to copy it with its ID, then adjust.
- **Hidden fruit:** always draw the whole fruit, including the part behind a leaf, and say how much is hidden:
  *not hidden*, *less than half*, *more than half*. If you cannot see the edge at all, draw your best guess and pick
  "more than half"; never leave a fruit out because it is hidden. The export has `occlusion`
  (`none`, `less_than_half`, `more_than_half`).
- Keys: `1 2 3` ripeness, `H` how much is hidden (steps through the three levels), `Del` delete the ellipse, `Shift+Del` delete the fruit, `+`/`-` zoom, `M` move-image mode on/off, `F` fit,
  wheel to zoom, right-drag or Space+drag to pan, `D` done and next, `N`/`P` next/previous.
- Every change is saved within a second.
- **Skip: unusable** (top bar): for a pair you cannot label, such as a washed-out image. Pick a reason (washed out,
  too dark, blurry, person in view, camera moved, other with a note); it moves on to the next pair and can be
  undone. The admin sees every skip on the admin page and can **Remove from labelling** a pair for everyone. The
  export lists the skips per image (`skipped_by`, `excluded`).
- **Colour** (side panel), for the blue early-January frames and lamp-lit nights. It only changes what you see;
  the images and labels are not changed.
  - *Auto white balance*: makes the brightest non-blown-out pixels neutral.
  - *White card*: click the white paper on the wall in each image. A pure-white (over-exposed) spot cannot be used;
    the tool says so and uses auto instead.
  - *Brightness* slider; *Reset colour* goes back to the original.
  - *Copy from previous pair* (key `C`): takes the setting of the nearest earlier pair you adjusted, since frames
    30 minutes apart usually need the same correction. The panel says which pair and which setting it would copy.
  - *Copy from last edited* (`Shift+C`): takes the colour you set most recently, on whichever pair and whatever its
    date (found from the change log), for example when you come back to work after a break or jump between batches.
  - Each pair remembers its own setting for each annotator (saved on the server): reopen a pair and it looks the way
    you left it; a pair you never adjusted opens with its original colours. The image files are never changed.

## Export
Admin page, or `python manage.py export labels.json [--user NAME]`. One COCO image per camera view; each
annotation has `attributes`: `fruit_id`, `hidden`, the ellipse (`cx, cy, rx, ry, angle` in pixels),
`side`, `annotator`, `stereo_partner` (the same fruit in the other image) and `unchecked_copy` (an outline copied
from the other image that the annotator never moved or confirmed; leave these out of training).
After a linking run (below) each fruit annotation also has `track_id` (the global tomato ID), `link_confidence`
(0-1; empty for a track's first sighting), `link_flags` and `ripeness_track`.

## Demo page (`/demo`)

Anyone can open this page, without an account, and run the paper's sizing pipeline on an example pair, or on their own left photo, right photo and
calibration file (`.npz` or `.json`). The page shows each step, the size and mass of every tomato, and the yield.

The page is off until the private data folder holds the pipeline (nothing of this is in git):

```
data/demo/pipeline/    tomato_measure_auto.py, stereo_measure.py, best.pt   (the paper's files, unchanged)
data/demo/examples/    examples.json and one folder per example: left.jpg, right.jpg, calibration.npz, thumb.jpg
data/demo/pictures/    pair_left.jpg, pair_right.jpg, camera.jpg, board.jpg          (for the explanation at the top)
```

- The pipeline needs its own packages: torch, ultralytics, opencv and matplotlib. `LABELTOOL_DEMO_PYTHON` can name a
  separate Python that has them.
- Each run is a separate process, one at a time. With the CPU-only torch
  it takes about 35 s and 650 MB of memory on a server with 1 CPU and 1 GB (plus 1 GB of swap). The normal torch needs more.
- Uploaded files are deleted when the run ends, results after an hour. Only the browser or user that started a run can see it.
- Runs are limited to 40 an hour per address, and 5 at most can wait.
- Behind Caddy, allow uploads of 45 MB on `/api/demo/run` (see `deploy/Caddyfile`).

## Leaderboard

- **My tasks** shows each grader their place this week and overall, how many pairs to the next place and the next badge,
  days in a row, and how far the whole team is. Other labellers' names are hidden until they choose to show them.
- A pair counts when it is done and had at least 15 s of active work (`MIN_ACTIVE_MS` in `leaderboard.py`), so clicking
  through copied outlines earns nothing. Opening a fast pair again and checking it makes it count.
- *Dashboard → Leaderboard* shows everyone with the fast pairs listed apart. Admins can leave a person out (a test
  account) or switch the board off for labellers.

## AI suggestions on the labelling screen

The button **Ask the AI** (or key `I`) runs the paper's detector and ellipse fit on the pair being labelled. It uses the
same files and Python as the demo (`data/demo/pipeline/`, `LABELTOOL_DEMO_PYTHON`).
- Each image is searched on its own; the two lists are then joined into one fruit per tomato (the same tomato sits by
  its disparity to the left in the right image, at about the same height). Every suggestion has an ellipse and a
  ripeness (the model's class).
- Suggestions are dashed outlines in the ripeness colour and are **never saved by themselves**. Clicking one, or
  *Accept all*, turns it into an ordinary fruit with `origin: "ai"`, which the grader then moves, resizes, re-classes
  or deletes. A fruit seen in one image only gets a dotted copy in the other, as when drawing by hand. An accepted fruit
  takes the previous day's ID when it sits inside one of the previous day's outlines.
- Who sees the button: *Settings → AI suggestions* on the admin page: admins only (the default, for testing),
  everyone, or off. *Timing* counts fruit accepted from the AI under "From AI".
- One run takes about 20-40 s and runs as its own process, taking turns with the demo runs. The answer is kept in
  `data/suggest/<pair id>.json`, so asking again (or reopening the pair) is instant until `best.pt` changes.
- On two hand-labelled pairs it found 60-80 % of the tomatoes; every fruit it found in both images was joined
  correctly, the ripeness agreed in 20 of 21, and the ellipses were within about 5 % of the grader's size.

## Linking: one ID per tomato (no manual linking)
Graders keep IDs only inside their batch. `python manage.py link` (or `POST /api/admin/link`, admin only;
`GET` shows the last run) joins all finished pairs into tomatoes `T0001`, `T0002`, ... and stores them in the `links`
table, rebuilt on every run (so the T numbers can change between runs). See `link.py`:
1. On each pair, the graders' outlines are merged by overlap into one fruit (unchecked copies are ignored).
2. Per camera period, fruit are linked hour to hour by the cheapest overall assignment. **Strong** evidence: position
   (within 1.2 fruit radii) and the left-right shift (depth). **Weak**, never a veto: size, ripeness going backwards,
   the same grader keeping the same ID. A tomato may be unseen for up to 12 h (`--max-gap-hours`).
3. If linking another way is almost as good, the tool does not guess: the tomato starts a new track and both are
   flagged `split`. A wrong join would spoil a growth curve; a split only shortens it.
4. Per track, ripeness may only go forward. The forward-only sequence with the fewest changes is `ripeness_track`;
   labels that differ get `ripeness_disagrees_with_track` (the grader's label is kept). Sizes outside 0.6-1.67x the
   track median get `size_jump`. The run prints these per grader.
Linking needs pairs about an hour apart: in the pilot (pairs 5 days apart) the fruit and camera shift 1-10 fruit
widths, so nothing is linked there, as it should be. Not yet: compensating camera drift between frames, crossing
camera moves, appearance of the crops, linking leaves.

**Tomatoes tab** (admin and supervisor): every track as a strip of crops (`/img/<pair>/<side>/crop?cx&cy&r&px`, a
square around the fruit with its outline), the frame coloured by the track's ripeness, flags as tags; filter by flag.
Admins press **Run linking** there. **Link check:** *Draw 100 random links* stores a random sample of links (two
consecutive sightings, with their pairs and positions, so answers survive later runs); the admin answers 1 same /
2 different / 3 can't tell, and the tab shows the share of correct links with a 95 % Wilson range ("can't tell" left
out). API: `GET /api/admin/tracks`, `GET /api/admin/link-check`, `POST /api/admin/link-check/sample {n}`,
`POST /api/admin/link-check/<id> {answer}`.

## Putting it online
See **[DEPLOY.md](DEPLOY.md)**: what to ask IT for, installing on Ubuntu (or Docker), HTTPS with Caddy, the daily
backup (`manage.py backup`), the first admin (`manage.py add-admin`), and moving the pilot data over.
Run it with `python serve.py` (waitress), not `python app.py`.

## Before putting it online (older notes)
- Serve it behind HTTPS (for example a reverse proxy) and set `LABELTOOL_SECURE_COOKIE=1`.
- Run with a proper WSGI server (for example `waitress` or `gunicorn`) instead of `python app.py`.
- Only import frames without people in view.

## Languages: English and Türkçe
Every page has an **English | Türkçe** switch in the top bar (and a big one on the sign-in and request pages). The
choice is remembered per browser; a browser set to Turkish starts in Turkish. The pages are written in English and
`static/i18n.js` swaps what is shown, also text the page adds later; `static/i18n-tr.js` is the dictionary.
- To change or add Turkish: edit `i18n/tr_*.json` (by string id) or `i18n/tr_extra.js` (sentences with names or numbers
  in them, values from the database, the server's messages), then run `python i18n/build.py`.
- After changing English text on a page: `python i18n/extract.py`, translate the new ids, `python i18n/build.py`.
  Text without a translation simply stays in English.
- To see what is still English on a page: in the browser console, `localStorage.setItem("lt-i18n-debug", "1")`, reload,
  then look at `I18N_MISSING`.
- Labels, IDs, exports and the change log stay in English; only what people see changes.

## Tests
`python -m unittest discover -s tests -v`

## Not in v1 yet
Row guide line on rectified pairs is coded but needs rectified images (`--rectified` on import, after the
calibration fix); merge script (one consensus label per fruit/leaf); example photo crops in the guide (it has drawn examples now).

## Licence
MIT (see `LICENSE`).
