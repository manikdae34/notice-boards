#!/usr/bin/env bash
# Remote deploy script for the Notice Board.
# Run on the Ubuntu server by the GitHub Actions workflow (or by hand).
#
# Usage: bash deploy/deploy.sh /home/<user>/notice-boards
#
# The script is safe to run again: it installs dependencies, applies database
# migrations, collects the static files and restarts the service. Nothing here
# deletes data. The database, the .env file and the uploaded media are never
# touched by the deploy pipeline (the rsync step excludes them).
set -euo pipefail

APP_DIR="${1:?Usage: deploy.sh /path/to/app}"
SERVICE_NAME="noticeboard"
SOCKET_PATH="/run/noticeboard.sock"
SYSTEM_USER="$(id -un)"
VENV_DIR="${APP_DIR}/env"

echo "==> Deploying Notice Board to ${APP_DIR}"

cd "$APP_DIR"

# 0. The nginx site.
#
# Cloudflare connects to this server over HTTPS on port 443, so the site
# needs a server block of its own listening there. That block names a
# certificate, and on a brand new server there is not one yet — so a
# self-signed certificate is put in its place to start with. Cloudflare
# accepts it as long as its SSL mode is "Full" rather than "Full (strict)",
# and it is what lets certbot's own check reach this server: the check comes
# in over HTTPS, and without a block of its own it would land in another
# site's block and be turned away.
#
# The site file is installed once and then left alone. Certbot owns it after
# that: it rewrites the file in place to add the certificate lines and the
# redirect, and copying the app's own copy over it on every deploy would
# throw those away and break the site.
echo "==> Checking the nginx site"
SITE_NAME="noticeboard"
NGINX_SITE="/etc/nginx/sites-available/${SITE_NAME}"
NGINX_LINK="/etc/nginx/sites-enabled/${SITE_NAME}"
CERT_DIR="/etc/nginx/ssl/${SITE_NAME}.cc.cd"
STANDALONE_CERT="${APP_DIR}/deploy/certs/${SITE_NAME}-selfsigned"
LETSENCRYPT_DIR="/etc/letsencrypt"

# The site file names a certificate in /etc/nginx/ssl. Until certbot has
# run, a self-signed one stands in there. It is deliberately NOT put in
# /etc/letsencrypt/live: that is certbot's own directory, and a certificate
# sitting there makes certbot refuse to issue one ("live directory exists
# for ...").
#
# certbot rewrites the site file in place and points the certificate lines
# at its own directory. From then on the real certificate is used and the
# stand-in is left alone.
#
# If a stand-in was put in certbot's directory by an earlier version of this
# script, it is cleared out here so that certbot can issue a real one.
#
# The renewal file is what says certbot has a record of a real certificate.
# A missing one means certbot never issued anything, and an empty one means
# a run was started and gave up. Either way there is no real certificate to
# lose, so the stand-in can go.
#
# certbot's own directory is closed to everyone but root, so these checks
# have to be made as root. Done as the deploy user they would always say
# "not there", and the stand-in would never be cleared.
#
# The checks are made with grep rather than test, because grep is the one
# that is already in the sudoers rule. "grep -q ." finds a file that has
# something in it, so a file with nothing in it — or no file at all — is
# found by grep failing.
#
# Only the plain name is cleared, never one with a number after it: certbot
# adds the number when the plain name is taken, and the numbered directory
# holds the real certificate that renews in place.
STANDALONE_IN_LETSENCRYPT="${LETSENCRYPT_DIR}/live/${SITE_NAME}.cc.cd/fullchain.pem"
STALE_RENEWAL="${LETSENCRYPT_DIR}/renewal/${SITE_NAME}.cc.cd.conf"

if sudo grep -q "BEGIN CERTIFICATE" "${STANDALONE_IN_LETSENCRYPT}" 2>/dev/null \
   && ! sudo grep -q "." "${STALE_RENEWAL}" 2>/dev/null; then
  echo "==> Clearing a stand-in certificate left in certbot's directory"
  sudo rm -rf "${LETSENCRYPT_DIR}/live/${SITE_NAME}.cc.cd"
  sudo rm -f "${STALE_RENEWAL}"
fi
if [ ! -f "${CERT_DIR}/fullchain.pem" ]; then
  echo "==> No certificate yet, making a self-signed one to stand in"
  mkdir -p "${APP_DIR}/deploy/certs"
  if [ ! -f "${STANDALONE_CERT}.crt" ]; then
    openssl req -x509 -newkey rsa:2048 -nodes \
      -keyout "${STANDALONE_CERT}.key" \
      -out "${STANDALONE_CERT}.crt" \
      -days 365 \
      -subj "/CN=${SITE_NAME}.cc.cd" \
      -addext "subjectAltName=DNS:${SITE_NAME}.cc.cd" 2>/dev/null
  fi
  sudo mkdir -p "${CERT_DIR}"
  sudo cp "${STANDALONE_CERT}.crt" "${CERT_DIR}/fullchain.pem"
  sudo cp "${STANDALONE_CERT}.key" "${CERT_DIR}/privkey.pem"
  sudo chmod 644 "${CERT_DIR}/fullchain.pem"
  sudo chmod 600 "${CERT_DIR}/privkey.pem"
fi

if [ ! -f "${NGINX_SITE}" ]; then
  echo "==> Installing the nginx site"
  sudo cp "deploy/nginx.conf" "${NGINX_SITE}"
elif sudo grep -q "managed by Certbot" "${NGINX_SITE}"; then
  # certbot owns this file now.
  #
  # certbot rewrites the site file in place when it issues a certificate: it
  # points the two certificate lines at its own directory, adds a redirect,
  # and marks what it has touched with "# managed by Certbot". Copying the
  # app's own copy over it would throw the certificate away and leave the
  # site serving the stand-in instead.
  #
  # So once that marker is there, the file is left alone for good. The
  # marker is the only reliable signal: the certificate path itself is not,
  # because certbot names the directory after the certificate it issued —
  # "noticeboard.cc.cd-0001" when an earlier attempt had left something
  # behind — and that name changes.
  echo "==> The nginx site is certbot's now, leaving it alone"
else
  # certbot has not been near the file, so the app's own copy may safely
  # replace it. That is how a change to deploy/nginx.conf reaches the
  # server.
  if sudo cmp -s "deploy/nginx.conf" "${NGINX_SITE}"; then
    echo "==> The nginx site is already installed, leaving it alone"
  else
    echo "==> Updating the nginx site"
    sudo cp "deploy/nginx.conf" "${NGINX_SITE}"
  fi
fi
if [ ! -L "${NGINX_LINK}" ]; then
  sudo ln -s "${NGINX_SITE}" "${NGINX_LINK}"
fi
sudo nginx -t
sudo systemctl reload nginx

# 1. Virtualenv + dependencies
if [ ! -d "$VENV_DIR" ]; then
  echo "==> Creating virtualenv"
  python3 -m venv "$VENV_DIR"
fi
# A venv made without the python3-venv package has the directory structure
# but no pip in it, and the failure that follows ("bin/pip: No such file or
# directory") says nothing about the real cause. Check for it here and say
# what is actually wrong.
if [ ! -x "$VENV_DIR/bin/pip" ]; then
  echo "!!! ${VENV_DIR}/bin/pip is missing."
  echo "!!! The virtualenv is broken - it was probably created without the"
  echo "!!! python3-venv package, so no pip was installed into it."
  echo "!!! Fix it with:"
  echo "!!!     sudo apt install -y python3-venv python3-pip"
  echo "!!!     rm -rf ${VENV_DIR}"
  echo "!!! then run this script again."
  exit 1
fi
"$VENV_DIR/bin/pip" install --upgrade pip setuptools wheel
"$VENV_DIR/bin/pip" install -r requirements.txt

# 2. Runtime directories (media is public via nginx; backups stay private)
mkdir -p logs media backups staticfiles

# 3. Environment file (create once from the production template)
if [ ! -f .env ]; then
  echo "==> Creating .env from template (EDIT THE VALUES!)"
  cp deploy/.env.production.example .env
  echo "!!! Stop here, edit ${APP_DIR}/.env, then run this script again."
  exit 1
fi

# 4. Install / refresh systemd units (service + socket)
echo "==> Installing systemd units"
sudo cp "deploy/${SERVICE_NAME}.service" "/etc/systemd/system/${SERVICE_NAME}.service"
sudo cp "deploy/${SERVICE_NAME}.socket" "/etc/systemd/system/${SERVICE_NAME}.socket"
sudo sed -i "s|^User=.*|User=${SYSTEM_USER}|" "/etc/systemd/system/${SERVICE_NAME}.service"
sudo sed -i "s|^SocketUser=.*|SocketUser=${SYSTEM_USER}|" "/etc/systemd/system/${SERVICE_NAME}.socket"
sudo sed -i "s|^Group=.*|Group=www-data|" "/etc/systemd/system/${SERVICE_NAME}.service"
sudo sed -i "s|/home/dae/notice-boards|${APP_DIR}|g" "/etc/systemd/system/${SERVICE_NAME}.service"
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}.socket" "${SERVICE_NAME}"

# 5. Django maintenance
echo "==> Migrating database"
"$VENV_DIR/bin/python" manage.py migrate --noinput

echo "==> Collecting static files"
"$VENV_DIR/bin/python" manage.py collectstatic --noinput

# 6. Translations. The Bangla messages are compiled from locale/*/LC_MESSAGES/*.po
# into .mo files. The script needs no GNU gettext, so it works on a bare
# Ubuntu server. (The .mo files are committed too, so this only matters when a
# .po file has just changed.)
echo "==> Compiling translations"
"$VENV_DIR/bin/python" scripts/compile_messages.py

# 7. Restart the app (socket first, then the service)
echo "==> Restarting ${SERVICE_NAME}"
sudo systemctl restart "${SERVICE_NAME}.socket"
sudo systemctl restart "${SERVICE_NAME}"

# 8. Wait for it to answer, and say so plainly if it does not.
#
# The home page redirects to the sign-in page, so the answer is a 302 and
# not a 200. Any answer at all means the app is up: what is being checked
# here is that the app is serving, not what the home page says.
echo "==> Waiting for the site to answer"
for attempt in $(seq 1 30); do
  code="$(curl -sS -o /dev/null -w '%{http_code}' --unix-socket "$SOCKET_PATH" http://noticeboard.cc.cd/ || true)"
  case "$code" in
    200|301|302|303|307|308)
      echo "==> Site answered with HTTP ${code}"
      break
      ;;
  esac
  if [ "$attempt" = "30" ]; then
    echo "!!! The site did not answer after 30 tries (last code: ${code:-none})."
    echo "!!! Recent log lines:"
    sudo journalctl -u "${SERVICE_NAME}" --no-pager -n 40 || true
    exit 1
  fi
  sleep 1
done

echo "==> Deploy complete"
