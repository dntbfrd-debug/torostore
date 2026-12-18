"""Публикация карточки товара в @storetoro через Bot API (обход недоступного MTProto).

Зачем: когда подсети MTProto (149.154.167.x, 149.154.175.x, 91.108.x) недоступны,
юзербот молчит, а api.telegram.org работает — и бот torostore_bot (админ канала
с can_post_messages) может опубликовать карточку сам.

Использование:
    TOROSTORE_ENV=/tmp/tt.env /app/venv/bin/python3 publish_bot.py <avito_id> [--dry]

Печатает JSON {'ok':true,'post_id':N,'via':'bot'} и пишет post_id в базу.
Логика подписи и подбора фото переиспользуется из publish_text.py, поэтому вид
поста совпадает с текстовым публикатором.
"""
import json
import os
import sys

import requests

sys.path.insert(0, '/app')
import publish_text as pt  # noqa: E402  (тянет .env и константы проекта)

API = 'https://api.telegram.org/bot{token}/{method}'
CHANNEL = os.environ.get('TG_CHANNEL') or '@storetoro'


def token():
    tok = os.environ.get('BOT_TOKEN_STONE') or os.environ.get('TELEGRAM_BOT_TOKEN')
    if not tok:
        raise RuntimeError('нет BOT_TOKEN_STONE в окружении/.env')
    return tok.strip().strip('"').strip("'")


def entities_dict(caption):
    out = []
    for e in pt.custom_emoji_entities(caption):
        out.append({'type': 'custom_emoji', 'offset': e.offset,
                    'length': e.length, 'custom_emoji_id': str(e.document_id)})
    return out


def prepare(paths):
    """webp → jpg/png, Bot API не принимает webp как photo."""
    send, tmp = pt._prepare_photos(paths)
    good = []
    for p in send:
        if p.lower().endswith(('.jpg', '.jpeg', '.png')):
            good.append(p)
    return good, tmp


def send_media(files, caption, ents, reply_to=None):
    """Альбом (или одно фото) в канал. Возвращает message_id первого сообщения.

    Если Telegram отверг custom emoji или reply — повторяем без них, чтобы пост
    всё равно вышел (обычные 🔥💸 останутся как обычные эмодзи).
    """
    for attempt in ('full', 'no_entities', 'no_reply'):
        use_ents = ents if attempt == 'full' else []
        use_reply = reply_to if attempt != 'no_reply' else None
        try:
            return _send_media_once(files, caption, use_ents, use_reply)
        except RuntimeError as ex:
            msg = str(ex)
            if attempt == 'full' and ('ENTITY' in msg.upper() or 'CUSTOM_EMOJI' in msg.upper()):
                continue
            if attempt != 'no_reply' and 'REPLY' in msg.upper():
                continue
            raise


def _send_media_once(files, caption, ents, reply_to=None):
    tok = token()
    data = {'chat_id': CHANNEL}
    if reply_to is not None:
        data['reply_parameters'] = json.dumps({'message_id': reply_to,
                                               'allow_sending_without_reply': True})
    attach = {}
    media = []
    for i, path in enumerate(files):
        key = f'f{i}'
        attach[key] = open(path, 'rb')
        item = {'type': 'photo', 'media': f'attach://{key}'}
        if i == 0:
            item['caption'] = caption
            if ents:
                item['caption_entities'] = ents
        media.append(item)
    try:
        if len(files) == 1:
            data['caption'] = caption
            if ents:
                data['caption_entities'] = json.dumps(ents, ensure_ascii=False)
            # sendPhoto ждёт поле с именем photo, а не attach://fN
            r = requests.post(API.format(token=tok, method='sendPhoto'),
                              data=data, files={'photo': attach['f0']}, timeout=180)
            body = r.json()
        else:
            data['media'] = json.dumps(media, ensure_ascii=False)
            r = requests.post(API.format(token=tok, method='sendMediaGroup'),
                              data=data, files=attach, timeout=300)
            body = r.json()
    finally:
        for f in attach.values():
            f.close()
    if not body.get('ok'):
        raise RuntimeError(json.dumps(body, ensure_ascii=False)[:400])
    res = body['result']
    return res[0]['message_id'] if isinstance(res, list) else res['message_id']


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    dry = '--dry' in sys.argv
    if not args:
        print(json.dumps({'ok': False, 'error': 'нет avito_id'}, ensure_ascii=False))
        return 1
    avito_id = args[0]
    product = pt.get_product(avito_id)
    if not product:
        print(json.dumps({'ok': False, 'error': 'товар не найден'}, ensure_ascii=False))
        return 1

    images = pt.resolve_images(product)
    defect_imgs = pt.resolve_defect_images(product)
    defects_text = (product.get('defects') or '').strip()
    has_nuances = False if '--no-defects' in sys.argv else bool(defects_text or defect_imgs)
    caption = pt.build_caption(product, has_nuances)
    ents = entities_dict(caption)

    photos, tmp = prepare(images)
    defects_photos, tmp2 = prepare(defect_imgs)
    try:
        if dry:
            print(json.dumps({'ok': True, 'dry': True, 'photos': photos,
                              'defect_photos': defects_photos, 'caption': caption,
                              'entities': ents}, ensure_ascii=False, indent=1))
            return 0

        if not photos:
            print(json.dumps({'ok': False, 'error': 'нет валидных фото (webp не конвертировался)'},
                             ensure_ascii=False))
            return 1

        post_id = send_media(photos, caption, ents)
        result = {'ok': True, 'post_id': post_id, 'via': 'bot'}
        pt.save_post_id(avito_id, post_id)

        if has_nuances:
            note = pt.build_defects_caption(defects_text)
            try:
                if defects_photos:
                    nid = send_media(defects_photos, note, [], reply_to=post_id)
                else:
                    r = requests.post(API.format(token=token(), method='sendMessage'),
                                      data={'chat_id': CHANNEL, 'text': note,
                                            'reply_parameters': json.dumps({'message_id': post_id})},
                                      timeout=60)
                    body = r.json()
                    nid = body['result']['message_id'] if body.get('ok') else None
                result['defects_ok'] = bool(nid)
                result['defect_post'] = nid
            except Exception as ex:
                result['defects_ok'] = False
                result['defects_error'] = str(ex)[:200]

        print(json.dumps(result, ensure_ascii=False))
        return 0
    finally:
        pt._cleanup(tmp)
        pt._cleanup(tmp2)


if __name__ == '__main__':
    sys.exit(main())
