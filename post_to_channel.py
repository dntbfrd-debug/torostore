#!/usr/bin/env python3

import os as _tg_os
TG_API = _tg_os.environ.get('TG_API_BASE', 'https://api.telegram.org').rstrip('/')
"""Публикация карточки Torostore в Telegram-канал @storetoro (юзербот Telethon).

Используется двумя путями:
1. CLI:  python3 post_to_channel.py <avito_id | ссылка> [--dry-run]
2. Flask: from post_to_channel import publish; publish(product_dict)

Публикация идёт от юзербота @rtmnklvch (Premium + админ канала), а не от бота.
Это решает две проблемы одновременно:
- анимированные кастомные эмодзи 🔥💸 в канале (Bot API их режет в каналах);
- пост идёт от имени канала, а не с подписью бота.

Поведение:
- В пост идут ВСЕ фото карточки (альбом, подпись на первом фото).
- Дефекты (нюансы): фото публикуются КОММЕНТАРИЕМ под этим постом
  (reply_to_message_id = id авто-пересылки поста в привязанной группе обсуждения).

Механика комментариев:
  Канал @storetoro привязан к группе обсуждения. При публикации поста Telegram
  сам пересылает его в группу (fwd_from.channel_post = id поста в канале).
  Ловим эту пересылку и отвечаем на неё дефект-фото.

Шаблон подписи:
    🔥{title}🔥
     - Размер: {size}
     - Состояние: {condition} (фото в коментах)   ← если есть нюансы

    💸ЦЕНА - {price}💸

     Все актуальные позиции - @torostore_bot
     Либо тут - https://torostore.ru/

    Купить - @denayme
    #вналичии
"""
import os
import re
import json
import time
import copy
import base64
import argparse
import asyncio
import logging
import sqlite3
import urllib.error
import urllib.request

import requests
from telethon import TelegramClient, functions, types
from telethon.tl.types import MessageEntityCustomEmoji, MessageEntityTextUrl
from PIL import Image

from stone.services.rich_card import build as build_rich_card

logger = logging.getLogger(__name__)

BASE = '/app'
TMP_DIR = '/tmp/torostore_tg'
DB_PATH = os.path.join(BASE, 'users.db')
IMG_DIR = os.path.join(BASE, 'static', 'stone_imgs')
CHANNEL = _tg_os.environ.get('TG_CHANNEL') or '@storetoro'
MAX_MEDIA = 10  # лимит фото в одной медиагруппе Telegram


from publish_common import (
    _json_list, _resolve_name, resolve_images, resolve_defect_images,
    price_display, build_defects_caption,
)

def _load_env():
    """Подгружает /app/.env в os.environ (для CLI-запуска без gunicorn)."""
    env_path = os.path.join(BASE, '.env')
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                k, v = line.split('=', 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env()

# Реквизиты юзербота @rtmnklvch (Premium, админ @storetoro) — из .env.
API_ID = int(os.environ.get('TELEGRAM_USERBOT_API_ID', '0'))
API_HASH = os.environ.get('TELEGRAM_USERBOT_API_HASH', '')
SESSION = os.path.join(BASE, 'torostore_user.session')

# Бот и канал-черновик для рич-карточек.
BOT_TOKEN_STONE = os.environ.get('BOT_TOKEN_STONE', '')
DRAFT_CHANNEL_ID = int(os.environ.get('DRAFT_CHANNEL_ID', '0'))

# Анимированные (кастомные) эмодзи — document_id из Telegram.
# В text остаётся обычный символ-заглушка (🔥/💸), поверх него шлём entity custom_emoji.
EMOJI_FIRE = '🔥'
EMOJI_MONEY = '💸'
EMOJI_FIRE_ID = 5289814380408503364
EMOJI_MONEY_ID = 5231449120635370684

# Значок «ПРОДАНО» на посте: тот же кастомный эмодзи ❗️, что в рич-карточке.
EMOJI_SOLD = '❗️'
EMOJI_SOLD_ID = 5274099962655816924
SOLD_LABEL = EMOJI_SOLD + 'ПРОДАНО' + EMOJI_SOLD
# Значок брони — тем же способом, кастомный эмодзи 📌 (из рич-карточки).
EMOJI_RESERVED = '📌'
EMOJI_RESERVED_ID = 5397782960512444700
RESERVE_LABEL = EMOJI_RESERVED + 'БРОНЬ' + EMOJI_RESERVED
IN_STOCK_TAG = '#вналичии'
# Метки, при которых строка #вналичии из подписи убирается, и их эмодзи.
HIDE_STOCK_LABELS = (SOLD_LABEL, RESERVE_LABEL)
LABEL_EMOJI_IDS = {SOLD_LABEL: EMOJI_SOLD_ID, RESERVE_LABEL: EMOJI_RESERVED_ID}


def parse_avito_id(arg):
    arg = (arg or '').strip()
    m = re.search(r'#([A-Za-z0-9_]+)$', arg) or re.search(r'item_([A-Za-z0-9_]+)', arg)
    return m.group(1) if m else arg


def get_product(avito_id):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute('SELECT * FROM stone_product WHERE avito_id=?', (avito_id,)).fetchone()
    conn.close()
    return row












def build_caption(product, has_nuances):
    title = (product['title'] or '').strip()
    size = (product['size'] or '').strip()
    condition = (product['condition'] or '').strip()
    price = price_display(product['price'])
    has_video = bool(parse_video_urls(product.get('video_url')))
    lines = [f'🔥{title}🔥']
    if size:
        lines.append(f' - Размер: {size}')
    cond = f' - Состояние: {condition}'
    # «фото в коментах» дописываем только если продавец сам этого не написал.
    if has_nuances and 'комент' not in cond.lower():
        cond += ' (фото в коментах)'
    lines.append(cond)
    lines.append('')
    lines.append(f'💸ЦЕНА - {price}💸')
    lines.append('')
    # Видео-обзор: сам текст «Видео-обзор» — кликабельная ссылка на ролик.
    # Разметку задаём сущностью MessageEntityTextUrl (см. video_link_entities),
    # markdown здесь не подходит: хранитель шлёт текст через formatting_entities.
    # Видео НЕ качаем — цель гнать трафик из Telegram в Instagram (20.11.2026).
    video_link = _first_insta_url(product.get('video_url'))
    if video_link:
        lines.append(VIDEO_LINK_TEXT)
        lines.append('')
    # Нюансы: фото уходят комментарием под постом. Подсказку пишем только если
    # продавец сам не написал про комментарии в строке «Состояние».
    cond_mentions = 'комент' in cond.lower()
    if has_nuances and not cond_mentions:
        lines.append('👇 Нюансы — в комментариях под постом')
        lines.append('')
    lines.append(' Все актуальные позиции - @torostore_bot')
    lines.append(' Либо тут - https://torostore.ru/')
    lines.append('')
    lines.append('Купить - @denayme')
    lines.append('#вналичии')
    return '\n'.join(lines)




def build_video_caption(product):
    """Подпись к видеообзору в комментарии под постом."""
    title = (product.get('title') or '').strip()
    return f'🎬 Видеообзор: {title}' if title else '🎬 Видеообзор'


def parse_video_urls(raw):
    """Ссылки на видео из карточки: через пробел, запятую или с новой строки."""
    return [u.strip() for u in (raw or '').replace(',', ' ').replace('\n', ' ').split()
            if u.strip().startswith('http')]


def _first_insta_url(raw):
    """Первая ссылка на Instagram из поля video_url (для кнопки-ссылки в посте)."""
    for url in parse_video_urls(raw):
        if 'instagram.com' in url or 'instagr.am' in url:
            return url
    return ''


VIDEO_LINK_TEXT = 'Видео-обзор'


def video_link_entities(caption, product):
    """Сущность-ссылка на текст «Видео-обзор» в готовой подписи.

    Telegram не делает текстовые ссылки по markdown, если подпись уходит с
    formatting_entities, поэтому ссылку ставим явной сущностью MessageEntityTextUrl.
    """
    url = _first_insta_url(product.get('video_url'))
    if not url:
        return []
    idx = (caption or '').find(VIDEO_LINK_TEXT)
    if idx < 0:
        return []
    offset = _utf16_len(caption[:idx])
    return [MessageEntityTextUrl(offset=offset,
                                 length=_utf16_len(VIDEO_LINK_TEXT), url=url)]


def custom_emoji_entities(text):
    """Находит в text заглушки 🔥/💸 и возвращает список MessageEntityCustomEmoji.

    Telegram считает offset/length в UTF-16 кодовых единицах, поэтому для
    эмодзи (суррогатная пара) length = 2, для обычного символа — 1.
    """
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


async def _get_linked_group(client):
    ch = await client.get_entity(CHANNEL)
    full = await client(functions.channels.GetFullChannelRequest(ch))
    return await client.get_entity(types.PeerChannel(full.full_chat.linked_chat_id))


def _prepare_photos(paths):
    """Конвертирует .webp → .jpg (или .png при альфа-канале) во временную папку.

    Telethon не умеет слать webp в альбомах (MediaEmptyError), поэтому заранее
    перегоняем в универсальный формат. Возвращает (paths_to_send, tmp_files).
    """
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


def _cleanup(tmp_files):
    for t in tmp_files:
        try:
            os.remove(t)
        except OSError:
            pass


async def _send_main_post(client, image_paths, caption, entities):
    """Публикует пост со всеми фото. Возвращает id поста в КАНАЛЕ."""
    ch = await client.get_entity(CHANNEL)
    send_paths, tmp = _prepare_photos(image_paths)
    try:
        if len(send_paths) == 1:
            msg = await client.send_file(ch, send_paths[0], caption=caption,
                                         formatting_entities=entities)
            return msg.id
        msgs = await client.send_file(ch, send_paths, caption=caption,
                                      formatting_entities=entities)
        return msgs[0].id
    finally:
        _cleanup(tmp)


async def _detect_autofwd(client, group, channel_message_id, timeout_s=15):
    """Ловит авто-пересылку поста в группу обсуждения, возвращает её id в ГРУППЕ."""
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
    """Фото дефектов — комментарием под постом (reply на авто-пересылку в группе)."""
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


def _bot_api(method, **params):
    """Запрос к Bot API с двумя адресами и повторами.

    Сеть с этого сервера до Telegram рвётся через раз (connect timeout), а
    api.telegram.org через прокси-воркер работает как резерв — поэтому три попытки.
    Возвращает (status, json).
    """
    files = params.pop('files', None)
    last = None
    bases = [TG_API]
    proxy = os.environ.get('TG_PROXY_FALLBACK', 'https://tg-proxy.dntbfrd.workers.dev')
    if proxy and proxy.rstrip('/') != TG_API:
        bases.append(proxy.rstrip('/'))
    bases.append(TG_API)
    for base in bases:
        try:
            if files:
                for f in files:
                    try:
                        f[1].seek(0)
                    except Exception:
                        pass
                r = requests.post(f'{base}/bot{BOT_TOKEN_STONE}/{method}',
                                  data=params, files=files, timeout=60)
            else:
                r = requests.post(f'{base}/bot{BOT_TOKEN_STONE}/{method}',
                                  data=params, timeout=40)
            try:
                return r.status_code, r.json()
            except ValueError:
                return r.status_code, {'raw': r.text[:200]}
        except Exception as exc:  # noqa: BLE001
            last = exc
            continue
    raise last if last else RuntimeError('Bot API недоступен')


def _bot_send_rich(card):
    """Бот шлёт рич-карточку в приватный канал-черновик. Возвращает message_id или None."""
    st, r = _bot_api(
        'sendRichMessage',
        chat_id=int(f"-100{DRAFT_CHANNEL_ID}"),
        rich_message=json.dumps({"html": card['html'], "media": card['media']}),
        reply_markup=json.dumps(card['keyboard']),
        files=card['files'],
    )
    if not r.get('ok'):
        logger.warning('sendRichMessage в черновик: %s %s', st, r.get('description'))
        return None
    return r['result']['message_id']


def _bot_forward_to_channel(draft_id):
    """Бот пересылает карточку из черновика в канал. Возвращает post_id или None.

    Раньше это делал юзербот (Telethon), но с сервера недоступны серверы
    Telegram для юзер-клиентов (149.154.167.51, .91, 149.175.x, 91.108.x — таймаут),
    поэтому пересылка идёт тем же ботом, который и админ канала.
    """
    st, r = _bot_api('forwardMessage', chat_id=CHANNEL,
                     from_chat_id=int(f"-100{DRAFT_CHANNEL_ID}"), message_id=draft_id)
    if not r.get('ok'):
        logger.warning('forwardMessage в %s: %s %s', CHANNEL, st, r.get('description'))
        return None
    return r['result']['message_id']


KEEPER_URLS = ['http://127.0.0.1:9131',   # хранитель: постоянное соединение юзербота
               'http://127.0.0.1:9122']   # tg_stt: то же соединение, резерв


def _keeper(path, payload, timeout=150, base=None):
    """Запрос к живому соединению юзербота (9131 хранитель, 9122 tg_stt).

    Без юзербота кастомные эмодзи в канале превращаются в обычные — поэтому при
    недоступности обоих публикация отказывает, а не уходит молча от бота.
    Ошибку одного адреса не считаем окончательной: пробуем следующий.
    """
    import urllib.request
    body = json.dumps(payload).encode()
    last = None
    for url in ([base] if base else KEEPER_URLS):
        req = urllib.request.Request(url + path, data=body,
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode()[:200]
            except Exception:  # noqa: BLE001
                detail = ''
            last = RuntimeError(f'{url}: {exc.code} {detail}')
            continue
        except Exception as exc:  # noqa: BLE001
            last = exc
            continue
    raise last if last else RuntimeError('юзербот недоступен')


def _keeper_state():
    """Состояние соединения юзербота или None, если ни один адрес не отвечает."""
    import urllib.request
    for url in KEEPER_URLS:
        try:
            with urllib.request.urlopen(url + '/status', timeout=5) as r:
                data = json.loads(r.read().decode())
                if data.get('connected') or data.get('ok'):
                    data.setdefault('connected', bool(data.get('ok')))
                    data['endpoint'] = url
                    return data
        except Exception:  # noqa: BLE001
            continue
    # у tg_stt статус отдаётся в /health — проверим его отдельно
    try:
        with urllib.request.urlopen(KEEPER_URLS[0] + '/health', timeout=5) as r:
            data = json.loads(r.read().decode())
            data['connected'] = bool(data.get('ok'))
            data['endpoint'] = KEEPER_URLS[0]
            return data
    except Exception:  # noqa: BLE001
        return None


def _card_files_b64(card):
    """Файлы карточки в base64 для передачи хранителю."""
    out = []
    for mid, (name, data, mime) in (card.get('files') or {}).items():
        out.append({'name': name, 'b64': base64.b64encode(data).decode(),
                    'mime': mime})
    return out


def _publish_sync(product):
    """Публикация карточки в канал через юзербота (премиум-эмодзи).

    Подпись собирается build_caption, кастомные эмодзи ставятся СУЩНОСТЯМИ
    (MessageEntityCustomEmoji) — html-теги <tg-emoji> понимает только Bot API,
    в MTProto они ломают подпись целиком (посты 1523–1526 вышли без текста).
    Bot API кастомные эмодзи в канале подменяет на обычные, поэтому постим
    юзерботом: у бота нет Premium, и подмена молчаливая.
    """
    state = _keeper_state()
    if not state or not state.get('connected'):
        detail = (state or {}).get('last_error') or 'хранитель не поднят'
        logger.warning('публикация отменена: юзербот не на связи (%s)', detail)
        return {'ok': False,
                'error': 'юзербот не на связи — отказываюсь публиковать без '
                         'кастомных эмодзи',
                'detail': detail}

    # Фото нюансов без текста тоже нюансы: у части карточек defects пустой,
    # а defect_images заполнен (46 карточек с фото, 40 с текстом — 6 терялись).
    has_defect_photos = bool(_json_list(product.get('defect_images') or ''))
    has_nuances = bool((product.get('defects') or '').strip()) or has_defect_photos
    caption = build_caption(product, has_nuances)
    entities = [{'type': 'custom_emoji', 'offset': e.offset, 'length': e.length,
                 'document_id': e.document_id}
                for e in custom_emoji_entities(caption)]
    # «Видео-обзор» — кликабельный текст, а не голый url в скобках.
    for e in video_link_entities(caption, product):
        entities.append({'type': 'text_link', 'offset': e.offset,
                         'length': e.length, 'url': e.url})

    photo_paths, tmp_files = _prepare_photos(resolve_images(product))
    files = []
    try:
        for p in photo_paths:
            with open(p, 'rb') as fh:
                files.append({'name': os.path.basename(p),
                              'b64': base64.b64encode(fh.read()).decode()})
    except Exception as exc:  # noqa: BLE001
        return {'ok': False, 'error': f'фото не прочитались: {exc}'}
    finally:
        for p in tmp_files:
            try:
                os.unlink(p)
            except Exception:  # noqa: BLE001
                pass

    card = build_rich_card(product)
    keyboard = card.get('keyboard') if isinstance(card, dict) else None

    try:
        res = _keeper('/send', {'chat': CHANNEL, 'text': caption,
                                'entities': entities, 'files': files,
                                'reply_markup': keyboard})
    except Exception as exc:  # noqa: BLE001
        logger.warning('публикация через хранителя не удалась: %s', exc)
        return {'ok': False, 'error': f'хранитель не ответил: {exc}'}
    if not res.get('ok'):
        return {'ok': False, 'error': res.get('error') or 'хранитель отказал'}
    post_id = res.get('message_id')

    # Нюансы: фото дефектов уходят комментарием под постом (в привязанной группе
    # обсуждения). Не критично для публикации — пост уже вышел, поэтому ошибку
    # только логируем и возвращаем в ответе.
    defects_result = None
    if has_nuances and post_id:
        # webp в альбоме не уходит (MediaEmptyError) — перегоняем как и фото товара
        defect_paths, defect_tmp = _prepare_photos(resolve_defect_images(product))
        defect_files = []
        try:
            for path in defect_paths:
                try:
                    with open(path, 'rb') as fh:
                        defect_files.append({'name': os.path.basename(path),
                                             'b64': base64.b64encode(fh.read()).decode()})
                except Exception as exc:  # noqa: BLE001
                    logger.warning('фото дефекта не прочиталось (%s): %s', path, exc)
        finally:
            _cleanup(defect_tmp)
        caption_defects = build_defects_caption(product.get('defects'))
        try:
            defects_result = _keeper('/call', {'op': 'defects', 'post_id': post_id,
                                               'caption': caption_defects,
                                               'files': defect_files})
        except Exception as exc:  # noqa: BLE001
            defects_result = {'ok': False, 'error': str(exc)[:200]}
        if not (defects_result or {}).get('ok'):
            logger.warning('нюансы не прикрепились к посту %s: %s', post_id,
                           (defects_result or {}).get('error'))

    # Видеообзор НЕ скачиваем: ссылка на ролик уже стоит кнопкой «🎬 Видеообзор»
    # в клавиатуре карточки (stone/services/rich_card.py). Цель — гнать трафик
    # из Telegram в Instagram, файл в Telegram этому противоречит (20.11.2026).
    video_url = _first_insta_url(product.get('video_url'))
    video_result = ({'ok': True, 'link': video_url, 'attached': False}
                    if video_url else None)

    return {'ok': True, 'post_id': post_id, 'defects': defects_result,
            'video': video_result}


async def _publish_async(product):
    """Оставлено для совместимости: публикация синхронная, через хранителя."""
    return _publish_sync(product)


def publish(product, dry_run=False):
    """Публикует карточку рич-сообщением: бот -> черновик -> юзербот -> @storetoro.

    product — dict с ключами title, size, condition, price, price_string, defects,
    images (JSON-строка списка имён), defect_images (JSON), season, art, avito_id.

    Возвращает {'ok': True, 'post_id': ...} или {'ok': False, 'error': ...}.
    При dry_run — {'dry_run': True, 'html', 'photos', 'keyboard'}.
    """
    if dry_run:
        card = build_rich_card(product)
        if 'error' in card:
            return {'dry_run': True, 'error': card['error']}
        return {'dry_run': True, 'photos': len(card['media']),
                'html': card['html'], 'keyboard': card['keyboard']}

    return asyncio.run(_publish_async(product))


# ===== Метки на посте (БРОНЬ / ПРОДАНО) =====

_LABEL_PREFIXES = ("🔒 БРОНЬ\n", RESERVE_LABEL + "\n", SOLD_LABEL + "\n",
                   "❌ ПРОДАНО\n")


def _utf16_len(s):
    return len(s.encode('utf-16-le')) // 2


def _strip_in_stock(text):
    """Убирает строку-хештег #вналичии (товар продан)."""
    lines = [l for l in text.split('\n') if l.strip() != IN_STOCK_TAG]
    return '\n'.join(lines)


def _ensure_in_stock(text):
    """Возвращает строку-хештег #вналичии (товар снова в продаже)."""
    if IN_STOCK_TAG in text:
        return text
    return text.rstrip('\n') + '\n' + IN_STOCK_TAG


def _label_entities(label):
    """Кастомные эмодзи по краям метки: «❗️»/«📌» — 2 единицы UTF-16."""
    doc_id = LABEL_EMOJI_IDS.get(label, EMOJI_SOLD_ID)
    units = _utf16_len(label)
    return [MessageEntityCustomEmoji(offset=0, length=2, document_id=doc_id),
            MessageEntityCustomEmoji(offset=units - 2, length=2, document_id=doc_id)]


async def _edit_post_label(client, channel, post_id, label, keep_in_stock=False):
    """Ставит/убирает метку в начале подписи поста.

    label='' — снять метку; SOLD_LABEL / RESERVE_LABEL — продано / бронь
    (значок кастомными эмодзи, строка #вналичии из подписи убирается);
    keep_in_stock=True — вернуть строку #вналичии (товар вернули в продажу).
    """
    msg = await client.get_messages(channel, ids=post_id)
    if not msg or not msg.message:
        return False
    text = msg.message
    body, shift = text, 0
    for p in _LABEL_PREFIXES:
        if body.startswith(p):
            body = body[len(p):]
            shift = -_utf16_len(p)
            break
    if label in HIDE_STOCK_LABELS:
        body = _strip_in_stock(body)
    elif not label and keep_in_stock:
        body = _ensure_in_stock(body)
    new_text = (label + '\n' + body) if label else body
    if new_text == text:
        return True  # менять нечего
    if label:
        shift += _utf16_len(label + '\n')
    new_entities = []
    for e in (msg.entities or []):
        ne = copy.deepcopy(e)
        ne.offset += shift
        new_entities.append(ne)
    if label in LABEL_EMOJI_IDS:
        new_entities = _label_entities(label) + new_entities
    await client.edit_message(channel, post_id, new_text, formatting_entities=new_entities)
    return True


def _mtproto_reachable(host='149.154.167.51', port=443, timeout=3.0):
    """Быстрая проверка: доступны ли серверы Telegram для юзер-клиентов.

    С этого хоста они бывают полностью недоступны (таймаут), а каждая неудачная
    попытка Telethon висит ~30 секунд — без этой проверки отметка «продано» в
    админке подвисала бы на полминуты.
    """
    import socket
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def set_post_status(avito_id, label=''):
    """Синхронно ставит/убирает метку на посте товара в канале. Возвращает True/False."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute('SELECT post_id, is_active FROM stone_product WHERE avito_id=?',
                       (avito_id,)).fetchone()
    conn.close()
    if not row or not row['post_id']:
        return False
    post_id = row['post_id']
    keep_tag = bool(row['is_active'])  # товар снова в продаже — хештег возвращаем

    # Метку ставит только юзербот (у бота нет Premium, рич-пост Bot API не правит).
    # Идём через хранителя: своё соединение на каждую отметку поднять нельзя —
    # провайдер режет новые TCP к серверам Telegram для юзер-клиентов.
    state = _keeper_state()
    if not state or not state.get('connected'):
        logger.warning('метка %r на посте %s не поставлена: юзербот не на связи (%s)',
                       label, post_id, (state or {}).get('last_error'))
        return False

    try:
        res = _keeper('/call', {'op': 'edit_label', 'post_id': post_id,
                                'label': label, 'keep_in_stock': keep_tag})
        return bool(res.get('ok'))
    except Exception as exc:  # noqa: BLE001
        logger.warning('метка %r на посте %s не поставлена: %s', label, post_id, exc)
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('target')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    avito_id = parse_avito_id(args.target)
    row = get_product(avito_id)
    if not row:
        raise SystemExit(f'Товар {avito_id} не найден')

    product = {k: row[k] for k in row.keys()}
    result = publish(product, dry_run=args.dry_run)

    if args.dry_run:
        print('=== HTML ===')
        print(result.get('html', ''))
        print('=== PHOTOS ===', result.get('photos'))
        print('=== KEYBOARD ===', json.dumps(result.get('keyboard', {}), ensure_ascii=False))
        print('[dry-run] не отправлено')
        return

    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
