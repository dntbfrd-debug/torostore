"""Проверка постов канала через Bot API (пересылка в личку + удаление копии).

Читает .env сам (при запуске от torostore окружение агента не прокидывается).
Использование: ... check_posts.py <id> [<id> ...]
"""
import json
import os
import sys
import time

import requests


def load_env():
    for line in open('/app/.env'):
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        k, v = line.split('=', 1)
        os.environ.setdefault(k.strip(), v.strip())


load_env()
TOK = (os.environ.get('BOT_TOKEN_STONE') or '').strip().strip('"').strip("'")
ADMIN = (os.environ.get('ADMIN_CHAT_ID') or '').strip().strip('"').strip("'")
CHANNEL_ID = '-1002523454610'


def forward(mid, attempts=3):
    last = None
    for i in range(attempts):
        try:
            r = requests.post(f'https://api.telegram.org/bot{TOK}/forwardMessage',
                              data={'chat_id': ADMIN, 'from_chat_id': CHANNEL_ID,
                                    'message_id': mid}, timeout=40)
            return r.json()
        except Exception as ex:  # noqa: BLE001
            last = f'{type(ex).__name__}: {str(ex)[:80]}'
            time.sleep(3 * (i + 1))
    return {'ok': False, 'description': last or 'нет ответа'}


def main():
    for arg in sys.argv[1:]:
        mid = int(arg)
        d = forward(mid)
        if not d.get('ok'):
            print(f'{mid}: нет в канале — {d.get("description")}')
            continue
        res = d['result']
        caption = (res.get('caption') or res.get('text') or '').replace('\n', ' | ')[:90]
        ents = res.get('caption_entities') or res.get('entities') or []
        customs = sum(1 for e in ents if e.get('type') == 'custom_emoji')
        has_photo = bool(res.get('photo'))
        print(f'{mid}: есть | фото {has_photo} | custom_emoji {customs} | {caption}')
        try:
            requests.post(f'https://api.telegram.org/bot{TOK}/deleteMessage',
                          data={'chat_id': ADMIN, 'message_id': res['message_id']}, timeout=25)
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
