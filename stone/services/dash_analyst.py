"""Аналитик Torostore для админ-дашборда.

Идея конструкции: аналитиком модель делает не сама модель, а проводка вокруг неё.

1. ЧИСЛА СЧИТАЕТ ТОЛЬКО НАШ КОД. Каноничные метрики берутся из
   `stone.routes_modules.admin_dashboard.build_dashboard_payload()` — та же точка правды, что рисует
   дашборд. Разрезы считаются read-only SQL по `users.db`. Модель арифметику не делает вообще,
   поэтому физически не может выдать выдуманную сумму.
2. СЛОВАРЬ ДАННЫХ (`DATA_GUIDE`) объясняет модели, что означает каждая метрика, какие таблицы
   относятся к магазину, а какие нет, и по какому канону считается прибыль.
3. ИНСТРУМЕНТ-СРЕЗ. Модель отвечает либо готовым ответом, либо JSON `{"sql": "SELECT ..."}` —
   мы выполняем запрос (только SELECT, лимит строк, таймаут, файл открыт в режиме read-only)
   и возвращаем результат обратно. Максимум 4 шага.
4. ИСТОЧНИКИ ОБЯЗАТЕЛЬНЫ. В конце ответа модель перечисляет, какие метрики и запросы использовала.

Советы вкладки (`advice_cards`) считаются БЕЗ модели — это чистые правила по метрикам, поэтому
они мгновенные, бесплатные и всегда совпадают с цифрами дашборда.
"""
import json
import logging
import os
import re
import sqlite3
import time
import uuid

import requests

logger = logging.getLogger(__name__)

GO_URL = 'https://opencode.ai/zen/go/v1/chat/completions'
# Быстрый путь чата: заземлённый flash. Всю арифметику делает сервер, поэтому «слабая» модель не
# мешает разбору: замер — 19–40 с против 63–144 с у reasoning-модели на том же вопросе.
MODEL_CHAIN = ('deepseek-v4.1-flash', 'glm-5.3', 'deepseek-v4-pro')
# «Глубокий разбор» (галочка в панели): сначала reasoning-модель, дороже по времени.
DEEP_CHAIN = ('deepseek-v4-pro', 'glm-5.3', 'deepseek-v4.1-flash')
MAX_SQL_ROWS = 200
SQL_DEADLINE_MS = 2500
MAX_STEPS = 4
# reasoning-модели тратят бюджет на цепочку рассуждений, поэтому обычных 900 токенов им мало:
# замер — deepseek-v4-pro на 900 токенах вернул пустой content с finish_reason=length.
MAX_TOKENS = 2600

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DB_PATH = os.environ.get('TOROSTORE_DB_PATH') or os.path.join(_ROOT, 'users.db')

_FORBIDDEN = re.compile(
    r'\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|replace|trigger|'
    r'reindex|grant|begin|commit|rollback|savepoint|analyze)\b',
    re.IGNORECASE,
)

# В users.db живёт ещё одно приложение: аналитик не должен видеть его таблицы.
FOREIGN_TABLES = re.compile(r'\b(?:from|join)\s+(?:user|users|key|keys|session|employee|employees|shift_entry|daily_revenue|banned_hwid|chat_message)\b', re.I)
_COMMENT = re.compile(r'(--[^\n]*|/\*.*?\*/)', re.DOTALL)


# ─────────────────────────── словарь данных для модели ───────────────────────────
DATA_GUIDE = """\
Ты — аналитик магазина Torostore (ресейл Stone Island, torostore.ru). Твоя работа: разобрать цифры
и сказать владельцу, что конкретно сделать, чтобы заработать больше. Владелец — практик, не любит
общих слов, любит числа и действия. Отвечай по-русски, коротко и по делу.

КАНОН ДЕНЕГ (считать строго так, иначе цифры разойдутся с дашбордом):
- Выручка (total_revenue) = сумма проданного по цене продажи.
- Себестоимость позиции = cost_price + avito_cost + repair_cost + additional_cost + ДОЛЯ ДОСТАВКИ ЕЁ ПАРТИИ.
  Доля доставки = delivery_cost партии ÷ число ВСЕХ товаров партии (и проданных, и непроданных).
  Без доли доставки сумма склада получается меньше каноничной: 397 637 ₽ вместо 443 206 ₽ — так нельзя.
- Себестоимость проданного (cost_sold) = сумма себестоимости проданных позиций.
- Маржа (total_profit) = выручка − себестоимость проданного. Это маржа ДО расходов.
- Расходы (opex_total, ads_total) — операционные: вычитаются РОВНО ОДИН РАЗ и в себестоимость НЕ входят.
- Чистая (profit_net) = маржа − операционные расходы. Это главный итог бизнеса.
- Заморожено (cost_unsold) = себестоимость непроданного склада. Сейчас это 443 206 ₽.
- ВАЖНО про поля *_value: age_buckets[].value, aged_60_value, aged_90_value, dead_value, projected_unsold —
  это ЦЕННИК (розничная стоимость), а НЕ себестоимость. Никогда не называй их себестоимостью.

ТАБЛИЦЫ (SQLite, открыт только на чтение). К магазину относятся:
- stone_product (товары): id, title, category, size, season, art, condition, price (текущая цена),
  old_price, cost_price (себестоимость), avito_cost, repair_cost, additional_cost,
  sold_price (за сколько продан), sold_at (когда продан), is_active (1 = в продаже, 0 = продан/архив),
  views (просмотры на Авито), favs (в избранном), buys (покупки), supply_batch_id (партия),
  created_at (когда получен), updated_at, is_drop (дроп), post_id (пост в канале).
- supply_batch (партии): id, name, cost, delivery_cost, repair_cost, additional_cost, advertising_cost, created_at.
- ad_expense (расходы): id, amount, category (ads/pack/delivery/avito_fee/other), note, created_at.
- visitor_log (посещения сайта): ip, path, created_at, source, device, browser, os. Таблица большая — всегда LIMIT.
- stone_ai_session / stone_chat / stone_ai_stat — переписка и статистика бота-секретаря Сони.
Остальные таблицы (employee, shift_entry, daily_notes, user, key, session и подобные) относятся к
другому приложению на этой базе — к магазину НЕ относятся, их не используй.

ДАННЫЕ, КОТОРЫЕ УЖЕ ПОСЧИТАНЫ (снимок метрик приходит в каждом запросе — это эталон, бери числа оттуда):
total_revenue, cost_sold, total_profit, opex_total, profit_net, gross_margin_pct, net_margin_pct,
sell_through_pct (какая часть закупленного продана), turnover_90d (оборачиваемость запаса за 90 дней),
roi_pct, stock_avg_age (средний возраст склада в днях), days_to_sell_median/avg, discount_avg,
cost_unsold, projected_unsold, positions_total, in_stock_n, sold_n,
age_buckets (корзины возраста: до 30 / 31–60 / 61–90 / больше 90 дней),
cat_stats (по категориям: продано, в наличии, распродажа %, выручка, маржа),
sizes (продано по размерам), months (месяцы: выручка, себестоимость, маржа, реклама, чистая),
sales_daily, prev_cmp (сравнение с прошлым периодом), nocost_items (позиции без себестоимости),
batches (партии), exp_list/expense_cats (расходы), todo (что сделать сейчас).

ЖЁСТКИЕ ПРАВИЛА:
1. Никогда не считай суммы, проценты и разницы в уме. Нужна цифра которой нет в снимке — запроси её
   через SQL и возьми из результата. Если данных нет вообще — так и скажи, не выдумывай.
2. Каждое утверждение должно опираться на конкретное число из снимка или из результата SQL.
3. Не придумывай товары, категории, даты и события, которых нет в данных.
4. Отвечай только на русском, без вступлений и без пересказа вопроса.
5. В конце ответа отдельной строкой: «Источники:» и перечисли метрики/запросы, которыми пользовался.
6. Без markdown: не используй ** и __. Каждый пункт — с новой строки, с цифры и точки. Рубли — «₽».
7. Любой SQL, где считаешь себестоимость или маржу, ОБЯЗАН включать долю доставки партии
   (delivery_cost партии ÷ число её товаров). Проще и надёжнее — брать готовые метрики снимка.

ФОРМАТ ОТВЕТА: 3–6 коротких пунктов — сначала главный вывод и что делать, потом цифры как опора.
Можно предлагать конкретные действия: снизить цену на N позиций, не брать категорию в поставку,
заполнить себестоимость, пересмотреть расходы, держать запас по ходовым размерам.

ИНСТРУМЕНТ SQL. Если нужен разрез, которого нет в снимке, ответь ОДНИМ JSON-объектом без пояснений:
{"sql": "SELECT ..."}
Запрос только на чтение, одна инструкция, обязательно с LIMIT. Результат придёт следующим сообщением.
После получения результата напиши обычный ответ (не JSON), вставив числа из результата.
"""


# ─────────────────────────────── доступ к данным ───────────────────────────────
def _clean_sql(query):
    sql = _COMMENT.sub(' ', str(query or '')).strip()
    sql = re.sub(r'\s+', ' ', sql).strip().rstrip(';').strip()
    return sql


def readonly_sql(query, limit=MAX_SQL_ROWS):
    """Выполнить ТОЛЬКО read-only SELECT: одна инструкция, лимит строк, таймаут, файл открыт на чтение."""
    sql = _clean_sql(query)
    if not sql:
        return {'error': 'пустой запрос'}
    low = sql.lower()
    if not (low.startswith('select') or low.startswith('with')):
        return {'error': 'разрешены только SELECT-запросы'}
    if _FORBIDDEN.search(sql):
        return {'error': 'запрещённое слово в запросе (только чтение)'}
    if FOREIGN_TABLES.search(sql):
        return {'error': 'в запросе таблица другого приложения'}
    if ';' in sql:
        return {'error': 'разрешена только одна инструкция'}
    if not re.search(r'\blimit\b', low):
        sql = sql + ' LIMIT %d' % int(limit)
    try:
        conn = sqlite3.connect('file:%s?mode=ro' % DB_PATH, uri=True, timeout=5.0)
    except sqlite3.Error as e:
        return {'error': 'база недоступна: %s' % e}
    started = time.monotonic()

    def _watchdog():
        return 1 if (time.monotonic() - started) * 1000 > SQL_DEADLINE_MS else 0

    try:
        conn.row_factory = sqlite3.Row
        conn.set_progress_handler(_watchdog, 20000)
        cur = conn.execute(sql)
        # fetchall() вытаскивал в память ВЕСЬ результат: запрос с большим LIMIT ронял процесс.
        # Берём не больше разрешённого числа строк.
        _cap = max(1, int(limit or MAX_SQL_ROWS))
        rows = cur.fetchmany(_cap)
        cols = [d[0] for d in (cur.description or [])]
    except sqlite3.Error as e:
        return {'error': 'SQL: %s' % e}
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass
    out = []
    for r in rows[:limit]:
        item = {}
        for c in cols:
            v = r[c]
            if isinstance(v, str) and len(v) > 120:
                v = v[:120] + '…'
            item[c] = v
        out.append(item)
    return {'columns': cols, 'rows': out, 'count': len(out), 'truncated': len(rows) > limit, 'sql': sql}


# ───────────────────────────────── вызов модели ─────────────────────────────────
def _key():
    return (os.environ.get('OPENCODE_GO_API_KEY') or '').strip()


def go_chat(messages, model, max_tokens=MAX_TOKENS, timeout=70, temperature=0.3):
    """Один вызов модели через подписку OpenCode Go. Бросает RuntimeError с понятной причиной."""
    key = _key()
    if not key:
        raise RuntimeError('нет OPENCODE_GO_API_KEY')
    resp = requests.post(
        GO_URL,
        headers={
            'Authorization': 'Bearer %s' % key,
            'Content-Type': 'application/json',
            'User-Agent': 'torostore-analyst/1.0',
            # без этого заголовка шлюз opencode-go отвечает 400 MissingSessionID
            'x-opencode-session': 'torostore-analyst-' + uuid.uuid4().hex[:16],
        },
        json={'model': model, 'messages': messages, 'max_tokens': max_tokens, 'temperature': temperature},
        timeout=timeout,
    )
    if resp.status_code != 200:
        raise RuntimeError('модель %s: HTTP %s %s' % (model, resp.status_code, resp.text[:160]))
    data = resp.json()
    choice = (data.get('choices') or [{}])[0]
    msg = choice.get('message') or {}
    return {'text': (msg.get('content') or '').strip(),
            'reasoning': msg.get('reasoning_content') or '',
            'finish': choice.get('finish_reason') or '',
            'model': data.get('model') or model,
            'usage': data.get('usage') or {}}


def models_note():
    return {'chain': list(MODEL_CHAIN), 'key_present': bool(_key())}


# ─────────────────────────── снимок метрик для модели ───────────────────────────
def metrics_for_model(payload):
    """Компактный снимок метрик: только то, что нужно аналитику, без служебных ключей."""
    keep = (
        'positions_total', 'in_stock_n', 'sold_n', 'total_revenue', 'cost_sold', 'total_profit',
        'opex_total', 'ads_total', 'profit_net', 'total_cost', 'cost_unsold', 'total_cost_price',
        'total_invested', 'total_projected', 'projected_sold', 'projected_unsold', 'global_ads',
        'gross_margin_pct', 'net_margin_pct', 'markup_pct', 'sell_through_pct', 'turnover_90d',
        'roi_pct', 'stock_avg_age', 'oldest_days', 'days_to_sell_avg', 'days_to_sell_median',
        'discount_avg', 'cogs_90d', 'sold_30d_n', 'sold_30d_revenue', 'sold_30d_margin',
        'aged_60_n', 'aged_60_value', 'aged_90_n', 'aged_90_value', 'dead_n', 'dead_value',
        'buys_total', 'favs_total', 'views_total', 'views_per_item', 'top_views', 'top_views_title',
        'visits_today', 'visitors_today', 'online_now', 'conversion_pct',
        'age_buckets', 'cat_stats', 'categories', 'sizes', 'months', 'sales_daily', 'prev_cmp',
        'nocost_items', 'expense_cats', 'todo',
    )
    snap = {}
    for k in keep:
        if k in payload:
            snap[k] = payload[k]
    return snap


# ─────────────────────── себестоимость склада по возрасту (канон) ───────────────────────
# Замер: без доли доставки партии сумма склада даёт 397 637 ₽, с долей — 443 206 ₽, то есть ровно
# cost_unsold дашборда. Поэтому любой расчёт себестоимости обязан включать долю доставки.
_COST_EXPR = ("p.cost_price + COALESCE(p.avito_cost,0) + COALESCE(p.repair_cost,0) "
              "+ COALESCE(p.additional_cost,0) + COALESCE(sb.delivery_cost,0)*1.0/"
              "MAX(1,(SELECT COUNT(*) FROM stone_product q WHERE q.supply_batch_id=p.supply_batch_id))")
_AGE_EXPR = "CAST(julianday('now')-julianday(p.created_at) AS INT)"
STOCK_COST_SQL = ("SELECT CASE WHEN age<=60 THEN 'young' WHEN age<=90 THEN 'mid' ELSE 'old' END band, "
                  "COUNT(*) n, ROUND(SUM(cost)) cost, ROUND(SUM(price)) retail FROM ("
                  "SELECT p.price, " + _COST_EXPR + " AS cost, " + _AGE_EXPR + " age "
                  "FROM stone_product p LEFT JOIN supply_batch sb ON sb.id=p.supply_batch_id "
                  "WHERE p.is_active=1) GROUP BY band")
DEAD_COST_SQL = ("SELECT COUNT(*) n, ROUND(SUM(cost)) cost, ROUND(SUM(price)) retail FROM ("
                 "SELECT p.price, " + _COST_EXPR + " AS cost, " + _AGE_EXPR + " age, "
                 "COALESCE(p.views,0) v FROM stone_product p "
                 "LEFT JOIN supply_batch sb ON sb.id=p.supply_batch_id WHERE p.is_active=1) "
                 "WHERE age>60 AND v<20")


def _bands():
    """Себестоимость и ценник склада по возрасту. Если SQL не прошёл — None, советы откатятся на ценник."""
    res = readonly_sql(STOCK_COST_SQL)
    if res.get('error'):
        logger.warning('dash_analyst: склад по возрасту не посчитался: %s', res['error'])
        return {}
    return {str(r.get('band')): r for r in (res.get('rows') or [])}


def _dead_seg():
    res = readonly_sql(DEAD_COST_SQL)
    if res.get('error'):
        logger.warning('dash_analyst: мёртвый сегмент не посчитался: %s', res['error'])
        return {}
    return (res.get('rows') or [{}])[0]


# ─────────────────────── советы вкладки (без модели, мгновенно) ───────────────────────
def _money(v):
    try:
        return '{:,.0f}'.format(float(v)).replace(',', ' ')
    except (TypeError, ValueError):
        return '0'


def advice_cards(payload):
    """Правила по каноничным метрикам: что делать. Никакой модели — мгновенно и всегда верно."""
    p = payload or {}
    cards = []

    def num(k, d=0):
        try:
            return float(p.get(k, d) or 0)
        except (TypeError, ValueError):
            return 0.0

    # 1. Деньги лежат в старом складе (себестоимость считаем по канону с долей доставки партии)
    bnd, dead = _bands(), _dead_seg()
    mid_, old_ = bnd.get('mid') or {}, bnd.get('old') or {}
    stale_n = int((mid_.get('n') or 0) + (old_.get('n') or 0))
    stale_cost = float((mid_.get('cost') or 0) + (old_.get('cost') or 0))
    stale_retail = float((mid_.get('retail') or 0) + (old_.get('retail') or 0))
    a90n, a90v = int(num('aged_90_n')), num('aged_90_value')
    if stale_n >= 3 and stale_cost:
        cards.append({
            'level': 'warn',
            'title': 'Замороженные деньги',
            'value': '%s ₽ себестоимости' % _money(stale_cost),
            'why': '%d позиций старше 60 дней: себестоимость %s ₽, ценник %s ₽. Из них %d старше 90 дней — '
                   '%s ₽ себестоимости. Всего в непроданном складе %s ₽, средний возраст %d дней.' % (
                       stale_n, _money(stale_cost), _money(stale_retail),
                       int(old_.get('n') or a90n), _money(old_.get('cost') or 0),
                       _money(num('cost_unsold')), int(num('stock_avg_age'))),
            'action': 'Решить по цене: 61–90 дней — скидка 15–20%, старше 90 — 25–30% или лотом.',
            'seg': 'aged60', 'seg_title': 'Старше 60 дней',
        })
    elif a90n >= 3 and a90v:
        cards.append({
            'level': 'warn',
            'title': 'Замороженные деньги',
            'value': '%d позиций старше 90 дней' % a90n,
            'why': 'Их ценник %s ₽ (это розничная стоимость, не себестоимость). Всего в непроданном '
                   'складе %s ₽ себестоимости, средний возраст %d дней.' % (
                       _money(a90v), _money(num('cost_unsold')), int(num('stock_avg_age'))),
            'action': 'Пройтись по списку и решить по цене: 25–30% или лотом.',
            'seg': 'aged60', 'seg_title': 'Старше 60 дней',
        })

    # 2. Склад без интереса
    dn, dv = int(num('dead_n') or dead.get('n') or 0), num('dead_value')
    if dn >= 3:
        d_cost, d_retail = float(dead.get('cost') or 0), float(dead.get('retail') or dv)
        cards.append({
            'level': 'warn',
            'title': 'Товар без интереса',
            'value': '%d позиций' % dn,
            'why': 'Старше 60 дней и меньше 20 просмотров: покупатель их просто не видит. '
                   'Себестоимость %s ₽ при ценнике %s ₽.' % (
                       _money(d_cost) if d_cost else '—', _money(d_retail)),
            'action': 'Переснять фото и переписать заголовок, а если не поможет — снижать цену агрессивно.',
            'seg': 'dead', 'seg_title': 'Мало интереса',
        })

    # 3. Себестоимость не заполнена — маржа врёт
    nc = p.get('nocost_items') or []
    if nc:
        sold_nc = len([x for x in nc if x.get('is_sold')])
        cards.append({
            'level': 'warn',
            'title': 'Себестоимость не заполнена',
            'value': '%d позиций' % len(nc),
            'why': 'Без себестоимости маржа и чистая прибыль по этим позициям недостоверны. '
                   'Из них уже продано: %d.' % sold_nc,
            'action': 'Заполнить себестоимость — от неё зависят все расчёты бизнеса.',
            'seg': 'nocost', 'seg_title': 'Без себестоимости',
        })

    # 4. Оборачиваемость запаса
    turn, st = num('turnover_90d'), num('sell_through_pct')
    if turn and turn < 0.6:
        cards.append({
            'level': 'idea',
            'title': 'Склад оборачивается медленно',
            'value': '%.2f×/90 дней' % turn,
            'why': 'Продано %s%% закупленного, средний возраст позиции %d дней. Ориентир для ресейла — 0,8–1,0× '
                   'за квартал: быстрее оборот — больше денег на новых поставках.' % (_money(st), int(num('stock_avg_age'))),
            'action': 'Сузить ассортимент до ходовых категорий и размеров, не добирать «на всякий случай».',
        })

    # 5. Лучшая категория — брать больше
    cats = [c for c in (p.get('cat_stats') or []) if (c.get('margin') or 0) > 0]
    if cats:
        best = max(cats, key=lambda c: (c.get('margin') or 0))
        cards.append({
            'level': 'idea',
            'title': 'Лучшая категория по деньгам',
            'value': str(best.get('name') or '—'),
            'why': 'Принесла %s ₽ маржи на %d продажах, распродано %s%% закупленного.' % (
                _money(best.get('margin')), int(best.get('sold') or 0), _money(best.get('st_pct'))),
            'action': 'В следующую поставку брать её шире — по ходовым размерам.',
        })

    # 6. Категория-балласт
    weak = [c for c in cats if (c.get('st_pct') or 0) < 45 and (c.get('stock') or 0) >= 3]
    if weak:
        w = min(weak, key=lambda c: (c.get('st_pct') or 0))
        cards.append({
            'level': 'warn',
            'title': 'Категория застаивается',
            'value': str(w.get('name') or '—'),
            'why': 'Распродано всего %s%%, в наличии %d позиций — деньги стоят.' % (
                _money(w.get('st_pct')), int(w.get('stock') or 0)),
            'action': 'В следующей поставке не брать или брать минимально; остаток распродавать со скидкой.',
        })

    # 7. Расходы
    opex, net = num('opex_total'), num('profit_net')
    if opex > 0 and net > 0:
        share = opex / net * 100
        cards.append({
            'level': 'warn' if share > 25 else 'idea',
            'title': 'Операционные расходы',
            'value': '%s ₽ (%.1f%% чистой)' % (_money(opex), share),
            'why': 'Расходы вычитаются из маржи один раз и не входят в себестоимость. '
                   'Реклама: %s ₽.' % _money(num('ads_total')),
            'action': 'Смотреть по статьям: если реклама растёт, а выручка нет — пересобрать кампанию.',
        })

    # 8. Динамика к прошлому периоду
    cmp_ = p.get('prev_cmp') or {}
    if cmp_ and cmp_.get('net_delta_pct') is not None:
        d = float(cmp_.get('net_delta_pct') or 0)
        cards.append({
            'level': 'warn' if d < 0 else 'ok',
            'title': 'Чистая к прошлому периоду',
            'value': '%+.1f%%' % d,
            'why': 'Сейчас %s ₽, было %s ₽ при выручке %s → %s ₽.' % (
                _money(cmp_.get('cur_net')), _money(cmp_.get('prev_net')),
                _money(cmp_.get('prev_rev')), _money(cmp_.get('cur_rev'))),
            'action': 'Если падение — разобрать, что просело: число продаж, средний чек или категория.',
        })

    # 9. Скидки и срок продажи
    ds, disc = num('days_to_sell_median'), num('discount_avg')
    if ds:
        cards.append({
            'level': 'ok' if disc < 5 else 'idea',
            'title': 'Скорость продажи',
            'value': '%d дней' % int(ds),
            'why': 'Средняя скидка при продаже %.1f%% — фактически товар уходит по цене.' % disc,
            'action': 'Держать цены: спешить со скидками нет причин, скидка нужна только старому складу.',
        })

    # 10. Партии с проблемами
    bad = [b for b in (p.get('batches') or [])
           if not (b.get('products_cost') or 0) and (b.get('delivery_cost') or 0)]
    if bad:
        cards.append({
            'level': 'warn',
            'title': 'Партия без товаров',
            'value': '%d шт' % len(bad),
            'why': 'У партии есть доставка %s ₽, но ни один товар к ней не привязан — расход висит в воздухе.'
                   % _money(bad[0].get('delivery_cost')),
            'action': 'Привязать товары к партии или удалить пустую, чтобы учёт закупки сходился.',
        })

    if not cards:
        cards.append({
            'level': 'ok', 'title': 'Проблем не видно',
            'value': 'Чистая %s ₽' % _money(net),
            'why': 'Склад свежий, себестоимость заполнена, расходы под контролем.',
            'action': 'Держать темп и следить за оборачиваемостью.',
        })

    order = {'warn': 0, 'idea': 1, 'ok': 2}
    cards.sort(key=lambda c: order.get(c['level'], 3))
    return cards


def advice_summary(payload, cards):
    """Одна-две строки вывода: считается правилами, без модели."""
    p = payload or {}
    try:
        net = float(p.get('profit_net') or 0)
    except (TypeError, ValueError):
        net = 0.0
    warns = [c for c in (cards or []) if c.get('level') == 'warn']
    head = 'Чистая прибыль %s ₽' % _money(net)
    if warns:
        return '%s. Главное сейчас: %s — %s.' % (head, warns[0]['title'].lower(), warns[0]['value'])
    ideas = [c for c in (cards or []) if c.get('level') == 'idea']
    if ideas:
        return '%s. Ближайший резерв: %s — %s.' % (head, ideas[0]['title'].lower(), ideas[0]['value'])
    return '%s. Критичных проблем нет.' % head


# ───────────────────────────────── чат с аналитиком ─────────────────────────────────
def _extract_sql(text):
    """Достать {"sql": "..."} из ответа модели (с разрешением ```json-обёртки)."""
    t = (text or '').strip()
    t = re.sub(r'^```(?:json)?|```$', '', t, flags=re.IGNORECASE | re.MULTILINE).strip()
    start, end = t.find('{'), t.rfind('}')
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(t[start:end + 1])
    except ValueError:
        return None
    if isinstance(obj, dict) and obj.get('sql'):
        return str(obj['sql'])
    return None


def _tidy(text):
    """Убрать markdown и разложить пункты по строкам: модель часто пишет всё одной строкой."""
    t = (text or '').replace('**', '').replace('__', '').replace('`', '')
    t = t.replace('\r\n', '\n').replace('\r', '\n')
    # Пункт «N.» переносим на новую строку, только если перед ним конец предложения —
    # иначе порежем десятичные числа и суммы (443 206 ₽. 2. → «443 206 ₽» + новый пункт).
    t = re.sub(r'([.!%₽)?])\s*(\d{1,2})\.\s+', r'\1\n\2. ', t)
    t = re.sub(r'\s*(Источники:)', r'\n\n\1', t)
    t = re.sub(r'[ \t]+\n', '\n', t)
    t = re.sub(r'\n{3,}', '\n\n', t)
    return t.strip()


def ask(question, history=None, payload=None, timeout=70, deep=False, model_chain=None):
    """Ответ аналитика на вопрос владельца. Возвращает текст, модель, источники и след запросов."""
    question = (question or '').strip()
    if not question:
        return {'error': 'пустой вопрос'}
    chain = tuple(model_chain or (DEEP_CHAIN if deep else MODEL_CHAIN))
    snap = metrics_for_model(payload if payload is not None else {})
    system = DATA_GUIDE + '\n\nСНИМОК МЕТРИК (эталон, бери числа отсюда):\n' + json.dumps(
        snap, ensure_ascii=False, separators=(',', ':'))
    messages = [{'role': 'system', 'content': system}]
    for h in (history or [])[-8:]:
        role = 'assistant' if h.get('role') == 'assistant' else 'user'
        text = (h.get('text') or '').strip()
        if text:
            messages.append({'role': role, 'content': text[:2000]})
    messages.append({'role': 'user', 'content': question})

    trace, errors, used_model = [], [], None
    started = time.monotonic()
    for step in range(MAX_STEPS):
        reply, err = None, None
        for model in chain:
            # reasoning-модели тратят большую часть бюджета на цепочку рассуждений: если ответ
            # пришёл пустым и обрезанным по лимиту — повторяем с удвоенным бюджетом, и только
            # потом уходим на следующую модель (раньше пустой ответ считался успехом и владелец
            # получал пустую строку вместо разбора).
            for budget in (MAX_TOKENS, MAX_TOKENS * 2):
                try:
                    reply = go_chat(messages, model, max_tokens=budget, timeout=timeout)
                except Exception as e:                  # noqa: BLE001 — нужен перебор моделей
                    err = str(e)[:200]
                    errors.append({'model': model, 'error': err})
                    logger.warning('dash_analyst: модель %s не ответила: %s', model, err)
                    reply = None
                    break
                if reply['text'] or _extract_sql(reply['text']):
                    break
                errors.append({'model': model, 'error': 'пустой ответ (finish=%s, бюджет %d)'
                                                       % (reply.get('finish'), budget)})
                logger.warning('dash_analyst: %s вернул пустой текст (finish=%s), бюджет %d',
                               model, reply.get('finish'), budget)
            if reply and (reply['text'] or _extract_sql(reply['text'])):
                used_model = reply['model']
                break
            reply = None
        if reply is None:
            return {'error': 'ни одна модель не ответила', 'errors': errors[-3:],
                    'ms': int((time.monotonic() - started) * 1000)}

        sql = _extract_sql(reply['text'])
        if not sql or step == MAX_STEPS - 1:
            answer = _tidy(reply['text'])
            if sql and step == MAX_STEPS - 1:
                answer = 'Не смог получить нужный срез за отведённые шаги.\n' + answer
            return {
                'answer': answer,
                'model': used_model,
                'deep': bool(deep),
                'reasoning': bool(reply.get('reasoning')),
                'steps': step + 1,
                'queries': trace,
                'ms': int((time.monotonic() - started) * 1000),
            }

        result = readonly_sql(sql)
        trace.append({'sql': result.get('sql', sql), 'rows': result.get('count', 0),
                      'error': result.get('error', '')})
        messages.append({'role': 'assistant', 'content': reply['text']})
        if result.get('error'):
            messages.append({'role': 'user', 'content': 'Ошибка запроса: %s\nДай другой SQL или ответь без него.' % result['error']})
        else:
            messages.append({'role': 'user', 'content': 'Результат SQL (%d строк):\n%s\n\nТеперь ответь владельцу обычным текстом, '
                                                        'числа бери из результата.' % (
                                                            result['count'],
                                                            json.dumps(result['rows'][:60], ensure_ascii=False, separators=(',', ':'))[:6000])})
    return {'error': 'исчерпаны шаги', 'queries': trace}
