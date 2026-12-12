# Notice Board — Deployment Guide

How the Notice Board is put on the server at `noticeboard.cc.cd` and how it is
updated afterwards.

- **Site:** https://noticeboard.cc.cd
- **Server:** Ubuntu VPS at `117.55.237.32`
- **App directory:** `/home/sarker/notice-boards`
- **Service user:** `sarker`
- **Runs under:** gunicorn + systemd, behind nginx

---

## Architecture

```
    Browser (person / display screen)
        |
        |  HTTPS  (TLS certificate from Let's Encrypt)
        v
    nginx  (117.55.237.32:80 -> :443)
        |
        |  unix socket  /run/noticeboard.sock
        v
    gunicorn  (1 worker, systemd: noticeboard.service)
        |
        +---> PostgreSQL          (database)
        +---> /home/sarker/notice-boards/media/    (uploaded images and videos)
        +---> /home/sarker/notice-boards/staticfiles/  (CSS, JavaScript, icons)
```

**Why a unix socket and not a TCP port.** The socket lives in `/run`, is owned by
`sarker:www-data` and has mode `0660`, so only nginx and the app can reach it.
Nothing on the internet can talk to gunicorn directly, and there is no port to
firewall.

**Why nginx serves `/static/` and `/media/`.** This project does not use
WhiteNoise. Without an nginx `location` block for `/static/`, every stylesheet
and script 404s and the site looks broken. The uploads in `/media/` are served
the same way.

**The shared server.** `117.55.237.32` already serves `cropmap`, `krishokcard`,
`fcshare` and `jibonjournal`. Each site has its **own** socket path, its **own**
systemd unit names and its **own** nginx site file. Never overwrite another
site's files:

| Site | socket | systemd unit | nginx file |
|---|---|---|---|
| notice-boards | `/run/noticeboard.sock` | `noticeboard.service` | `/etc/nginx/sites-available/noticeboard` |
| jibonjournal | `/run/jibon.sock` | `jibon.service` | `/etc/nginx/sites-available/jibon` |
| others | their own | their own | their own |

---

## How the pipeline works

Every push to `main` runs `.github/workflows/deploy.yml`:

```
   push to main
        |
        +-- lint ............... pyflakes over boards/, config/, scripts/
        +-- django-checks ...... manage.py check
        |                       manage.py check --deploy
        |                       manage.py makemigrations --check --dry-run
        +-- test ............... manage.py test
        |                       translations up to date?
        |
        +-- deploy (only if all three passed, and only on main)
              1. rsync the code to the server
                 (the .env file, the database, the uploads and the virtualenv
                  are excluded, so nothing on the server is overwritten)
              2. bash deploy/deploy.sh
                   - install the dependencies
                   - migrate the database
                   - collect the static files
                   - compile the translations
                   - restart the socket and the service
                   - wait for the site to answer, and fail loudly if it does not
              3. smoke test over the unix socket
              4. smoke test over https://noticeboard.cc.cd
```

**Nothing deploys unless the checks pass.** A broken commit never reaches the
server.

**The database is never reset.** `migrate` only ever adds what is missing.

---

## Part 1 — GitHub settings

Two places to go: **Actions** for the key, **Environments** for the reviewer.
Neither one is a secret except the key itself.

### The variables

Open the repository on GitHub:
**Settings → Secrets and variables → Actions → New repository variable**.

Add these three:

| Name | Value |
|---|---|
| `DEPLOY_HOST` | `117.55.237.32` |
| `DEPLOY_USER` | `sarker` |
| `DEPLOY_PATH` | `/home/sarker/notice-boards` |

These three are **variables**, not secrets: the host, the user name and the
directory are not secret, and a variable can be read by the workflow's own
`if:` condition. That is what lets the deploy job skip itself cleanly until
they are filled in, instead of failing on a missing secret.

### The secret

**Settings → Secrets and variables → Actions → New repository secret**.

| Name | Value |
|---|---|
| `DEPLOY_SSH_KEY` | the private key for the deploy user (see 2.1) |

This one *is* a secret, because it is the key that opens the server.

> The secrets in the server's `.env` file (database password, mail password,
> OAuth secrets) are **never** sent by the pipeline. They stay on the server.

### GitHub environment (optional but recommended)

**Settings → Environments → New environment**, name it `production`. The
deploy job uses it, so you can require a reviewer before a deploy goes out:
**Environment settings → Deployment protection rules → Required reviewers**.
Add yourself. Every deploy then waits for your approval.

---

## Part 2 — Server setup (done once)

### 2.1 The deploy SSH key

> **Generate the key on your own machine, not on the server.**
>
> The pair has two halves. The **public** half (`*.pub`) is a lock; the
> **private** half is the key that opens it. GitHub Actions needs the private
> half in order to log into the server, so it is the private half that goes
> into GitHub — and the private half must never live on the server. If you
> generate the pair on the server, you end up copying the private key off the
> server by hand, and the server then holds a key that can log into itself.

On your own machine:

```bash
ssh-keygen -t ed25519 -C "notice-boards-deploy" -f ~/.ssh/noticeboard_deploy
```

Put the **public** key (`~/.ssh/noticeboard_deploy.pub`) on the server:

```bash
ssh sarker@117.55.237.32 "mkdir -p ~/.ssh && chmod 700 ~/.ssh"
ssh sarker@117.55.237.32 "cat >> ~/.ssh/authorized_keys" < ~/.ssh/noticeboard_deploy.pub
ssh sarker@117.55.237.32 "chmod 600 ~/.ssh/authorized_keys"
```

Then paste the **private** key into the `DEPLOY_SSH_KEY` secret on GitHub:

```bash
cat ~/.ssh/noticeboard_deploy
```

Keep the `~` part out of the secret: paste only the `-----BEGIN OPENSSH PRIVATE
KEY-----` block.

Check that the pair worked before wiring it into GitHub:

```bash
ssh -i ~/.ssh/noticeboard_deploy sarker@117.55.237.32 "echo it works"
```

### 2.2 Passwordless sudo

The deploy script needs `sudo` for three things only: installing the systemd
units, `daemon-reload` and restarting the service. Grant exactly those:

```bash
sudo visudo /etc/sudoers.d/noticeboard-deploy
```

with this line:

```
sarker ALL=(ALL) NOPASSWD: /bin/cp /etc/systemd/system/noticeboard.service, /bin/cp /etc/systemd/system/noticeboard.socket, /usr/bin/sed -i *, /bin/systemctl daemon-reload, /bin/systemctl enable *, /bin/systemctl restart *, /usr/bin/journalctl -u noticeboard *
```

(`sed -i` needs the `*` because the script rewrites the `User=` and
`WorkingDirectory=` lines in the unit file.)

> The `sarker` user may already have a wider sudo rule from another project on
> this server. If so, leave it alone — this one only adds what is missing.

### 2.3 System packages

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx rsync curl postgresql postgresql-contrib
```

> **Python version.** Django 6.0 needs **Python 3.12 or newer**. Ubuntu 24.04
> ships 3.12 and works out of the box. Ubuntu 22.04 ships 3.10, which is too
> old — check with `python3 --version`, and if it says 3.10, either move to
> 24.04 or install 3.12 from the deadsnakes PPA.

### 2.4 PostgreSQL

```bash
sudo -u postgres psql <<'SQL'
CREATE USER noticeboard WITH PASSWORD 'a-long-random-password';
CREATE DATABASE noticeboard OWNER noticeboard;
\q
SQL
```

Put the same password in the server's `.env` (see 2.7). The connection is over
the loopback interface only, so the password never crosses a network.

### 2.5 DNS

Point `noticeboard.cc.cd` at the server:

```
noticeboard.cc.cd.   A   117.55.237.32
```

Wait for it to spread, then check:

```bash
dig +short noticeboard.cc.cd
```

It must print `117.55.237.32`. **Let's Encrypt will not issue a certificate for
a name that does not resolve to this server.**

### 2.6 The app directory and the code

```bash
ssh sarker@117.55.237.32
cd /home/sarker
git clone git@github.com:manikdae34/notice-boards.git notice-boards
cd notice-boards
```

### 2.7 The environment file

```bash
cp deploy/.env.production.example .env
chmod 600 .env
nano .env
```

Fill in at least:

```ini
DJANGO_SECRET_KEY=<a long random string>
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=noticeboard.cc.cd
DJANGO_CSRF_TRUSTED_ORIGINS=https://noticeboard.cc.cd
DJANGO_HTTPS=1
DJANGO_BEHIND_PROXY=1
DJANGO_HSTS_SECONDS=31536000

DJANGO_DB_ENGINE=postgresql
DJANGO_DB_NAME=noticeboard
DJANGO_DB_USER=noticeboard
DJANGO_DB_PASSWORD=<the password from 2.4>
DJANGO_DB_HOST=127.0.0.1
DJANGO_DB_PORT=5432

DJANGO_MEDIA_ROOT=/home/sarker/notice-boards/media
NOTICEBOARD_SITE_URL=https://noticeboard.cc.cd
```

Generate a secret key with:

```bash
env/bin/python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```

> **`DJANGO_BEHIND_PROXY=1` is not optional.** It makes Django read the site's
> address from `X-Forwarded-Host` and the scheme from `X-Forwarded-Proto`.
> Passkeys are tied to the address the browser saw, so without it **every
> passkey is refused** with "That passkey could not be used." It is also what
> stops the HTTPS redirect turning into a loop.

### 2.8 The first deploy

Run the script by hand the first time, so you can read every step:

```bash
cd /home/sarker/notice-boards
bash deploy/deploy.sh /home/sarker/notice-boards
```

It creates the virtualenv, installs the packages, applies the migrations,
collects the static files, compiles the translations and starts the service.

The first run stops after copying the template and asks you to edit `.env`.
Edit it (2.7) and run it again.

### 2.9 An admin account

```bash
cd /home/sarker/notice-boards
env/bin/python manage.py createsuperuser
```

### 2.10 nginx

```bash
sudo cp /home/sarker/notice-boards/deploy/nginx.conf /etc/nginx/sites-available/noticeboard
sudo ln -s /etc/nginx/sites-available/noticeboard /etc/nginx/sites-enabled/noticeboard
sudo nginx -t
sudo systemctl reload nginx
```

`nginx -t` must say "syntax is ok" and "test is successful". If the site file
is already linked, `ln -s` complains — that is harmless.

### 2.11 The TLS certificate

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d noticeboard.cc.cd
```

Answer `Y` to "redirect all traffic to HTTPS". certbot rewrites the nginx site
file in place, adding the `443` server block and the certificate lines. **Do
not hand-edit those additions** — re-running certbot regenerates them.

certbot also installs a timer that renews the certificate twice a day. Check it:

```bash
sudo systemctl status certbot.timer
sudo certbot renew --dry-run
```

### 2.12 The alert emails (optional but needed for the site to be useful)

The emergency alert emails are sent by a command, not by a web request, so
they need a cron job of their own. Run it as a systemd timer instead of cron,
so it survives a reboot and writes to the service log:

```bash
sudo tee /etc/systemd/system/noticeboard-alerts.service >/dev/null <<'UNIT'
[Unit]
Description=Send the Notice Board alert emails
After=network.target

[Service]
Type=oneshot
User=sarker
Group=www-data
WorkingDirectory=/home/sarker/notice-boards
EnvironmentFile=-/home/sarker/notice-boards/.env
ExecStart=/home/sarker/notice-boards/env/bin/python manage.py send_alert_emails
UNIT

sudo tee /etc/systemd/system/noticeboard-alerts.timer >/dev/null <<'UNIT'
[Unit]
Description=Send the Notice Board alert emails every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=10s

[Install]
WantedBy=timers.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now noticeboard-alerts.timer
```

Check it:

```bash
systemctl list-timers noticeboard-alerts.timer
sudo journalctl -u noticeboard-alerts -n 20
```

---

## Part 3 — Deploying

### The normal way

Push to `main`:

```bash
git push origin main
```

Watch it on GitHub: **Actions → the running workflow**. The pipeline lints,
checks, tests and then deploys. The deploy job waits for your approval if you
set up a reviewer in Part 1.

### By hand

```bash
ssh sarker@117.55.237.32
cd /home/sarker/notice-boards
git pull origin main
bash deploy/deploy.sh /home/sarker/notice-boards
```

### Rolling back

```bash
ssh sarker@117.55.237.32
cd /home/sarker/notice-boards
git log --oneline -5          # find the commit before the bad one
git checkout <that commit>
bash deploy/deploy.sh /home/sarker/notice-boards
```

**Read this before rolling back a release that had migrations.** `migrate` only
ever goes forward. If the bad release added a migration, rolling the code back
leaves the database one step ahead of the code. Django will usually carry on
working, but the honest fix is to restore a database backup (see Part 4).

To go back to the tip later:

```bash
git checkout main
bash deploy/deploy.sh /home/sarker/notice-boards
```

---

## Part 4 — Maintenance

### Backups

The database is the only thing that cannot be rebuilt. Back it up:

```bash
sudo -u postgres pg_dump noticeboard | gzip > /home/sarker/notice-boards/backups/noticeboard-$(date +%F-%H%M).sql.gz
```

Keep a week of them:

```bash
sudo tee /etc/systemd/system/noticeboard-backup.service >/dev/null <<'UNIT'
[Unit]
Description=Back up the Notice Board database

[Service]
Type=oneshot
User=sarker
ExecStart=/bin/bash -c "sudo -u postgres pg_dump noticeboard | gzip > /home/sarker/notice-boards/backups/noticeboard-$(date +\%F-\%H\%M).sql.gz"
UNIT

sudo tee /etc/systemd/system/noticeboard-backup.timer >/dev/null <<'UNIT'
[Unit]
Description=Back up the Notice Board database every night

[Timer]
OnCalendar=*-*-* 02:30:00
Persistent=true

[Install]
WantedBy=timers.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now noticeboard-backup.timer
```

To restore:

```bash
gunzip -c backups/noticeboard-2026-01-01-0230.sql.gz | sudo -u postgres psql noticeboard
```

**The uploads in `media/` need backing up too** — they are not in the database.
Copy them somewhere else with `rsync`:

```bash
rsync -a --delete /home/sarker/notice-boards/media/ /backup/noticeboard-media/
```

### Logs

```bash
sudo journalctl -u noticeboard -f          # follow the app's log
sudo journalctl -u noticeboard --since "1 hour ago"
sudo tail -f /var/log/nginx/access.log
sudo tail -f /var/log/nginx/error.log
```

### Restarting the app

```bash
sudo systemctl restart noticeboard
```

### The server running out of memory

The server has **1 GB of RAM**, and it already hosts several other sites. So
gunicorn runs with **one worker** (`deploy/noticeboard.service`). Each worker is
a separate process with its own copy of the app, and gunicorn's usual advice of
`2 * CPU + 1` workers would not fit in that memory.

If the site feels slow with more than one person on it at once, check the memory
before adding workers:

```bash
free -h
ps -o pid,rss,cmd -C gunicorn      # how much each worker is holding
```

A worker that sits at 150–250 MB is normal for Django. If there is 400 MB or
more free, raising `--workers` to `2` in `deploy/noticeboard.service` is
reasonable — and the next deploy picks the change up, because the deploy script
copies the unit file onto the server and restarts the service.

If the machine is already swapping, the answer is more memory, not more workers.

### The disk filling up

```bash
df -h /
du -sh /home/sarker/notice-boards/media /home/sarker/notice-boards/backups
```

Old backups and old uploads are usually the reason. Keep the media folder under
watch — it only grows.

---

## Part 5 — Troubleshooting

### The site is down

```bash
systemctl status noticeboard.socket noticeboard
sudo journalctl -u noticeboard -n 50
```

### The deploy job fails

Open the workflow run on GitHub and read the failing step.

| What you see | What it means | What to do |
|---|---|---|
| The deploy job is **skipped** | `DEPLOY_HOST` or `DEPLOY_PATH` is not set as a repository variable | Check Part 1 |
| `Permission denied (publickey)` | The `DEPLOY_SSH_KEY` secret is wrong or the public key is not on the server | Check 2.1 |
| `Host key verification failed` | The server's host key changed | Delete the old line from `~/.ssh/known_hosts` on the runner and re-run |
| `sudo: a password is required` | The sudoers rule is missing or wrong | Check 2.2 |
| `!! The site did not answer` | The service started but the app failed | `sudo journalctl -u noticeboard -n 40` |
| `nginx: [emerg] ...` | The nginx site file is wrong | `sudo nginx -t` |
| The tests failed | The commit is broken | Fix it; nothing was deployed |

### The site is up but looks broken (no CSS, no JavaScript)

The static files were not collected, or nginx is not serving them.

```bash
ls /home/sarker/notice-boards/staticfiles/ | head
sudo nginx -t
grep -n "location /static/" /etc/nginx/sites-available/noticeboard
```

### Every passkey is refused

"**That passkey could not be used.** It may belong to another address…"

The server thinks the site's address is something other than
`noticeboard.cc.cd`. Two things must both be true:

```bash
grep DJANGO_BEHIND_PROXY /home/sarker/notice-boards/.env   # must be 1
grep X-Forwarded-Host /etc/nginx/sites-available/noticeboard
```

`DJANGO_BEHIND_PROXY=1` tells Django to read the address from
`X-Forwarded-Host`, and nginx has to actually send it. If either is missing,
Django falls back to `localhost` and every passkey is refused.

A passkey also **cannot** be created on a plain `http://` address other than
`localhost`. If the certificate is not in place yet, passkeys will not work
until it is — use the password in the meantime.

### "CSRF verification failed" on every form

`DJANGO_CSRF_TRUSTED_ORIGINS` does not match the address the browser used:

```bash
grep DJANGO_CSRF_TRUSTED_ORIGINS /home/sarker/notice-boards/.env
```

It must be the full origin, with the scheme: `https://noticeboard.cc.cd`.

### Redirect loop (the site bounces between http and https)

`DJANGO_BEHIND_PROXY=1` is missing, so Django does not know the request was
already secure:

```bash
grep DJANGO_BEHIND_PROXY /home/sarker/notice-boards/.env
```

Check that nginx sends `X-Forwarded-Proto`:

```bash
sudo nginx -T | grep X-Forwarded-Proto
```

### "DisallowedHost"

`DJANGO_ALLOWED_HOSTS` does not list the address the browser used. It must be
the **host name**, without the scheme and without a path:

```ini
DJANGO_ALLOWED_HOSTS=noticeboard.cc.cd
```

### The certificate is not issued

```bash
sudo certbot certonly --nginx -d noticeboard.cc.cd
```

Common causes:

- the name does not resolve to `117.55.237.32` (`dig +short noticeboard.cc.cd`)
- port 80 is closed, so the check cannot reach the server
- the nginx site file is not enabled, so there is nothing to answer the check

### Emails are not going out

```bash
sudo journalctl -u noticeboard | grep -i mail
```

- `DJANGO_EMAIL_HOST` blank means the emails are **printed to the log** instead
  of being sent. That is the development default.
- For Gmail, `DJANGO_EMAIL_HOST_PASSWORD` must be an **App Password**, not the
  account password.
- `DJANGO_DEFAULT_FROM_EMAIL` should match the account the mail is sent from.

### The display screens do not update

```bash
grep NOTICEBOARD_POLL_SECONDS /home/sarker/notice-boards/.env
sudo journalctl -u noticeboard -f
```

The screens poll the server at `/display/<token>/data/`; if the poll fails, they
keep the last notice they saw. Check that the screen's browser can reach
`https://noticeboard.cc.cd`, and that the display's token is still valid.

Note that a display screen signs in with a token in the address, not with a
session, so it needs no account. It must, however, reach the site over **HTTPS**
if it is to use push notifications.

### The uploads do not show up

```bash
ls -la /home/sarker/notice-boards/media/
grep MEDIA_ROOT /home/sarker/notice-boards/.env
sudo grep -n "location /media/" /etc/nginx/sites-available/noticeboard
```

The app writes to `DJANGO_MEDIA_ROOT`; nginx serves `/home/sarker/notice-boards/media/`.
The two must be the same folder, and it must be readable by `www-data`.

### Uploads fail with "413 Request Entity Too Large"

nginx's limit is smaller than the app's:

```ini
# deploy/nginx.conf
client_max_body_size 200M;
```

and in `.env`:

```ini
NOTICEBOARD_MAX_UPLOAD_MB=200
```

Keep them in step, then `sudo nginx -t && sudo systemctl reload nginx`.

---

## Part 6 — A quick checklist for the first deploy

- [ ] `dig +short noticeboard.cc.cd` prints `117.55.237.32`
- [ ] Python on the server is 3.12 or newer
- [ ] PostgreSQL has the `noticeboard` user and database
- [ ] The deploy public key is in `~/.ssh/authorized_keys`
- [ ] The sudoers rule is in place
- [ ] `.env` is filled in and `chmod 600`
- [ ] `DJANGO_BEHIND_PROXY=1` is in `.env`
- [ ] `deploy/deploy.sh` has run once by hand without error
- [ ] `sudo nginx -t` passes
- [ ] `certbot --nginx -d noticeboard.cc.cd` has issued a certificate
- [ ] `sudo systemctl is-active noticeboard` says `active`
- [ ] https://noticeboard.cc.cd/ opens and looks right
- [ ] The Bangla version works (switch the language with the button in the
      header; the choice is kept in a cookie, so there is no `/bn/` address)
- [ ] A passkey can be created and used
- [ ] The three GitHub variables and the one secret are set
- [ ] The backup timer is enabled
