"""Прикрепляет фото нюансов к уже опубликованному посту (ответ под постом).

Нужно, когда карточка уже в канале, а комментарий с нюансами не ушёл.
Использование: ... send_defect.py <avito_id> <post_id>
"""
import json
import os
import sys

import requests

sys.path.insert(0, '/app')
import publish_text as pt  # noqa: E402  (тянет .env и пути проекта)

TOK = (os.environ.get('BOT_TOKEN_STONE') or '').strip().strip('"').strip("'")
CHANNEL_ID = '-1002523454610'


def main():
    avito_id, post_id = sys.argv[1], int(sys.argv[2])
    product = pt.get_product(avito_id)
    if not product:
        print(json.dumps({'ok': False, 'error': 'товар не найден'}, ensure_ascii=False))
        return 1
    defects_text = (product.get('defects') or '').strip()
    note = pt.build_defects_caption(defects_text)
    photos, tmp = pt._prepare_photos(pt.resolve_defect_images(product))
    photos = [p for p in photos if p.lower().endswith(('.jpg', '.jpeg', '.png'))]
    if not photos:
        print(json.dumps({'ok': False, 'error': 'нет фото нюансов после конвертации'},
                         ensure_ascii=False))
        return 1
    media = []
    attach = {}
    for i, path in enumerate(photos):
        key = f'f{i}'
        attach[key] = open(path, 'rb')
        item = {'type': 'photo', 'media': f'attach://{key}'}
        if i == 0:
            item['caption'] = note
        media.append(item)
    try:
        if len(photos) == 1:
            body = requests.post(f'https://api.telegram.org/bot{TOK}/sendPhoto',
                                 data={'chat_id': CHANNEL_ID, 'caption': note,
                                       'reply_parameters': json.dumps({'message_id': post_id})},
                                 files={'photo': attach['f0']}, timeout=180).json()
        else:
            body = requests.post(f'https://api.telegram.org/bot{TOK}/sendMediaGroup',
                                 data={'chat_id': CHANNEL_ID,
                                       'media': json.dumps(media, ensure_ascii=False),
                                       'reply_parameters': json.dumps({'message_id': post_id})},
                                 files=attach, timeout=180).json()
    finally:
        for f in attach.values():
            f.close()
        pt._cleanup(tmp)
    if not body.get('ok'):
        print(json.dumps({'ok': False, 'error': body}, ensure_ascii=False)[:400])
        return 1
    res = body['result']
    nid = res[0]['message_id'] if isinstance(res, list) else res['message_id']
    print(json.dumps({'ok': True, 'defect_post': nid, 'caption': note}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
