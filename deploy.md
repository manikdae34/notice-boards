# Notice Board — Deployment Guide

How the Notice Board is put on the server and how it is updated afterwards.

| | |
|---|---|
| **Site** | https://noticeboard.cc.cd |
| **Server** | Ubuntu VPS at `36.50.11.181` |
| **App directory** | `/home/dae/notice-boards` |
| **Service user** | `dae` |
| **Stack** | Django 6 · PostgreSQL · gunicorn · systemd · nginx |

---

## The short version

Deploying is one command:

```bash
git push origin main
```

That runs the checks and, if they pass, deploys to the server. Everything
else in this guide is either how the server was set up once, or what to do
when something breaks.

To watch it: **GitHub → Actions → the running workflow**.

---

## How it fits together

```
    Browser
        |  HTTPS
        v
    Cloudflare          (holds the certificate the browser sees)
        |
        |  HTTPS on port 443
        v
    nginx               (36.50.11.181:443)
        |
        |  unix socket  /run/noticeboard.sock
        v
    gunicorn            (systemd: noticeboard.service)
        |
        +---> PostgreSQL
        +---> /home/dae/notice-boards/media/      (uploads)
        +---> /home/dae/notice-boards/staticfiles/ (CSS, JavaScript, icons)
```

**Why a unix socket and not a TCP port.** The socket lives in `/run`, is owned
by `dae:www-data` and has mode `0660`, so only nginx and the app can reach it.
Nothing on the internet can talk to gunicorn directly, and there is no port to
firewall.

**Why nginx serves `/static/` and `/media/`.** This project does not use
WhiteNoise. Without an nginx `location` block for `/static/`, every stylesheet
and script 404s and the site looks broken. The uploads in `/media/` are served
the same way.

**Why the origin needs its own certificate.** Cloudflare holds the certificate
the browser sees, but it still talks to this server over HTTPS on port 443.
Without a `443` server block of its own, the request lands in another site's
block and the browser gets a bare **HTTP 400**. See [2.8](#28-the-tls-certificate).

**One site per socket, unit and nginx file.** If this server runs other sites,
each has its own socket path, its own systemd unit names and its own nginx
site file — with its own `server_name` on both the port 80 and the port 443
block. Never overwrite another site's files.

| Site | socket | systemd unit | nginx file |
|---|---|---|---|
| notice-boards | `/run/noticeboard.sock` | `noticeboard.service` | `/etc/nginx/sites-available/noticeboard` |
| others | their own | their own | their own |

---

## Part 1 — GitHub settings

Two places on GitHub, and they are **not the same place**:

- **Settings → Secrets and variables → Actions → Variables** — plain text.
- **Settings → Secrets and variables → Actions → Secrets** — write-only.

A secret saved under Variables does not count, and neither does a variable
saved under Secrets.

### The switch

One **variable**:

| Name | Value |
|---|---|
| `DEPLOY_ENABLED` | `true` |

This turns the deploy on. Set it to `false` to stop the pipeline deploying
without deleting anything.

> **Why a variable and not a secret?** GitHub does not allow the `secrets`
> context in a job's `if:` condition. A condition written as
> `secrets.DEPLOY_HOST != ''` is rejected when the workflow is parsed, and the
> whole run fails with **no jobs at all** and nothing to read. A variable can
> be read there. This one is only ever `true` or `false`, so there is nothing
> in it worth hiding.

### The details

Four **secrets**:

| Name | Value |
|---|---|
| `DEPLOY_HOST` | `36.50.11.181` |
| `DEPLOY_USER` | `dae` |
| `DEPLOY_PATH` | `/home/dae/notice-boards` |
| `DEPLOY_SSH_KEY` | the private key for the deploy user — the whole `-----BEGIN…-----END` block |

These are secrets because that is the only kind that can be read from inside a
step without the value being written into the workflow file.

> **"This job was skipped" means exactly one thing:** `DEPLOY_ENABLED` is not
> `true` on the Variables tab.
>
> To see what is there: **Settings → Secrets and variables → Actions** shows
> both tabs. The *Deploy settings* job on every run prints each name as `set`
> or `empty` — never the value — so the log says which one is missing.
>
> Values are read when the job starts, so anything added after a push needs a
> new run to pick it up. Re-running the skipped job from the Actions tab works
> too, because it re-evaluates the condition.

### The reviewer (optional)

**Settings → Environments → New environment** → name it `production` → add
yourself under **Deployment protection rules** as a required reviewer.

The deploy job then waits for your approval before it touches the server.

---

## Part 2 — Server setup (done once)

Do these in order. Each one builds on the last.

| Step | What it is |
|---|---|
| [2.1](#21-the-deploy-ssh-key) | The deploy SSH key |
| [2.2](#22-passwordless-sudo) | Passwordless sudo, for the deploy script |
| [2.3](#23-system-packages) | The system packages |
| [2.4](#24-postgresql) | The PostgreSQL user and database |
| [2.5](#25-dns) | The DNS record |
| [2.6](#26-the-app-directory-and-the-code) | The app directory and the code |
| [2.7](#27-the-environment-file) | The environment file |
| [2.8](#28-the-tls-certificate) | The TLS certificate |
| [2.9](#29-an-admin-account) | An admin account |

> `ssh cone` below is your own alias for this server in `~/.ssh/config`. If you
> do not have one, use `dae@36.50.11.181` instead.
>
> Check which machine you are on before running anything:
>
> ```bash
> ssh cone "hostname && whoami"
> ```
>
> It must print the server's name and `dae`.

### 2.1 The deploy SSH key

The pair has two halves. The **public** half (`*.pub`) is a lock; the
**private** half is the key that opens it. GitHub Actions needs the private
half in order to log into the server.

**A separate key, not the one you log in with.** Your personal
`~/.ssh/id_ed25519` is already on this server and already registered with
GitHub, so reusing it would work and would save a step. The dedicated key is
better because a leak of this project's `DEPLOY_SSH_KEY` secret then grants
only the deploy, not your interactive access to the server and everything else
that key opens.

Generate the pair **on the server**:

```bash
ssh cone
ssh-keygen -t ed25519 -C "notice-boards-deploy" -f ~/.ssh/noticeboard_deploy -N ""
chmod 600 ~/.ssh/noticeboard_deploy
chmod 644 ~/.ssh/noticeboard_deploy.pub
```

`-N ""` sets an empty passphrase, because the pipeline runs unattended and
cannot be asked for one.

> If you run this twice, `ssh-keygen` says the file already exists and stops.
> That is the safe behaviour — it will not overwrite a key that is in use. To
> start fresh, move the old pair aside first, and remove the old public half
> from `authorized_keys` too, or the old key stays able to log in.

Put the **public** key into your login list:

```bash
cat ~/.ssh/noticeboard_deploy.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
ssh-keygen -lf ~/.ssh/authorized_keys | grep notice-boards-deploy
```

**Now get the private key off the server.** It has to reach GitHub, and GitHub
is not on the server. Print it and copy it:

```bash
cat ~/.ssh/noticeboard_deploy
```

Copy **the whole block**, from `-----BEGIN` to `-----END`, and paste it into
the `DEPLOY_SSH_KEY` secret.

Keep a copy on your own machine too — the manual deploy steps in
[Part 3](#part-3-deploying) use it:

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
public half did not land in `authorized_keys`.

> **Delete the private key from the server once it is in GitHub.** While the
> private half sits in `~/.ssh/noticeboard_deploy`, the server holds a key
> that can log into itself — anyone who gets a shell on the box as `dae` can
> use it.
>
> ```bash
> # on the server
> rm ~/.ssh/noticeboard_deploy
> ```
>
> The **public** half stays. That is what goes in `authorized_keys`, and it is
> what GitHub's copy of the private key needs to match. The key still works
> after the private half is gone from the server, because the server only ever
> checks the public half.

### 2.2 Passwordless sudo

The deploy script needs `sudo` to install the systemd units and the nginx site
file, reload nginx, restart the service, and read the logs when something goes
wrong. Grant exactly those.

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
> individual line is long enough to be wrapped in the first place. The rule is
> written to a temporary file first and only copied into place once it is
> complete, so a half-written file is never left behind.

> **Why the two `rm` rules name exact paths.** The deploy script clears a
> stand-in certificate out of certbot's directory so that certbot can issue a
> real one. Those two rules name the two paths it touches and nothing else —
> a blanket `rm -rf *` would let anything remove anything.

> **The paths are `/usr/bin/...`, not `/bin/...`.** On Ubuntu `/bin` is a
> symlink to `/usr/bin`, but sudo matches the rule against the path you
> actually type, so write the one `which` reports. And `sed -i` needs the `*`
> because the script rewrites the `User=` and `WorkingDirectory=` lines in the
> unit file.

> **`cp` needs the `*`.** Sudo matches a rule against the **whole argument
> list**, not against the command name on its own. The deploy script copies
> the unit file with two arguments — `cp deploy/noticeboard.service
> /etc/systemd/system/noticeboard.service` — so a rule that allows only
> `cp /etc/systemd/system/noticeboard.service` does not match it, and sudo
> asks for a password partway through the deploy.

> **`chmod 440` matters.** Sudo skips files in `sudoers.d` that are group- or
> world-writable, so a file left at 644 with a stray typo is silently
> ignored.

Check it took:

```bash
ls -la /etc/sudoers.d/noticeboard-deploy     # -r--r-----
sudo -n -u dae sudo -n journalctl -u noticeboard --no-pager -n 1
sudo -n cp deploy/noticeboard.service /tmp/nb-test.service && echo "cp works" && rm -f /tmp/nb-test.service
sudo -n nginx -t && echo "nginx check works"
```

The second should print `-- No entries --` rather than asking for a password.

### 2.3 System packages

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx rsync curl postgresql postgresql-contrib
```

> **Do not skip `python3-venv`.** Without it, `python3 -m venv` still creates the
> directory and the python symlinks, but puts no `pip` inside it, and the deploy
> fails with `env/bin/pip: No such file or directory`.

### 2.4 PostgreSQL

```bash
sudo -u postgres psql -c "CREATE USER noticeboard WITH PASSWORD 'your-password';"
sudo -u postgres psql -c "CREATE DATABASE noticeboard OWNER noticeboard;"
```

Use the same password in `.env` (2.7).

### 2.5 DNS

Point `noticeboard.cc.cd` at `36.50.11.181` and leave it proxied through
Cloudflare.

```bash
dig +short noticeboard.cc.cd     # must print 36.50.11.181
```

### 2.6 The app directory and the code

```bash
ssh cone
mkdir -p /home/dae/notice-boards
cd /home/dae/notice-boards
git clone https://github.com/manikdae34/notice-boards.git .
```

### 2.7 The environment file

Copy the template and fill it in:

```bash
cd /home/dae/notice-boards
cp deploy/.env.production.example .env
chmod 600 .env
```

The settings that matter most:

| Setting | Value | Why |
|---|---|---|
| `DJANGO_SECRET_KEY` | a long random string | the secret Django signs things with |
| `DJANGO_DEBUG` | `0` | never on in production |
| `DJANGO_ALLOWED_HOSTS` | `noticeboard.cc.cd` | the host name, no scheme, no path |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | `https://noticeboard.cc.cd` | the full origin, with the scheme |
| `DJANGO_HTTPS` | `1` | the site is always on HTTPS |
| `DJANGO_BEHIND_PROXY` | `1` | reads the real address from `X-Forwarded-*` |
| `DJANGO_HSTS_SECONDS` | `31536000` | once HTTPS works |
| `DJANGO_DB_*` | the PostgreSQL details from 2.4 | |
| `DJANGO_EMAIL_HOST` | your SMTP host | blank means emails are printed to the log |

> **`DJANGO_EMAIL_HOST_PASSWORD` must be an App Password** for Gmail, not the
> account password.

Check it:

```bash
env/bin/python manage.py check
```

### 2.8 The TLS certificate

> Cloudflare holds the certificate the browser sees. But the origin still needs
> one of its own, because Cloudflare connects to this server over HTTPS on
> port 443 (see [the diagram](#how-it-fits-together)). The deploy script puts a
> self-signed certificate in place to start with; certbot replaces it with a
> real one.

Install certbot and issue a real certificate:

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d noticeboard.cc.cd
```

Answer `Y` to "redirect all traffic to HTTPS". certbot rewrites the nginx site
file in place, pointing the certificate lines at its own directory.

Check it worked and that renewal is set up:

```bash
sudo systemctl status certbot.timer
sudo certbot renew --dry-run
```

> **The check must be able to reach this server.** certbot's check comes in
> over HTTPS, because Cloudflare redirects every plain-HTTP request to HTTPS.
> That is why the self-signed certificate is put in place first: without a
> `443` block of its own, the check would land in another site's block and be
> turned away before it ever got here.

> **The certificate may be in a directory called `noticeboard.cc.cd-0001`.**
> certbot numbers a certificate when the name it would normally use is already
> taken — by the stand-in, or by a certificate from an earlier attempt. The
> number is not a version: the certificate in `noticeboard.cc.cd-0001` is the
> only one, and it renews in place.

> **After certbot has run, the deploy script never touches the nginx file
> again.** certbot marks what it has touched with `# managed by Certbot`, and
> that marker is how the deploy script knows the file is certbot's. Copying
> the app's own copy over it would take the real certificate off the origin and
> put the stand-in back, so the deploy script leaves it alone.
>
> This means a change to `deploy/nginx.conf` no longer reaches the server once
> certbot has run — the change has to be made in certbot's file, or the
> certificate has to be issued again.

> **If certbot says "live directory exists for noticeboard.cc.cd"**, a
> certificate of some kind is already sitting in
> `/etc/letsencrypt/live/noticeboard.cc.cd/` and certbot will not issue one
> over it. That happens when a stand-in certificate was put in certbot's own
> directory by mistake. To clear it by hand:
>
> ```bash
> sudo rm -rf /etc/letsencrypt/live/noticeboard.cc.cd
> sudo rm -f /etc/letsencrypt/renewal/noticeboard.cc.cd.conf
> ```

**Then set Cloudflare's SSL mode to Full (strict).** "Flexible" leaves the leg
from Cloudflare to this server in plain HTTP. "Full" encrypts both but accepts
the self-signed certificate. "Full (strict)" requires the certbot one — which
is now in place. Check the mode at **Cloudflare → SSL/TLS → Overview**.

### 2.9 An admin account

```bash
ssh cone
cd /home/dae/notice-boards
env/bin/python manage.py createsuperuser
```

It asks for a username, an email and a password. The username is the one you
type — the automatic "username from the email" rule applies only to people who
sign up through the web form.

**Then create the first organization.** Once the site is up, sign in with that
account and add your office under **Organizations**. Until there is one, people
who sign up are told that no organization is accepting sign-ups, and cannot
send a request.

### 2.10 The first deploy

Run the script by hand the first time, so you can read every step:

```bash
ssh cone
cd /home/dae/notice-boards
bash deploy/deploy.sh /home/dae/notice-boards
```

It does these things in order:

1. creates `env/` (the virtualenv) and installs `requirements.txt` into it;
2. creates `logs/`, `media/`, `backups/` and `staticfiles/`;
3. copies `deploy/.env.production.example` to `.env` **and stops** — this is
   the first run only;
4. copies the two systemd unit files into `/etc/systemd/system/` and
   rewrites their `User=`, `Group=` and `WorkingDirectory=` lines for this
   server;
5. installs the nginx site file and reloads nginx;
6. runs `manage.py migrate`;
7. runs `manage.py collectstatic`;
8. compiles the Bangla translations;
9. restarts the socket and the service, then waits up to 30 seconds for the
   site to answer over the unix socket.

So: **run it once**, let it stop at step 3, **fill in `.env` (2.7)**, then
**run it again**. The second run goes all the way through.

Check that it worked:

```bash
sudo systemctl is-active noticeboard.socket   # active
sudo systemctl is-active noticeboard          # active
sudo journalctl -u noticeboard -n 20          # no errors
```

The service logs to the **system journal**, not to a file — `logs/` is created
for anything the app writes there, but the app's own output goes to
`journalctl`. That is why `journalctl` is in the sudoers rule (2.2).

---

## Part 3 — Deploying

### The normal way

```bash
git push origin main
```

The pipeline lints, checks and tests, and then deploys — but only if all three
passed, only on `main`, and only when `DEPLOY_ENABLED` is `true`.

Watch it on **GitHub → Actions**. The deploy job waits for your approval if
you set up a reviewer in [Part 1](#part-1-github-settings).

### What the pipeline does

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

**Two deploys never run at once.** The workflow sets
`concurrency: {group: noticeboard-deploy}`, so a new push waits for the running
one to finish rather than cancelling it half-way through a migration.

**The server is a git clone, but the pipeline does not use it.** The workflow
copies the code with `rsync` and excludes `.git`, so the pipeline overwrites
the working files without touching the server's git history. The server's
`git pull` (below) is the *manual* path; the pipeline's `rsync` is the
automatic one. Both end up with the same files — only the history differs.

### By hand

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
> git status --short          # should be empty
> ```
>
> If it lists changes to files you did not edit, something on the server has
> been changed by hand. Look at them before pulling over the top:
>
> ```bash
> git diff
> ```

> **One deploy at a time.** If you deploy by hand while a pipeline deploy is
> running, you can end up with a half-copied tree. Check first: on GitHub,
> **Actions → the running workflow**.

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
working, but the honest fix is to restore a database backup (see
[Backups](#backups)).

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

To restore:

```bash
sudo -u postgres psql noticeboard < backups/noticeboard-2026-01-01-0300.sql.gz
```

### Logs

The app logs to the system journal:

```bash
sudo journalctl -u noticeboard -f          # follow
sudo journalctl -u noticeboard -n 50       # the last 50 lines
```

nginx's own log is separate:

```bash
sudo tail -f /var/log/nginx/access.log
sudo tail -f /var/log/nginx/error.log
```

### Restarting the app

```bash
sudo systemctl restart noticeboard.socket
sudo systemctl restart noticeboard
sudo systemctl status noticeboard
```

### The server running out of memory

Check first:

```bash
free -h
ps aux --sort=-%mem | head -10
```

Gunicorn has three workers. To change that, edit `deploy/noticeboard.service`
in the repository and run the deploy script again.

### The disk filling up

```bash
df -h /
du -sh /home/dae/notice-boards/backups/*
du -sh /var/log/journal/*
```

Old database backups are the usual culprit. To shrink the journal:

```bash
sudo journalctl --vacuum-time=14d
```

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
| The deploy job is **skipped** | `DEPLOY_ENABLED` is not `true` on the Variables tab | [Part 1](#part-1-github-settings) |
| The whole run fails with **no jobs at all** | The workflow file itself was rejected. The *Deploy settings* job says which setting is missing | [Part 1](#part-1-github-settings) |
| `Permission denied (publickey)` | The `DEPLOY_SSH_KEY` secret is wrong or the public key is not on the server | [2.1](#21-the-deploy-ssh-key) |
| `Host key verification failed` | The server's host key changed | Delete the old line from `~/.ssh/known_hosts` on the runner and re-run |
| `sudo: a password is required` | The sudoers rule is missing or wrong | [2.2](#22-passwordless-sudo) |
| `env/bin/pip: No such file or directory` | The virtualenv was created without `python3-venv`, so no pip went into it | [2.3](#23-system-packages) |
| `Error loading psycopg2 or psycopg module` | The PostgreSQL driver is not installed | It is in `requirements.txt` — `git pull` and re-run the script |
| `!! The site did not answer` | The service started but the app failed | `sudo journalctl -u noticeboard -n 40` |
| `nginx: [emerg] ...` | The nginx site file is wrong | `sudo nginx -t` |
| The tests failed | The commit is broken | Fix it; nothing was deployed |

### The site is up but looks broken (no CSS, no JavaScript)

The static files were not collected, or nginx is not serving them.

```bash
ls /home/dae/notice-boards/staticfiles/ | head
sudo nginx -t
sudo grep -n "location /static/" /etc/nginx/sites-available/noticeboard
```

### Every sign-in is refused with a 403

The app counts sign-in attempts per visitor, and it needs to know the
visitor's address to do that. Over a unix socket there is no address, so the
app takes it from the headers instead — the first entry of `X-Forwarded-For`,
which nginx fills in with the address the browser used.

If `boards/allauth_adapter.py` is missing, or nginx has stopped passing the
header on, the app cannot work out an address and refuses every form with a
403 — a plain page that looks perfectly ordinary.

Check both halves:

```bash
grep -n "get_client_ip" /home/dae/notice-boards/boards/allauth_adapter.py
sudo grep -n "X-Forwarded-For" /etc/nginx/sites-available/noticeboard
```

The first should print a `get_client_ip` method; the second should print a
`proxy_set_header X-Forwarded-For` line for **each** server block.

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

### The uploads do not show up

```bash
ls -la /home/dae/notice-boards/media/
grep MEDIA_ROOT /home/dae/notice-boards/.env
sudo grep -n "location /media/" /etc/nginx/sites-available/noticeboard
```

The app writes to `DJANGO_MEDIA_ROOT`; nginx serves
`/home/dae/notice-boards/media/`. The two must be the same folder, and it must
be readable by `www-data`.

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

## Part 6 — A checklist for a fresh server

The order matters: each step depends on the one before it.

**On the server** (`ssh cone`):

- [ ] `ssh cone "hostname && whoami"` prints the server and `dae`
- [ ] `dig +short noticeboard.cc.cd` prints `36.50.11.181`
- [ ] The system packages are installed ([2.3](#23-system-packages))
- [ ] PostgreSQL has the `noticeboard` user and database ([2.4](#24-postgresql))
- [ ] The sudoers rule is in place — `ls -la /etc/sudoers.d/noticeboard-deploy`
      shows `-r--r-----` ([2.2](#22-passwordless-sudo))
- [ ] The deploy key is in `authorized_keys` and its private half is in
      GitHub ([2.1](#21-the-deploy-ssh-key))
- [ ] The code is in `/home/dae/notice-boards`, cloned from GitHub
      ([2.6](#26-the-app-directory-and-the-code))
- [ ] `git status --short` on the server shows nothing to commit
- [ ] `.env` is filled in and is mode `600` ([2.7](#27-the-environment-file))
- [ ] `env/bin/python manage.py check` prints no errors
- [ ] `deploy/deploy.sh` has run twice by hand without error
      ([2.10](#210-the-first-deploy))
- [ ] `sudo systemctl is-active noticeboard.socket` says `active`
- [ ] `sudo systemctl is-active noticeboard` says `active`
- [ ] `sudo nginx -t` passes
- [ ] A real certificate is in place and `certbot.timer` is running
      ([2.8](#28-the-tls-certificate))
- [ ] Cloudflare's SSL mode is **Full (strict)**
- [ ] A superuser exists ([2.9](#29-an-admin-account))

**On GitHub** (Settings → Secrets and variables → Actions):

- [ ] The `DEPLOY_ENABLED` **variable** is set to `true`
- [ ] The four **secrets** are set: `DEPLOY_HOST`, `DEPLOY_USER`,
      `DEPLOY_PATH`, `DEPLOY_SSH_KEY`
- [ ] The private key has been copied to your own machine and **removed from
      the server**

**Then push** — the first pipeline run is the real proof that all of the above
is wired together:

```bash
git push origin main
```

Watch it on **Actions**. It should go green through Lint, Django checks,
Tests, and then Deploy.
