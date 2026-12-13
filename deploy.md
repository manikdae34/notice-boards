# Notice Board — Deployment Guide

How the Notice Board is put on the server at `noticeboard.cc.cd` and how it is
updated afterwards.

- **Site:** https://noticeboard.cc.cd
- **Server:** Ubuntu VPS at `36.50.11.181`
- **App directory:** `/home/dae/notice-boards`
- **Service user:** `dae`
- **Runs under:** gunicorn + systemd, behind nginx

---

## Architecture

```
    Browser (person / display screen)
        |
        |  HTTPS  (TLS certificate held by Cloudflare)
        v
    Cloudflare  (noticeboard.cc.cd, proxied)
        |
        |  HTTPS  (port 443, from Cloudflare to the server)
        v
    nginx  (36.50.11.181:443, server_name noticeboard.cc.cd)
        |
        |  unix socket  /run/noticeboard.sock
        v
    gunicorn  (3 workers, systemd: noticeboard.service)
        |
        +---> PostgreSQL          (database)
        +---> /home/dae/notice-boards/media/    (uploaded images and videos)
        +---> /home/dae/notice-boards/staticfiles/  (CSS, JavaScript, icons)
```

> **The leg from Cloudflare to this server is HTTPS on port 443**, not plain
> HTTP. Cloudflare holds the certificate the browser sees, but it still
> encrypts the leg to the origin. So this server needs a `443` server block
> of its own — and a certificate to go with it. If it has neither, the
> request lands in another site's block and the browser gets a bare
> **HTTP 400**. See 2.10 and 2.11.

**Why a unix socket and not a TCP port.** The socket lives in `/run`, is owned by
`dae:www-data` and has mode `0660`, so only nginx and the app can reach it.
Nothing on the internet can talk to gunicorn directly, and there is no port to
firewall.

**Why nginx serves `/static/` and `/media/`.** This project does not use
WhiteNoise. Without an nginx `location` block for `/static/`, every stylesheet
and script 404s and the site looks broken. The uploads in `/media/` are served
the same way.

**One site per socket, unit and nginx file.** If this server also runs other
sites, each of them has its **own** socket path, its **own** systemd unit names
and its **own** nginx site file — with **its own `server_name` on both the
port 80 and the port 443 block**. Never overwrite another site's files, and
never let two sites share a `server_name`:

| Site | socket | systemd unit | nginx file |
|---|---|---|---|
| notice-boards | `/run/noticeboard.sock` | `noticeboard.service` | `/etc/nginx/sites-available/noticeboard` |
| others | their own | their own | their own |

Check what is already on the box before installing anything:

```bash
ls /etc/nginx/sites-available/
ls /etc/systemd/system/*.socket
```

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

**The server is a git clone, but the pipeline does not use it.** The workflow
copies the code with `rsync` and excludes `.git`, so the pipeline overwrites
the working files without touching the server's git history. The server's
`git pull` (Part 3) is the *manual* path; the pipeline's `rsync` is the
automatic one. Both end up with the same files — only the history differs.

---

## Part 1 — GitHub settings

Two places to go: **Actions** for the key, **Environments** for the reviewer.
Neither one is a secret except the key itself.

### The switch

Open the repository on GitHub:
**Settings → Secrets and variables → Actions → New repository variable**.

Add this one:

| Name | Value |
|---|---|
| `DEPLOY_ENABLED` | `true` |

This is the switch that turns the deploy on. It is a **variable**, not a
secret, and that is not an oversight: GitHub does not let a job's `if:`
condition read the `secrets` context. A condition written as
`secrets.DEPLOY_HOST != ''` is rejected when the workflow is parsed, and the
whole run fails with no jobs at all and nothing to read. A variable can be
read there. This one is only ever `true` or `false`, so there is nothing in
it worth hiding.

Set it to `false` to stop the pipeline deploying without deleting anything.

### The details

**Settings → Secrets and variables → Actions → New repository secret**.

| Name | Value |
|---|---|
| `DEPLOY_HOST` | `36.50.11.181` |
| `DEPLOY_USER` | `dae` |
| `DEPLOY_PATH` | `/home/dae/notice-boards` |
| `DEPLOY_SSH_KEY` | the private key for the deploy user, generated on the server in 2.1 — paste the whole `-----BEGIN…-----END` block |

These are **secrets**, because a secret is the only kind that can be read
from inside a step without the value being written into the workflow file.

> **The Secrets tab and the Variables tab are different places.** On the
> "Secrets and variables" page, GitHub shows two tabs: **Secrets** and
> **Variables**. A secret added under Variables does not count, and the
> other way round. `DEPLOY_ENABLED` is a variable; the four above are
> secrets.
>
> **"This job was skipped" means exactly one thing:** `DEPLOY_ENABLED` is not
> `true` on the Variables tab.
>
> To check what is there: **Settings → Secrets and variables → Actions** shows
> both tabs. The *Deploy settings* job on every run prints each name as
> `set` or `empty` — never the value — so the log says which one is missing.
>
> The values are read at the moment the job starts, so anything added after a
> push needs a new run to pick it up — re-running the skipped job from the
> Actions tab works too, because it re-evaluates the condition.

> The secrets in the server's `.env` file (database password, mail password,
> OAuth secrets) are **never** sent by the pipeline. They stay on the server.

### GitHub environment (optional but recommended)

**Settings → Environments → New environment**, name it `production`. The
deploy job uses it, so you can require a reviewer before a deploy goes out:
**Environment settings → Deployment protection rules → Required reviewers**.
Add yourself. Every deploy then waits for your approval.

---

## Part 2 — Server setup (done once)

Do these in order. Each one builds on the last, and the checklist at the end
of this guide (Part 6) is the same list in a shorter form.

| Step | What it is | Where it runs |
|---|---|---|
| 2.1 | The deploy SSH key | the server |
| 2.2 | Passwordless sudo, for the deploy script | the server |
| 2.3 | The system packages | the server |
| 2.4 | The PostgreSQL user and database | the server |
| 2.5 | The DNS record | your DNS provider |
| 2.6 | The app directory and the code | the server |
| 2.7 | The environment file | the server |
| 2.8 | The first deploy | the server |
| 2.9 | An admin account | the server |
| 2.10 | nginx | the server |
| 2.11 | The TLS certificate | the server (optional — Cloudflare already holds one) |
| 2.12 | The alert emails | the server |

`ssh cone` in the steps below is your own alias for this server in
`~/.ssh/config`. If you do not have one, use `dae@36.50.11.181` instead.

> **The alias may still point at the old machine.** If `ssh cone` still lands
> you on the previous VPS, your `~/.ssh/config` has not been updated. Point it
> at the new server:
>
> ```
> Host cone
>     HostName 36.50.11.181
>     User dae
>     IdentityFile ~/.ssh/id_ed25519
> ```
>
> Check which machine you are on before running anything:
>
> ```bash
> ssh cone "hostname && whoami"
> ```
>
> It must print the new server's name and `dae`.

### 2.1 The deploy SSH key

> **This key is generated on the server.** You asked for that, and it works —
> with one thing to be careful about at the end.
>
> The pair has two halves. The **public** half (`*.pub`) is a lock; the
> **private** half is the key that opens it. GitHub Actions needs the private
> half in order to log into the server, so the private half is what goes into
> GitHub.

This matches what the other projects on this server already do — the server's
`authorized_keys` holds `jibon-deploy`, `shaili-deploy`, `cropmap-server-deploy-key`,
`fcshare-deploy` and `bazaar-deploy`, one key per project.

Log in to the server:

```bash
ssh cone
```

Generate the pair there:

```bash
ssh-keygen -t ed25519 -C "notice-boards-deploy" -f ~/.ssh/noticeboard_deploy -N ""
```

It prints something like:

```
Your identification has been saved in /home/dae/.ssh/noticeboard_deploy
Your public key has been saved in /home/dae/.ssh/noticeboard_deploy.pub
```

`-N ""` sets an empty passphrase, because the pipeline runs unattended and
cannot be asked for one.

> **If you run this twice,** `ssh-keygen` will say
> `~/.ssh/noticeboard_deploy already exists` and stop. That is the safe
> behaviour — it will not overwrite a key that is already in use. If you
> really want a fresh pair, move the old one aside first:
>
> ```bash
> mv ~/.ssh/noticeboard_deploy ~/.ssh/noticeboard_deploy.old
> mv ~/.ssh/noticeboard_deploy.pub ~/.ssh/noticeboard_deploy.pub.old
> ```
>
> Remember to remove the old public half from `authorized_keys` too, or the
> old key stays able to log in.

Make sure the private half is not readable by anyone else:

```bash
chmod 600 ~/.ssh/noticeboard_deploy
chmod 644 ~/.ssh/noticeboard_deploy.pub
```

Now put the **public** key into your login list:

```bash
cat ~/.ssh/noticeboard_deploy.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
```

Check that it landed:

```bash
ssh-keygen -lf ~/.ssh/authorized_keys | grep notice-boards-deploy
```

**Now get the private key off the server.** It has to reach GitHub, and
GitHub is not on the server. Print it and copy it:

```bash
cat ~/.ssh/noticeboard_deploy
```

It prints a block like:

```
-----BEGIN OPENSSH PRIVATE KEY-----
b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW
QyNTUxOQAAAC...
-----END OPENSSH PRIVATE KEY-----
```

Copy **the whole block**, from `-----BEGIN` to `-----END`. Then paste it into
the `DEPLOY_SSH_KEY` secret on GitHub (**Settings → Secrets and variables →
Actions → New repository secret**).

Now keep a copy of the private key on your own machine, because the manual
deploy steps in Part 3 use it:

```bash
# on your own machine — paste the block you copied into a file
cat > ~/.ssh/noticeboard_deploy <<'EOF'
-----BEGIN OPENSSH PRIVATE KEY-----
...the lines you copied...
-----END OPENSSH PRIVATE KEY-----
EOF
chmod 600 ~/.ssh/noticeboard_deploy
```

Check the pair works:

```bash
ssh -i ~/.ssh/noticeboard_deploy dae@36.50.11.181 "echo it works"
```

It must print `it works`. If it says `Permission denied (publickey)`, the
public half did not land in `authorized_keys` — go back two steps.

> **Delete the private key from the server now.** This is the one real
> drawback of generating the key on the VPS: while the private half sits in
> `~/.ssh/noticeboard_deploy`, the server holds a key that can log into
> itself. Anyone who gets a shell on the box as `dae` can use it.
>
> ```bash
> # on the server
> rm ~/.ssh/noticeboard_deploy
> ```
>
> The **public** half stays — that is what goes in `authorized_keys`, and it
> is what GitHub's copy of the private key needs to match. The key still
> works after the private half is gone from the server, because the server
> only ever checks the public half.

> **Why a separate key rather than the one you log in with.** Your personal
> `~/.ssh/id_ed25519` is already on this server and already registered with
> GitHub, so reusing it would work and would save a step. The dedicated key is
> better because a leak of this project's `DEPLOY_SSH_KEY` secret then grants
> only the deploy, not your interactive access to the server and everything
> else that key opens.

### 2.2 Passwordless sudo

The deploy script needs `sudo` for these things: installing the systemd units
and the nginx site file, `daemon-reload`, restarting the service, reloading
nginx, making the directory for the certificate, and reading the logs when
something goes wrong. Grant exactly those.

**Run this on the server.** It asks for your password once, writes the rule,
sets the mode and checks the syntax:

```bash
printf '%s\n' \
  'dae ALL=(ALL) NOPASSWD:' \
  ' /usr/bin/cp *' \
  ', /usr/bin/sed -i *' \
  ', /usr/bin/mkdir -p *' \
  ', /usr/bin/chmod *' \
  ', /usr/bin/ln -s *' \
  ', /usr/bin/cmp -s *' \
  ', /usr/bin/grep *' \
  ', /usr/bin/rm -rf /etc/letsencrypt/live/noticeboard.cc.cd' \
  ', /usr/bin/rm -f /etc/letsencrypt/renewal/noticeboard.cc.cd.conf' \
  ', /usr/sbin/nginx -t' \
  ', /usr/bin/systemctl daemon-reload' \
  ', /usr/bin/systemctl enable *' \
  ', /usr/bin/systemctl restart *' \
  ', /usr/bin/systemctl reload nginx' \
  ', /usr/bin/journalctl -u noticeboard *' \
  | tr -d '\n' > /tmp/nb-rule && printf '\n' >> /tmp/nb-rule
sudo cp /tmp/nb-rule /etc/sudoers.d/noticeboard-deploy
sudo chmod 440 /etc/sudoers.d/noticeboard-deploy
sudo visudo -c -f /etc/sudoers.d/noticeboard-deploy
```

The last line must say `parsed OK`. If it complains, the file is broken and
sudo will fall back to asking for a password for everything — fix the typo
before going on.

> **Why the rule is written in pieces.** A sudoers rule has to be on **one
> line**, and that line has to **end with a newline**. Written out in full it
> is longer than a terminal or a chat window will hold on one line — and if
> that wrap is saved into the file, the rule becomes a syntax error (`expected
> path to binary`, `garbage at end of line`). If the newline at the end is
> missing instead, the error is `missing line terminator at end of file`.
>
> The command above avoids both: the pieces are joined into one line with
> `tr -d '\n'`, the newline is added back with `printf '\n' >>`, and no
> individual line of the command is long enough to be wrapped in the first
> place. The rule is written to a temporary file first and only copied into
> place once it is complete, so a half-written file is never left behind.

> **Why the two `rm` rules name exact paths.** The deploy script clears a
> stand-in certificate out of certbot's directory so that certbot can issue a
> real one. Those two rules name the two paths it touches and nothing else —
> a blanket `rm -rf *` would let anything remove anything.

> **Why `nginx -t` is in the rule.** The deploy script checks the nginx
> configuration before reloading it. Without the rule, the check asks for a
> password in the middle of a deploy, and the deploy stops there.

To check it took:

```bash
ls -la /etc/sudoers.d/noticeboard-deploy
sudo -n -u dae sudo -n journalctl -u noticeboard --no-pager -n 1
sudo -n cp deploy/noticeboard.service /tmp/nb-test.service && echo "cp works" && rm -f /tmp/nb-test.service
sudo -n nginx -t && echo "nginx check works"
```

The first command should show `-r--r-----`, the second should print
`-- No entries --` rather than asking for a password, the third should
print `cp works`, and the fourth should print `nginx check works`.

> **If the rule is already there but the deploy still asks for a password,**
> compare it with the one above. The usual cause is the `cp` entry. Sudo
> matches a rule against the **whole argument list**, not against the command
> name on its own. The deploy script copies the unit file with two arguments —
> `cp deploy/noticeboard.service /etc/systemd/system/noticeboard.service` — so
> a rule that allows only
> `cp /etc/systemd/system/noticeboard.service` does not match it, and sudo
> asks for a password partway through the deploy. The `*` after `cp` allows
> the copy whatever the source and destination are.

The rule in full:

```
dae ALL=(ALL) NOPASSWD: /usr/bin/cp *, /usr/bin/sed -i *, /usr/bin/systemctl daemon-reload, /usr/bin/systemctl enable *, /usr/bin/systemctl restart *, /usr/bin/journalctl -u noticeboard *
```

Two things about the paths. They are `/usr/bin/...`, **not** `/bin/...` — on
Ubuntu 24.04 `/bin` is a symlink to `/usr/bin`, but sudo matches the rule
against the path you actually type, so write the one that `which` reports.
And `sed -i` needs the `*` because the script rewrites the `User=` and
`WorkingDirectory=` lines in the unit file.

`journalctl` is in the list on purpose. Without it the pipeline cannot read
the app's log, and the log is the first thing you want when a deploy misbehaves.

> **Already done on the old server.** The rule above was installed on the
> previous VPS (`117.55.237.32`, user `sarker`) at mode `440`. **On this new
> server it has to be installed again** — the sudoers file did not travel with
> the change of machine. Install it (the block just above), then check it
> took:
>
> ```bash
> ls -la /etc/sudoers.d/noticeboard-deploy
> sudo -n -u dae sudo -n journalctl -u noticeboard --no-pager -n 1
> ```
>
> The first command should show `-r--r-----` and the second should print
> `-- No entries --` rather than asking for a password.
>
> To check that the copies work too — this is the one that catches a rule
> like the old one, because it fails quietly until the deploy reaches it:
>
> ```bash
> sudo -n cp deploy/noticeboard.service /tmp/nb-test.service && echo "cp works"
> rm -f /tmp/nb-test.service
> ```

> The `chmod 440` matters: sudo skips files in `sudoers.d` that are group- or
> world-writable, and a file left at 644 with a stray typo is silently
> ignored.

### 2.3 System packages

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx rsync curl postgresql postgresql-contrib
```

> **Do not skip `python3-venv`.** Without it, `python3 -m venv` still creates the
> directory and the python symlinks, but puts no `pip` inside it, and the deploy
> fails with `env/bin/pip: No such file or directory`. The deploy script now
> says so in plain words, but the fix is to install the package and remove the
> broken `env/` directory:
>
> ```bash
> sudo apt install -y python3-venv python3-pip
> rm -rf /home/dae/notice-boards/env
> ```

> **Python version.** Django 6.0 needs **Python 3.12 or newer**. Ubuntu 26.04
> ships 3.14, Ubuntu 24.04 ships 3.12 — both work. Ubuntu 22.04 ships 3.10,
> which is too old — check with `python3 --version`, and if it says 3.10, either
> move to a newer Ubuntu or install 3.12 from the deadsnakes PPA.

### 2.4 PostgreSQL

Make up a password and use it in both places — the `CREATE USER` line here and
`DJANGO_DB_PASSWORD` in the server's `.env` (2.7):

```bash
sudo -u postgres psql <<'SQL'
CREATE USER noticeboard WITH PASSWORD 'a-long-random-password';
CREATE DATABASE noticeboard OWNER noticeboard;
\q
SQL
```

> **Change that password before you run it.** `a-long-random-password` is
> example text, not a secret. If it is what the server actually uses, it is a
> password anybody can read in this guide. Generate a real one:
>
> ```bash
> openssl rand -base64 24
> ```
>
> Use the result in the `CREATE USER` line and in the `.env`. To change it later
> on a server that already has the role:
>
> ```bash
> sudo -u postgres psql -c "ALTER USER noticeboard WITH PASSWORD 'the-new-one';"
> ```
>
> and put the same new value in the `.env`, then restart the service.

The connection is over the loopback interface only, so the password never
crosses a network.

### 2.5 DNS

Point `noticeboard.cc.cd` at the server:

```
noticeboard.cc.cd.   A   36.50.11.181
```

Wait for it to spread, then check:

```bash
dig +short noticeboard.cc.cd
```

It must print `36.50.11.181`. **Let's Encrypt will not issue a certificate for
a name that does not resolve to this server.**

### 2.6 The app directory and the code

The server gets the code with `git clone`, so the directory is a real
working copy with its history. That is what makes `git pull` the normal
way to update it (Part 3).

```bash
ssh cone
cd /home/dae
git clone git@github.com:manikdae34/notice-boards.git
cd notice-boards
```

> **The clone needs a key that GitHub accepts.** `git@github.com:...` means
> SSH to GitHub, and GitHub checks your key against your account. Your
> personal `~/.ssh/id_ed25519` is already registered with GitHub, so it
> works. If the clone hangs or says `Permission denied (publickey)`, the
> key GitHub is using is not the one you think — check with
> `ssh -T git@github.com` (it should say `Hi <your-name>!`).

> **If the directory already exists,** `git clone` will refuse with
> `destination path 'notice-boards' already exists`. That means the code is
> already there — skip the clone and just pull (Part 3). If you are starting
> from scratch and want a clean copy:
>
> ```bash
> cd /home/dae
> mv notice-boards notice-boards.old
> git clone git@github.com:manikdae34/notice-boards.git
> ```
>
> Do **not** delete the old directory until the new one works — the old one
> holds the `.env` file and the uploaded media, neither of which is in the
> repository.

Make the runtime folders. They hold the uploads and the collected static
files, and they are **not** in the repository:

```bash
mkdir -p /home/dae/notice-boards/{media,staticfiles,backups,logs}
```

Check that the clone landed:

```bash
ssh cone "ls /home/dae/notice-boards"
```

You should see `manage.py`, `requirements.txt`, `boards/`, `config/`,
`deploy/`, `locale/` and `scripts/`.

> **The pipeline copies the code a different way.** The GitHub workflow uses
> `rsync` and excludes `.git`, so a pipeline deploy leaves the server's git
> history alone — it just overwrites the working files. That means the
> server's copy and the pipeline's copy can drift: after a pipeline deploy
> the working tree on the server is clean (the files match the commit that
> was deployed) but its `git log` shows the commit that was pushed. If that
> ever confuses you, `git reset --hard origin/main` on the server puts the
> history and the files back in step. Nothing on the server depends on the
> history — only the files matter.

```bash
ssh cone "ls /home/dae/notice-boards"
```

You should see `manage.py`, `requirements.txt`, `boards/`, `config/`,
`deploy/`, `locale/` and `scripts/`.

### 2.7 The environment file

The deploy script creates `.env` from the template on its first run and then
stops, asking you to edit it. So the order is: **run the script once (2.8),
it stops, then edit `.env`, then run it again.** If you prefer to write the
file yourself before the first run, do it now:

```bash
ssh cone
cd /home/dae/notice-boards
cp deploy/.env.production.example .env
chmod 600 .env
nano .env
```

`chmod 600` matters: the file holds the database password, the mail password
and the push-notification private key.

Fill in at least:

```ini
DJANGO_SECRET_KEY=<a long random string>
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=noticeboard.cc.cd
DJANGO_CSRF_TRUSTED_ORIGINS=https://noticeboard.cc.cd
DJANGO_HTTPS=1
DJANGO_BEHIND_PROXY=1
DJANGO_HSTS_SECONDS=31536000
DJANGO_HSTS_INCLUDE_SUBDOMAINS=0
DJANGO_TIME_ZONE=Asia/Dhaka

DJANGO_DB_ENGINE=postgresql
DJANGO_DB_NAME=noticeboard
DJANGO_DB_USER=noticeboard
DJANGO_DB_PASSWORD=<the password from 2.4>
DJANGO_DB_HOST=127.0.0.1
DJANGO_DB_PORT=5432

DJANGO_MEDIA_ROOT=/home/dae/notice-boards/media
NOTICEBOARD_MAX_UPLOAD_MB=200
NOTICEBOARD_POLL_SECONDS=15
NOTICEBOARD_SITE_URL=https://noticeboard.cc.cd
NOTICEBOARD_SITE_NAME=Notice Board
```

The rest of the template can stay as it is until you want that feature:

| Setting | Leave it | When you fill it in |
|---|---|---|
| `DJANGO_EMAIL_HOST` and the two around it | blank | When you want real emails. Blank means the emails are **printed to the service log** instead of being sent — the activation code would never reach anyone. For Gmail, the password must be an **App Password**. |
| `PUSH_VAPID_PUBLIC_KEY` / `PUSH_VAPID_PRIVATE_KEY` | blank | When you want push notifications on the screens. Generate a pair with `env/bin/python manage.py generate_vapid_keys` and paste both in. |
| `SMS_BACKEND` | `console` | `console` prints the texts to the log. Change it to `twilio` or `http` when you have an account with that provider. |
| `SOCIAL_*_CLIENT_ID` / `SECRET` | blank | When you want sign-in with Google, Microsoft, Facebook or GitHub. A provider with a blank client id is not offered on the sign-in page at all. |

Generate a secret key with:

```bash
env/bin/python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```

> **`DJANGO_BEHIND_PROXY=1` is not optional.** It makes Django read the site's
> address from `X-Forwarded-Host` and the scheme from `X-Forwarded-Proto`.
> Passkeys are tied to the address the browser saw, so without it **every
> passkey is refused** with "That passkey could not be used." It is also what
> stops the HTTPS redirect turning into a loop.

> **`DJANGO_HSTS_SECONDS=0` until HTTPS works.** The number tells browsers
> to refuse plain HTTP for this site for that many seconds. If you set it to
> a year and then the certificate breaks, people cannot reach the site to
> fix it. Set it to `31536000` once the certificate is working.

Save the file, then check the app can read it:

```bash
cd /home/dae/notice-boards
env/bin/python manage.py check
```

It must print no errors.

### 2.8 The first deploy

Run the script by hand the first time, so you can read every step:

```bash
ssh cone
cd /home/dae/notice-boards
bash deploy/deploy.sh /home/dae/notice-boards
```

It does eight things in order:

1. creates `env/` (the virtualenv) and installs `requirements.txt` into it;
2. creates `logs/`, `media/`, `backups/` and `staticfiles/`;
3. copies `deploy/.env.production.example` to `.env` **and stops** — this is
   the first run only;
4. copies the two systemd unit files into `/etc/systemd/system/` and
   rewrites their `User=`, `Group=` and `WorkingDirectory=` lines for this
   server;
5. runs `manage.py migrate`;
6. runs `manage.py collectstatic`;
7. compiles the Bangla translations;
8. restarts the socket and the service, then waits up to 30 seconds for the
   site to answer over the unix socket.

So: **run it once**, let it stop at step 3, **edit `.env` (2.7)**, then **run
it again**. The second run goes all the way through.

Check that it worked:

```bash
sudo systemctl is-active noticeboard.socket   # active
sudo systemctl is-active noticeboard          # active
sudo journalctl -u noticeboard -n 20          # no errors
```

The service logs to the **system journal**, not to a file — `logs/` is created
for anything the app writes there, but the app's own output goes to
`journalctl`. That is why `journalctl` is in the sudoers rule (2.2).

### 2.9 An admin account

```bash
ssh cone
cd /home/dae/notice-boards
env/bin/python manage.py createsuperuser
```

It asks for a username, an email and a password. The username is the one you
type — the automatic "username from the email" rule applies only to people who
sign up through the web form.

### 2.10 nginx

The site file has **two** server blocks: one for port 80 and one for port 443.

```bash
ssh cone
sudo cp /home/dae/notice-boards/deploy/nginx.conf /etc/nginx/sites-available/noticeboard
sudo ln -s /etc/nginx/sites-available/noticeboard /etc/nginx/sites-enabled/noticeboard
sudo nginx -t
sudo systemctl reload nginx
```

`nginx -t` must say "syntax is ok" and "test is successful". If the site file
is already linked, `ln -s` complains — that is harmless.

Check that nginx is talking to the app:

```bash
curl -sS -o /dev/null -w 'HTTP %{http_code}\n' --unix-socket /run/noticeboard.sock http://noticeboard.cc.cd/
```

It must print `HTTP 200` (or a redirect). If it prints `000`, the service is
not running — go back to 2.8.

And that nginx is serving the site itself:

```bash
curl -sS -o /dev/null -w 'HTTP %{http_code}\n' -H 'Host: noticeboard.cc.cd' http://127.0.0.1/
```

> **Why the site needs a block on port 443 as well.** Cloudflare holds the
> certificate the browser sees, but it still talks to this server over HTTPS
> on **port 443**. Without a server block of its own listening there, the
> request lands in the block belonging to whatever other site runs on this
> machine, whose app does not know this hostname and refuses it with
> `DisallowedHost`. Cloudflare passes that refusal straight on to the browser
> as a bare **HTTP 400**, with no explanation. This is the single most likely
> cause of a 400 on a site that "works fine over HTTP".

> **The nginx file must not be edited by hand after certbot runs.** certbot
> rewrites it in place, adding the certificate lines and the redirect.
> Re-running certbot regenerates those. If you change something else in it,
> change `deploy/nginx.conf` in the repository as well — and remember that the
> deploy script installs the site file **once**, so a change in the repository
> has to be copied across by hand afterwards.

### 2.11 The TLS certificate

> **This server sits behind Cloudflare, and the certificate is already
> issued.** `noticeboard.cc.cd` is proxied through Cloudflare, and Cloudflare
> holds its own Let's Encrypt certificate for the domain. The certificate
> people see is Cloudflare's, not one on this server.
>
> That means:
>
> - **The public address works over HTTPS** — no certbot run is needed for
>   the certificate people see.
> - **But the origin still needs one of its own**, because Cloudflare
>   connects to this server over HTTPS on port 443 (see 2.10). The deploy
>   script puts a self-signed certificate in place to start with; certbot
>   replaces it with a real one.
> - **Cloudflare's SSL/TLS mode matters.** "Flexible" leaves the leg from
>   Cloudflare to this server in plain HTTP — the site then works without a
>   certificate, but the origin leg is unencrypted. "Full" encrypts both and
>   accepts the self-signed certificate. "Full (strict)" will not accept a
>   self-signed certificate, so it needs the certbot one.
> - `DJANGO_BEHIND_PROXY=1` and `DJANGO_HTTPS=1` in the `.env` are what make
>   the app behave as if it were always on HTTPS. They are already set.
>
> To check which mode is on: Cloudflare → **SSL/TLS → Overview**.

The deploy script has already put a self-signed certificate in place, so the
site works over HTTPS right now. To replace it with a real one — so the origin
is properly encrypted too and Cloudflare can be set to "Full (strict)" — run
certbot and let it rewrite the nginx file:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d noticeboard.cc.cd
```

Answer `Y` to "redirect all traffic to HTTPS". certbot rewrites the nginx site
file in place, pointing the certificate lines at its own directory. **Do not
hand-edit those additions** — re-running certbot regenerates them.

> **The check must be able to reach this server.** certbot's check comes in
> over HTTPS, because Cloudflare redirects every plain-HTTP request to HTTPS.
> That is why the self-signed certificate is put in place first: without a
> `443` block of its own, the check would land in another site's block and
> be turned away before it ever got here.

> **If certbot says "live directory exists for noticeboard.cc.cd",** a
> certificate of some kind is already sitting in
> `/etc/letsencrypt/live/noticeboard.cc.cd/`, and certbot will not issue
> one over it. That happens when a stand-in certificate was put in
> certbot's own directory by mistake. The deploy script clears that out
> before it makes a new stand-in, so running the deploy script again fixes
> it. To do it by hand:
>
> ```bash
> sudo rm -rf /etc/letsencrypt/live/noticeboard.cc.cd
> sudo rm -f /etc/letsencrypt/renewal/noticeboard.cc.cd.conf
> ```
>
> The stand-in the deploy script makes lives in `/etc/nginx/ssl/`, not in
> certbot's directory, so it does not get in the way.

> **The certificate may be in a directory called `noticeboard.cc.cd-0001`.**
> certbot numbers a certificate when the name it would normally use is
> already taken — by the stand-in, or by a certificate from an earlier
> attempt. The number is not a version: the certificate in
> `noticeboard.cc.cd-0001` is the only one, and it renews in place.

> **After certbot has run, the deploy script never touches the nginx file
> again.** certbot marks what it has touched with `# managed by Certbot`,
> and that marker is how the deploy script knows the file is certbot's.
> Copying the app's own copy over it would take the real certificate off the
> origin and put the stand-in back, so the deploy script leaves it alone.
> This means a change to `deploy/nginx.conf` no longer reaches the server
> once certbot has run — the change has to be made in certbot's file, or the
> certificate has to be issued again.

certbot also installs a timer that renews the certificate twice a day. Check it:

```bash
sudo systemctl status certbot.timer
sudo certbot renew --dry-run
```

Now check the site from the outside:

```bash
curl -I https://noticeboard.cc.cd/
```

Once HTTPS is working, set `DJANGO_HSTS_SECONDS=31536000` in `.env` (2.7) and
restart the service:

```bash
cd /home/dae/notice-boards
sed -i 's/^DJANGO_HSTS_SECONDS=.*/DJANGO_HSTS_SECONDS=31536000/' .env
sudo systemctl restart noticeboard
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
User=dae
Group=www-data
WorkingDirectory=/home/dae/notice-boards
EnvironmentFile=-/home/dae/notice-boards/.env
ExecStart=/home/dae/notice-boards/env/bin/python manage.py send_alert_emails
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

Two steps on the server: pull the code, then run the deploy script.

```bash
ssh cone
cd /home/dae/notice-boards
git pull origin main
bash deploy/deploy.sh /home/dae/notice-boards
```

Or in one line from your own machine:

```bash
ssh cone "cd /home/dae/notice-boards && git pull origin main && bash deploy/deploy.sh /home/dae/notice-boards"
```

To watch each step of the script, run it on its own:

```bash
ssh cone
cd /home/dae/notice-boards
git pull origin main
bash deploy/deploy.sh /home/dae/notice-boards
```

> **`git pull` is safe here.** The `.env` file, the database, the uploaded
> media and the virtualenv are all in `.gitignore`, so git leaves them alone.
> Check what is ignored before you pull:
>
> ```bash
> cd /home/dae/notice-boards
> git status --short          # should be empty
> ```
>
> If it lists changes to files you did not edit, something on the server has
> been changed by hand. Look at them before pulling over the top:
>
> ```bash
> git diff
> ```

> **One deploy at a time.** The pipeline sets
> `concurrency: {group: noticeboard-deploy}` so two deploys never run against
> the same directory and socket at once. If you deploy by hand while a
> pipeline deploy is running, you can end up with a half-copied tree. Check
> first: on GitHub, **Actions → the running workflow**.

### Rolling back

Roll back on the server, by checking out the older commit and running the
deploy script again:

```bash
ssh cone
cd /home/dae/notice-boards
git log --oneline -5                       # find the commit before the bad one
git checkout <that commit>
bash deploy/deploy.sh /home/dae/notice-boards
```

**Read this before rolling back a release that had migrations.** `migrate` only
ever goes forward. If the bad release added a migration, rolling the code back
leaves the database one step ahead of the code. Django will usually carry on
working, but the honest fix is to restore a database backup (see Part 4).

To go back to the tip later:

```bash
ssh cone
cd /home/dae/notice-boards
git checkout main
bash deploy/deploy.sh /home/dae/notice-boards
```

> `git checkout <commit>` puts the server in a **detached HEAD** state — it is
> no longer on a branch. That is fine while the older commit is running, but
> `git pull` will not work there. `git checkout main` (above) puts it back.
>
> If you want the old commit without leaving the branch, use a tag instead:
>
> ```bash
> git tag rollback-2026-01-01 <that commit>
> git checkout rollback-2026-01-01
> ```
>
> and later `git checkout main && git tag -d rollback-2026-01-01`.

---

## Part 4 — Maintenance

### Backups

The database is the only thing that cannot be rebuilt. Back it up:

```bash
sudo -u postgres pg_dump noticeboard | gzip > /home/dae/notice-boards/backups/noticeboard-$(date +%F-%H%M).sql.gz
```

Keep a week of them:

```bash
sudo tee /etc/systemd/system/noticeboard-backup.service >/dev/null <<'UNIT'
[Unit]
Description=Back up the Notice Board database

[Service]
Type=oneshot
User=dae
ExecStart=/bin/bash -c "sudo -u postgres pg_dump noticeboard | gzip > /home/dae/notice-boards/backups/noticeboard-$(date +\%F-\%H\%M).sql.gz"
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
rsync -a --delete /home/dae/notice-boards/media/ /backup/noticeboard-media/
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

gunicorn runs with **three workers** (`deploy/noticeboard.service`). Each worker
is a separate process with its own copy of the app, and gunicorn's usual advice of
`2 * CPU + 1` workers is a rule of thumb for a machine running nothing else.

> **The worker count was changed with the server.** The previous VPS had 1 GB of
> RAM and ran one worker. The current server has more memory, so the unit file
> asks for three. Check what it actually has:
>
> ```bash
> free -h
> nproc
> ```

Three workers matter for more than raw speed: gunicorn passes each request to
one worker, so a slow request (a large upload, an image Pillow is decoding) does
not hold up everybody else.

If the site feels slow with more than one person on it at once, check the memory
before adding workers:

```bash
free -h
ps -o pid,rss,cmd -C gunicorn      # how much each worker is holding
```

A worker that sits at 150–250 MB is normal for Django, so three of them want
roughly 600–750 MB. If there is plenty more free, raising `--workers` to `4` in
`deploy/noticeboard.service` is reasonable — and the next deploy picks the change
up, because the deploy script copies the unit file onto the server and restarts
the service.

If the machine is already swapping, the answer is more memory, not more workers —
drop back to `2` and check what else is running:

```bash
sudo systemctl status noticeboard
sudo journalctl -u noticeboard --since "1 hour ago" | tail -40
```

### The disk filling up

```bash
df -h /
du -sh /home/dae/notice-boards/media /home/dae/notice-boards/backups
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
| The deploy job is **skipped** | `DEPLOY_ENABLED` is not `true` on the Variables tab | Check Part 1 |
| The whole run fails with **no jobs at all** | The workflow file itself was rejected. The `Deploy settings` job says which setting is missing | Check Part 1 |
| `Permission denied (publickey)` | The `DEPLOY_SSH_KEY` secret is wrong or the public key is not on the server | Check 2.1 |
| `Host key verification failed` | The server's host key changed | Delete the old line from `~/.ssh/known_hosts` on the runner and re-run |
| `sudo: a password is required` | The sudoers rule is missing or wrong | Check 2.2 |
| `env/bin/pip: No such file or directory` | The virtualenv was created without `python3-venv`, so no pip went into it | Check 2.3 |
| `Error loading psycopg2 or psycopg module` | The PostgreSQL driver is not installed | `env/bin/pip install "psycopg[binary]"` — it is in `requirements.txt`, so `git pull` and re-run the script |
| `!! The site did not answer` | The service started but the app failed | `sudo journalctl -u noticeboard -n 40` |
| `nginx: [emerg] ...` | The nginx site file is wrong | `sudo nginx -t` |
| The tests failed | The commit is broken | Fix it; nothing was deployed |

### The site is up but looks broken (no CSS, no JavaScript)

The static files were not collected, or nginx is not serving them.

```bash
ls /home/dae/notice-boards/staticfiles/ | head
sudo nginx -t
grep -n "location /static/" /etc/nginx/sites-available/noticeboard
```

### Every passkey is refused

"**That passkey could not be used.** It may belong to another address…"

The server thinks the site's address is something other than
`noticeboard.cc.cd`. Two things must both be true:

```bash
grep DJANGO_BEHIND_PROXY /home/dae/notice-boards/.env   # must be 1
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
grep DJANGO_CSRF_TRUSTED_ORIGINS /home/dae/notice-boards/.env
```

It must be the full origin, with the scheme: `https://noticeboard.cc.cd`.

### Redirect loop (the site bounces between http and https)

`DJANGO_BEHIND_PROXY=1` is missing, so Django does not know the request was
already secure:

```bash
grep DJANGO_BEHIND_PROXY /home/dae/notice-boards/.env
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

- the name does not resolve to `36.50.11.181` (`dig +short noticeboard.cc.cd`)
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
grep NOTICEBOARD_POLL_SECONDS /home/dae/notice-boards/.env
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
ls -la /home/dae/notice-boards/media/
grep MEDIA_ROOT /home/dae/notice-boards/.env
sudo grep -n "location /media/" /etc/nginx/sites-available/noticeboard
```

The app writes to `DJANGO_MEDIA_ROOT`; nginx serves `/home/dae/notice-boards/media/`.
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

The order matters: each step depends on the one before it.

**On the server** (`ssh cone`):

- [ ] `ssh cone "hostname && whoami"` prints the new server and `dae`
- [ ] `dig +short noticeboard.cc.cd` prints `36.50.11.181` — the DNS record
      has to be changed to point at the new machine, and it takes a little
      while to spread
- [ ] Python on the server is 3.12 or newer (`python3 --version`)
- [ ] PostgreSQL has the `noticeboard` user and database (2.4)
- [ ] The sudoers rule is in place (2.2) — `ls -la /etc/sudoers.d/noticeboard-deploy`
      shows `-r--r-----`. **This has to be installed on the new server; it
      did not travel with the move.**
- [ ] The code is in `/home/dae/notice-boards`, cloned from GitHub (2.6)
- [ ] `git status --short` on the server shows nothing to commit
- [ ] `.env` is filled in and is mode `600`
- [ ] `DJANGO_BEHIND_PROXY=1` is in `.env`
- [ ] `env/bin/python manage.py check` prints no errors
- [ ] `deploy/deploy.sh` has run twice by hand without error (2.8)
- [ ] `sudo systemctl is-active noticeboard.socket` says `active`
- [ ] `sudo systemctl is-active noticeboard` says `active`
- [ ] `sudo nginx -t` passes
- [ ] `curl -I https://noticeboard.cc.cd/` answers `200` (Cloudflare holds the certificate — 2.11)
- [ ] `DJANGO_HSTS_SECONDS=31536000` is set now that HTTPS works
- [ ] A superuser exists (`env/bin/python manage.py createsuperuser`, 2.9)
- [ ] The backup timer is enabled (`systemctl list-timers noticeboard-backup.timer`)
- [ ] The alerts timer is enabled (`systemctl list-timers noticeboard-alerts.timer`)

**On the site** (in a browser):

- [ ] https://noticeboard.cc.cd/ opens and looks right
- [ ] The sign-in page accepts an email address as well as a username
- [ ] Signing up sends **one** email with a six-digit code, and the code
      lets you in
- [ ] A notice can be uploaded and shows up on a display screen
- [ ] The Bangla version works (switch the language with the button in the
      header; the choice is kept in a cookie, so there is no `/bn/` address)
- [ ] A passkey can be created and used

**On GitHub** (Settings → Secrets and variables → Actions):

- [ ] The `DEPLOY_ENABLED` **variable** is set to `true` (Part 1)
- [ ] The four repository **secrets** are set: `DEPLOY_HOST`, `DEPLOY_USER`,
      `DEPLOY_PATH`, `DEPLOY_SSH_KEY` (the whole private-key block from
      2.1), and the key's public half is in the server's
      `~/.ssh/authorized_keys` (2.1)
- [ ] The private key has been copied to your own machine and **removed from
      the server** (2.1)
- [ ] The `production` environment exists with you as the required reviewer
      (Part 1)

**Then push** — the first pipeline run is the real proof that all of the
above is wired together:

```bash
git push origin main
```

Watch it on **Actions**. It should go green through Lint, Django checks,
Tests, and then Deploy.
