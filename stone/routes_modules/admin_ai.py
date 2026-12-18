import json
import re
import logging
import os
import threading
import time
from flask import jsonify, request
from utils import rate_limit
from stone.middleware import admin_required
from stone.routes import stone_bp
import requests

logger = logging.getLogger(__name__)

# Раньше здесь читался DEEPSEEK_API_KEY — в .env он закомментирован (пустой), и помощник карточек
# всегда получал 401 от api.deepseek.com («не работает»). Теперь идём тем же рабочим путём,
# что Соня: шлюз opencode-go (подписка) через stone.services.ai_manager._ai_request.
OPENCODE_KEY = os.environ.get('OPENCODE_GO_API_KEY', '') or os.environ.get('DEEPSEEK_API_KEY', '')
CACHE_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'article_cache.json')
# Файловый кэш артикулов: читаем и пишем под замком, пишем через временный файл.
_CACHE_LOCK = threading.Lock()


def _quick_search(query):
    """Search with cache"""
    art = re.search(r'\d{6,}', query)
    art = art.group() if art else query[:20]
    
    # Check cache
    cache = {}
    if os.path.exists(CACHE_FILE):
        try:
            with _CACHE_LOCK:
                with open(CACHE_FILE, encoding='utf-8') as _fh:
                    cache = json.loads(_fh.read())
        except Exception:
            pass
    
    if art in cache:
        logger.info(f"Cache hit for {art}")
        return cache[art]
    
    # Live search
    try:
        from ddgs import DDGS
        results = list(DDGS().text(f'stone island {query}', max_results=5))
        text = ' | '.join([r.get('body', '')[:200] for r in results if r.get('body')])[:2000]
        if text:
            cache[art] = text
            try:
                # Атомарная запись: два одновременных запроса рвали JSON пополам.
                with _CACHE_LOCK:
                    with open(CACHE_FILE + '.tmp', 'w', encoding='utf-8') as _fh:
                        _fh.write(json.dumps(cache, ensure_ascii=False, indent=2))
                    os.replace(CACHE_FILE + '.tmp', CACHE_FILE)
            except Exception:
                pass
        return text
    except Exception:
        pass
    return ''


def _decode_art(query):
    """Extract and decode Stone Island article number"""
    import re
    m = re.search(r'(\d{6,})', query)
    if not m:
        return ''
    art = m.group(1)
    # Stone Island article format: SSCCCPPP where SS=season, CCC=color/model, PPP=product
    season_map = {'22':'SPRING/SUMMER','23':'SPRING/SUMMER','42':'AUTUMN/WINTER','43':'AUTUMN/WINTER',
                  '52':'SPRING/SUMMER','53':'SPRING/SUMMER','56':'SPRING/SUMMER','57':'SPRING/SUMMER',
                  '62':'AUTUMN/WINTER','63':'AUTUMN/WINTER','65':'AUTUMN/WINTER','66':'AUTUMN/WINTER',
                  '67':'AUTUMN/WINTER','68':'AUTUMN/WINTER','69':'AUTUMN/WINTER',
                  '72':'SPRING/SUMMER','73':'SPRING/SUMMER','75':'SPRING/SUMMER','76':'SPRING/SUMMER',
                  '77':'AUTUMN/WINTER','78':'AUTUMN/WINTER','81':'AUTUMN/WINTER'}
    season_code = art[:2]
    season = season_map.get(season_code, '')
    year = '20' + art[:2] if art[:2].isdigit() else ''
    return f'\n\nРАСШИФРОВКА АРТИКУЛА:\nАртикул: {art}\nСезон: {season}\nГод: {year}\nВАЖНО: Определи ТИП ВЕЩИ (куртка/худи/свитер/штаны/аксессуар) по артикулу и результатам поиска. Если не уверен — укажи наиболее вероятный тип с оговоркой.\n'


def _price_hints():
    """Медианы наших цен по категориям — чтобы модель не выдумывала рынок.

    Модель без данных давала по куртке 45 000 при медиане 19 000. Считаем по своей базе
    (read-only, с таймаутом): не получилось — просто пропускаем подсказку.
    """
    import sqlite3
    import statistics
    from collections import defaultdict
    db_path = os.environ.get('TOROSTORE_DB_PATH') or '/app/users.db'
    try:
        conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True, timeout=5.0)
        rows = conn.execute('select category, price from stone_product '
                            'where price is not null and price > 0').fetchall()
        conn.close()
    except Exception as e:
        logger.warning('ai-search: медианы цен не посчитались: %s', e)
        return ''
    groups = defaultdict(list)
    for cat, price in rows:
        if cat:
            groups[cat].append(price)
    if not groups:
        return ''
    names = {'jackets': 'куртки', 'hoodies': 'худи', 'sweaters': 'свитера/свитшоты',
             'polos': 'поло/футболки', 'pants': 'штаны', 'accessories': 'аксессуары'}
    items = ['%s — %d ₽' % (names.get(cat, cat), int(statistics.median(v)))
             for cat, v in sorted(groups.items())]
    return '\nОРИЕНТИР ПО НАШИМ ЦЕНАМ (медианы по проданным и выставленным позициям): ' + \
           ', '.join(items) + '.'


ZEN_URL = 'https://opencode.ai/zen/go/v1/chat/completions'
ZEN_VISION_MODEL = 'glm-5.3-flash'
_BROWSER_UA = ('Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0')
MAX_PHOTO_SIDE = 1024
MAX_PHOTO_SIDE_MULTI = 768  # при 2+ фото режем сильнее: шлюз отвечает заметно быстрее


def _parse_card_json(ai_resp):
    """Достаёт JSON карточки из ответа модели. Возвращает (данные|None, сырой текст)."""
    try:
        msg = ai_resp['choices'][0]['message']
        raw = (msg.get('content') or msg.get('reasoning_content') or '').strip()
    except Exception:
        return None, ''
    if not raw:
        return None, ''
    m = re.search(r'\{[\s\S]*\}', raw)
    for candidate in ([m.group()] if m else []) + [raw]:
        try:
            data = json.loads(candidate)
            if isinstance(data, dict) and (data.get('title') or data.get('description')):
                return data, raw
        except Exception:
            pass
    return None, raw


def _photo_part(src, multiple=False):
    """Готовит одну картинку для модели. src — либо путь на сайте ('/stone/media/...',
    '/si-...'), либо base64/data-url из формы.

    Путь тянем по loopback (127.0.0.1:8000) — работает для любых наших роутов картинок и
    не гоняет мегабайты через JSON. Дальше ужимаем до 1024px в JPEG: шлюз режет большие payload.
    """
    import base64
    import io
    from PIL import Image
    src = (src or '').strip()
    if not src:
        raise ValueError('пустая ссылка')
    if src.startswith('/'):
        resp = requests.get('http://127.0.0.1:8000' + src, timeout=20,
                            headers={'Accept': 'image/avif,image/webp,image/jpeg,*/*'})
        if resp.status_code != 200:
            raise ValueError('картинка не отдалась (%s)' % resp.status_code)
        data = resp.content
    else:
        data = base64.b64decode(src.split(',')[-1])
    img = Image.open(io.BytesIO(data))
    if img.mode not in ('RGB', 'L'):
        img = img.convert('RGB')
    side = MAX_PHOTO_SIDE_MULTI if multiple else MAX_PHOTO_SIDE
    img.thumbnail((side, side), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=82, optimize=True)
    logger.info('ai-search: фото %s — %d → %d байт', src[-40:], len(data), len(buf.getvalue()))
    return {'type': 'image_url',
            'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()}}


MAX_PHOTOS = 4


def _ai_vision(system_prompt, user_text, sources, timeout=70):
    """Запрос к vision-модели шлюза: она смотрит фото вещи (до MAX_PHOTOS штук) и заполняет карточку."""
    import uuid
    parts = [{'type': 'text', 'text': user_text}]
    seen = 0
    for one in sources[:MAX_PHOTOS]:
        try:
            parts.append(_photo_part(one, multiple=len(sources) > 1))
            seen += 1
        except Exception as e:
            # одно битое фото не должно ломать разбор остальных
            logger.warning('ai-search: фото пропущено (%s): %s', str(one)[-30:], e)
    if not seen:
        raise ValueError('ни одно фото не прочиталось')
    if not OPENCODE_KEY:
        return None
    try:
        resp = requests.post(
            ZEN_URL,
            headers={'Authorization': f'Bearer {OPENCODE_KEY}',
                     'Content-Type': 'application/json',
                     'User-Agent': _BROWSER_UA,
                     'x-opencode-session': 'torostore-card-' + uuid.uuid4().hex[:16]},
            json={'model': ZEN_VISION_MODEL,
                  'messages': [{'role': 'system', 'content': system_prompt},
                               {'role': 'user', 'content': parts}],
                  'max_tokens': 2000, 'temperature': 0.3},
            timeout=timeout,
        )
        if resp.status_code == 200:
            return resp.json()
        logger.warning('ai-search vision: %s: %s', resp.status_code, resp.text[:200])
    except Exception as e:
        logger.warning('ai-search vision ошибка: %s', e)
    return None


@stone_bp.route('/admin/api/ai-search', methods=['POST'])
@admin_required
@rate_limit(max_per_minute=5)
def admin_api_ai_search():
    data = request.json or {}
    query = data.get('query', '').strip()
    photos = data.get('photos') or []
    if isinstance(photos, str):
        photos = [photos]
    if data.get('photo'):
        photos = [data['photo']] + list(photos)
    photos = [p for p in photos if isinstance(p, str) and p.strip()]
    if not query and not photos:
        return jsonify({'error': 'Опишите товар или приложите фото: куртка синяя nylon metal'}), 400

    system_prompt = (
        "Ты эксперт по Stone Island. Пиши ТОЛЬКО на русском.\n"
        "Админ передаёт описание или артикул товара. Твоя задача — заполнить карточку товара.\n"
        "ПРАВИЛА:\n"
        "1. ТОЧНО определи тип вещи по артикулу. Stone Island НЕ ДЕЛАЕТ худи/свитера из nylon metal.\n"
        "2. Если в данных поиска сказано 'hoodie' или 'sweatshirt' — это худи/свитшот, а НЕ куртка.\n"
        "3. Артикул на 5 — трикотаж (свитер/худи), на 4 или 6 — верх (куртка).\n"
        "4. Не выдумывай материал, если он не указан в данных поиска.\n"
        "5. size — только латиницей (S, M, L, XL, XXL). Смотри ярлыки и бирки на фото: если виден\n"
        "   размер или артикул — возьми их оттуда. Не видно — пустая строка, не угадывай.\n"
        "6. season — формат 'SS 2020' или 'AW 2019'; год только если он известен.\n"
        "7. condition — строго одно из: Новая, Отличное, Хорошее, Удовлетворительное.\n"
        "8. category — строго одно из: jackets, hoodies, sweaters, polos, pants, accessories.\n"
        "9. price_est — только число (рубли, без пробелов и знаков). Считай от нашего ориентира\n"
        "   в конце задания, а не от цен на зарубежных сайтах.\n"
        "10. color — одним словом по-русски (например 'синий').\n"
        "Верни ТОЛЬКО JSON без пояснений:\n"
        '{"title":"","description":"","size":"","season":"","art":"","price_est":0,'
        '"condition":"","color":"","category":""}'
    )

    user_msg = (
        (f"Товар Stone Island. Админ описал его так: {query}\n" if query
         else "Определи по фото, что это за вещь Stone Island.\n")
        + "Заполни карточку: название (title) и описание (description, 3-5 предложений на русском),"
          " а также размер, сезон, артикул, ориентир цены, состояние, цвет и категорию."
    )
    
    user_msg += _price_hints()
    # Последняя строка — про формат: если правило только в system-промпте, модель уходит
    # в рассуждения по-английски и JSON приходится переспрашивать (это удваивало ожидание).
    user_msg += ('\n\nОТВЕЧАЙ РОВНО ОДНИМ JSON-ОБЪЕКТОМ, без рассуждений и без текста вокруг: '
                 '{"title":"","description":"","size":"","season":"","art":"","price_est":0,'
                 '"condition":"","color":"","category":""}')

    # Add article decoding
    art_info = _decode_art(query)
    if art_info:
        user_msg += art_info
    
    # Quick search for additional context
    extra = _quick_search(query)
    if extra:
        user_msg += f"\nДАННЫЕ ИЗ ПОИСКА (используй эту информацию для определения типа вещи и деталей!):\n{extra[:1500]}"

    _t0 = time.time()
    if photos:
        # Фото вещи → смотрит vision-модель. Раньше фронт отправлял картинку, а бэкенд её
        # игнорировал: без текста запрос падал с «Опишите товар», с текстом фото просто терялось.
        try:
            ai_resp = _ai_vision(system_prompt, user_msg, photos)
        except Exception as e:
            # HEIC с телефона Pillow без плагина не читает — лучше понятная ошибка, чем 500.
            logger.warning('ai-search: фото не прочиталось: %s', e)
            return jsonify({'error': 'Не удалось прочитать фото из карточки. Загрузите его заново (JPG/PNG) '
                                     'и попробуйте снова (или опишите товар текстом).'}), 400
    else:
        try:
            from stone.services.ai_manager import _ai_request
            ai_resp = _ai_request(
                [{"role": "system", "content": system_prompt},
                 {"role": "user", "content": user_msg}],
                max_tokens=1200, timeout=90,
            )
        except Exception as e:
            logger.warning('ai-search: ai_manager недоступен: %s', e)
            ai_resp = None
    if not ai_resp:
        spent = time.time() - _t0
        if spent >= 60:
            # Мягкий выход: шлюз загружен — отдаём понятный текст вместо спиннера на 170 с.
            return jsonify({'error': 'Шлюз отвечал слишком долго (%d с) и не успел. '
                                     'Нажмите кнопку ещё раз или впишите название текстом.' % int(spent)}), 504
        return jsonify({'error': 'ИИ недоступен: шлюз не ответил. Попробуйте ещё раз чуть позже'}), 502

    card, raw = _parse_card_json(ai_resp)
    # Повтор при срыве формата — только если в бюджете 60 с осталось время на него.
    _left = 80 - (time.time() - _t0)
    if card is None and photos and _left > 25:
        # Модель иногда уходит в рассуждения по-английски и забывает про формат —
        # один повтор с жёстким требованием JSON это лечит.
        logger.info('ai-search: повтор с требованием JSON')
        nudge = ('\n\nВАЖНО: не рассуждай и не описывай фото текстом. '
                 'Ответь РОВНО одним JSON-объектом по схеме: '
                 '{"title":"","description":"","size":"","season":"","art":"","price_est":0,'
                 '"condition":"","color":"","category":""}')
        try:
            retry = _ai_vision(system_prompt, user_msg + nudge, photos, timeout=min(50, int(_left)))
        except Exception as e:
            logger.warning('ai-search: повтор не удался: %s', e)
            retry = None
        if retry:
            card, raw = _parse_card_json(retry)
    if card is not None:
        return jsonify({'success': True, 'data': card})
    if not raw:
        return jsonify({'error': 'ИИ вернул пустой ответ'}), 502
    return jsonify({'error': 'AI не вернул JSON', 'raw': raw[:500]})
