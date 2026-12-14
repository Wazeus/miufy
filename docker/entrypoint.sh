#!/bin/sh
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
UMASK="${UMASK:-022}"
TZ="${TZ:-Asia/Shanghai}"
PORT="${MIUFY_PORT:-8004}"

if [ -f "/usr/share/zoneinfo/${TZ}" ]; then
  ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime
  echo "${TZ}" > /etc/timezone
fi

umask "${UMASK}"

if ! getent group miufy >/dev/null 2>&1; then
  if getent group "${PGID}" >/dev/null 2>&1; then
    GROUP_NAME="$(getent group "${PGID}" | cut -d: -f1)"
  else
    groupadd -g "${PGID}" miufy
    GROUP_NAME="miufy"
  fi
else
  GROUP_NAME="miufy"
fi

if [ "${PUID}" != "0" ] && ! getent passwd "${PUID}" >/dev/null 2>&1; then
  if ! id -u miufy >/dev/null 2>&1; then
    useradd -u "${PUID}" -g "${GROUP_NAME}" -M -s /usr/sbin/nologin miufy
  fi
fi

mkdir -p /data /data/cover_cache /data/trash
chown -R "${PUID}:${PGID}" /data

cd /app/backend
exec gosu "${PUID}:${PGID}" uvicorn app.main:app --host 0.0.0.0 --port "${PORT}"
