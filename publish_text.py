import os, sys, sqlite3, asyncio, json, time
from PIL import Image
from telethon import TelegramClient, functions, types
from telethon.tl.types import MessageEntityCustomEmoji

BASE = '/app'
DB_PATH = os.path.join(BASE, 'users.db')
IMG_DIR = os.path.join(BASE, 'static', 'stone_imgs')
TMP_DIR = '/tmp/torostore_tg'
CHANNEL = os.environ.get('TG_CHANNEL') or '@storetoro'
MAX_MEDIA = 10

EMOJI_FIRE = '🔥'
EMOJI_MONEY = '💸'
EMOJI_FIRE_ID = 5289814380408503364
EMOJI_MONEY_ID = 5231449120635370684


from publish_common import (
    _json_list, _resolve_name, resolve_images, resolve_defect_images,
    price_display, build_defects_caption,
)

def load_env():
    with open(os.path.join(BASE, '.env')) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())


load_env()
API_ID = int(os.environ['TELEGRAM_USERBOT_API_ID'])
API_HASH = os.environ['TELEGRAM_USERBOT_API_HASH']
SESSION = os.path.join(BASE, 'torostore_user.session')












def build_caption(product, has_nuances):
    title = (product['title'] or '').strip()
    size = (product['size'] or '').strip()
    condition = (product['condition'] or '').strip()
    price = price_display(product['price'])
    lines = [f'🔥{title}🔥']
    if size:
        lines.append(f' - Размер: {size}')
    cond = f' - Состояние: {condition}'
    if has_nuances:
        cond += ' (фото в коментах)'
    lines.append(cond)
    lines.append('')
    lines.append(f'💸ЦЕНА - {price}💸')
    lines.append('')
    lines.append(' Все актуальные позиции - @torostore_bot')
    lines.append(' Либо тут - https://torostore.ru/')
    lines.append('')
    lines.append('Купить - @denayme')
    lines.append('#вналичии')
    return '\n'.join(lines)




def custom_emoji_entities(text):
    entities = []
    units = 0
    for ch in text:
        n = 2 if ord(ch) > 0xFFFF else 1
        if ch == EMOJI_FIRE:
            entities.append(MessageEntityCustomEmoji(offset=units, length=n,
                                                     document_id=EMOJI_FIRE_ID))
        elif ch == EMOJI_MONEY:
            entities.append(MessageEntityCustomEmoji(offset=units, length=n,
                                                     document_id=EMOJI_MONEY_ID))
        units += n
    return entities


def _prepare_photos(paths):
    os.makedirs(TMP_DIR, exist_ok=True)
    send, tmp = [], []
    for p in paths:
        if not p.lower().endswith('.webp'):
            send.append(p)
            continue
        try:
            im = Image.open(p)
            has_alpha = im.mode in ('RGBA', 'LA', 'PA') or \
                (im.mode == 'P' and 'transparency' in im.info)
            base = os.path.basename(p).rsplit('.', 1)[0]
            if has_alpha:
                out = os.path.join(TMP_DIR, base + '.png')
                im.save(out, 'PNG')
            else:
                out = os.path.join(TMP_DIR, base + '.jpg')
                im.convert('RGB').save(out, 'JPEG', quality=92)
            send.append(out)
            tmp.append(out)
        except Exception:
            send.append(p)
    return send, tmp


def _cleanup(tmp):
    for t in tmp:
        try:
            os.remove(t)
        except OSError:
            pass


def get_product(avito_id):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute('SELECT * FROM stone_product WHERE avito_id=?', (avito_id,)).fetchone()
    conn.close()
    return {k: row[k] for k in row.keys()} if row else None


def save_post_id(avito_id, post_id):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('UPDATE stone_product SET post_id=? WHERE avito_id=?', (post_id, avito_id))
    conn.commit()
    conn.close()


async def _get_linked_group(client):
    ch = await client.get_entity(CHANNEL)
    full = await client(functions.channels.GetFullChannelRequest(ch))
    return await client.get_entity(types.PeerChannel(full.full_chat.linked_chat_id))


async def _detect_autofwd(client, group, channel_message_id, timeout_s=20):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            msgs = await client.get_messages(group, limit=10)
        except Exception:
            await asyncio.sleep(0.5)
            continue
        for m in msgs:
            fwd = getattr(m, 'fwd_from', None)
            if fwd and getattr(fwd, 'channel_post', None) == channel_message_id:
                return m.id
        await asyncio.sleep(0.5)
    return None


async def _send_defect_photos(client, group, group_message_id, photo_paths, caption):
    if not photo_paths:
        if caption:
            await client.send_message(group, caption, reply_to=group_message_id)
        return
    send_paths, tmp = _prepare_photos(photo_paths)
    try:
        await client.send_file(group, send_paths, caption=caption,
                               reply_to=group_message_id)
    finally:
        _cleanup(tmp)


async def publish_text(product):
    images = resolve_images(product)
    defect_imgs = resolve_defect_images(product)
    defects_text = (product.get('defects') or '').strip()
    has_nuances = bool(defects_text or defect_imgs)
    caption = build_caption(product, has_nuances)
    entities = custom_emoji_entities(caption)

    client = TelegramClient(SESSION, API_ID, API_HASH)
    await client.connect()
    try:
        ch = await client.get_entity(CHANNEL)
        send_paths, tmp = _prepare_photos(images)
        try:
            if len(send_paths) == 1:
                msg = await client.send_file(ch, send_paths[0], caption=caption,
                                             formatting_entities=entities)
                post_id = msg.id
            else:
                msgs = await client.send_file(ch, send_paths, caption=caption,
                                              formatting_entities=entities)
                post_id = msgs[0].id
        finally:
            _cleanup(tmp)

        result = {'ok': True, 'post_id': post_id}
        if has_nuances:
            group = await _get_linked_group(client)
            group_id = await _detect_autofwd(client, group, post_id)
            if not group_id:
                result['ok'] = False
                result['error'] = ('Пост создан, но не удалось поймать '
                                   'авто-пересылку — комментарий не отправлен')
                return result
            await _send_defect_photos(client, group, group_id, defect_imgs,
                                      build_defects_caption(defects_text))
            result['defects_ok'] = True
            result['group_id'] = group_id
        return result
    finally:
        await client.disconnect()


def _keeper_connected():
    """Один ключ — одно соединение. Если хранитель уже держит сессию, второй клиент
    открывать нельзя: два клиента с одного ключа через разные IP = AuthKeyDuplicated."""
    import urllib.request, json
    try:
        with urllib.request.urlopen('http://127.0.0.1:9131/status', timeout=3) as r:
            return bool(json.load(r).get('connected'))
    except Exception:
        return False


def main():
    if _keeper_connected():
        print(json.dumps({'ok': False, 'error': 'хранитель юзербота уже держит сессию — второй клиент запрещён. Публикуй через post_to_channel.py'}, ensure_ascii=False))
        return 2
    avito_id = sys.argv[1] if len(sys.argv) > 1 else None
    if not avito_id:
        print(json.dumps({'ok': False, 'error': 'нет avito_id'}))
        return
    product = get_product(avito_id)
    if not product:
        print(json.dumps({'ok': False, 'error': 'товар не найден'}))
        return
    result = asyncio.run(publish_text(product))
    if result.get('ok') and result.get('post_id'):
        save_post_id(avito_id, result['post_id'])
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
