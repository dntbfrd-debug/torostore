
import os as _tg_os
TG_API = _tg_os.environ.get('TG_API_BASE', 'https://api.telegram.org').rstrip('/')
import logging
import html
import json
import os
import threading
from datetime import datetime, timedelta
from flask import jsonify, request
from stone.models import StoneProduct, StoneChatMessage, PendingAsk, StoneAiSession, StoneAiStat, StonePurchaseRequest
from db import db
from utils import rate_limit
from stone.config import BOT_TOKEN_STONE, ADMIN_CHAT_ID, SELLER_CHAT_IDS, TG_CHANNEL, TG_SELLER, BASE_URL, WEBHOOK_SECRET, DENAYME_CHAT_ID
from stone.routes import stone_bp
from stone.services.ai_manager import (parse_product_query, search_products, ambiguous_category,
                                CATEGORY_NAMES, normalize_category, _cond_num,
                                expand_keyword, client_requirements)
from stone.services.ai_lead import lead_turn, _is_greeting
from stone.services.rich_card import build as build_rich_card
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Таймаут с запасом: сеть сервер -> api.telegram.org бывает нестабильной
# (SSL-handshake до 6+ сек). Повторяем только CONNECT-фазу (handshake),
# НЕ повторяем отправку уже ушедших сообщений (read=0).
TG_TIMEOUT = (10, 25)
# Форма «Задать вопрос» живёт ограниченное время: иначе висящий PendingAsk перехватывает
# ЛЮБОЕ следующее сообщение покупателя (даже через сутки) и отправляет его продавцу
# вместо Сони. Проверено на живом боте: «привет» ушёл Денису как вопрос по товару.
FORM_TTL_MINUTES = 30
_tg_session = requests.Session()
_tg_retry = Retry(total=2, connect=2, read=0, status=0, backoff_factor=0.5,
                  allowed_methods=frozenset(['GET', 'POST']))
_tg_session.mount('https://', HTTPAdapter(max_retries=_tg_retry))
_tg_session.mount('http://', HTTPAdapter(max_retries=_tg_retry))

# --- Защита кнопки «Купить» от спама и офлайн-режим продавца ---
# Покупатель иногда жмёт «Купить» несколько раз подряд (22.10.2026: 4 заявки на одну
# вещь за минуту). В окне BUY_DEDUP_MINUTES повтор по паре (покупатель, вещь) не
# рассылается продавцам и не пишется в журнал — покупателю отвечаем «уже у продавца».
BUY_DEDUP_MINUTES = 30


def _buy_is_repeat(chat_id, avito_id):
    """True, если по этой паре (покупатель, вещь) заявка уже была в окне дедупа."""
    try:
        cutoff = datetime.utcnow() - timedelta(minutes=BUY_DEDUP_MINUTES)
        row = (StonePurchaseRequest.query
               .filter_by(chat_id=str(chat_id), avito_id=str(avito_id))
               .filter(StonePurchaseRequest.created_at >= cutoff)
               .order_by(StonePurchaseRequest.id.desc()).first())
        return row is not None
    except Exception as e:
        logger.warning('buy dedup check: %s', e)
        return False


def _shop_offline():
    """Продавец сейчас в офлайне? Флаг живёт в stone_shop_state (одна строка)."""
    try:
        from stone.models import StoneShopState
        row = StoneShopState.query.first()
        return bool(row and row.seller_offline)
    except Exception as e:
        logger.warning('shop offline read: %s', e)
        return False


def _shop_set_offline(value, by=''):
    """Переключить офлайн-режим продавца. Возвращает новое значение флага."""
    from stone.models import StoneShopState
    row = StoneShopState.query.first()
    if not row:
        row = StoneShopState()
        db.session.add(row)
    row.seller_offline = 1 if value else 0
    row.offline_since = datetime.utcnow() if value else None
    row.offline_by = str(by or '')[:64]
    db.session.commit()
    return bool(row.seller_offline)


def _shop_send_repeat(chat_id, product):
    """Ответ покупателю на повторный клик «Купить» (продавцов не трогаем)."""
    title = html.escape(product.title or '')
    payload = {
        "chat_id": chat_id,
        "text": (f"✅ Заявка на <b>{title}</b> уже у продавца — он напишет вам, как только посмотрит.\n\n"
                 "Если нужна другая вещь, нажмите «Купить» на её карточке 🙌"),
        "parse_mode": "HTML",
    }
    if TG_SELLER:
        payload["reply_markup"] = {"inline_keyboard": [[
            {"text": "📩 Написать продавцу " + TG_SELLER,
             "url": "https://t.me/" + TG_SELLER.lstrip('@')}]]}
    _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
             json=payload, timeout=TG_TIMEOUT)


def _shop_panel(chat_id):
    """Панель продавца: две кнопки Онлайн / Офлайн, текущий режим отмечен галочкой."""
    offline = _shop_offline()
    state = '🔕 Сейчас: ОФЛАЙН — покупателям Соня пишет, что вы напишете позже' if offline \
        else '🟢 Сейчас: ОНЛАЙН — покупатели получают обычное «свяжется продавец»'
    kb = {"inline_keyboard": [[
        {"text": ("✓ " if not offline else "") + "🟢 Онлайн", "callback_data": "shop:on"},
        {"text": ("✓ " if offline else "") + "🔕 Офлайн", "callback_data": "shop:off"},
    ]]}
    _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
             json={"chat_id": chat_id, "text": state, "reply_markup": kb},
             timeout=TG_TIMEOUT)


def _shop_toggle(cb, cb_chat_id, cb_data):
    """Кнопки продавца «🔕 Не работаю» / «✅ Снова на связи».

    Переключать может ТОЛЬКО chat_id из SELLER_CHAT_IDS: иначе любой покупатель
    одним колбэком выключил бы магазин.
    """
    if str(cb_chat_id) not in [str(x) for x in SELLER_CHAT_IDS]:
        if cb:
            _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                     json={"callback_query_id": cb.get('id'),
                           "text": "Переключать режим может только продавец"},
                     timeout=TG_TIMEOUT)
        return
    online = (cb_data == 'shop:on')
    try:
        _shop_set_offline(not online, by=str(cb_chat_id))
    except Exception as e:
        logger.warning('shop toggle: %s', e)
    if cb:
        _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                 json={"callback_query_id": cb.get('id'),
                       "text": "Вы снова на связи" if online else "Офлайн включён"},
                 timeout=TG_TIMEOUT)
    _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
             json={"chat_id": cb_chat_id,
                   "text": ("✅ Вы снова на связи. Покупателям Соня пишет, что вы отвечаете."
                            if online else
                            "🔕 Офлайн включён. Покупателям Соня пишет, что вы не на связи "
                            "и напишете им в ближайшее время. Заявки приходят как обычно."),
                   "reply_markup": {"inline_keyboard": [[{
                       "text": "🔕 Не работаю" if online else "✅ Снова на связи",
                       "callback_data": "shop:off" if online else "shop:on"}]]}},
             timeout=TG_TIMEOUT)


def _tg_post(url, **kwargs):
    """POST к Telegram API. НИКОГДА не бросает исключение.

    Сеть сервер→api.telegram.org флакит (read timeout). Если выброс уйдёт из вебхука —
    Telegram ретраит весь апдейт → дубли заявок/карточек. Поэтому глушим сбой: логируем
    и возвращаем None. Ошибки отправки видны в логе, но вебхук всегда отвечает 200.
    """
    kwargs.setdefault('timeout', TG_TIMEOUT)
    try:
        return _tg_session.post(url, **kwargs)
    except Exception as e:
        logger.warning('_tg_post сбой (сеть Telegram): %s %s', url.split('/bot')[0], e)
        return None

def _tg_get(url, **kwargs):
    kwargs.setdefault('timeout', TG_TIMEOUT)
    try:
        return _tg_session.get(url, **kwargs)
    except Exception as e:
        logger.warning('_tg_get сбой (сеть Telegram): %s', e)
        return None

logger = logging.getLogger(__name__)

# Клиент не должен сидеть в тишине: «печатает…» гаснет через ~5 с, а ход Сони может
# тянуться дольше (сеть сервер→opencode флакит, отправка фото карточек медленная).
# Пороги подобраны по замерам 06.10.2026: штатный ответ модели ~3 с, отправка
# 3 карточек с фото ≈ 10,6 с (+~3,5 с на каждую следующую).
SLOW_AI_AFTER = 8
SLOW_CARDS_AFTER = 12


class _SlowNotice:
    """Предупреждение клиенту, если шаг Сони тянется дольше порога.

    start() запускает таймер, stop() гасит его: штатный быстрый ход до порога не
    дотягивает, и клиент лишнего сообщения не видит. Флаки-сеть: шлём своим
    requests.post, а не через общую сессию бота — в этот момент её занимает
    основной поток (запрос к модели или отправка карточек).
    """

    def __init__(self, chat_id, bconn_id, seconds, text):
        self._done = threading.Event()
        self._chat_id = chat_id
        self._bconn_id = bconn_id
        self._text = text
        self._timer = threading.Timer(seconds, self._fire)
        self._timer.daemon = True

    def start(self):
        self._timer.start()
        return self

    def stop(self):
        # Сначала флаг, потом cancel: если таймер уже сработал и висит в сети —
        # он увидит флаг и не отправит предупреждение после ответа Сони.
        self._done.set()
        self._timer.cancel()

    def _fire(self):
        if self._done.is_set():
            return
        body = {'chat_id': self._chat_id, 'text': self._text}
        if self._bconn_id:
            body['business_connection_id'] = self._bconn_id
        try:
            requests.post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json=body, timeout=(10, 20)
            )
            logger.info('Соня: предупреждение о долгом поиске → chat %s', self._chat_id)
        except Exception as e:
            logger.warning('предупреждение о долгом поиске не ушло: %s', e)

# Темы формы «Задать вопрос»
ASK_CATEGORIES = ['Размер', 'Доставка', 'Оплата', 'Состояние', 'Другое']

# Инфо-кнопки при нажатии «Купить» (Оплата / Доставка / Самовывоз)
INFO_BUTTONS = [
    {"text": "💳 Оплата", "callback_data": "info_pay"},
    {"text": "🚚 Доставка", "callback_data": "info_delivery"},
    {"text": "📍 Самовывоз", "callback_data": "info_pickup"},
]

INFO_TEXTS = {
    "info_pay": (
        "<h2>💳 Оплата</h2>"
        "<p>Оплата производится следующим способом:</p>"
        "<table>"
        "<tr><td><b>Карта</b></td><td>перевод на карту</td></tr>"
        "<tr><td><b>USDT</b></td><td>криптовалюта</td></tr>"
        "<tr><td><b>Наличные</b></td><td>при самовывозе</td></tr>"
        "</table>"
    ),
    "info_delivery": (
        "<h2>🚚 Доставка</h2>"
        "<p>Доставка осуществляется <b>CDEK</b> и <b>Яндекс Доставкой</b>.</p>"
        "<p>Также можем отправить <b>Avito Доставкой</b> для защищённой сделки "
        "(Avito доставка + комиссия сервиса к цене).</p>"
    ),
    "info_pickup": (
        "<h2>📍 Самовывоз</h2>"
        "<p>Вещи находятся в Санкт-Петербурге, станция метро <b>Василеостровская</b> "
        "(10 минут от метро).</p>"
        "<p>Точный адрес напишем по договорённости.</p>"
    ),
}

# Кнопка «написать продавцу» внутри каждого инфо-сообщения (ссылка на @denayme)
INFO_REPLY_TEXT = {
    "info_pay": "Есть вопросы об оплате?",
    "info_delivery": "Есть вопросы о доставке?",
    "info_pickup": "🤝 Договориться о встрече",
}


def _send_measure_photo(chat_id, product):
    """Отправляет покупателю фото с замерами (если заполнены)."""
    from stone.services.measure_image import generate_measurement_image
    try:
        data = generate_measurement_image(product)
    except Exception as e:
        logger.warning('Генерация замеров не удалась: %s', e)
        return
    if not data:
        return
    _tg_post(
        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendPhoto",
        data={"chat_id": chat_id, "caption": "Замеры"},
        files={"photo": ("merki.jpg", data, "image/jpeg")},
        timeout=TG_TIMEOUT,
    )

def _ru_plural(n, one, few, many):
    n = abs(int(n)) % 100
    if 11 <= n <= 14:
        return many
    n = n % 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


def _extract_rich_text(node):
    """Рекурсивно достаёт плоский текст из RichMessage (blocks / RichText)."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return '\n'.join(_extract_rich_text(x) for x in node)
    if not isinstance(node, dict):
        return ''
    t = node.get('type', '')
    if t == 'custom_emoji':
        return node.get('alternative_text', '') or ''
    if t == 'url':
        return node.get('url', '') or node.get('text', '')
    if 'text' in node and isinstance(node['text'], (str, list)):
        txt = node['text']
        return ''.join(_extract_rich_text(x) for x in txt) if isinstance(txt, list) else txt
    out = []
    for key in ('summary', 'blocks', 'cells', 'items', 'caption'):
        if node.get(key):
            out.append(_extract_rich_text(node[key]))
    return ' '.join(x for x in out if x)


PING_STATE = os.environ.get('SONYA_PING_STATE', '/app/sonya_ping.json')


def _ping_mark(chat_id, bconn_id='', n=0):
    """Отметка «показала карточки» — по ней сторож sonya_ping.py решает, напомнить ли о себе.

    Клиент, который ушёл думать, в магазине считается почти-покупкой: через 10 минут тишины
    ему уходит одна мягкая строка. Вебхук сам ничего не ждёт (иначе висел бы запрос).
    """
    try:
        data = {}
        if os.path.exists(PING_STATE):
            with open(PING_STATE, encoding='utf-8') as f:
                data = json.load(f) or {}
        data[str(chat_id)] = {'at': datetime.utcnow().isoformat()[:19],
                              'bconn': bconn_id or '', 'n': int(n or 0), 'nudged': False}
        tmp = PING_STATE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, PING_STATE)
    except Exception as e:
        logger.warning('соня-пинг: отметку не записала: %s', e)


def _send_product_cards(chat_id, bconn_id, prods, refine=None, whys=None):
    """Отправляет карточки товаров как красивые рич-сообщения (rich_card.build + sendRichMessage).

    sendRichMessage поддерживает business_connection_id (секретарка), в отличие от
    inline-кнопки web_app. Слайдшоу, таблица, кастомные эмодзи и url-кнопка «Купить» — как в канале.

    NOTE: multipart-загрузка фото тяжёлая, а сеть сервер→api.telegram.org нестабильна —
    шлём напрямую requests.post с длинным таймаутом и БЕЗ ретрая (ретрай перезаливает тело
    и на флаки-сети заваливает вебхук).
    """
    sent = 0
    for i, p in enumerate(prods):
        # Один битый товар раньше ронял весь цикл и вебхук отвечал 500 — телеграм повторял
        # запрос и карточки уходили дублями. Теперь пропускаем только проблемную.
        try:
            card = build_rich_card(p, refine=refine, book=True,
                                   why=(whys[i] if whys and i < len(whys) else None))
        except Exception as e:
            logger.warning('rich-карточка %s упала: %s', p.get('avito_id'), e)
            continue
        if 'error' in card:
            logger.warning('rich-карточка %s не собралась: %s', p.get('avito_id'), card['error'])
            continue
        try:
            resp = requests.post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendRichMessage",
                data={
                    "business_connection_id": bconn_id,
                    "chat_id": chat_id,
                    "rich_message": json.dumps({"html": card['html'], "media": card['media']}),
                    "reply_markup": json.dumps(card['keyboard']),
                },
                files=card['files'],
                timeout=60
            )
            if resp.status_code == 200:
                sent += 1
            else:
                logger.warning('sendRichMessage карточки %s не удался: %s %s',
                               p.get('avito_id'), resp.status_code, resp.text[:300])
        except Exception as e:
            logger.warning('sendRichMessage карточки %s: исключение %s', p.get('avito_id'), e)
    return sent


_CYR_LAT = {'Х': 'X', 'С': 'S', 'М': 'M', 'Л': 'L', 'х': 'X', 'с': 'S', 'м': 'M', 'л': 'L'}
# Русские числительные/слова размера → цифры/латиница
_SIZE_WORDS = {
    'сорок шестой': '46', 'сорок': '40', 'сорок восьмой': '48', 'сорок восьмой': '48',
    'пятьдесят': '50', 'пятьдесят второй': '52', 'пятьдесят четвёртый': '54',
    'пятьдесят шестой': '56', 'степень': '', 'плюс': '', 'одна': '',
}


def normalize_size(raw):
    """Приводит размер к каноничному виду: кириллица→латиница, слова→цифры.

    «М»→M, «сорок шестой»→46, «XL»→XL и т.п. Съедает пробелы/регистр.
    """
    s = (raw or '').strip()
    if not s:
        return s
    low = s.lower()
    # длинные словосочетания заменяем раньше, чтобы «сорок восьмой» не разбился на «сорок»+
    for word, num in sorted(_SIZE_WORDS.items(), key=lambda kv: -len(kv[0])):
        low = low.replace(word, num)
    # латинизируем одиночные буквенные размеры
    out = []
    for ch in low:
        out.append(_CYR_LAT.get(ch, ch))
    res = ''.join(out).strip()
    # M / L / XL / XXL стандартизация регистра
    return res.upper()


SHOWN_KEEP = 12   # сколько последних карточек держим в памяти чата (и в промпте, и для исключений)


def _remember_shown(chat_id, prods, reset_lead=True, append=True):
    """Запоминает названия карточек, показанных в чате (чтобы соня понимала «вот эти/эта»).

    append=True (по умолчанию) — ДОПОЛНЯЕТ список, а не заменяет: подборка идёт волнами, и без
    накопления «Показать ещё» после второго клика снова показывало вещи из первой волны (проверка
    06.10.2026). Держим последние SHOWN_KEEP штук, чтобы промпт не пух.
    """
    try:
        chat_id = str(chat_id)
        session = StoneAiSession.query.get(chat_id)
        if not session:
            session = StoneAiSession(chat_id=chat_id)
            db.session.add(session)
        fresh = [{'title': p.get('title') or p.get('avito_id') or 'товар',
                  'avito_id': p.get('avito_id') or ''} for p in prods]
        if append:
            old = []
            try:
                old = [x for x in json.loads(session.shown_items or '[]') if isinstance(x, dict)]
            except Exception:
                old = []
            seen = {x.get('avito_id') for x in old}
            fresh = old + [x for x in fresh if x.get('avito_id') not in seen]
            fresh = fresh[-SHOWN_KEEP:]
        session.shown_items = json.dumps(fresh, ensure_ascii=False)
        # Новая подборка = сброс незавершённой заявки (клиент смотрит другое)
        if reset_lead and session.state not in ('order_ready',):
            session.state = 'collecting'
        db.session.commit()
    except Exception as e:
        logger.warning('_remember_shown: %s', e)


CARDS_WAVE = 3     # волна в подборке: одна карточка ≈ 3,5 с отправки, 3 → ~10 с
REFINE_BATCH = 3   # волна на «Показать ещё»


def _season_code(season):
    """Сезон → короткий код для callback_data (лимит Telegram — 64 байта)."""
    t = (season or '').lower()
    if any(k in t for k in ('весн', 'лет', 'spring', 'summer', 'ss', 's/s')):
        return 'ss'
    if any(k in t for k in ('зим', 'осен', 'autumn', 'winter', 'aw')):
        return 'aw'
    return '-'


def _season_from_code(code):
    return {'ss': 'весна-лето', 'aw': 'зима'}.get(code, '')


_ORDER_CODE = {'price_asc': 'a', 'price_desc': 'd', 'condition_desc': 'c'}
_ORDER_BY_CODE = {v: k for k, v in _ORDER_CODE.items()}


def _refine_rows(cat, size, season, cond, offset, keyword=None, order=None, max_price=None):
    """Кнопки-уточнения под карточкой. Параметры подбора едут в самой кнопке — сессию
    читать не нужно, кнопка работает и через час.

    offset — сколько карточек уже показано. order/max_price обязательны: без них «Показать ещё»
    после «Дешевле» искало в общем порядке и без фильтра цены — смещение не совпадало и карточки
    повторялись. Лимит Telegram на callback_data — 64 байта, поэтому ключевое слово берём только
    целиком и не длиннее 12 знаков (обрезанное — уже другой поиск, а кириллица весит 2 байта).
    """
    cond_s = ('%g' % cond) if cond else '-'
    kw = (keyword or '').strip()
    kw = kw if len(kw) <= 12 else ''
    base = '|'.join([cat or '-', size or '-', _season_code(season), cond_s, str(int(offset or 0)),
                     kw or '-', _ORDER_CODE.get(order, 's'),
                     str(int(max_price)) if max_price else '-'])

    def btn(text, act):
        return {'text': text, 'callback_data': 'sn:%s|%s' % (act, base)}

    return [
        [btn('Показать ещё', 'more'), btn('Дешевле', 'cheap')],
        [btn('Состояние лучше', 'cond'), btn('Другой размер', 'size')],
    ]


def _client_lines(session, limit=4):
    """Последние реплики КЛИЕНТА из истории (свои вопросы Сони не считаем)."""
    try:
        hist = str(getattr(session, 'history', '') or '')
        parts = [p.split('Соня:')[0].strip() for p in hist.split('Клиент:')[1:]]
        return [p for p in parts if p][-limit:]
    except Exception:
        return []


def _why_line(product, batch, req):
    """Одна строка «почему эта» — только по фактам, без выдумки.

    Считаем по тому, что реально совпало: размер, сезон, состояние лучше остальных в подборке,
    цена ниже остальных. Длинных простыней не пишем: максимум два довода.
    """
    bits = []
    size = (req.get('size') or '').strip()
    psize = (product.get('size') or '').strip()
    if size and psize and (psize == size or psize.startswith(size + '/') or ('/' + size) in psize):
        bits.append('ваш размер %s' % psize)
    season = (req.get('season') or '').strip().lower()
    ps = (product.get('season') or '').strip().lower()
    if season and ps:
        want_ss = any(k in season for k in ('весн', 'лет', 'spring', 'summer', 'ss', 's/s'))
        want_aw = any(k in season for k in ('зим', 'осен', 'autumn', 'winter', 'aw'))
        is_ss = any(k in ps for k in ('весн', 'лет', 'spring', 'summer', 's/s', 'ss'))
        is_aw = any(k in ps for k in ('зим', 'осен', 'autumn', 'winter', 'aw'))
        # «не лето» ≠ «зима»: на нераспознанном сезоне («демисезон», «межсезонье») молчим,
        # иначе осенне-зимняя вещь получала «подходит под сезон» под любой запрос.
        if (want_ss and is_ss) or (want_aw and is_aw):
            bits.append('подходит под сезон')
    cond = _cond_num(product.get('condition'))
    conds = [c for c in (_cond_num(p.get('condition')) for p in (batch or [])) if c]
    if cond and conds and cond == max(conds):
        # Двум карточкам с одинаковыми 9.5/10 «лучшее состояние» писать нельзя — клиент видит
        # две «лучшие» рядом. При равенстве — честное «одно из лучших».
        if conds.count(cond) == 1:
            bits.append('лучшее состояние в подборке (%s)'
                        % (product.get('condition') or '').strip())
        else:
            bits.append('одно из лучших состояний в подборке (%s)'
                        % (product.get('condition') or '').strip())
    prices = [p.get('price') for p in (batch or []) if p.get('price')]
    # «дешевле остальных» — только если она и правда одна такая дешевая (при равных ценах
    # писать это двум карточкам сразу — враньё, клиент сравнивает и видит одинаковые цены)
    if (len(prices) > 1 and product.get('price') == min(prices)
            and prices.count(product['price']) == 1):
        bits.append('дешевле остальных')
    if len(batch or []) == 1:
        bits.append('по этим условиям сейчас одна такая')
    if not bits:
        return ''
    return 'Почему эта: ' + ', '.join(bits[:2]) + '.'


def _promises_cards(reply):
    """Пообещала подборку? Тогда карточки обязаны уйти, иначе клиент остаётся ни с чем.

    Список расширен по живым фразам (06–07.10.2026): «вот что есть в каталоге», «держите
    подборку», «вот варианты», «посмотрите, что приглянется» — старый детектор пропускал
    часть, и клиент 222695123 дважды остался без карточек.
    """
    t = (reply or '').lower()
    return any(w in t for w in ('вот подборк', 'держите подборк', 'подборк', 'вот что есть',
                                'вот вариант', 'варианты', 'вот зип', 'вот худи', 'вот куртк',
                                'вот свитер', 'вот эти', 'гляньте', 'посмотрите', 'смотрите',
                                'держите вариант', 'держите'))


# Категории, где сезон важен (правило владельца: без сезона не показываем). Поло, футболки
# и шорты сезон не спрашивают — иначе Соня задаёт лишний вопрос на ровном месте.
_SEASONAL_CATS = ('jackets', 'hoodies', 'sweaters')
_SEASON_ANY = ('не важн', 'любой', 'любая', 'любое', 'без разницы', 'всё равно',
               'все равно', 'не принципиально', 'по барабану')


def _season_known(session, user_text):
    """Назван ли сезон в переписке клиента (или он сказал «любой»)."""
    try:
        lines = _client_lines(session, 6) if session else []
    except Exception:
        lines = []
    txt = (' '.join(lines + [user_text or ''])).lower()
    if any(w in txt for w in _SEASON_ANY):
        return True
    try:
        return bool(client_requirements(txt).get('season'))
    except Exception:
        return False


def _should_show_cards(reply, user_text, session):
    """Обязан ли показ случиться, даже если модель не дала show_cards («обещала — прислала»).

    Условия жёсткие, чтобы не слать карточки наугад: у клиента в переписке есть И категория,
    И размер, а модель не задаёт вопрос (вопрос в ответе = Соня собирает данные, показ не форсируем).
    """
    if '?' in (reply or ''):
        return False
    # Требования берём из ТЕКУЩЕГО сообщения, а не из истории: иначе на «а сколько стоит?»
    # гейт срабатывал по давним «худи M» и досылал лишние карточки с оговоркой «пусто».
    try:
        sz_now, cat_now = parse_product_query(user_text or '')
    except Exception as e:
        logger.warning('гарантия показа: разбор сообщения упал: %s', e)
        return False
    if not (cat_now and sz_now):
        return False
    # Категория сезонная, а сезон в диалоге не назван → сначала вопрос про сезон.
    if cat_now in _SEASONAL_CATS and not _season_known(session, user_text):
        return False
    return True


def _sonya_rescue(chat_id, bconn_id, user_text):
    """«Не тупик»: карточек не ушло, а модель пообещала подборку — собираем ближайшее.

    Живой случай (chat 222695123): клиент дважды получил «вот что есть в каталоге / держите
    подборку» и ни одной карточки. Тянем категорию/размер из последних реплик КЛИЕНТА
    (parse_product_query), показываем что есть; если пусто — честно предлагаем шаг:
    другой размер/сезон, заявка, канал. Возвращает True, если карточки ушли.
    """
    def _send(text):
        d = {'chat_id': chat_id, 'text': text}
        if bconn_id:
            d['business_connection_id'] = bconn_id
        _tg_post(
            f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
            json=d,
            timeout=TG_TIMEOUT)

    session = StoneAiSession.query.get(str(chat_id))
    quest = ' '.join(_client_lines(session, 4) + [user_text or ''])
    # Требования из переписки: «не тупик» не должен терять то, что клиент уже назвал
    # («лёгкую», «на молнии», размер) — синонимы разворачиваем здесь же.
    reqs = client_requirements(quest)
    rsize, rcat = reqs['size'], reqs['category']
    rkw_inc, rkw_exc = expand_keyword(quest)
    # Последнее слово клиента важнее истории: «худи XL» … затем «ветровка L» — размер берём
    # из текущего сообщения, иначе показываем L с оговоркой «в размере XL пусто».
    try:
        _sz_now, _cat_now = parse_product_query(user_text or '')
        rsize, rcat = (_sz_now or rsize), (_cat_now or rcat)
        _kw_now, _kwe_now = expand_keyword(user_text or '')
        rkw_inc, rkw_exc = (_kw_now or rkw_inc), (_kwe_now or rkw_exc)
    except Exception as e:
        logger.warning('спасательный показ: разбор текущего сообщения упал: %s', e)
    shown_ids = []
    try:
        shown_ids = [it.get('avito_id') for it in
                     json.loads((getattr(session, 'shown_items', '') or '[]'))
                     if it.get('avito_id')]
    except Exception:
        shown_ids = []
    try:
        _bmax = int(str(getattr(session, 'budget', '') or '').strip() or 0) or None
    except Exception:
        _bmax = None
    def _search(**over):
        kw = {'size': rsize or None, 'category': rcat or None, 'season': reqs['season'] or None,
              'keyword': rkw_inc or None, 'not_keywords': rkw_exc or None, 'max_price': _bmax,
              'limit': CARDS_WAVE, 'exclude': shown_ids}
        kw.update(over)
        return search_products(**kw)

    if not (rsize or rcat or rkw_inc or rkw_exc):
        # искать нечего (клиент ещё ничего не назвал) — молчим, диалог ведёт Соня
        logger.info('спасательный показ: требований нет, не пишу клиенту (%s)', chat_id)
        return False
    res, note = _search(), 'Уточнила по складу — вот что есть под ваши слова:'
    # Ослабляем фильтры только пока остаётся хоть один настоящий (размер или категория):
    # иначе пустой поиск вернёт весь каталог — так в чат уезжали «Поло XXL, Свитшот M, Худи L».
    if not res and (reqs.get('season') or rkw_inc) and (rsize or rcat):
        # Клиент не должен остаться без вариантов из-за сезона или слова-синонима:
        # ослабляем их и говорим честно, чем именно расширили.
        res = _search(season=None, keyword=None)
        # Если клиент сам отказался от сезона («любой») — не говорим про «сезон пусто».
        _any_season = any(w in (quest or '').lower() for w in _SEASON_ANY)
        note = ('Вот что есть под ваши слова:' if _any_season
                else 'Под ваши слова и сезон сейчас пусто — вот что есть рядом:')
    if not res and rsize and rcat:
        res = _search(season=None, keyword=None, size=None)
        note = ('В размере %s под ваши слова пусто — вот что есть в каталоге:' % rsize)
    if not res:
        logger.info('спасательный показ: под условия пусто (%s) — предлагаю шаг', chat_id)
        _send('Под эти условия сейчас пусто. Подберу другой размер или сезон — либо оставлю '
              'заявку и сообщу, как появится. Скажите, что важнее.')
        return False
    logger.info('спасательный показ: нашла %d (%s), чат %s', len(res), note[:40], chat_id)
    _send(note)
    _send_product_cards(chat_id, bconn_id, res,
                        refine=_refine_rows(rcat or '', rsize or '', '', None, len(res)),
                        whys=[_why_line(p, res, {'size': rsize or ''}) for p in res])
    _remember_shown(chat_id, res)
    _ping_mark(chat_id, bconn_id, len(res))
    try:
        StoneAiStat.bump('cards_shown', len(res))
    except Exception:
        pass
    return True


def _looks_like_contact(text):
    """Похоже на контакт для связи? Возвращает нормализованный контакт или пусто.

    Нужно после брони: заявка уже у продавца, и контакт клиента — единственное, что осталось.
    Без regex — по токенам, чтобы не зависеть от импорта в модуле.
    """
    t = (text or '').strip()
    if not t or len(t) > 90:
        return ''
    low = t.lower()
    if any(w in low for w in ('whatsapp', 'ватсап', 'вотсап', 'wa.me', 'vk.com',
                              'вконтакте', 'вк ', 't.me')):
        return t
    for tok in t.split():
        if tok.startswith('@') and len(tok) > 3 and not tok.startswith('@storetoro'):
            return tok
    if sum(ch.isdigit() for ch in t) >= 9:
        return t
    return ''


def _sonya_book(chat_id, avito_id, cb_id, bconn_id=None, buyer_tag='Клиент'):
    """Кнопка «Забронировать» под карточкой: заявка создаётся внутри чата Сони.

    Обязательных полей два: вещь (из карточки) и клиент (чат). Доставку и оплату подтверждает
    продавец, поэтому у клиента спрашиваем только контакт — и уже ПОСЛЕ того, как заявка ушла.
    """
    def _send(text, kb=None):
        d = {'chat_id': chat_id, 'text': text, 'parse_mode': 'HTML',
             'disable_web_page_preview': True}
        if bconn_id:
            d['business_connection_id'] = bconn_id
        if kb:
            d['reply_markup'] = {'inline_keyboard': kb}
        _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage", json=d,
                 timeout=TG_TIMEOUT)

    # Кнопка перестаёт «крутиться» сразу — до сетевых вызовов к продавцу
    try:
        _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                 json={'callback_query_id': cb_id, 'text': 'Бронирую'}, timeout=TG_TIMEOUT)
    except Exception:
        pass

    try:
        product = StoneProduct.query.filter_by(avito_id=avito_id).first()
    except Exception as e:
        logger.warning('бронь: не нашла товар %s: %s', avito_id, e)
        product = None
    if not product:
        _send('Не нашла эту карточку в каталоге — напишите, какую вещь бронируем?')
        return

    title = product.title or ''
    price = (product.price_string or '').strip() or (str(product.price) if product.price else '')

    session = StoneAiSession.query.get(str(chat_id))
    if not session:
        session = StoneAiSession(chat_id=str(chat_id))
        db.session.add(session)
    already = bool(session.order_sent) and (session.item_avito_id or '') == avito_id
    if already:
        _send('По этой вещи заявка уже у продавца — он свяжется с вами. '
              'Если нужна другая, просто напишите 🙌')
        return

    session.item = title
    session.item_avito_id = avito_id
    session.state = 'order_ready'
    session.order_sent = True
    db.session.commit()

    a_link = f"{BASE_URL}/stone/#{avito_id}" if avito_id else ''
    seller_text = (
        "🛍 <b>Соня: новая заявка</b> (кнопка «Забронировать»)\n"
        f"👤 Клиент: {html.escape(buyer_tag)}\n"
        f"🧥 Товар: {html.escape(title)}"
        + (f"\n🔗 Карточка: <a href='{a_link}'>#{html.escape(avito_id)}</a>" if a_link else "")
        + "\n📦 Доставка: уточнит продавец\n💳 Оплата: уточнит продавец\n"
        f"📬 Чат клиента: <code>{html.escape(str(chat_id))}</code>"
    )
    for cid in SELLER_CHAT_IDS:
        _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                 json={'chat_id': cid, 'text': seller_text, 'parse_mode': 'HTML'},
                 timeout=TG_TIMEOUT)
    try:
        StoneAiStat.bump('orders')
    except Exception:
        pass
    StonePurchaseRequest.log(source='sonya', chat_id=str(chat_id), buyer=buyer_tag,
                             avito_id=avito_id, item=title, delivery='', payment='',
                             contact=session.contact or '',
                             note='кнопка «Забронировать» в чате Сони')
    if ADMIN_CHAT_ID not in [str(c) for c in SELLER_CHAT_IDS]:
        _tg_post(f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                 json={'chat_id': ADMIN_CHAT_ID,
                       'text': '🧾 Копия заявки отправлена продавцам.\n' + seller_text,
                       'parse_mode': 'HTML'}, timeout=TG_TIMEOUT)

    _send('Забронировала: <b>%s</b>%s — продавец подтвердит наличие и напишет вам.\n\n'
          'Как удобнее связаться — @телеграм, VK или WhatsApp? Доставку и оплату уточнит сам 🙌'
          % (html.escape(title), (' — ' + html.escape(str(price))) if price else ''),
          kb=([[{'text': '📩 Написать продавцу ' + TG_SELLER,
                 'url': 'https://t.me/' + TG_SELLER.lstrip('@')}]] if TG_SELLER else None))


def _sonya_refine(chat_id, data, cb_id, bconn_id=None):
    """Кнопки под подборкой: ещё варианты / дешевле / состояние лучше / другой размер.

    Зачем: клиент не должен печатать запрос заново. «Дешевле» и «состояние лучше» считаются
    от того, что уже показано в этом чате (session.shown_items), чтобы кнопка не повторяла.
    """
    try:
        head, _, rest = data.partition('|')
        act = head.split(':', 1)[1]
        f = (rest.split('|') + ['-'] * 8)[:8]
        cat = '' if f[0] == '-' else f[0]
        size = normalize_size('' if f[1] == '-' else f[1]) or ''
        season = _season_from_code(f[2])
        min_cond = None if f[3] == '-' else float(f[3])
        offset = int(f[4] or 0)
        kw = '' if f[5] == '-' else f[5]
        order = _ORDER_BY_CODE.get(f[6])
        price_cap = None if f[7] == '-' else int(f[7])
    except Exception as e:
        logger.warning('refine: не разобрала callback %r: %s', data, e)
        return

    def _ack(text=''):
        _tg_post(
            f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
            json={'callback_query_id': cb_id, 'text': text[:190]},
            timeout=TG_TIMEOUT)

    def _say(text):
        d = {'chat_id': chat_id, 'text': text}
        if bconn_id:
            d['business_connection_id'] = bconn_id
        _tg_post(
            f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
            json=d,
            timeout=TG_TIMEOUT)
        _ack(text)

    if act == 'size':
        _say('Какой размер нужен? Напишите — подберу заново, категорию и сезон уже помню.')
        return

    session = StoneAiSession.query.get(str(chat_id))
    ids = []
    try:
        ids = [it.get('avito_id') for it in
               json.loads((getattr(session, 'shown_items', '') or '[]')) if it.get('avito_id')]
    except Exception:
        ids = []

    # порядок и верхняя цена — из кнопки (для «Показать ещё» это продолжение того же списка)
    max_price = price_cap
    if ids:
        rows = StoneProduct.query.filter(StoneProduct.avito_id.in_(ids)).all()
        if act == 'cheap':
            prices = [p.price for p in rows if p.price]
            if prices:
                max_price = int(min(prices)) - 1
            order = 'price_asc'
            offset = 0
        elif act == 'cond':
            conds = [n for n in (_cond_num(p.condition) for p in rows) if n]
            if conds:
                min_cond = max(conds) + 0.1
            order = 'condition_desc'
            offset = 0

    def _find(min_condition=None):
        return search_products(category=cat or None, size=size or None, season=season or None,
                               keyword=kw or None, min_condition=min_condition,
                               max_price=max_price, order=order, limit=REFINE_BATCH,
                               offset=offset, exclude=ids)

    prods = _find(min_cond)
    if not prods and act == 'cond' and min_cond:
        # Первая волна и так идёт от лучшего состояния, поэтому «состояние лучше» часто просит
        # 9.6/10, а выше 9.5 в базе нет. Показываем оставшиеся в таком же состоянии, а не пустоту.
        min_cond = round(min_cond - 0.1, 2)
        prods = _find(min_cond)
        if prods:
            _say('Выше %g/10 в базе сейчас нет — вот ещё в таком же состоянии:' % min_cond)
        else:
            _say('В таком же состоянии больше ничего не осталось — остальное я уже показывала. '
                 'Могу подобрать подешевле или в другом размере.')
            return
    if not prods:
        if act == 'cond':
            _say('Выше этого состояния в базе сейчас ничего нет — от %g/10 пусто. Могу показать '
                 'подешевле или в другом размере.' % (min_cond or 0))
        elif act == 'cheap':
            _say('Дешевле этого сейчас ничего нет. Могу показать ещё варианты или другой размер.')
        else:
            _say('Больше по этому запросу сейчас ничего нет. Подберу в другом размере или сезоне — '
                 'или оформлю заявку и сообщу, когда появится.')
        return

    _send_product_cards(chat_id, bconn_id, prods,
                        refine=_refine_rows(cat, size, season, min_cond, offset + len(prods), kw,
                                            order, max_price),
                        whys=[_why_line(p, prods, {'size': size, 'season': season}) for p in prods])
    _remember_shown(chat_id, prods, reset_lead=False)
    _ping_mark(chat_id, bconn_id, len(prods))
    try:
        StoneAiStat.bump('cards_shown', len(prods))
    except Exception:
        pass
    _ack('Ещё %d вариантов' % len(prods))


# Set global default menu button (visible to all users, left of input)
try:
    requests.post(
        f"{TG_API}/bot{BOT_TOKEN_STONE}/setChatMenuButton",
        json={"menu_button": {"type": "web_app", "text": "STORE", "web_app": {"url": f"{BASE_URL}/stone/webapp"}}},
        timeout=3
    )
except Exception:
    pass


def _sonya_flow(chat_id, user_text, buyer_tag, rich_text='', bconn_id=None, notify_admin=True):
    """Один ход Сони: ответ клиенту → карточки по сигналу show_cards → заявка продавцу.

    Используется и в бизнес-чате (secretary mode, обязательно bconn_id), и в личке
    бота — отличается только наличием business_connection_id и тем, слать ли
    владельцу служебные уведомления о ходе диалога.

    Возвращает turn (dict), чтобы вызывающий код мог что-то дорешать.
    """
    def _payload(extra):
        d = dict(extra)
        if bconn_id:
            d['business_connection_id'] = bconn_id
        return d

    # «печатает…», чтобы клиент видел: Соня работает, а не зависла
    _tg_post(
        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendChatAction",
        json=_payload({"chat_id": chat_id, "action": "typing"}),
        timeout=TG_TIMEOUT
    )

    # Клиент ответил контактом после брони — сохраняем и досылаем продавцу.
    # Заявка уже ушла (order_sent=True), поэтому без этого крючка контакт терялся.
    try:
        _s0 = StoneAiSession.query.get(str(chat_id))
        if _s0 and _s0.order_sent and not (_s0.contact or '').strip():
            _contact = _looks_like_contact(user_text)
            if _contact:
                _s0.contact = _contact
                db.session.commit()
                _row = (StonePurchaseRequest.query
                        .filter_by(chat_id=str(chat_id))
                        .order_by(StonePurchaseRequest.id.desc()).first())
                if _row:
                    _row.contact = _contact
                    db.session.commit()
                for _cid in SELLER_CHAT_IDS:
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={'chat_id': _cid, 'parse_mode': 'HTML',
                              'text': '📬 Контакт клиента для связи: <b>%s</b>'
                                      % html.escape(_contact)},
                        timeout=TG_TIMEOUT)
    except Exception as e:
        logger.warning('контакт после брони: %s', e)

    card_ctx = rich_text if rich_text else ''
    slow_ai = _SlowNotice(
        chat_id, bconn_id, SLOW_AI_AFTER,
        'Секунду, уточняю по каталогу — это займёт чуть дольше обычного. Никуда не уходите, я здесь 🙌'
    ).start()
    # Вебхук обязан всегда отвечать 200: неотловленное исключение = 500, Telegram
    # повторяет апдейт, и ответ/заявка уходит клиенту дважды.
    try:
        turn = lead_turn(
            chat_id=chat_id,
            user_text=user_text or '',
            user_name=buyer_tag,
            rich_text=card_ctx,
        )
    except Exception as e:
        logger.error(f"lead_turn упал на вебхуке (chat {chat_id}): {e}", exc_info=True)
        turn = {}
    finally:
        slow_ai.stop()
    ai_reply = turn.get('reply') or 'Секунду, уточню наличие и вернусь с ответом 🙌'
    # «Кофта/кофточка» без уточнения — не угадываем категорию, а спрашиваем клиента
    # (правило владельца 07.10.2026). Ставим до ветки показа, чтобы вопрос уходил и когда
    # модель сама не собралась показывать карточки. Если модель уже спросила про худи/свитер —
    # не дублируем, её ответ и так уйдёт клиенту.
    _amb_asked = False
    try:
        _amb, _amb_cats = ambiguous_category(user_text or '')
    except Exception as e:
        logger.warning('Соня: разбор двусмысленного слова упал: %s', e)
        _amb, _amb_cats = None, ()
    if _amb:
        _low = (ai_reply or '').lower()
        # Считаем, что модель уже спросила, только если в её вопросе есть само слово «кофт»:
        # обычное приветствие тоже перечисляет худи и свитера и ломало эту проверку.
        if not ('?' in _low and 'кофт' in _low and ('худи' in _low or 'свитер' in _low)):
            logger.info('Соня: «%s» неоднозначно (%s) — спрашиваю, что имел в виду',
                        (user_text or '')[:40], '/'.join(_amb_cats))
            ai_reply = ('Уточню, чтобы не ошибиться: кофта — это худи с капюшоном или свитер? '
                        'Скажите, что именно нужно, и сразу пришлю подборку 🙌')
            turn['show_cards'] = None
            _amb_asked = True

    # Сезон для верхней одежды: если клиент назвал категорию и размер, а сезон не назвал и
    # модель сама не спросила — спрашиваем мы (правило владельца «без сезона не показывать»).
    if not _amb_asked:
        try:
            _sz_s, _cat_s = parse_product_query(user_text or '')
            _sess_s = StoneAiSession.query.get(str(chat_id))
        except Exception as e:
            logger.warning('Соня: проверка сезона упала: %s', e)
            _sz_s = _cat_s = ''
        # Дублируем вопрос только если модель спросила про сезон сама: на общий вопрос
        # («что именно ищете?») сезон всё равно нужно уточнить.
        _low_s = (ai_reply or '').lower()
        _asked_season = ('?' in _low_s and any(w in _low_s for w in
                         ('сезон', 'зим', 'лет', 'весн', 'утеплит')))
        if (_sz_s and _cat_s in _SEASONAL_CATS
                and not _season_known(_sess_s, user_text)
                and not _asked_season):
            logger.info('Соня: категория %s и размер %s есть, сезон не назван — спрашиваю',
                        _cat_s, _sz_s)
            ai_reply = ('Отлично! Осталось уточнить сезон: вам зимний вариант (тёплый, '
                        'с утеплителем) или полегче — на весну/лето?')
            turn['show_cards'] = None
            _amb_asked = True

    # Клиент сам отказался от сезона («любой», «не важно»), а модель всё равно переспрашивает:
    # гасим вопрос — карточки покажет гарантия показа.
    if not _amb_asked and any(w in (user_text or '').lower() for w in _SEASON_ANY):
        _low_r = (ai_reply or '').lower()
        if '?' in _low_r and any(w in _low_r for w in ('сезон', 'зим', 'лет', 'весн', 'утеплит')):
            logger.info('Соня: клиент отказался от сезона, модель переспрашивает — убираю вопрос')
            ai_reply = ('Поняла, сезон не важен — вот что есть под ваши слова. '
                        'Скажете, если нужно сузить по цвету или состоянию 🙌')
            turn['show_cards'] = turn.get('show_cards') or {'category': '', 'size': '', 'keyword': ''}

    # Стейт «печатает…» держится ~5с, а Соня думает дольше — обновим сигнал
    _tg_post(
        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendChatAction",
        json=_payload({"chat_id": chat_id, "action": "typing"}),
        timeout=TG_TIMEOUT
    )
    _tg_post(
        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
        json=_payload({"chat_id": chat_id, "text": ai_reply}),
        timeout=TG_TIMEOUT
    )

    # Соня решила показать карточки → ищем по фильтру (категория/размер/ключевое слово)
    sprods = []
    _rescued = False
    sc = turn.get('show_cards')
    # Чистое приветствие не должно показывать карточки новой подборки (Соня могла
    # «прицепить» старую тему) — гасим сигнал, отвечает только текстом.
    if sc and isinstance(sc, dict) and _is_greeting(user_text or ''):
        sc = None
    if sc and isinstance(sc, dict) and (sc.get('category') or sc.get('size') or sc.get('keyword')):
        # Категория из ответа модели → ключ БД: «худи»→hoodies, «Куртки»→jackets и т.п.
        # Раньше карта знала только полные названия («худи и зипы»), и простое «худи»
        # уходило в SQL кириллицей → 0 позиций.
        skeyword = (sc.get('keyword') or '').strip()
        # Синонимы: «на молнии» в базе зовётся Zip/«Зип», «без молнии» — обычное худи без zip.
        # Раньше LIKE шёл ровно по слову клиента и не находил ничего.
        skw_inc, skw_exc = expand_keyword(skeyword)
        scat = normalize_category(sc.get('category') or '')
        if not scat:
            scat = (sc.get('category') or '').strip()
            if scat:
                logger.warning('Соня: категория %r не распознана — ищем без фильтра категории', scat)
            scat = ''
        ssize = normalize_size(sc.get('size') or '')
        sseason = (sc.get('season') or '').strip()
        # Порог состояния: клиент просит «10/10» → 9.5 (выше в базе не бывает). Без этого
        # Соня обещала «ищем только 10/10», а в подборке приезжала вещь 6/10.
        scond_val = None
        try:
            _scond_raw = str(sc.get('condition') or '').strip()
            scond_val = float(_scond_raw) if _scond_raw else None
        except Exception:
            scond_val = None
        # Подстраховка на разбор строки клиента («ZipHoodie XL 20000»): если модель поле не
        # заполнила, берём то, что мы прочитали сами. Бюджет — настоящий фильтр по цене.
        try:
            _sess = StoneAiSession.query.get(str(chat_id))
            _reqs = client_requirements(' '.join(_client_lines(_sess, 4) + [user_text or '']),
                                        budget=getattr(_sess, 'budget', '') or '') if _sess else {}
        except Exception as e:
            logger.warning('Соня: разбор строки клиента упал: %s', e)
            _reqs = {}
        if not ssize and _reqs.get('size'):
            ssize = _reqs['size']
        if not scat and _reqs.get('category'):
            scat = _reqs['category']
        if not sseason and _reqs.get('season'):
            sseason = _reqs['season']
        # Модель иногда придумывает размер: на «а сколько стоит?» выдала «подборка в размере S»,
        # хотя клиент называл M. Размер клиента важнее: свой выдуманный убираем совсем.
        try:
            _sz_now, _ = parse_product_query(user_text or '')
        except Exception:
            _sz_now = ''
        _cli_size = _sz_now or (_reqs.get('size') or '')
        if ssize and not _cli_size:
            logger.info('показ: размер %s модель назвала, клиент — нет → убираю размер', ssize)
            ssize = ''
        elif ssize and str(ssize).upper() != str(_cli_size).upper():
            logger.info('показ: размер от модели %s ≠ клиента %s → беру клиента', ssize, _cli_size)
            ssize = _cli_size
        smaxprice = None
        try:
            smaxprice = int(str((getattr(_sess, 'budget', '') or '')).strip() or 0) or None
        except Exception:
            smaxprice = None
        # Клиент не должен сидеть в тишине, пока идёт поиск по базе: предупреждаем сразу,
        # что смотрим наличие (поиск + подбор карточек занимает заметное время).
        _tg_post(
            f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
            json=_payload({"chat_id": chat_id, "text": "Секунду, смотрю, что есть в базе…"}),
            timeout=TG_TIMEOUT
        )
        sprods = search_products(size=ssize or None, category=scat or None,
                                 keyword=skw_inc or None, not_keywords=skw_exc or None,
                                 season=sseason or None, min_condition=scond_val,
                                 max_price=smaxprice, limit=CARDS_WAVE)
        used = {'category': scat, 'size': ssize, 'season': sseason,
                'keyword': skeyword, 'min_condition': scond_val}
        widened_note = ''
        # Лестница расширения: узкий фильтр регулярно даёт 0 — например «ветровка S
        # весна-лето»: таких позиций в базе нет, а Соня уже пообещала подборку. Ослабляем
        # по одному условию и честно пишем, что именно ослабили.
        # КАТЕГОРИЮ не выбрасываем, пока она известна: иначе на «худи M» клиент получал
        # свитера и куртки (разбор теста 06.10.2026), а подпись обещала «эту категорию».
        if not sprods:
            base = {'size': ssize, 'category': scat, 'season': sseason,
                    'min_condition': scond_val, 'keyword': skw_inc or None,
                    'not_keywords': skw_exc or None, 'max_price': smaxprice}
            ladder = []
            if skeyword:
                # Первая ступень снимает ключевое слово (его уже проверили выше) — иначе
                # ступень повторяла тот же пустой поиск
                ladder.append((
                    {**base, 'keyword': None},
                    'Точного совпадения по «%s» не нашлось, но вот подборка по категории и размеру.' % skeyword))
            if smaxprice:
                ladder.append((
                    {**base, 'max_price': None},
                    'В бюджет %s ₽ сейчас ничего не подобралось — вот что есть поблизости, '
                    'цены в карточках.' % smaxprice))
            if sseason:
                ladder.append((
                    {**base, 'season': ''},
                    'Подходящего в этом сезоне не нашлось — вот ближайшее по категории.'))
            if scond_val:
                ladder.append((
                    {**base, 'min_condition': None},
                    'От %g/10 в этих условиях сейчас пусто — вот что есть, состояние указано '
                    'в каждой карточке.' % scond_val))
            if ssize and scat:
                ladder.append((
                    {'category': scat},
                    'В размере %s сейчас пусто — вот эта категория в других размерах.' % ssize))
            if scat:
                ladder.append((
                    {'category': scat},
                    'По размеру %s подходящего нет — вот что есть в этой категории.' % (ssize or '—')))
            if not scat and ssize:
                ladder.append((
                    {'size': ssize},
                    'По этой категории в размере %s пока пусто — вот что есть в этом размере.' % ssize))
            # Крайний случай: клиент не должен остаться без карточек вообще.
            ladder.append(({}, 'По этим условиям ничего не нашлось — вот что есть в наличии.'))
            for conds, note in ladder:
                cand = search_products(limit=CARDS_WAVE,
                                       **{k: v for k, v in conds.items() if v})
                if cand:
                    sprods, widened_note = cand, note
                    # кнопки должны продолжать тот набор, который сработал, а не исходный
                    # узкий фильтр: иначе «Ещё варианты» отдаёт уже показанное
                    used = {k: conds.get(k) for k in
                            ('category', 'size', 'season', 'min_condition')}
                    # в кнопке храним слово клиента, а не служебные синонимы
                    used['keyword'] = skeyword if conds.get('keyword') else ''
                    break
        if sprods and widened_note:
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json=_payload({"chat_id": chat_id, "text": widened_note}),
                timeout=TG_TIMEOUT
            )
        if sprods:
            slow_cards = _SlowNotice(
                chat_id, bconn_id, SLOW_CARDS_AFTER,
                'Подобрала варианты — собираю карточки с фото, ещё пару секунд 🙌'
            ).start()
            refine = _refine_rows(used['category'], used['size'], used['season'],
                                  used['min_condition'], len(sprods), used['keyword'])
            whys = [_why_line(p, sprods, used or {}) for p in sprods]
            try:
                sent = _send_product_cards(chat_id, bconn_id, sprods, refine=refine, whys=whys)
            finally:
                slow_cards.stop()
            _remember_shown(chat_id, sprods)
            _ping_mark(chat_id, bconn_id, sent)
            if sent > 0:
                try:
                    StoneAiStat.bump('cards_shown', sent)
                except Exception:
                    pass
            # подсказка, если фильтр уж слишком сузил
            note = '' if sent else ' (0 — не отправлено, проверь логи)'
            if notify_admin:
                _tg_post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                    json={"chat_id": ADMIN_CHAT_ID, "text": f"🔔 <b>Секретарь</b> — {html.escape(buyer_tag)} показал карточки: {html.escape(scat or 'без категории')}{(' · ' + ssize) if ssize else ''}{(' · ключ: ' + skeyword) if skeyword else ''}: {sent} шт{note}", "parse_mode": "HTML"},
                    timeout=TG_TIMEOUT
                )
        else:
            # Расширение не помогло даже по всей категории — пробуем ближайшее из слов клиента
            _rescued = True
            _sonya_rescue(chat_id, bconn_id, user_text)

    # «Не тупик»: карточек не ушло вообще, а клиент уже всё назвал (или модель пообещала показ).
    # Именно так клиент 222695123 остался без вариантов (дважды «вот что есть в каталоге»).
    if not sprods and not _rescued and not _amb_asked:
        _sess_g = StoneAiSession.query.get(str(chat_id))
        _by_reqs = _should_show_cards(ai_reply, user_text, _sess_g)
        # Обещание показываем, только если это не вопрос: «пришлю подборку, что именно нужно?» —
        # это уточнение, а не обещание, и карточки под него подставлять нельзя.
        _by_promise = _promises_cards(ai_reply) and '?' not in (ai_reply or '')
        if _by_reqs or _by_promise:
            logger.info('гарантия показа: карточек от модели нет (требования=%s, обещание=%s) — '
                        'собираю показ кодом, чат %s', _by_reqs, _by_promise, chat_id)
            _rescued = True
            _sonya_rescue(chat_id, bconn_id, user_text)

    # Заявка готова → шлём продавцу структурированную заявку (только один раз)
    if turn.get('order_ready'):
        session = StoneAiSession.query.get(str(chat_id))
        if session and session.order_sent:
            # уже отправили — не дублируем (вебхук-ретрай или повторный стимул)
            logger.info('ai_lead: заявка для %s уже отправлена, пропускаю', chat_id)
            return turn
        # Помечаем отправленной ДО сетевых вызовов, чтобы ретрай вебхука не продублировал
        if session:
            session.order_sent = True
            db.session.commit()
        forwarded = f" (карточка: {turn['card_context'][:200]})" if turn.get('card_context') else ''
        aid = turn.get('item_avito_id') or ''
        a_link = f"{BASE_URL}/stone/#{aid}" if aid else ''
        order_text = (
            f"🛍 <b>Соня: новая заявка</b>\n"
            f"👤 Клиент: {html.escape(buyer_tag)}\n"
            f"🧥 Товар: {html.escape(turn.get('item') or '—')}{html.escape(forwarded)}"
            + (f"\n🔗 Карточка: <a href='{a_link}'>#{html.escape(aid)}</a>" if a_link else "")
            + f"\n📦 Доставка: {html.escape(turn.get('delivery') or '—')}\n"
              f"💳 Оплата: {html.escape(turn.get('payment') or '—')}\n"
              f"📬 Чат клиента: <code>{html.escape(str(chat_id))}</code>"
        )
        for cid in SELLER_CHAT_IDS:
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json={"chat_id": cid, "text": order_text, "parse_mode": "HTML"},
                timeout=TG_TIMEOUT
            )
        try:
            StoneAiStat.bump('orders')
        except Exception:
            pass
        # Журнал заявок: продавец может спросить «что там по запросам?» и получить список
        # по базе, не поднимая переписку.
        StonePurchaseRequest.log(
            source='sonya', chat_id=str(chat_id), buyer=buyer_tag,
            avito_id=aid, item=turn.get('item') or '',
            delivery=turn.get('delivery') or '', payment=turn.get('payment') or '',
            contact=turn.get('contact') or '',
            note=('карточка: ' + str(turn.get('card_context'))[:80]) if turn.get('card_context') else '',
        )
        # Копия в админку — только если админ НЕ в списке продавцов (иначе это дубль:
        # продавец == админ == ты). Когда продавец отдельный (Денис), копия полезна.
        if ADMIN_CHAT_ID not in [str(c) for c in SELLER_CHAT_IDS]:
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json={"chat_id": ADMIN_CHAT_ID, "text": f"🧾 Копия заявки отправлена продавцам.\n{order_text}", "parse_mode": "HTML"},
                timeout=TG_TIMEOUT
            )

    # Диалог зашёл в тупик → честно передаём продавцу без заявки
    elif turn.get('handed_off'):
        passed_text = (
            f"🎙 <b>Соня: передала клиента продавцу</b>\n"
            f"👤 {html.escape(buyer_tag)} (чат <code>{html.escape(str(chat_id))}</code>)\n"
            f"🗣 Последнее от клиента: {html.escape((user_text or '')[:300])}\n"
            f"{('🧥 Пересланная карточка: ' + html.escape(turn['card_context'][:300])) if turn.get('card_context') else ''}"
        )
        for cid in SELLER_CHAT_IDS:
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json={"chat_id": cid, "text": passed_text, "parse_mode": "HTML"},
                timeout=TG_TIMEOUT
            )
        try:
            StoneAiStat.bump('handoffs')
        except Exception:
            pass

    # Обычный ход — лишь уведомляем владельца (контроль)
    elif notify_admin:
        _tg_post(
            f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
            json={"chat_id": ADMIN_CHAT_ID, "text": f"🔔 <b>Секретарь</b> — от {html.escape(buyer_tag)}:\n{html.escape((user_text or '')[:300])}\n\n🤖 <b>Ответ ИИ:</b> {html.escape(ai_reply)}", "parse_mode": "HTML"},
            timeout=TG_TIMEOUT
        )
    return turn


@stone_bp.route('/webhook', methods=['POST'])
@rate_limit(max_per_minute=60)
def stone_webhook():
    # Проверка secret-токена: Telegram шлёт его в заголовке, только если вебхук
    # был зарегистрирован с secret_token. Без проверки любой мог слать фейковые
    # апдейты (в т.ч. от имени владельца — /r ответы в чаты).
    if WEBHOOK_SECRET and request.headers.get('X-Telegram-Bot-Api-Secret-Token') != WEBHOOK_SECRET:
        logger.warning('webhook: неверный/отсутствует secret token')
        return 'OK', 200

    data = request.get_json()
    if not data:
        return 'OK', 200

    # Handle inline button callbacks
    if 'callback_query' in data:
        cb = data['callback_query']
        cb_data = cb.get('data', '')
        cb_chat_id = str(cb['message']['chat']['id'])
        
        if cb_data.startswith('reply_'):
            avito_id = cb_data[6:]
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json={
                    "chat_id": cb_chat_id,
                    "text": f"✏️ Введите ответ для товара {html.escape(str(avito_id))}:\n<code>/r {html.escape(str(avito_id))} ваш текст</code>",
                    "parse_mode": "HTML"
                },
                timeout=TG_TIMEOUT
            )
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                json={"callback_query_id": cb['id'], "text": "Введите /r команду для ответа"},
                timeout=TG_TIMEOUT
            )
        elif cb_data.startswith('askcat:'):
            # Форма «Задать вопрос»: покупатель выбрал тему. Формат askcat:<avito_id>:<тема>
            parts = cb_data.split(':', 2)
            avito_id = parts[1] if len(parts) > 1 else ''
            cat = parts[2] if len(parts) > 2 else 'Другое'
            pa = PendingAsk.query.get(cb_chat_id)
            if not pa:
                pa = PendingAsk(chat_id=cb_chat_id)
            pa.avito_id = avito_id
            pa.category = cat
            pa.user_name = (cb['from'].get('first_name', '') or '') + ' ' + (cb['from'].get('last_name', '') or '')
            db.session.add(pa)
            db.session.commit()
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                json={"callback_query_id": cb['id'], "text": f"Тема: {cat}"},
                timeout=TG_TIMEOUT
            )
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json={
                    "chat_id": cb_chat_id,
                    "text": f"Тема: <b>{cat}</b>. Напишите ваш вопрос одним сообщением — передам продавцу.",
                    "parse_mode": "HTML"
                },
                timeout=TG_TIMEOUT
            )
        elif cb_data in ('shop:off', 'shop:on'):
            _shop_toggle(cb, cb_chat_id, cb_data)
        elif cb_data.startswith('sn:book|'):
            # Кнопка «Забронировать» под карточкой: заявка создаётся здесь же
            _bconn_b = (cb.get('business_connection_id')
                        or (cb.get('message') or {}).get('business_connection_id'))
            _cb_from = cb.get('from') or {}
            _cb_buyer = ('@' + _cb_from['username']) if _cb_from.get('username') else (
                (_cb_from.get('first_name') or 'Клиент').strip())
            try:
                _sonya_book(cb_chat_id, cb_data.split('|', 1)[1], cb['id'], _bconn_b,
                            buyer_tag=_cb_buyer)
            except Exception as e:
                logger.warning('бронь %r: сбой %s', cb_data, e)
        elif cb_data.startswith('sn:'):
            # Кнопки под подборкой Сони: ещё варианты / дешевле / состояние лучше / другой размер
            try:
                _bconn = (cb.get('business_connection_id')
                          or (cb.get('message') or {}).get('business_connection_id'))
                _sonya_refine(cb_chat_id, cb_data, cb['id'], _bconn)
            except Exception as e:
                logger.warning('refine %r: сбой %s', cb_data, e)
                try:
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                        json={"callback_query_id": cb['id']},
                        timeout=TG_TIMEOUT
                    )
                except Exception:
                    pass
        elif cb_data in INFO_TEXTS:
            try:
                _tg_post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                    json={"callback_query_id": cb['id']},
                    timeout=TG_TIMEOUT
                )
                _tg_post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/sendRichMessage",
                    json={
                        "chat_id": cb_chat_id,
                        "rich_message": {"html": INFO_TEXTS[cb_data]},
                        "reply_markup": {
                            "inline_keyboard": [[{
                                "text": INFO_REPLY_TEXT.get(cb_data, "📩 Написать продавцу"),
                                "url": f"https://t.me/{TG_SELLER.lstrip('@')}",
                            }]]
                        },
                    },
                    timeout=TG_TIMEOUT
                )
            except Exception as e:
                logger.warning('Инфо-кнопка %s: не удалось отправить ответ: %s', cb_data, e)
        elif cb_data.startswith('measures_'):
            avito_id = cb_data.split('measures_', 1)[1]
            try:
                prod = StoneProduct.query.filter_by(avito_id=avito_id).first()
                if prod:
                    _send_measure_photo(cb_chat_id, prod)
            except Exception as e:
                logger.warning('Замеры %s: ошибка отправки: %s', avito_id, e)
            try:
                _tg_post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/answerCallbackQuery",
                    json={"callback_query_id": cb['id']},
                    timeout=TG_TIMEOUT
                )
            except Exception:
                pass
        return 'OK', 200

    if 'message' in data:
        msg = data['message']
        chat_id = str(msg['chat']['id'])
        text = msg.get('text', '')
        
        # Seller commands
        if chat_id == ADMIN_CHAT_ID:
            # /r avito_id message
            if text.startswith('/r '):
                parts = text[3:].strip().split(maxsplit=1)
                if len(parts) == 2:
                    aid, reply_text = parts
                    # Find the session token for this avito_id
                    last_session = StoneChatMessage.query.filter_by(avito_id=aid.strip(), is_owner=False).order_by(StoneChatMessage.created_at.desc()).first()
                    stoken = last_session.session_token if last_session else ''
                    reply = StoneChatMessage(
                        avito_id=aid.strip(),
                        session_token=stoken,
                        user_name='Продавец',
                        message=reply_text[:500],
                        is_owner=True
                    )
                    db.session.add(reply)
                    db.session.commit()
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={"chat_id": chat_id, "text": f"✅ Ответ отправлен в чат товара {aid}"},
                        timeout=TG_TIMEOUT
                    )
                else:
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={"chat_id": chat_id, "text": "Формат: /r АЙДИ_ТОВАРА текст ответа"},
                        timeout=TG_TIMEOUT
                    )
                return 'OK', 200
            
            # Plain text = reply to last active chat
            if text and not text.startswith('/'):
                last = StoneChatMessage.query.filter_by(is_owner=False).order_by(StoneChatMessage.created_at.desc()).first()
                # Ответ продавца уходит в чат Авито только если там есть СВЕЖИЙ вопрос
                # (сутки). Раньше return стоял вне этого условия, и любой текст владельца
                # в личке бота молча глотался — до Сони он не доходил вообще.
                fresh = bool(last and last.created_at and
                             last.created_at > datetime.utcnow() - timedelta(hours=24))
                if fresh:
                    reply = StoneChatMessage(
                        avito_id=last.avito_id,
                        session_token=last.session_token,
                        user_name='Продавец',
                        message=text[:500],
                        is_owner=True
                    )
                    db.session.add(reply)
                    db.session.commit()
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={"chat_id": chat_id, "text": f"✅ Ответ в чат {last.avito_id}: {text[:50]}"},
                        timeout=TG_TIMEOUT
                    )
                    return 'OK', 200
                # Свежего клиентского чата нет — текст не глотаем, дальше его обработает Соня.

        # Продавец может уйти в офлайн и вернуться без заявок: /offline и /online
        if text.strip() in ('/shop', '/menu') and str(chat_id) in [str(x) for x in SELLER_CHAT_IDS]:
            _shop_panel(chat_id)
            return 'OK', 200
        if text.strip() in ('/offline', '/online') and str(chat_id) in [str(x) for x in SELLER_CHAT_IDS]:
            _shop_toggle(None, str(chat_id), 'shop:off' if text.strip() == '/offline' else 'shop:on')
            return 'OK', 200
        if text.startswith('/start buy_'):
            avito_id = text.split('buy_', 1)[1].strip().split()[0]
            # Защита от спама: повтор по этой же вещи в окне — без рассылки продавцам
            _repeat = _buy_is_repeat(chat_id, avito_id)
            _offline = _shop_offline()
            
            try:
                sub_check_r = _tg_get(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/getChatMember",
                    params={"chat_id": TG_CHANNEL, "user_id": chat_id},
                    timeout=TG_TIMEOUT
                )
                sub_check = sub_check_r.json() if sub_check_r else {}
                is_member = sub_check.get('result', {}).get('status') in ('member', 'administrator', 'creator', 'restricted')
            except Exception:
                is_member = False
            
            product = StoneProduct.query.filter_by(avito_id=avito_id).first()
            user_name = msg.get('from', {}).get('first_name', '') + ' ' + msg.get('from', {}).get('last_name', '')
            user_name = user_name.strip() or 'Пользователь'
            username = msg.get('from', {}).get('username', '')
            user_tag = ('@' + username) if username else (user_name or '')
            user_tag = html.escape(user_tag)
            
            sub_icon = '✅' if is_member else '❌'
            sub_text = 'подписан' if is_member else 'НЕ ПОДПИСАН'
            
            if product and product.is_active:
                # Повторный клик в окне дедупа: продавцам не шлём, в журнал не пишем
                if _repeat:
                    _shop_send_repeat(chat_id, product)
                    return 'OK', 200
                # Продавец офлайн — покупателю не обещаем мгновенный ответ
                _lead_line = ('Продавец сейчас не на связи — он напишет вам, как только будет онлайн.'
                              if _offline else 'С вами свяжется продавец.')
                # Кнопка продавца прямо в уведомлении: «работаю / не работаю»
                _shop_kb = {'inline_keyboard': [[{
                    'text': ('✅ Снова на связи' if _offline else '🔕 Не работаю'),
                    'callback_data': ('shop:on' if _offline else 'shop:off'),
                }]]}
                tg_link = f"tg://user?id={chat_id}"
                esc = html.escape
                title = esc(product.title or '')
                tag = esc(user_tag or '')
                price = esc(product.price_string or '')
                # Rich Message (заголовок + таблица + ссылки); при неудаче — обычный HTML
                rich_html = (
                    "<h2>🛒 ЗАПРОС НА ПОКУПКУ</h2>"
                    "<table>"
                    f"<tr><td><b>Подписка</b></td><td>{sub_icon} {sub_text} на {TG_CHANNEL}</td></tr>"
                    f"<tr><td><b>Покупатель</b></td><td>{tag}</td></tr>"
                    f"<tr><td><b>Товар</b></td><td>{title}</td></tr>"
                    f"<tr><td><b>Цена</b></td><td>{price}</td></tr>"
                    "</table>"
                    f"<p>🔗 <a href='{BASE_URL}/stone/#{avito_id}'>Карточка на сайте</a> · "
                    f"📱 <a href='https://t.me/torostore_bot?startapp=item_{avito_id}'>Карточка в миниапп</a></p>"
                    f"<p>💬 <a href='{tg_link}'>Написать покупателю</a></p>"
                    + ("<p>⚠️ Ты сейчас в офлайне — клиенту сказали, что ты напишешь позже.</p>"
                       if _offline else "")
                )
                owner_msg = (
                    f"🛒 <b>ЗАПРОС НА ПОКУПКУ</b>\n\n"
                    f"{sub_icon} <b>{sub_text}</b> на канал {TG_CHANNEL}\n"
                    f"👤 {user_tag}\n"
                    f"📦 {product.title}\n"
                    f"💰 {product.price_string}\n\n"
                    f"🔗 <a href='{BASE_URL}/stone/#{avito_id}'>Карточка на сайте</a>\n"
                    f"📱 <a href='https://t.me/torostore_bot?startapp=item_{avito_id}'>Карточка в миниапп</a>\n"
                    f"💬 <a href='{tg_link}'>Написать покупателю</a>"
                    + ("\n\n⚠️ Ты сейчас в офлайне — клиенту сказали, что ты напишешь позже."
                       if _offline else "")
                )
                for seller_cid in SELLER_CHAT_IDS:
                    try:
                        r_rich = _tg_post(
                            f"{TG_API}/bot{BOT_TOKEN_STONE}/sendRichMessage",
                            json={"chat_id": seller_cid,
                                  "rich_message": {"html": rich_html},
                                  "reply_markup": _shop_kb},
                            timeout=TG_TIMEOUT
                        )
                        r = r_rich.json() if r_rich else {"ok": False}
                        if r.get("ok"):
                            continue
                    except Exception:
                        pass
                    # Fallback — обычный HTML-текст
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={"chat_id": seller_cid, "text": owner_msg, "reply_markup": _shop_kb,
                              "parse_mode": "HTML"},
                        timeout=TG_TIMEOUT
                    )
                # Журнал запросов на покупку (кнопка «Купить» в боте)
                StonePurchaseRequest.log(
                    source='bot', chat_id=str(chat_id),
                    buyer=('@' + username) if username else user_name,
                    avito_id=avito_id, item=product.title or '',
                    note=f'{sub_text} на {TG_CHANNEL}',
                )
                measure_row = [[{"text": "📏 Замеры", "callback_data": f"measures_{avito_id}"}]] if (product.measure_a or product.measure_b or product.measure_c or product.measure_d) else []
                if not is_member:
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={
                            "chat_id": chat_id,
                            "text": f"✅ Ваш запрос на <b>{html.escape(product.title or '')}</b> принят! {_lead_line}\n\nПродавец: {TG_SELLER}\n\n💡 Подпишитесь на <a href='https://t.me/{TG_CHANNEL.lstrip('@')}'>{TG_CHANNEL}</a>, чтобы не пропускать новые поступления!",
                            "parse_mode": "HTML",
                            "reply_markup": {
                                "inline_keyboard": [
                                    INFO_BUTTONS,
                                    *measure_row,
                                    [{"text": f"📩 Написать продавцу {TG_SELLER}", "url": f"https://t.me/{TG_SELLER.lstrip('@')}"}],
                                    [{"text": "📢 Подписаться на канал", "url": f"https://t.me/{TG_CHANNEL.lstrip('@')}"}]
                                ]
                            }
                        },
                        timeout=TG_TIMEOUT
                    )
                else:
                    _tg_post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={
                            "chat_id": chat_id,
                            "text": f"✅ Ваш запрос на <b>{html.escape(product.title or '')}</b> принят! {_lead_line}\n\nПродавец: {TG_SELLER}",
                            "parse_mode": "HTML",
                            "reply_markup": {
                                "inline_keyboard": [
                                    INFO_BUTTONS,
                                    *measure_row,
                                    [{"text": f"📩 Написать продавцу {TG_SELLER}", "url": f"https://t.me/{TG_SELLER.lstrip('@')}"}]
                                ]
                            }
                        },
                        timeout=TG_TIMEOUT
                    )
            elif product:
                # Товар есть, но не активен (продан / в брони / в архиве)
                StonePurchaseRequest.log(
                    source='bot', chat_id=str(chat_id),
                    buyer=('@' + username) if username else user_name,
                    avito_id=avito_id, item=product.title or '',
                    note='товар не активен: ' + (product.status or '—'),
                )
                if product.status == 'reserved':
                    status_msg = "❌ Этот товар уже забронирован."
                    reply_markup = {
                        "inline_keyboard": [[
                            {"text": "💬 Обсудить с продавцом",
                             "url": f"https://t.me/{TG_SELLER.lstrip('@')}"}
                        ]]
                    }
                else:
                    status_msg = "❌ Этот товар уже продан."
                    reply_markup = None
                payload = {"chat_id": chat_id, "text": status_msg}
                if reply_markup:
                    payload["reply_markup"] = reply_markup
                _tg_post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                    json=payload,
                    timeout=TG_TIMEOUT
                )
            else:
                _tg_post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                    json={"chat_id": chat_id, "text": "❌ Товар не найден."},
                    timeout=TG_TIMEOUT
                )
        elif text.startswith('/start ask_'):
            # Форма «Задать вопрос»: рич-сообщение с категориями (по кнопке в ряд)
            avito_id = text.split('ask_', 1)[1].strip().split()[0]
            kb = {"inline_keyboard": [
                [{"text": c, "callback_data": f"askcat:{avito_id}:{c}"}] for c in ASK_CATEGORIES
            ]}
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendRichMessage",
                json={"chat_id": chat_id,
                      "rich_message": {"html": "<h2>💬 Задать вопрос</h2><p>Выберите тему вопроса:</p>"},
                      "reply_markup": kb},
                timeout=TG_TIMEOUT
            )
            return 'OK', 200
        elif text.startswith('/start'):
            # Приветствие — статичная карточка, весь текст уже на ней.
            # Отправляем именно ФОТО: анимации Telegram всегда показывает мелким превью
            # (sendAnimation ограничивает размер), а фото раскрывается на всю ширину чата.
            # ?v= обязателен: /static/ отдаётся с immutable на год, и без смены версии
            # Telegram (и браузеры) показывали бы закэшированный старый файл.
            sent_photo = _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendPhoto",
                json={"chat_id": chat_id, "photo": f"{BASE_URL}/static/sonya_intro.png?v=5"},
                timeout=TG_TIMEOUT
            )
            if not sent_photo or not sent_photo.ok:
                _tg_post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                    json={"chat_id": chat_id,
                          "text": "TORO STORE — ресейл Stone Island. Каталог — кнопка STORE слева от строки ввода.",
                          "reply_markup": {"remove_keyboard": True}},
                    timeout=TG_TIMEOUT
                )
            # Set persistent menu button
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/setChatMenuButton",
                json={
                    "chat_id": chat_id,
                    "menu_button": {"type": "web_app", "text": "STORE", "web_app": {"url": f"{BASE_URL}/stone/webapp"}}
                },
                timeout=TG_TIMEOUT
            )

        # Форма «Задать вопрос»: покупатель прислал текст вопроса.
        # Просроченную форму не применяем (иначе она глотает все последующие сообщения),
        # и владельцу тоже не применяем — он тестирует бота с собственного аккаунта.
        pa = PendingAsk.query.get(chat_id)
        if pa and pa.updated_at and pa.updated_at < datetime.utcnow() - timedelta(minutes=FORM_TTL_MINUTES):
            logger.info('pending_ask: форма просрочена для chat %s — снимаем', chat_id)
            db.session.delete(pa)
            db.session.commit()
            pa = None
        if pa and chat_id == ADMIN_CHAT_ID:
            pa = None
        if pa and text and not text.startswith('/'):
            product = StoneProduct.query.filter_by(avito_id=pa.avito_id, is_active=True).first()
            title = product.title if product else pa.avito_id
            from_user = msg.get('from', {})
            buyer_name = pa.user_name or ((from_user.get('first_name', '') or '') + ' ' + (from_user.get('last_name', '') or '')).strip() or 'Покупатель'
            buyer_username = from_user.get('username', '')
            buyer_tag = '@' + buyer_username if buyer_username else buyer_name
            q = (
                "❓ <b>Вопрос по товару</b>\n\n"
                f"👤 {html.escape(buyer_tag)}\n"
                f"📦 {html.escape(title)} <code>{pa.avito_id}</code>\n"
                f"🏷 Тема: {html.escape(pa.category)}\n\n"
                f"💬 {html.escape(text)}\n\n"
                f"🔗 {BASE_URL}/stone/#{pa.avito_id}"
            )
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json={"chat_id": DENAYME_CHAT_ID, "text": q, "parse_mode": "HTML"},
                timeout=TG_TIMEOUT
            )
            _tg_post(
                f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                json={"chat_id": chat_id, "text": "✅ Вопрос отправлен продавцу. Он ответит вам в ближайшее время."},
                timeout=TG_TIMEOUT
            )
            db.session.delete(pa)
            db.session.commit()
            return 'OK', 200

        # --- Соня в личке бота: покупатель пишет боту напрямую (не бизнес-чат) ---
        # Команды (в т.ч. /start, /start buy_...) сюда не попадают — они обработаны выше.
        # Админский чат ТОЖЕ ведём через Соню: владелец тестирует бота с собственного
        # аккаунта, и раньше он не получал ответа вообще (исключение было лишним —
        # команды и кнопки админа всё равно перехватываются раньше по коду).
        if (text and not text.startswith('/')
                and msg.get('chat', {}).get('type') == 'private'):
            from_user = msg.get('from', {})
            buyer_name = ((from_user.get('first_name', '') or '') + ' ' + (from_user.get('last_name', '') or '')).strip() or 'Клиент'
            buyer_tag = '@' + from_user.get('username', '') if from_user.get('username') else buyer_name
            _sonya_flow(chat_id, text, buyer_tag)
            return 'OK', 200

    # --- Бот-секретарь (Secretary Mode) ---
    if 'business_connection' in data:
        bc = data['business_connection']
        u = bc.get('user', {})
        logger.info('business_connection: id=%s user=%s can_reply=%s', bc.get('id'), u.get('username') or u.get('id'), bc.get('can_reply'))
        return 'OK', 200

    if 'business_message' in data:
        bm = data['business_message']
        bconn_id = bm.get('business_connection_id')
        bm_chat_id = str(bm.get('chat', {}).get('id'))
        bm_text = bm.get('text', '') or bm.get('caption', '')
        rich_text = _extract_rich_text(bm.get('rich_message'))
        fu = bm.get('from', {})
        buyer_name = ((fu.get('first_name', '') or '') + ' ' + (fu.get('last_name', '') or '')).strip() or 'Клиент'
        buyer_tag = '@' + fu.get('username', '') if fu.get('username') else buyer_name
        logger.info('business_message: bconn=%s from=%s chat=%s text=%s', bconn_id, buyer_tag, bm_chat_id, bm_text[:100])
        # Всё ведение клиента (ответ, карточки по show_cards, заявка продавцу) — в _sonya_flow,
        # чтобы тот же код обслуживал и личку бота, без второй копии на 170 строк.
        _sonya_flow(bm_chat_id, bm_text, buyer_tag, rich_text=rich_text, bconn_id=bconn_id)
        return 'OK', 200

    if 'edited_business_message' in data:
        return 'OK', 200

    if 'deleted_business_messages' in data:
        return 'OK', 200

    return 'OK', 200
