# Notice Board

Digital notice boards for offices. Upload a notice once, arrange it into a set, pick a layout, and every screen showing a board updates within seconds — no touching the TV. Admin interface in English and বাংলা.

Built for government offices and workplaces where a notice has to reach every screen in the building: an emergency alert that reaches a hundred displays at the same second, a training schedule on the lobby screen, a daily report on the reception screen.

![The Notice Board dashboard](docs/screenshots/dashboard.png)

## Features

- **Screens update themselves** — boards poll every 15 s and re-render only the parts that changed. The last good content is cached in the browser, so screens keep working through network drops and reboots.
- **Custom screen addresses and passwords** — give a board a friendly link such as `/display/lobby-tv/` (the private UUID link keeps working too), and optionally protect it with a screen password. A locked screen asks once per device and remembers the device; changing the password locks every screen out again.
- **Eight layouts, up to four zones each** — split a screen into zones and give every zone its own notice set. A layout is picked from a picture, not from guesswork.
- **Live preview** — the board editor shows the saved version beside the form. You see what the screen will look like before you save.
- **Content library** — drag-and-drop upload of images, video and text notices, with tags, per-organization storage quota, and a search that reads the text inside a notice.
- **Notice sets are playlists** — *slideshow*, *continuous scroll* (good for long report images) or *single*. Per-item duration, caption and show-from/until schedule. The "How it plays" panel only shows the settings the chosen mode actually uses.
- **Emergency alerts that reach everyone at once** — start now or schedule for later, with an optional chime, siren or beep. Screens correct their own clock and start and stop the alert on the second, even while offline.
- **Alerts by email, SMS and push** — the same alert can reach admins by email, by text message, and by push notification on their phones. Each channel is switched on separately, and each sends once per alert.
- **Alert history** — every alert that was switched on, scheduled, changed or switched off is recorded with who did it and when. Filter it, and download it as a CSV that opens in Excel with Bengali intact.
- **Organizations and roles** — each office has its own boards, content, branding and quota, and nobody sees another office's data. A person can belong to several offices with a different role in each.
- **Self sign-up with an admin's approval** — anyone can create an account and prove their email address with a six-digit code. An admin then gives them a role. Nobody can change their own role or remove themselves.
- **Notifications in the bell** — when somebody asks to join, the admins' bell lights up with the person's name, the role they asked for and when. When an admin approves or turns the request down, the person's own bell is told — with the admin's note if there was one. The badge, the dropdown, and mark-one / mark-all all work without reloading the page, and the count survives signing out and back in.
- **Passkeys and social sign-in** — sign in with a fingerprint, face or screen lock, or with Google, Microsoft, Facebook or GitHub. The password still works; a passkey is a choice, not a forced second factor.
- **English and বাংলা** — the whole admin interface, the notices, the clock and the emails. The screen decides its own theme: dark, light, or light by day and dark at night.
- **Works on a phone** — the sidebar becomes a drawer, tables become labelled lists, and the command palette (**Ctrl+K**) finds anything by name, tag or text.

| Screen editor | Content library |
|---|---|
| ![The board editor, with the layout picker and a live preview](docs/screenshots/board-editor.png) | ![The content library, with drag-and-drop upload and a storage meter](docs/screenshots/content-library.png) |

### The screen itself

This is what a display shows. It needs no login — the link's token is the secret unless you add a screen password — so a TV or a cheap mini-PC needs nothing but a browser.

![A board on a screen, showing a notice with the organization's branding, clock and date](docs/screenshots/display-screen.png)

## Requirements

| Requirement | Minimum | Notes |
|---|---|---|
| Python | 3.12+ | Django 6.0 needs 3.12 or newer. |
| Database | PostgreSQL 14+ | SQLite is fine for development. PostgreSQL once several people edit at once — the screens poll every 15 s and a file database cannot take that. |
| Web server | nginx | Serves `/static/` and `/media/` itself and passes the request to gunicorn over a unix socket. |
| OS | Linux | Any distribution. The deployment guide assumes Debian or Ubuntu. |
| Fonts | — | Google Fonts with a system fallback. Everything else is self-hosted, so screens work on an offline LAN. |

No Node.js, no build step, no frontend framework. The only JavaScript is plain, written for this app.

## Quick start

```bash
git clone https://github.com/manikdae34/notice-boards.git
cd notice-boards

uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env      # then fill in DJANGO_SECRET_KEY and DJANGO_ALLOWED_HOSTS
.venv/bin/python manage.py migrate
.venv/bin/python scripts/compile_messages.py      # the Bengali interface
.venv/bin/python manage.py seed_demo              # optional: demo offices and accounts
.venv/bin/python manage.py runserver
```

Open http://localhost:8000, sign in, go to **Notice boards**, and open a board's **screen link** on the TV's browser (double-click, or press F for full screen).

> Use `localhost`, not `127.0.0.1`. Browsers will not accept a bare IP number as a site's name, and a passkey is tied to that name — so passkeys do not work on `http://127.0.0.1:8000`. See **Passkeys** below.

Demo accounts from `seed_demo`:

| Username / password | What they see |
|---|---|
| `admin` / `admin12345` | Platform admin: every organization, plus **Organizations** |
| `editor` / `editor12345` | Editor in কৃষি সম্প্রসারণ অধিদপ্তর |
| `rajshahi` / `rajshahi12345` | Admin of Rajshahi Regional Office only |

## Project layout

```
.
├── boards/                     # the application
│   ├── models.py               # Board, Playlist, Asset, Organization, Membership
│   ├── views.py                # the dashboard and the boards
│   ├── views_accounts.py       # members, organizations, sign-up requests
│   ├── views_activation.py     # the six-digit code and the activation link
│   ├── views_passkeys.py       # passkeys (allauth's cryptography, our pages)
│   ├── views_push.py           # web push subscriptions and the service worker
│   ├── layouts.py              # the eight screen layouts
│   ├── tenancy.py              # which organization the request belongs to
│   ├── auth.py                 # sign in with a username or an email address
│   ├── activation.py           # issuing and checking the activation code
│   ├── notifications.py        # email, SMS and push for the alerts
│   ├── allauth_adapter.py      # how allauth behaves in this app
│   ├── management/commands/    # send_alert_emails, seed_demo, generate_vapid_keys
│   ├── migrations/             # including the app's own copies of allauth's
│   ├── templates/boards/       # every page of the admin app
│   └── static/boards/          # CSS, JavaScript and icons
├── config/                     # settings, URLs, WSGI
├── locale/bn/LC_MESSAGES/      # the Bengali messages
├── templates/account/          # the pages that override allauth's
├── scripts/compile_messages.py # compiles .po to .mo without needing gettext
├── deploy/                     # deploy.sh, nginx.conf, the systemd units
├── docs/screenshots/           # the pictures in this README
└── deploy.md                   # the full deployment guide
```

## Deployment

The app runs under gunicorn behind nginx, over a unix socket, with systemd keeping it alive. **Every push to `main` runs the checks and then deploys** — a broken commit never reaches the server.

```
   push to main
        │
        ├── lint · Django checks · tests ── fail → nothing is deployed
        │
        └── deploy
              1. rsync the code to the server
              2. bash deploy/deploy.sh
                   install · migrate · collectstatic · compile translations
                   restart the socket and the service
              3. smoke test over the socket, then over https
```

The database is never reset: `migrate` only ever adds what is missing.

Full instructions — packages, PostgreSQL, DNS, the `.env`, nginx, a TLS certificate, backups, updates and troubleshooting — are in **[deploy.md](deploy.md)**.

The short version on a Debian-family server:

```bash
sudo apt install python3-venv nginx postgresql rsync curl
git clone git@github.com:manikdae34/notice-boards.git /home/dae/notice-boards
cd /home/dae/notice-boards
bash deploy/deploy.sh /home/dae/notice-boards    # stops the first time: fill in .env
bash deploy/deploy.sh /home/dae/notice-boards    # then it goes all the way through
```

## Configuration

All settings and secrets live in `.env` next to `manage.py`. `.env.example` is the
commented template listing every option; `.env` itself is git-ignored and
readable only by its owner (`chmod 600 .env`). Blank values fall back to the
defaults, and variables set in the real environment (systemd, Docker, CI)
override the file.

What you need to fill in for production: `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`,
`DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, the `DJANGO_EMAIL_*`
settings, the `SMS_*` settings if you send alert texts, the `PUSH_VAPID_*`
settings for push notifications, `NOTICEBOARD_SITE_URL`, the `SOCIAL_*` settings
if you offer social sign-in, and for PostgreSQL `DJANGO_DB_ENGINE=postgresql`
plus the `DJANGO_DB_*` credentials. The `psycopg` driver is in
`requirements.txt`, so it installs with everything else.

The app refuses to start with `DJANGO_DEBUG=0` and no secret key. Changing the
secret key signs everyone out and voids open password-reset links.

### Serving over HTTPS

Once the site is behind HTTPS, set `DJANGO_HTTPS=1`: the session and CSRF
cookies become secure-only and plain HTTP is redirected to HTTPS. If nginx or
another proxy ends TLS and passes the real scheme in `X-Forwarded-Proto`, also
set `DJANGO_BEHIND_PROXY=1` so Django does not redirect in a loop. HSTS is a
separate, deliberate choice: `DJANGO_HSTS_SECONDS` (e.g. `31536000` for a year)
tells browsers to refuse plain HTTP for the site, so only set it once HTTPS is
known to work. All three default to off, so `runserver` over plain HTTP keeps
working in development.

## Signing in

People sign in with their **username or their email address** (email is not
case-sensitive). An exact username match is tried first, so usernames that
contain "@" keep working. Email sign-in needs the address to belong to exactly
one account: the account and member forms refuse an address another account
already uses, and if two older accounts share one, those people sign in with
their username instead. The logic is in `boards/auth.py`.

### Signing in with Google, Microsoft, Facebook or GitHub

The sign-in page can also offer a button for Google, Microsoft, Facebook or
GitHub. Put the **Client ID** and **Client Secret** from the provider's own
page into `.env`:

```bash
SOCIAL_GOOGLE_CLIENT_ID=...
SOCIAL_GOOGLE_SECRET=...
SOCIAL_MICROSOFT_CLIENT_ID=...
SOCIAL_MICROSOFT_SECRET=...
SOCIAL_FACEBOOK_CLIENT_ID=...
SOCIAL_FACEBOOK_SECRET=...
SOCIAL_GITHUB_CLIENT_ID=...
SOCIAL_GITHUB_SECRET=...
```

**Leave a pair blank to keep that provider switched off.** A provider with no
client id is not offered on the sign-in page at all, so the page stays tidy
when only one of them is set up. The secrets live only in `.env` — they are
never written to the database and never appear in a page.

Whichever provider is used, the **callback address** to register with the
provider is this one:

```
https://your-server/accounts/google/login/callback/     # google
https://your-server/accounts/microsoft/login/callback/  # microsoft
https://your-server/accounts/facebook/login/callback/   # facebook
https://your-server/accounts/github/login/callback/     # github
```

Someone who arrives through one of these has already proved their email
address with the provider, so no six-digit code is needed. The account still
waits for an admin to give it a role, exactly like any other sign-up.

> The `socialaccount` tables are part of the migrations, so run `manage.py
> migrate` after upgrading.

### Signing in with a passkey

The sign-in page also offers a **Passkey** button. A passkey is the phone's or
computer's own fingerprint, face or screen lock: the browser makes the key and
signs a challenge, and the server checks the signature. It is tried in place of
a password, and it never leaves the device, so there is no password to steal or
reuse.

A passkey is a **choice, not a forced second factor**. Someone who has one may
sign in with it; someone who prefers the password still signs in with one step.
(allauth would otherwise treat a passkey as two-factor authentication and make
every later password sign-in prove a second factor; the app leaves that step
out on purpose — see `get_login_stages` in `boards/allauth_adapter.py`.)

To add one, open **My account → Passkeys**. For safety, the password is asked
for first: a session left open on a shared machine must not be able to attach a
key to the account. The passkey then shows up on the sign-in page, and each
device can be named and removed from the same page.

The page is easy to find again: a **fingerprint icon in the header**, on every
page, goes straight to it, and the dashboard's *Getting started* list has a
step for it that is ticked once a passkey exists.

Passkeys need **HTTPS**, or `http://localhost` while developing. Two rules
decide whether a browser will use one:

- the page must be a **secure context** — `https://`, or plain `http` on
  `localhost`;
- the site's address must be a **name browsers accept**, not a bare IP
  number. `http://127.0.0.1:8000` is refused by Chrome ("This is an invalid
  domain"), so open the site at `http://localhost:8000` while developing.

#### Using a passkey on another device

A passkey lives on the device that made it, or in the account's password
manager — it is not copied between machines. So a passkey made on a phone is
used on a laptop in one of three ways:

- **the password manager syncs it.** If the phone's passkey is in iCloud
  Keychain or Google Password Manager and the laptop is signed in to the same
  account, the laptop's browser can offer it directly. Nothing to set up.
- **a QR code.** The browser's own sign-in sheet offers *"Use a different
  device"*, which shows a QR code; the phone scans it, unlocks with Face ID or
  the fingerprint, and signs the challenge for the laptop over Bluetooth. The
  phone does not have to be on the same network.
- **a security key.** A USB/NFC key with a passkey on it appears in the same
  sheet, under *"Use a security key"*.

The QR route is the browser's own, not the app's: this app asks for a
*discoverable* credential (the server sends an empty `allowCredentials`), which
is the flow that lets the browser offer a passkey held somewhere else. The
script on the sign-in page calls plain `navigator.credentials.get()` and never
overrides that choice.

One thing to know: the QR code is generated by the **browser**, not by this
app, and it only appears when the browser knows the site could be signed into
another way. On a desktop with no passkey and no sync, the sheet may offer
only *"Use a security key"* — plug in a USB key and it appears there instead.

The machinery is django-allauth's `mfa` app and the `fido2` library — the app
supplies only the pages (`boards/views_passkeys.py`, `boards/passkeys.py`) and
does no cryptography of its own. There are no `.env` settings to fill in.

> The `mfa` tables are part of the migrations, so run `manage.py migrate` after
> upgrading, and `pip install -r requirements.txt` for `fido2`.

> Behind nginx or another proxy, set `DJANGO_BEHIND_PROXY=1`. A passkey is
> tied to the address the browser saw, so the real host has to reach Django
> (`X-Forwarded-Host`); otherwise every passkey is refused.

## Organizations and roles

Each **organization** has its own boards, notice sets, content library,
branding and storage quota, and nobody sees another organization's data. A
person can belong to several organizations, with a different role in each,
and switches between them from the sidebar.

| | Editor | Admin | Platform admin (superuser) |
|---|:-:|:-:|:-:|
| Upload content, build notice sets | ✓ | ✓ | ✓ |
| Change what plays on a board, headline, ticker, emergency alert | ✓ | ✓ | ✓ |
| Create, delete, duplicate boards; change name, layout, header | | ✓ | ✓ |
| Branding (logos, colours) | | ✓ | ✓ |
| Add/remove members, change roles, reset passwords | | ✓ | ✓ |
| Create organizations, set quotas, deactivate, delete | | | ✓ |

Setting up a new office: a platform admin creates the organization under
**Organizations**, then adds its first admin under **Members**; from then on
that admin manages their own people. Create the first platform admin with
`manage.py createsuperuser`.

### Signing up

People do not have to wait to be invited. Anyone can create an account at
`/register/` with just three things: their **name**, their **email address**
and a **password**. The username is built automatically from the first part of
the email address — `rina.khan@example.com` becomes `rina.khan` — so nobody has
to invent a name or remember it. If that name is already taken, a number is
added (`rina.khan2`, `rina.khan3`). People can also sign in with their email
address instead of their username.

The new account is emailed a six-digit code and a link. The person uses one of
them to prove the address belongs to them (see **Activating your account**
below). Only after that does the site ask which office or department they
work for and what they would like to do there.

Signing up **does not grant access**. The account exists, but no membership
does, so the person lands on a "waiting for review" page instead of the
dashboard. An admin of that organization reviews the request under
**Sign-up requests** in the sidebar and decides the role — they can grant a
different role than the one that was asked for, and can turn the request down
with a short note. Only then does the membership appear and the dashboard
open up with the permissions of that role.

An organization is offered in the sign-up list when somebody can approve the
request: an admin of its own, or a platform admin, who can act in every
organization. With neither, it is left out.

Safety rules worth knowing: nobody can change their own role or remove
themselves; an organization admin can reset passwords only for accounts that
belong to no other organization; removing someone's last membership switches
their account off (adding them back switches it on); deactivating an
organization blocks sign-in and blanks its screens.

Upgrading from the single-organization version: `migrate` moves all existing
boards, sets and contents into the first organization and makes every
existing user its admin.

### Notifications

The bell in the top bar is the notification centre. Two events ring it:

- **A sign-up request** — every admin of the organization the person asked to
  join sees a notification naming the person, the role they asked for and the
  organization, and when they asked. Clicking it opens **Sign-up requests**.
- **A review** — the person who asked is told whether their request was
  approved or turned down. An approval says which role they were given; a
  rejection carries the admin's note, if the admin left one. Clicking it opens
  the dashboard (approved) or the "no organization" page (turned down).

The bell shows an unread count, and opens a dropdown of the newest
notifications with unread rows marked. Each row can be marked read on its own,
or every row at once with **Mark all as read**. Everything happens without a
page reload, and the read state is stored in the database — signing out and
back in keeps it.

Notifications are a `Notification` row, one per recipient (`boards/inbox.py`
creates them). Because a row belongs to exactly one person, isolation is
structural: the feed and the mark-read endpoint only ever query the signed-in
person's own rows, so nobody can read or clear anyone else's. Each row also
carries a `dedupe_key` that is unique per recipient, so submitting the same
request twice — or approving twice — never adds a second notification. The
message text is built from the stored payload when it is read, so it appears in
whatever language the reader is using.

**How it stays live without WebSockets.** Delivery is a short poll of a small
JSON endpoint (`/notifications/`), which the browser asks while the tab is
visible and stops asking while it is hidden. It answers with an `ETag`, so a
poll that finds nothing new costs a `304` and no body. This is the same pattern
the dashboard already uses for live screen status. It is deliberate: the app is
served by **one synchronous gunicorn worker** (see `deploy/noticeboard.service`),
and a WebSocket or Server-Sent Event stream held open per dashboard would tie
that single worker up. A WebSocket layer would need an ASGI server, a Redis
channel layer and a second process — more than the 1 GB server has room for —
so the poll is the right fit for how this project is deployed.

## How it fits together

| Concept | What it is |
|---|---|
| **Person** (`User`) | The app's own user model, so a person can have a profile photo. Coloured initials stand in when there is no picture. |
| **Content library** (`Asset`) | Images, videos and text notices. Drag-and-drop multi-upload, tags, storage quota. |
| **Notice set** (`Playlist`) | Ordered contents with a play mode: *slideshow*, *continuous scroll* (good for long report images) or *single*. Per-item duration, caption and show-from/until schedule. The "How it plays" panel shows only the settings the chosen mode uses: seconds and a transition for a slideshow, a scroll speed for a scroll. |
| **Notice board** (`Board`) | One physical screen: a layout (8 to choose from, up to 4 zones), a notice set per zone, header with logos, clock/date (English or Bengali), headline, scrolling ticker, emergency alert. |
| **Organization** | A tenant: branding shared by its boards, storage quota, members. |
| **Membership** | A user's role (admin or editor) in one organization. |
| **Registration request** (`RegistrationRequest`) | A person's self-registration, waiting for an admin to decide the role. |
| **Account activation** (`AccountActivation`) | The email proof for a self-registered account: a hashed code and a one-time link. No row means no activation needed. |

Screens load `/display/<token>/` (no login, the token is the secret) and poll
`/display/<token>/data/` every 15 s. Only changed parts are re-rendered, the
last good content is cached in the browser so screens keep working through
network drops and reboots, and each poll doubles as a heartbeat for the
online/offline status on the dashboard.

A board can also have a **custom screen address** — an optional slug such as
`lobby-tv`, which makes the link `/display/lobby-tv/` and
`/display/lobby-tv/data/`. The private UUID link stays usable for a TV that
was already set up with it; changing the custom address makes the old custom
address stop working. Custom addresses are unique across all organizations.

A board can be protected with a **screen password**, managed by an
organization admin under the board's *Screen access* card. While it is set,
both the display page and its data endpoint stay locked: the page shows a
password prompt, and an unauthenticated poll gets `401` with no content,
heartbeat or alert side effects. A correct password sets a signed, HttpOnly
cookie for that board for 30 days (`NOTICEBOARD_SCREEN_UNLOCK_SECONDS`), so a
TV does not ask every time it polls. Changing or removing the password
invalidates every unlocked screen. Signed-in members of the board's
organization can still open and preview their own boards without typing the
screen password. Wrong attempts are rate-limited per visitor and per board
(`NOTICEBOARD_SCREEN_MAX_ATTEMPTS`, `NOTICEBOARD_SCREEN_BOARD_MAX_ATTEMPTS`,
`NOTICEBOARD_SCREEN_ATTEMPT_WINDOW`). The password is stored only as a slow
Django password hash. Note that media files under `/media/` are still served
directly by nginx, and a device that already fetched content may keep showing
its offline cache until its next check.

Each board has a **screen theme**: *Dark* (the default), *Light*, or
*Automatic*. Automatic is light by day and dark between two times you pick,
6 pm to 6 am unless you change them. The screen decides with its own clock,
checking every 30 s, so it keeps switching while offline. The theme changes
the notice area only; header, headline and ticker keep the branding colours.
Each theme's background colour is set under Branding.

The **emergency alert** can start now or be scheduled. Give it a start time,
an end time, or both; leave both empty and it stays on until switched off.
The dashboard lists scheduled alerts with a *Cancel* button. The quick
*Alert* button shows an alert immediately, and on a scheduled one it cancels.
Screens get the alert's time window plus the server's time. They correct
their own clock and start and stop the alert on the second, even offline.
Editors can schedule alerts too.

Every alert change is kept in the **alert history**: switched on, scheduled,
changed, switched off or cancelled. Each entry records who did it, when,
from where (dashboard button or board settings), and the message, times and
sound at that moment. The dashboard shows the latest six. *Alert history*
in the sidebar lists everything, with board and action filters and a CSV
download that opens in Excel with Bengali intact. Entries keep the board's
and person's names, so they still read correctly after either is deleted.
Nobody can edit or add entries, including in Django admin. An alert that
reaches its end time on its own is not a separate entry; its scheduled end
is shown on the entry that set it.

An alert can also **sound**: a chime, beeps or a siren, made in the browser
with no audio files. It can play for about 10 seconds, once a minute, or
nonstop while the alert shows, and the volume is adjustable. The board form
has a *Test sound* button. Browsers only play sound after a click or key
press on the page. Until then, a screen with sound set shows a reminder
note, and one click or key press is enough. The admin preview never makes a
sound.

An alert can also send an **email** when it starts. Admins turn this on
under *Settings → Emergency alert emails* and choose who gets it: all
admins, or all members (admins and editors). They can add other addresses,
such as a security desk, and pick the email language (English or Bengali).
Each person gets their own email with the board, its location, the message,
start and end times, who switched it on, and a link to the dashboard. The
email is sent once per alert. It is sent again only when the alert is
switched off and on again, or a scheduled alert is given a new start time. Editing the
text of an alert that is already showing does not send another email.
People without an email address on their account are skipped. *Send me a
test* sends a sample email to the admin who clicks it.

An alert switched on from the dashboard or the board form emails at once.
A **scheduled** alert emails when its start time comes, as soon as a screen
for that board or the dashboard checks in. If a board's screens can be off
when an alert starts, add a cron job so the email still goes out on time:

```
* * * * * cd /path/to/notice-boards && .venv/bin/python manage.py send_alert_emails
```

Emails go out in a background thread, so pressing the button never waits on
the mail server; set `NOTICEBOARD_ALERT_EMAIL_ASYNC=0` to send them inline.
Emails sent from cron or a screen check-in link to `NOTICEBOARD_SITE_URL`
(e.g. `https://notice.example.com`), so set that in `.env`. Without it, those
emails have no link. Send failures are logged and never stop the alert.

An alert can also send a **text message (SMS)** when it starts, under
*Settings → Emergency alert texts (SMS)*. It works like the email: the same
admins-or-all-members choice, extra numbers (such as a security desk), its
own language setting, and *Text me a test*. Texts are sent at the same
moment as the emails, by the same triggers and the cron command above, and
also only once per alert. Email and SMS can each be switched on alone.

People add their mobile number under *My account*, and admins can add it
when creating a member or on the member's page. Numbers can be typed any
common way (`01711-223344`, `+880 1711 223344`). They are saved in
international form (`+8801711223344`). Numbers without a country code get
`SMS_DEFAULT_COUNTRY_CODE` (880, Bangladesh).

A text is short: board, location, organization, the alert message (cut to
`SMS_MAX_TEXT` letters, 160 by default), the end time if there is one, and
a dashboard link. Curly quotes and dashes are sent as plain ones, because a
single one would switch the text to Unicode, which fits 70 letters per SMS
part instead of 160. Bangla texts are always Unicode, so they cost more.
To control costs, one alert never texts more than `SMS_MAX_PER_ALERT`
numbers (50 by default), and *Text me a test* works 5 times an hour per
organization.

Choose the SMS gateway in `.env` with `SMS_BACKEND`:

- `console` (default): texts are printed in the `runserver` console, and
  the settings page says no gateway is set up.
- `http`: any bulk SMS provider with a simple HTTP API, which includes most
  Bangladeshi providers. Put the provider's send URL in `SMS_HTTP_URL`;
  `{to}` and `{message}` are filled in. For example:
  `https://gateway.example.com/api/send?api_key=KEY&senderid=ID&number={to}&message={message}`.
  For POST APIs, set `SMS_HTTP_METHOD=POST` and put the form fields in
  `SMS_HTTP_BODY`. `SMS_HTTP_NUMBER_FORMAT` picks how numbers are sent:
  `digits` (8801711223344, the default), `e164` (+8801711223344) or `local`
  (01711223344). If the provider answers HTTP 200 even when it fails, set
  `SMS_HTTP_SUCCESS_TEXT` to a word its success reply contains.
- `twilio`: fill in `SMS_TWILIO_ACCOUNT_SID`, `SMS_TWILIO_AUTH_TOKEN` and
  `SMS_TWILIO_FROM`.
- `off`: never send texts.

If a gateway setting is missing, the settings page names it. Failed texts
are logged, with the last digits of the number hidden, and never stop the
alert.

An alert can also pop up a **push notification** on people's phones and
computers, even when the site isn't open. Push is free, unlike SMS. Admins
switch it on under *Settings → Emergency alert push notifications* and
choose all admins or all members. Each person then turns it on for each
device they use. They do this on the *Alert notifications* card on *My
account*, or with the reminder on the dashboard (*Not now* hides the
reminder for 30 days). The card lists the person's devices, marks the one
they're using, and has *Send me a test* and a remove button for each
device. A device that has been unsubscribed or has expired is removed
automatically the next time an alert is sent.

Notifications go out at the same moment, and from the same triggers, as the
email and SMS, once per alert. They stay on screen until someone deals with
them, and clicking one opens the dashboard. Each device gets the
notification in the language it was using when it was turned on. A device
that is offline for more than `PUSH_TTL` seconds (default one hour) skips
that alert.

Push needs a VAPID key pair, made once per site:

```bash
.venv/bin/python manage.py generate_vapid_keys   # prints two lines for .env
```

Put both lines in `.env`, with `PUSH_VAPID_SUBJECT=mailto:you@example.com`
(or your site's `https://` address) so the push services can contact you,
then restart. Keep the private key secret. New keys mean everyone has to
turn notifications on again.

Push works in Chrome, Edge, Firefox and Safari on computers and Android, and
needs HTTPS (or `localhost` in development). On iPhone and iPad it works
only after the site is added to the Home Screen from Safari's Share menu.
The card explains this, and explains what to do when a browser blocks
notifications. The server sends only to the known push services in
`PUSH_ALLOWED_HOSTS` (Google, Mozilla, Apple, Microsoft), so it needs
internet access to them. A made-up subscription can't make the server call
any other address.

Layouts live in `boards/layouts.py`; add one there and it shows up everywhere.
Tenancy lives in `boards/tenancy.py`: middleware sets `request.org` and
`request.role`, and every view filters by `request.org`. Uploaded files are
stored under `media/org_<id>/`.

## Your profile photo

A person can have their own picture. It is uploaded on the **My account** page,
or by an organization admin on the **Manage** page of a member. The picture is
shown wherever that person appears: the header at the top of the screen, the
members list, the sign-up request list, and beside their name on the member's
own page.

Choosing a picture opens a crop modal, the way Google and Facebook do it: the
picture can be dragged, zoomed (slider, pinch or mouse wheel) and rotated a
quarter turn at a time inside a square, and a circular opening shows exactly
what the round avatar will keep. *Use this photo* cuts it to a square and puts
that through the form; *Cancel* changes nothing. The crop is done in the
browser, so no upload happens until the form is saved. The picker is plain
JavaScript with a canvas (`boards/static/boards/js/photo-crop.js`) — no library,
so it works on an offline LAN — and without JavaScript the plain file input is
used and the picture is uploaded whole.

The picture is stored under `media/avatars/<user id>/`, so each person's
folder holds only their own. JPG, PNG, GIF and WEBP are accepted, up to
**5 MB**; a larger file or a different kind of file is refused with a message
rather than being quietly dropped.

**Nobody is ever a blank circle.** A person with no picture gets their
initials instead — "AK" for Abdul Karim — on a colour worked out from their
username, so the same person keeps the same colour from one day to the next.
The colour and the initials live on the user model, so they show up in the
header and the lists without anybody having to do anything.

Replacing a picture takes the old file off the disk, and so does removing it
or deleting the account, so the media folder does not fill up with pictures
nobody can see any more.

> The app carries its own user model (`boards.User`) rather than Django's, so
> that a person can have a photo at all. This is set by
> `AUTH_USER_MODEL` in `config/settings.py` and **cannot be changed after the
> first migration has run** — Django will not allow it. Migration
> `0014_app_user_model` makes the table and
> `0016_move_users_to_the_app_model` copies the old accounts across, so
> upgrading in place keeps every user, membership and password.

> **allauth's migrations are copied into the project.** They live in
> `boards/allauth_migrations/` and are pointed at by `MIGRATION_MODULES` in
> `config/settings.py`. The copies are allauth's own files with one change:
> the two migrations that read the user table wait for the app's migration
> that makes it, so a database set up before the app had its own user model
> can still be upgraded. When allauth is upgraded, copy its new migration
> files over the same way.

## Activating your account

An account somebody creates for themselves is not usable until its email
address is proved. Signing up sends a six-digit code and a link to that
address; either one will do:

- **The link** opens the site and activates the account there and then.
- **The code** is typed on the activation page, `/activate/`. The page asks
  for the email address as well, so the code can be typed on a different
  device or in a different browser from the one that signed up.

Until then the account cannot sign in. The sign-in page says so, but only
when the password was right, so a stranger cannot learn whether an address
has an account.

The code stops working after **24 hours** (`DJANGO_ACTIVATION_TIMEOUT`, in
seconds). After **5 wrong codes** (`DJANGO_ACTIVATION_MAX_ATTEMPTS`) the code
locks and a new one has to be asked for. Asking for a new code is limited to
**5 per email address** and **10 per IP address** per hour, so it cannot be
used to flood somebody's inbox or to guess at codes. Asking for a new code
gives a new code and makes every older link useless.

The plain code is never stored. Only a slow password hash of it is kept, so a
copy of the database cannot be used to work out the codes — a six-digit code
has only a million possible values, which a fast hash would not protect.

Accounts an admin creates under **Members** need no activation: the address
was never in doubt, and those people can sign in straight away.

If the mail server is down when somebody signs up, the account is still
created and the page says the email did not go out. Nothing is lost: the
person asks for a new code and tries again.

The activation link is built from `NOTICEBOARD_SITE_URL`, so set that in
production. Without it the link is built from the address in the request,
which works but follows whatever host name the browser used.

The cache-based limits (like the password-reset ones) are per process by
default; with several gunicorn workers, point `CACHES` at Redis or the
database so the limits are shared. The count of wrong codes is kept in the
database, so it is correct however many workers there are.

## Forgot password

**Forgot password?** on the sign-in page emails a link to choose a new
password. Links are signed, work once, and expire after 2 hours
(`DJANGO_PASSWORD_RESET_TIMEOUT`, in seconds). The page gives the same answer
whether or not the address has an account, and requests are limited to 3 per
email address and 10 per IP address per hour.

People add their email under **My account** (click your name in the sidebar);
admins can set it for members on the member's page. The Members list flags
anyone without one. Without an email, an admin resets the password from the
Members page instead.

In development the email is printed in the `runserver` console. To send real
mail, set:

```bash
DJANGO_EMAIL_HOST=smtp.example.com
DJANGO_EMAIL_PORT=587                 # 587 = STARTTLS, 465 = SSL
DJANGO_EMAIL_HOST_USER=noreply@example.com
DJANGO_EMAIL_HOST_PASSWORD=...
DJANGO_DEFAULT_FROM_EMAIL="Notice Board <noreply@example.com>"
```

The link uses the address the request came in on, so in production set
`DJANGO_ALLOWED_HOSTS` to your real domain and serve over HTTPS. The request
limits use Django's cache, which is per process by default; with several
gunicorn workers, point `CACHES` at Redis or the database so the limits are
shared.

## How the app looks

The admin app wears one visual language across every page: soft layered
shadows instead of hard borders, generous corner radii, a single indigo
accent used only where you are meant to press something, and quiet text
links that do not shout. The sign-in and sign-up pages carry a brand panel on
the left so they read as a product rather than a form.

![The sign-in page, with its dark canvas and floating form](docs/screenshots/sign-in.png)

The whole palette is CSS custom properties in `app.css`, so a brand change is
one edit:

| Token | What it controls |
|---|---|
| `--accent-gradient` | The primary button, the brand mark, the sign-in panel, the progress fill |
| `--accent-glow` | The coloured shadow under the primary button |
| `--shadow` / `--shadow-lg` | Card depth and the lift on hover |
| `--radius` / `--radius-sm` | Card and control corner rounding |
| `--link` | Links in running text — quieter than the accent, so buttons stand out |
| `--primary` / `--primary-soft` | Tinted accents, focus rings, selected states |

`--accent-gradient` is the one to change when the brand colour changes. The
dark theme redefines the same tokens, so nothing falls back to a light value
by accident.

### The app shell

The admin app is a two-part frame: a sidebar on the left and a content area
on the right, with a sticky header running across the top of the content area.

The header leads, on the left, with the things that are about you — the
profile avatar (which links to your account page), the alert-history bell and
the light/dark/system theme switcher. The search field sits on the right, next
to the language switcher.

The sidebar holds nothing but navigation, plus the organization switcher at the
top and **Log out** at the bottom. On a desktop it can be collapsed to an icon
rail with **Ctrl+B**; on a phone it becomes a drawer behind the menu button in
the header.

![Branding, with a live preview of the screen header](docs/screenshots/branding.png)

## Finding things quickly

Press **Ctrl+K** (**⌘K** on Mac), or click the **Search** field in the header,
to open the command palette. Start typing to search the current organization's
boards, notice sets and contents by name, description, tag or text; arrow keys
move through the results and **Enter** opens one. With an empty box it lists
pages and common actions (*New board*, *Write a text notice*, *Upload
content*, …), so the palette doubles as a launcher. Only pages the signed-in
person may use are listed, and results never leak across organizations.

The dashboard updates screen status in place every 30 seconds (and catches up
as soon as a background tab comes back) instead of reloading the page, so a
screen going online appears without losing your place. Each table becomes a
labelled list on phones, and long tables scroll inside their card rather than
pushing the page sideways.

![The dashboard on a phone](docs/screenshots/mobile-dashboard.png)

## Production notes

Set the production values in `.env` (above); run `collectstatic`; serve with gunicorn behind
nginx and let nginx serve `/static/` and `/media/` (raise
`client_max_body_size` for video uploads). PostgreSQL is recommended once
several people edit at once. Fonts load from Google Fonts with system
fallbacks; everything else is self-hosted, so screens work on an offline LAN.

For unattended screens, start Chrome or Chromium in kiosk mode with
autoplay allowed. Alert sounds then work without anyone touching the
screen, even after a reboot:

```
chromium --kiosk --autoplay-policy=no-user-gesture-required https://your-server/display/<token>/
```

## Tests

```bash
.venv/bin/python manage.py test boards
```

## License

Released under the [MIT License](LICENSE).
