# Putting the labelling tool online

The tool is small; the images are what need space. 70 pairs (both cameras) are about 130 MB; all 10,400 time-lapse
images about 9.5 GB. Labels live in one SQLite file (`data/labels.db`) that must be backed up every day.

Google Drive cannot run the tool (it stores files, it does not run programs); at most it can carry the images to the
server.

## 1. What to ask for (message for the IT team)

> For the tomato labelling tool we need a small Linux server reachable from Türkiye and Pakistan:
> - Ubuntu 22.04 or 24.04, 2 CPU cores, 4 GB RAM, 50 GB disk
> - a web address for it, for example labels.<department>.gtu.edu.tr, pointing to the server
> - ports 80 and 443 open to the internet (HTTPS; the certificate is made automatically)
> - SSH access for the maintainer, with sudo
> The tool is a Python web app (Flask) with its own logins; nothing else at GTU is touched.

If IT prefers to put it behind the university's own HTTPS proxy, ask them to forward the address to port 8000 of the
server; then skip Caddy (step 3) and keep `LABELTOOL_BEHIND_PROXY=1`.

## 2. Install (option A: directly on Ubuntu, recommended)

```bash
sudo apt update && sudo apt install -y python3-venv caddy
sudo useradd --system --create-home --home-dir /srv/labeltool labeltool
sudo -u labeltool mkdir -p /srv/labeltool/app /srv/labeltool/data/images
# copy this labeltool folder (without data/) into /srv/labeltool/app, e.g. from your PC:
#   scp -r app.py agreement.py batches.py manage.py serve.py requirements.txt static deploy user@server:/tmp/labeltool/
sudo cp -r /tmp/labeltool/* /srv/labeltool/app/ && sudo chown -R labeltool /srv/labeltool/app
sudo -u labeltool python3 -m venv /srv/labeltool/venv
sudo -u labeltool /srv/labeltool/venv/bin/pip install -r /srv/labeltool/app/requirements.txt
```

## 3. HTTPS and start-up

```bash
sudo cp /srv/labeltool/app/deploy/labeltool.service /srv/labeltool/app/deploy/labeltool-backup.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now labeltool labeltool-backup.timer
# put the real address in deploy/Caddyfile, then:
sudo cp /srv/labeltool/app/deploy/Caddyfile /etc/caddy/Caddyfile && sudo systemctl reload caddy
curl https://labels.<your address>/healthz        # answers {"ok": true}
```

## 4. Images, batches and the first admin

The work is the labelling pool: one pair per hour, day and night, all seasons (2,465 pairs, about 12 GB of images),
cut into batches of 30 (see the README, *Batches*).

**On your PC** (in `Thesis/Data journal paper`): gather just the pool's images into one folder, then upload it
together with the pool list.
```bash
python scripts/make_label_pool.py --copy-to D:/pool_upload
scp -r D:/pool_upload user@server:/tmp/pool_upload          # or rsync -a, which can resume
scp results/label_pool.csv user@server:/tmp/
```
**On the server**:
```bash
sudo mkdir -p /srv/archive && sudo mv /tmp/pool_upload/* /srv/archive/ && sudo chown -R labeltool /srv/archive
cd /srv/labeltool/app
sudo -u labeltool LABELTOOL_DATA=/srv/labeltool/data /srv/labeltool/venv/bin/python manage.py import-batches \
     /tmp/label_pool.csv --path-from 'E:\Masters AI GTU' --path-to /srv/archive
sudo -u labeltool LABELTOOL_DATA=/srv/labeltool/data /srv/labeltool/venv/bin/python manage.py add-admin "Your Name" you@example.org
```
`import-batches` checks that every image is found under the new path before it imports anything, copies the images
into the tool's data folder (after that, `/srv/archive` can be deleted) and prints the number of batches (96, 14 of
them agreement batches). `add-admin` prints your secret key once. Sign in with it, open requests or add people; the
graders then press **Get next batch** themselves. The disk needs about 30 GB free during this (the upload plus the
tool's copy), so the 50 GB asked for is enough.

**Moving the pilot instead of starting fresh:** stop the tool, copy your PC's `labeltool/data/` (labels.db and
images/) to `/srv/labeltool/data/`, `chown -R labeltool` it, start the tool, then run `import-batches` as above. Every
account, mark and log entry comes along, and pilot pairs that are also in the pool join their batch with their labels.

## 5. Every day

- Backups: `data/backups/labels_YYYYMMDD_HHMMSS.db`, made at 03:00, the newest 30 kept. Copy them off the server now
  and then (they are small). A manual one any time: `manage.py backup`.
- Health: `https://<address>/healthz`.
- Updating the code: copy the new files into `/srv/labeltool/app`, then `sudo systemctl restart labeltool`.
  The database updates itself on start.
- Lost admin key: `manage.py new-key a001` (or your username) on the server.

## Option B: Docker

If the server has Docker: put the address in `deploy/Caddyfile.docker`, then from the labeltool folder
`docker compose -f deploy/docker-compose.yml up -d`. Data stays in `labeltool/data/` on the server. Run manage.py
commands with `docker compose -f deploy/docker-compose.yml exec app python manage.py ...`.

## What protects it

- HTTPS only (Caddy), session cookies marked secure, login with long random keys stored only as hashes.
- At most 10 wrong keys per address in 15 minutes, 5 access requests per address per hour.
- Security headers (no framing, no foreign scripts), 1 MB request limit, the app listening only on 127.0.0.1.
- Graders see only their own pairs and marks; the change log cannot be edited or deleted.
