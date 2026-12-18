"""Сборка рич-карточки товара для Telegram (Rich Messages).

Возвращает готовый payload для sendRichMessage:
    {"html": ..., "media": [...], "files": {...}, "keyboard": {...}}

Фото конвертируются webp -> jpg на лету (Telegram не принимает webp как фото
в рич-сообщениях), поэтому files содержит уже готовые байты для multipart.
"""
import os
import json
import html as _html

from PIL import Image

BASE = '/app'
IMG_DIR = os.path.join(BASE, 'static', 'stone_imgs')
TMP_DIR = '/tmp/torostore_rich'
MAX_MEDIA = 10
STATUS_ANIM_DIR = os.path.join(BASE, 'static', 'stone_status')

EMOJI_FIRE_ID = "5289814380408503364"
EMOJI_MONEY_ID = "5231449120635370684"
EMOJI_CHECK_ID = "5206607081334906820"      # ✔️ кнопка «Купить»
EMOJI_STATUS_SOLD_ID = "5274099962655816924"       # ❗️ ПРОДАНО
EMOJI_STATUS_AVAILABLE_ID = "5382357040008021292"  # 🆕 В НАЛИЧИИ
EMOJI_STATUS_RESERVED_ID = "5397782960512444700"   # 📌 БРОНЬ
EMOJI_BOOKMARK_ID = "5222444124698853913"          # 🔖 Нюансы


def _json_list(raw):
    try:
        v = json.loads(raw or '[]')
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _first_video_url(raw):
    """Ссылка на ролик из поля video_url карточки.

    Поле хранит либо одну ссылку строкой, либо JSON-список; после ручной правки
    в админке встречается несколько ссылок через запятую/перенос строки.
    """
    if not raw:
        return ''
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        text = str(raw).strip()
        items = _json_list(text) if text[:1] in '[{' else []
        if not items:
            items = [p.strip() for p in text.replace(',', '\n').splitlines()]
    for item in items:
        url = str(item or '').strip()
        if url.startswith('http') and ('instagram.com' in url or 'instagr.am' in url):
            return url
    return ''


def _resolve_full(name):
    for prefix in ('/stone/media/', '/stone/static/stone_imgs/', '/si-'):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    full = name.replace('_thumb', '')
    for cand in (full + '.webp', full + '.jpg', full + '.png',
                 name + '.webp', name + '.jpg', name + '.png', full):
        p = os.path.join(IMG_DIR, cand)
        if os.path.exists(p):
            return p
    return None


def _to_jpg_bytes(src):
    """Конвертирует webp/jpg/png в jpg и возвращает байты."""
    os.makedirs(TMP_DIR, exist_ok=True)
    im = Image.open(src).convert('RGB')
    out = os.path.join(TMP_DIR, os.path.basename(src).rsplit('.', 1)[0] + '.jpg')
    im.save(out, 'JPEG', quality=90)
    with open(out, 'rb') as f:
        return f.read()


def _status_anim_path(status):
    """Возвращает путь к MP4-анимации статуса или None."""
    name = {'sold': 'sold', 'reserved': 'reserved'}.get((status or '').strip(), 'available')
    p = os.path.join(STATUS_ANIM_DIR, name + '.mp4')
    return p if os.path.exists(p) else None


_MEASURE_LABELS = {
    'top': ('плечи', 'грудь', 'длина', 'рукав'),
    'bottom': ('пояс', 'длина по боку', 'внутр. шов', 'низ'),
}


def _measures_line(product):
    """Замеры одной строкой: «плечи 44 · грудь 52 · длина 66 · рукав 66 см».

    measure_a..measure_d в базе — это разные места для верха и низа (см. AGENTS.md).
    """
    cat = (product.get('category') or '').lower()
    labels = _MEASURE_LABELS['bottom'] if cat == 'pants' else _MEASURE_LABELS['top']
    vals = [(labels[i], (product.get('measure_' + ch) or '').strip())
            for i, ch in enumerate('abcd')]
    vals = [(n, v) for n, v in vals if v]
    if not vals:
        return ''
    if len(vals) == 4:
        return _html.escape(' · '.join(f'{n} {v}' for n, v in vals) + ' см')
    return _html.escape(', '.join(f'{n}: {v} см' for n, v in vals))


def build(product, refine=None, why=None, book=False):
    """product — dict с ключами title, size, season, art, condition, price_string,
    price, defects, measure_a..measure_d, avito_id, images (JSON), defect_images (JSON).

    why — короткая строка «почему эта вещь»: совпала по размеру/сезону, лучшее состояние
    в подборке. В карточке идёт сразу под характеристиками.

    Возвращает {"html", "media", "files", "keyboard"} или {"error": ...}."""
    title = _html.escape((product.get('title') or '').strip())
    size = _html.escape((product.get('size') or '').strip())
    season = _html.escape((product.get('season') or '').strip())
    art = _html.escape((product.get('art') or '').strip())
    condition = _html.escape((product.get('condition') or '').strip())
    price = (product.get('price_string') or '').strip() or str(product.get('price') or '')
    price = _html.escape(price)
    defects_text = _html.escape((product.get('defects') or '').strip())
    avito_id = product.get('avito_id') or ''
    post_id = product.get('post_id') or ''

    images = _json_list(product.get('images'))
    defect_images = _json_list(product.get('defect_images'))

    main_path = _resolve_full(images[0]) if images else None
    rest_paths = [_resolve_full(x) for x in images[1:]]
    rest_paths = [p for p in rest_paths if p]
    defect_paths = [_resolve_full(x) for x in defect_images]
    defect_paths = [p for p in defect_paths if p]

    if not main_path:
        return {'error': 'Нет фото'}

    media = []
    files = {}

    def add_photo(mid, path):
        data = _to_jpg_bytes(path)
        media.append({"id": mid, "media": {"type": "photo", "media": "attach://f_" + mid}})
        files["f_" + mid] = (mid + '.jpg', data, "image/jpeg")

    def add_animation(mid, path):
        with open(path, 'rb') as f:
            data = f.read()
        media.append({"id": mid, "media": {"type": "animation", "media": "attach://f_" + mid}})
        files["f_" + mid] = (mid + '.mp4', data, "video/mp4")

    # Название
    html = (f"<h2><tg-emoji emoji-id='{EMOJI_FIRE_ID}'>🔥</tg-emoji> {title} "
            f"<tg-emoji emoji-id='{EMOJI_FIRE_ID}'>🔥</tg-emoji></h2>")

    # Все фото карточки — слайдшоу (полноширинное, листается свайпом)
    all_paths = [main_path] + rest_paths
    imgs = ''
    for i, p in enumerate(all_paths[:MAX_MEDIA], 1):
        mid = f"p{i}"
        add_photo(mid, p)
        imgs += f"<img src='tg://photo?id={mid}'/>"
    if imgs:
        html += f"<tg-slideshow>{imgs}</tg-slideshow>"

    # Характеристики — таблица «ключ-значение» (2 колонки), по атрибуту на строку
    rows = []
    if size:
        rows.append(f"<tr><td><b>Размер</b></td><td>{size}</td></tr>")
    if condition:
        rows.append(f"<tr><td><b>Состояние</b></td><td>{condition}</td></tr>")
    if season:
        rows.append(f"<tr><td><b>Сезон</b></td><td>{season}</td></tr>")
    if art:
        rows.append(f"<tr><td><b>Артикул</b></td><td>{art}</td></tr>")
    meas = _measures_line(product)
    if meas:
        rows.append(f"<tr><td><b>Замеры</b></td><td>{meas}</td></tr>")
    if rows:
        html += "<table>" + "".join(rows) + "</table>"

    # «Почему эта» — чтобы клиент не гадал, чем вещь подошла (и почему рядом лежит другая)
    if why:
        html += f"<p><i>{_html.escape(why)}</i></p>"

    # Нюансы — отдельная секция с заголовком
    nuan = ''
    if defects_text:
        nuan += f"<p>{defects_text}</p>"
    if defect_paths:
        dimgs = ''
        for i, p in enumerate(defect_paths[:MAX_MEDIA], 1):
            mid = f"d{i}"
            add_photo(mid, p)
            dimgs += f"<img src='tg://photo?id={mid}'/>"
        nuan += f"<tg-slideshow>{dimgs}</tg-slideshow>"
    if nuan:
        html += "<h3>Нюансы</h3>"
        html += f"<details><summary><tg-emoji emoji-id='{EMOJI_BOOKMARK_ID}'>🔖</tg-emoji> Показать нюансы</summary>{nuan}</details>"

    # Цена — крупно, с 💸 с двух сторон
    html += (f"<h1><tg-emoji emoji-id='{EMOJI_MONEY_ID}'>💸</tg-emoji> {price} "
             f"<tg-emoji emoji-id='{EMOJI_MONEY_ID}'>💸</tg-emoji></h1>")

    # Крупные строки со ссылками на магазин
    html += "<h3>Все актуальные позиции - @torostore_bot</h3>"
    html += "<h3>Либо тут - https://torostore.ru/</h3>"
    if post_id:
        html += f"<h3>Пост в канале - https://t.me/storetoro/{post_id}</h3>"
    html += "<h3>По всем вопросам - @denayme</h3>"

    kb_rows = []
    # Кнопку «Видеообзор» не ставим: ссылка на ролик идёт строкой в самой подписи
    # («Видео-обзор (url)»), как в прежних постах канала — build_caption.
    # Кнопка брони — только в чате Сони (book=True): заявка создаётся, не выходя из
    # диалога, товар известен из карточки. Раньше единственная кнопка «Купить» уводила
    # клиента в @torostore_bot, где Соня уже не работает (07.10.2026: все 4 заявки
    # оттуда пришли без доставки, оплаты и контакта).
    if book and avito_id:
        kb_rows.append([{"text": "🛒 Забронировать",
                         "callback_data": "sn:book|%s" % avito_id}])
    kb_rows.append(
        [{"text": "Купить", "icon_custom_emoji_id": EMOJI_CHECK_ID,
          "url": f"https://t.me/torostore_bot?start=buy_{avito_id}"}])
    # Кнопки-уточнения подборки (callback-и «ещё варианты», «дешевле», «состояние лучше»)
    for row in (refine or []):
        if row:
            kb_rows.append(row)
    keyboard = {"inline_keyboard": kb_rows}

    return {"html": html, "media": media, "files": files, "keyboard": keyboard}
