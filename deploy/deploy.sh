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
echo "==> Waiting for the site to answer"
for attempt in $(seq 1 30); do
  code="$(curl -sS -o /dev/null -w '%{http_code}' --unix-socket "$SOCKET_PATH" http://noticeboard.cc.cd/ || true)"
  if [ "$code" = "200" ] || [ "$code" = "301" ] || [ "$code" = "302" ]; then
    echo "==> Site answered with HTTP ${code}"
    break
  fi
  if [ "$attempt" = "30" ]; then
    echo "!!! The site did not answer after 30 tries (last code: ${code:-none})."
    echo "!!! Recent log lines:"
    sudo journalctl -u "${SERVICE_NAME}" --no-pager -n 40 || true
    exit 1
  fi
  sleep 1
done

echo "==> Deploy complete"
