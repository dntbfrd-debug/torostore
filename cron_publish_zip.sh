#!/bin/bash
# Публикация карточки в @storetoro от имени torostore (владелец .env и сессии юзербота).
# Лежит в /app, потому что домашний каталог agent закрыт (700).
# Аргументы пробрасываются в cron_publish_at.py:
#   cron_publish_zip.sh <avito_id> [--expect-title "…"] [--expect-price N]
set -a
. /app/.env
set +a
cd /app || exit 1
export PYTHONPATH=
exec /app/venv/bin/python /app/cron_publish_at.py "$@"
