import json
import logging
from datetime import datetime
from flask import jsonify, request
from stone.models import StoneProduct, SupplyBatch, AdExpense, VisitorLog, StonePurchaseRequest, CATEGORIES

# IP самого сервера: его запросы (мониторинг, наши проверки сайта) — не визиты.
# Без этого «визиты сегодня» были раздуты: за 24.09.2026 — 812 записей, из них 561 картинка и 326 с IP сервера.
SERVER_IP = '127.0.0.1'
from db import db
from stone.utils import get_thumbnail
from stone.middleware import admin_required
from stone.routes import stone_bp

logger = logging.getLogger(__name__)


def _safe_int(v, default=0):
    """Число из JSON: строка или мусор не должны давать 500."""
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _abc_rank(sold_all):
    """Единая разбивка проданного по ABC: A до 80% накопленной выручки, B до 95%, C — хвост.
    Возвращает (список (товар, выручка) по убыванию, класс по avito_id, общая выручка)."""
    rev_sorted = sorted(((p, (p.sold_price or p.price or 0)) for p in sold_all), key=lambda x: -x[1])
    total_rev = sum(v for _, v in rev_sorted) or 1
    cls_of = {}
    cum = 0
    for p, v in rev_sorted:
        cum += v
        share = 100.0 * cum / total_rev
        cls_of[p.avito_id] = 'A' if share <= 80 else ('B' if share <= 95 else 'C')
    return rev_sorted, cls_of, total_rev


def build_dashboard_payload():
    """Каноничные метрики дашборда. Одна точка правды: и API, и аналитик-помощник берут числа отсюда,
    чтобы в панели и в советах помощника не было двух разных расчётов одной и той же суммы."""
    batches = SupplyBatch.query.order_by(SupplyBatch.created_at.desc()).all()
    batch_ids = [b.id for b in batches]

    # Bulk fetch ALL products for ALL batches in ONE query
    products_by_batch = {}
    if batch_ids:
        all_products = StoneProduct.query.filter(
            StoneProduct.supply_batch_id.in_(batch_ids)
        ).all()
        for p in all_products:
            products_by_batch.setdefault(p.supply_batch_id, []).append(p)

    result = []
    total_cost = 0
    total_revenue = 0
    total_projected = 0
    cost_sold = 0
    cost_unsold = 0
    projected_sold = 0
    projected_unsold = 0
    total_avito = 0
    total_cost_price = 0
    # доля доставки партии на товар — нужна, чтобы маржа везде считалась по полной себестоимости
    delivery_share = {}
    for b in batches:
        products = products_by_batch.get(b.id, [])
        sold_count = sum(1 for p in products if p.status == 'sold')
        total_count = len(products)
        actual_revenue = sum(p.sold_price or p.price for p in products if p.status == 'sold')
        projected_revenue = sum(p.price or 0 for p in products)
        products_cost = sum(p.cost_price or 0 for p in products)
        total_cost_price += products_cost
        products_repair = sum(p.repair_cost or 0 for p in products)
        products_avito = sum(p.avito_cost or 0 for p in products)

        # Sold vs unsold breakdown
        b_sold_rev = 0
        b_sold_cost = 0
        for p in products:
            p_full_cost = (p.cost_price or 0) + (p.repair_cost or 0) + (p.avito_cost or 0) + (b.delivery_cost / total_count if total_count else 0)
            delivery_share[p.avito_id] = (b.delivery_cost / total_count if total_count else 0)
            p_price = p.price or 0
            if p.status == 'sold':
                cost_sold += p_full_cost
                projected_sold += p_price
                b_sold_rev += (p.sold_price or p_price)
                b_sold_cost += p_full_cost
            else:
                cost_unsold += p_full_cost
                projected_unsold += p_price

        total_avito += products_avito
        batch_total_cost = b.delivery_cost + products_cost + products_repair + products_avito
        # P8 (аудит 16.11.2026): у поставки без товаров доставка — это деньги без товара.
        # В «вложено в товар» её не кладём (иначе вложенное завышено на 7 600 ₽), но показываем отдельно.
        if total_count:
            total_cost += batch_total_cost
        else:
            total_cost += products_cost + products_repair + products_avito
        total_revenue += actual_revenue
        total_projected += projected_revenue
        result.append({
            'id': b.id, 'name': b.name,
            'delivery_cost': b.delivery_cost,
            'products_cost': products_cost, 'products_repair': products_repair,
            'products_avito': products_avito,
            'total_cost': batch_total_cost,
            'total': total_count, 'sold': sold_count,
            'projected': projected_revenue,
            'revenue': actual_revenue, 'profit': int(round(b_sold_rev - b_sold_cost)),
            'created_at': b.created_at.strftime('%d.%m.%Y'),
        })

    expenses = AdExpense.query.order_by(AdExpense.created_at.desc()).all()
    # статьи расходов: реклама — не единственная статья. Все статьи — операционные расходы:
    # вычитаются из маржи ровно один раз и в себестоимость товара НЕ входят.
    _CAT_NAMES = {'ads': 'Реклама', 'pack': 'Упаковка', 'delivery': 'Доставка клиенту',
                  'avito_fee': 'Комиссия Авито', 'other': 'Прочее'}
    _by_cat = {}
    for _e in expenses:
        _c = _e.category or 'ads'
        _by_cat[_c] = _by_cat.get(_c, 0) + (_e.amount or 0)
    expense_cats = [{'key': _k, 'name': _CAT_NAMES.get(_k, _k), 'amount': int(round(_v))}
                    for _k, _v in sorted(_by_cat.items(), key=lambda x: -x[1])]
    opex_total = sum(_by_cat.values())
    global_ads = _by_cat.get('ads', 0)
    exp_list = [{
        'id': e.id,
        'amount': e.amount,
        'note': e.note or '',
        'date': e.created_at.strftime('%d.%m.%Y'),
        'category': e.category or 'ads',
        'cat_name': _CAT_NAMES.get(e.category or 'ads', 'Прочее'),
    } for e in expenses]
    # реклама (global_ads ниже) — операционный расход: вычитается из прибыли ОДИН раз и в себестоимость не входит

    # Aggregate orphan products without loading all rows
    from sqlalchemy import func, or_
    orphan_filter = or_(StoneProduct.supply_batch_id == None, StoneProduct.supply_batch_id == 0)
    orphan_revenue = db.session.query(func.coalesce(func.sum(StoneProduct.sold_price), 0)).filter(
        orphan_filter, StoneProduct.status == 'sold'
    ).scalar() or 0
    if orphan_revenue == 0:
        orphan_revenue = db.session.query(func.coalesce(func.sum(StoneProduct.price), 0)).filter(
            orphan_filter, StoneProduct.status == 'sold'
        ).scalar() or 0
    orphan_cost = db.session.query(func.coalesce(
        func.sum(func.coalesce(StoneProduct.cost_price, 0) + func.coalesce(StoneProduct.repair_cost, 0) + func.coalesce(StoneProduct.avito_cost, 0)), 0
    )).filter(orphan_filter, StoneProduct.status == 'sold').scalar() or 0
    orphan_projected = db.session.query(func.coalesce(func.sum(StoneProduct.price), 0)).filter(orphan_filter).scalar() or 0
    total_cost += orphan_cost
    total_revenue += orphan_revenue
    total_projected += orphan_projected
    cost_sold += orphan_cost
    projected_sold += orphan_revenue
    projected_unsold += (orphan_projected - orphan_revenue)

    # --- расширенная аналитика: скорость продаж, возраст склада, просмотры, категории ---
    import statistics
    from datetime import timedelta
    now = datetime.utcnow()
    all_products = StoneProduct.query.all()
    sold_all = [p for p in all_products if p.status == 'sold']
    with_age = [p for p in all_products if p.created_at]
    stock_all = [p for p in with_age if p.status != 'sold']
    age = lambda p: (now - p.created_at).days
    days_list = [age(p) for p in stock_all]

    views_total = sum(p.views or 0 for p in all_products)
    favs_total = sum(p.favs or 0 for p in all_products)
    buys_total = sum(p.buys or 0 for p in all_products)
    top_viewed = max(all_products, key=lambda p: p.views or 0, default=None)

    s30 = [p for p in sold_all if p.sold_at and p.sold_at >= now - timedelta(days=30)]
    sold_30d_revenue = sum(p.sold_price or p.price or 0 for p in s30)
    landed = lambda p: (p.cost_price or 0) + (p.repair_cost or 0) + (p.avito_cost or 0) + delivery_share.get(p.avito_id, 0)
    sold_30d_cost = sum(landed(p) for p in s30)

    dts = [(p.sold_at - p.created_at).days for p in sold_all if p.sold_at and p.created_at]
    aged60 = [p for p in stock_all if age(p) > 60]
    aged90 = [p for p in stock_all if age(p) > 90]
    dead = [p for p in stock_all if age(p) > 60 and (p.views or 0) < 20]
    disc = [100 * (p.price - p.sold_price) / p.price for p in sold_all if p.price and p.sold_price]

    cat = {}
    for p in sold_all:
        c = cat.setdefault(p.category or '—', {'name': p.category or '—', 'revenue': 0, 'sold': 0, 'margin': 0})
        pr = p.sold_price or p.price or 0
        c['revenue'] += pr
        c['sold'] += 1
        c['margin'] += pr - landed(p)
    categories = sorted(cat.values(), key=lambda x: -x['revenue'])[:4]
    for c in categories:
        c['margin'] = int(round(c['margin']))

    # --- расходы на рекламу и чистая прибыль ПО МЕСЯЦАМ (реклама — расход, вычитается из маржи) ---
    MONTHS_RU = {'01': 'январь', '02': 'февраль', '03': 'март', '04': 'апрель', '05': 'май', '06': 'июнь',
                 '07': 'июль', '08': 'август', '09': 'сентябрь', '10': 'октябрь', '11': 'ноябрь', '12': 'декабрь'}
    months = {}
    NO_DATE_KEY = '0000-00'
    def _m(k):
        return months.setdefault(k, {'key': k, 'label': '%s %s' % (MONTHS_RU.get(k[5:7]) or k, k[:4]),
                                     'revenue': 0, 'cost': 0, 'ads': 0, 'sold': 0})
    for p in sold_all:
        # Продажи без даты (импорт из Авито 22.06.2026: пометили проданными, дату не
        # проставили) раньше молча выпадали из месяцев, и сумма месяцев не сходилась
        # с общей выручкой на 681 807 ₽. Складываем их в отдельную строку «без даты»,
        # а не выдумываем месяц.
        m = _m(p.sold_at.strftime('%Y-%m') if p.sold_at else NO_DATE_KEY)
        m['revenue'] += (p.sold_price or p.price or 0)
        m['cost'] += landed(p)
        m['sold'] += 1
    for e in expenses:
        if not e.created_at:
            continue
        _m(e.created_at.strftime('%Y-%m'))['ads'] += (e.amount or 0)
    months_by_period = []
    for k in sorted(months.keys()):
        m = months[k]
        m['revenue'] = int(round(m['revenue']))
        m['cost'] = int(round(m['cost']))
        m['margin'] = m['revenue'] - m['cost']
        m['net'] = m['margin'] - m['ads']
        m['key'] = k
        if k == NO_DATE_KEY:
            m['label'] = 'без даты (импорт)'
        months_by_period.append(m)
    # «Без даты» живёт в конце списка и не должно срезаться вместе со старыми месяцами
    # P4 (аудит 16.11.2026): 55 продаж без sold_at = 681 807 ₽. Даты не выдумываем, но показываем
    # их количество и сумму рядом со сроком продажи, чтобы выборка не выглядела полной.
    undated_sold = [p for p in sold_all if not p.sold_at]
    undated_sold_n = len(undated_sold)
    undated_sold_revenue = int(round(sum((p.sold_price or p.price or 0) for p in undated_sold)))
    _undated = [m for m in months_by_period if m['key'] == NO_DATE_KEY]
    months_by_period = [m for m in months_by_period if m['key'] != NO_DATE_KEY][-6:] + _undated

    # --- продажи по дням за 30 дней: данные для графика (рисуем SVG, а не div-полоски) ---
    _daily = {}
    for _p in sold_all:
        if _p.sold_at and _p.sold_at >= now - timedelta(days=30):
            _k = _p.sold_at.strftime('%Y-%m-%d')
            _d = _daily.setdefault(_k, {'key': _k, 'label': _p.sold_at.strftime('%d.%m'), 'n': 0, 'revenue': 0})
            _d['n'] += 1
            _d['revenue'] += (_p.sold_price or _p.price or 0)
    sales_daily = [{'label': v['label'], 'n': v['n'], 'revenue': int(round(v['revenue']))}
                   for v in sorted(_daily.values(), key=lambda x: x['key'])]

    # --- метрики эффективности (формулы как в индустрии: gross/net margin, sell-through, оборачиваемость, ROI) ---
    total_units = len(sold_all) + len(stock_all)
    sell_through = round(100 * len(sold_all) / total_units, 1) if total_units else 0
    gross_margin_pct = round(100 * (total_revenue - cost_sold) / total_revenue, 1) if total_revenue else 0
    net_margin_pct = round(100 * (total_revenue - cost_sold - opex_total) / total_revenue, 1) if total_revenue else 0
    roi_pct = round(100 * (total_revenue - cost_sold - opex_total) / (total_cost + opex_total), 1) if (total_cost + opex_total) else 0
    s90 = [p for p in sold_all if p.sold_at and p.sold_at >= now - timedelta(days=90)]
    cogs90 = sum(landed(p) for p in s90)
    # P7 (аудит 16.11.2026): раньше делили COGS 90 дней на стоимость склада СЕЙЧАС — это не оборот.
    # Средний склад = (склад 90 дней назад + склад сейчас) / 2.
    _cut = now - timedelta(days=90)
    inv_begin = sum(landed(p) for p in all_products
                    if p.created_at and p.created_at <= _cut and (not p.sold_at or p.sold_at > _cut))
    inv_avg = (inv_begin + cost_unsold) / 2
    turnover_90d = round(cogs90 / inv_avg, 2) if inv_avg else 0

    # --- категории: сколько продано / сколько стоит / скорость распродажи (sell-through) ---
    cat_stats = []
    for _c in sorted({(p.category or '—') for p in all_products}):
        _sold = [p for p in sold_all if (p.category or '—') == _c]
        _stock = [p for p in stock_all if (p.category or '—') == _c]
        _units = len(_sold) + len(_stock)
        _rev = sum(p.sold_price or p.price or 0 for p in _sold)
        cat_stats.append({
            'name': _c,
            'sold': len(_sold),
            'stock': len(_stock),
            'st_pct': round(100.0 * len(_sold) / _units, 1) if _units else 0,
            'revenue': int(round(_rev)),
            'margin': int(round(sum((p.sold_price or p.price or 0) - landed(p) for p in _sold))),
        })
    cat_stats.sort(key=lambda c: -c['revenue'])

    # --- размеры проданного: что берут чаще (подсказка для закупки) ---
    _sz = {}
    for p in sold_all:
        _k = (p.size or '—').upper()
        _sz[_k] = _sz.get(_k, 0) + 1
    sizes = [{'size': k, 'n': v} for k, v in sorted(_sz.items(), key=lambda x: -x[1])][:8]

    # --- этот месяц против прошлого: растём или стоим ---
    _m0 = datetime(now.year, now.month, 1)
    _m1 = datetime(_m0.year - 1, 12, 1) if _m0.month == 1 else datetime(_m0.year, _m0.month - 1, 1)

    def _month_stats(a, b):
        _ss = [p for p in sold_all if p.sold_at and a <= p.sold_at < b]
        _rev = sum(p.sold_price or p.price or 0 for p in _ss)
        _cost = sum(landed(p) for p in _ss)
        _ex = sum((e.amount or 0) for e in expenses if e.created_at and a <= e.created_at < b)
        return int(round(_rev)), int(round(_rev - _cost - _ex)), len(_ss)

    _cur = _month_stats(_m0, now + timedelta(days=1))
    _prev = _month_stats(_m1, _m0)
    # P5 (аудит 16.11.2026): 16 ноября против полного октября давало «−52%» и читалось как падение.
    # Добавляем честное сравнение день-в-день: 1–16 ноября против 1–16 октября.
    _elapsed = (now - _m0)
    _prev_same_end = min(_m1 + _elapsed, _m0)
    _prev_same = _month_stats(_m1, _prev_same_end)
    prev_cmp = {
        'cur_rev': _cur[0], 'cur_net': _cur[1], 'cur_n': _cur[2],
        'prev_rev': _prev[0], 'prev_net': _prev[1], 'prev_n': _prev[2],
        'rev_delta_pct': round(100.0 * (_cur[0] - _prev[0]) / _prev[0], 1) if _prev[0] else 0,
        'net_delta_pct': round(100.0 * (_cur[1] - _prev[1]) / abs(_prev[1]), 1) if _prev[1] else 0,
        # сравнение день-в-день (1..N текущего месяца против 1..N прошлого)
        'prev_rev_same': _prev_same[0], 'prev_net_same': _prev_same[1], 'prev_n_same': _prev_same[2],
        'rev_delta_same_pct': round(100.0 * (_cur[0] - _prev_same[0]) / _prev_same[0], 1) if _prev_same[0] else 0,
        'net_delta_same_pct': round(100.0 * (_cur[1] - _prev_same[1]) / abs(_prev_same[1]), 1) if _prev_same[1] else 0,
        'cur_partial': now.day < 28,
        'cur_day': now.day,
    }

    # --- корзины возраста склада (aging buckets — как в складских отчётах) ---
    age_buckets = [
        {'label': 'до 30 дней', 'n': 0, 'value': 0},
        {'label': '31–60 дней', 'n': 0, 'value': 0},
        {'label': '61–90 дней', 'n': 0, 'value': 0},
        {'label': 'больше 90', 'n': 0, 'value': 0},
    ]
    for p in stock_all:
        a0 = age(p)
        i = 0 if a0 <= 30 else (1 if a0 <= 60 else (2 if a0 <= 90 else 3))
        age_buckets[i]['n'] += 1
        age_buckets[i]['value'] += (p.price or 0)

    # --- «что сделать сейчас»: короткий список действий, собранный из реальных данных ---
    no_cost_prods = [p for p in all_products if not (p.cost_price or 0)]
    no_cost_sold = [p for p in no_cost_prods if not p.is_active]
    nobatch_prods = [p for p in stock_all if not p.supply_batch_id]
    # список для правки прямо в дашборде: у кого нет себестоимости (в продаже и проданные).
    # Маржа по ним неверна, поэтому это не отчёт, а рабочая форма.
    nocost_items = [{
        'avito_id': p.avito_id,
        'title': p.title or '',
        'size': p.size or '',
        'category': p.category or '',
        'price': p.price or 0,
        'sold_price': p.sold_price or 0,
        'days': age(p),
        'is_sold': not p.is_active,
        'repair': p.repair_cost or 0,
        'avito': p.avito_cost or 0,
    } for p in sorted(no_cost_prods, key=lambda x: (x.is_active, -age(x)))][:60]
    empty_batches = [b for b in batches if not products_by_batch.get(b.id)]
    empty_delivery = sum((b.delivery_cost or 0) for b in empty_batches)
    todo = []
    if aged60:
        todo.append({'seg': 'aged60', 'title': 'Снизить цену',
                     'text': '%d позиций старше 60 дней · заморожено %s ₽' % (len(aged60), int(round(sum(p.price or 0 for p in aged60)))),
                     'count': len(aged60)})
    if dead:
        todo.append({'seg': 'dead', 'title': 'Мало интереса',
                     'text': '%d позиций старше 60 дней и меньше 20 просмотров' % len(dead), 'count': len(dead)})
    if undated_sold_n:
        todo.append({'seg': 'undated', 'title': 'Проставить даты продаж',
                     'text': '%d продаж без даты на %s ₽ — месячные графики и срок продажи неполные' % (
                         undated_sold_n, '{:,}'.format(undated_sold_revenue).replace(',', ' ')),
                     'count': undated_sold_n})
    if no_cost_prods:
        _txt = '%d позиций без себестоимости — маржа по ним неверна' % len(no_cost_prods)
        if no_cost_sold:
            _txt += ' (%d уже проданы, задним числом не восстановить)' % len(no_cost_sold)
        todo.append({'seg': 'nocost', 'title': 'Заполнить себестоимость', 'text': _txt,
                     'count': len(no_cost_prods)})
    if nobatch_prods:
        todo.append({'seg': 'nobatch', 'title': 'Привязать к поставке',
                     'text': '%d позиций в продаже без поставки — доставка партии не входит в их себестоимость' % len(nobatch_prods),
                     'count': len(nobatch_prods)})
    if empty_delivery:
        names = ', '.join((b.name.split(' от ')[0] or ('Поставка #%d' % b.id)) for b in empty_batches[:3])
        todo.append({'seg': 'all', 'title': 'Привязать товары к поставке',
                     'text': '%s ₽ доставки не привязано к товарам (%s)' % (int(round(empty_delivery)), names),
                     'count': len(empty_batches)})

    # визиты и вовлечённость (та же логика, что в admin_stats)
    from sqlalchemy import func as _func
    today_start = datetime(now.year, now.month, now.day)
    try:
        # только реальные просмотры страниц: без картинок/статики и без запросов самого сервера
        # (иначе «визиты» раздуты в разы — в сентябре 2026 было 812 записей, из них 561 картинка и 326 с IP сервера)
        vq = db.session.query(VisitorLog).filter(
            ~VisitorLog.path.like('/stone/media/%'),
            ~VisitorLog.path.like('/static/%'),
            ~VisitorLog.path.like('/si-%'),
            VisitorLog.ip != SERVER_IP,
        )
        visits_today = vq.filter(VisitorLog.created_at >= today_start).count()
        visitors_today = len({r.ip for r in vq.filter(VisitorLog.created_at >= today_start).with_entities(VisitorLog.ip)})
        online_now = len({r.ip for r in vq.filter(VisitorLog.created_at >= now - timedelta(minutes=5)).with_entities(VisitorLog.ip)})
        webapp_today = vq.filter(VisitorLog.created_at >= today_start, VisitorLog.source == 'webapp').count()
    except Exception:
        logger.warning('visitor stats failed', exc_info=True)
        visits_today = visitors_today = online_now = webapp_today = 0
    # P3 (аудит 16.11.2026): раньше «конверсия» = продано / просмотры товаров (133/6335 = 2,1%) —
    # это не конверсия, а «продаж на 100 просмотров товаров». Считаем по уникальным посетителям:
    # за 30 дней (основная) и за всё время (справочная).
    sold_per_views = round(len(sold_all) / views_total * 100, 1) if views_total else 0
    visitors_30d = 0
    try:
        vq30 = db.session.query(VisitorLog.ip).filter(
            ~VisitorLog.path.like('/stone/media/%'),
            ~VisitorLog.path.like('/static/%'),
            ~VisitorLog.path.like('/si-%'),
            VisitorLog.ip != SERVER_IP,
            VisitorLog.created_at >= now - timedelta(days=30),
        )
        visitors_30d = len({r[0] for r in vq30})
    except Exception:
        logger.warning('visitors 30d failed', exc_info=True)
    conversion_30d = round(len(s30) / visitors_30d * 100, 1) if visitors_30d else 0
    try:
        vq_all = db.session.query(VisitorLog.ip).filter(
            ~VisitorLog.path.like('/stone/media/%'),
            ~VisitorLog.path.like('/static/%'),
            ~VisitorLog.path.like('/si-%'),
            VisitorLog.ip != SERVER_IP,
        )
        visitors_all = len({r[0] for r in vq_all})
    except Exception:
        visitors_all = 0
    conversion_all = round(len(sold_all) / visitors_all * 100, 1) if visitors_all else 0

    # --- Пакет 3 (16.11.2026): ABC-анализ по выручке и теплокарта категория × размер ---
    _rev_sorted, _abc_cls_of, _total_rev = _abc_rank(sold_all)
    abc = {'A': {'n': 0, 'rev': 0}, 'B': {'n': 0, 'rev': 0}, 'C': {'n': 0, 'rev': 0}}
    for p, v in _rev_sorted:
        cls = _abc_cls_of[p.avito_id]
        abc[cls]['n'] += 1
        abc[cls]['rev'] += v
    abc_stats = [{
        'cls': k,
        'n': abc[k]['n'],
        'rev': int(round(abc[k]['rev'])),
        'share_pct': round(100.0 * abc[k]['rev'] / _total_rev, 1),
        'items_pct': round(100.0 * abc[k]['n'] / max(1, len(sold_all)), 1),
    } for k in ('A', 'B', 'C')]
    # сумма долей после округления должна быть ровно 100% — остаток отдаём C
    _ip = round(abc_stats[0]['items_pct'] + abc_stats[1]['items_pct'], 1)
    abc_stats[2]['items_pct'] = round(100.0 - _ip, 1)
    abc_top = [{
        'avito_id': p.avito_id, 'title': p.title or '', 'size': p.size or '',
        'price': int(round(v)), 'profit': int(round(v - landed(p))),
    } for p, v in _rev_sorted[:10]]

    _SIZES = ['S', 'M', 'L', 'XL', 'XXL', 'XXXL']
    def _size_key(raw):
        k = (raw or '').upper().replace(' ', '')
        if k in _SIZES:
            return k
        for base in ('XXXL', 'XXL', 'XL', 'L', 'M', 'S'):
            if k.startswith(base):
                return base
        return '—'
    _hm = {}
    for p in all_products:
        c = p.category or '—'
        z = _size_key(p.size)
        cell = _hm.setdefault(c, {}).setdefault(z, {'sold': 0, 'stock': 0, 'value': 0})
        if p.status == 'sold':
            cell['sold'] += 1
        else:
            cell['stock'] += 1
            cell['value'] += (p.price or 0)
    _hm_sizes = _SIZES + ['—']
    heatmap = [{
        'cat': c,
        'cells': [{'size': z, **(_hm[c].get(z) or {'sold': 0, 'stock': 0, 'value': 0})} for z in _hm_sizes],
        'sold': sum(v['sold'] for v in _hm[c].values()),
        'stock': sum(v['stock'] for v in _hm[c].values()),
    } for c in sorted(_hm.keys(), key=lambda c: -(sum(v['sold'] for v in _hm[c].values())))]
    heatmap_sizes = _hm_sizes

    return {
        'batches': result,
        'global_ads': global_ads,
        'expenses': exp_list,
        'total_cost': int(round(total_cost)),
        'total_revenue': total_revenue,
        'total_projected': total_projected,
        # gross-маржа = выручка факт − себестоимость ПРОДАННОГО (товар + доставка + ремонт + авито).
        # Раньше здесь было total_revenue − total_cost, где total_cost — стоимость ВСЕГО склада
        # (включая непроданное) и ещё и реклама: прибыль получалась заниженной в разы.
        'total_profit': int(round(total_revenue - cost_sold)),
        'ads_total': global_ads,
        'opex_total': int(round(opex_total)),
        'unallocated_delivery': int(round(empty_delivery)),
        'expense_cats': expense_cats,
        'exp_list': exp_list,
        'profit_net': int(round(total_revenue - cost_sold - opex_total)),
        'total_invested': int(round(total_cost + opex_total)),
        'cost_sold': int(cost_sold),
        'cost_unsold': int(cost_unsold),
        'projected_sold': int(projected_sold),
        'projected_unsold': int(projected_unsold),
        # P1/P2 (аудит 16.11.2026): «наценка» считалась как ВСЕ позиции по текущим ценам ÷ вложенное —
        # в числитель попадали уже проданные вещи, цифра была завышена (76% вместо 88,9% на склад).
        # Теперь честная наценка склада: (ценники склада − себестоимость склада) ÷ себестоимость склада.
        'markup_pct': int(round((projected_unsold - cost_unsold) / cost_unsold * 100)) if cost_unsold else 0,
        'markup_sold_pct': int(round((total_revenue - cost_sold) / cost_sold * 100)) if cost_sold else 0,
        'projected_stock': int(round(projected_unsold)),
        'total_cost_price': int(total_cost_price),
        # расширенная аналитика
        'positions_total': len(all_products),
        'in_stock_n': len(stock_all),
        'sold_n': len(sold_all),
        'views_total': views_total,
        'favs_total': favs_total,
        'buys_total': buys_total,
        'views_per_item': round(views_total / len(all_products), 1) if all_products else 0,
        'top_views_title': (top_viewed.title or '') if top_viewed else '',
        'top_views': (top_viewed.views or 0) if top_viewed else 0,
        'sold_30d_n': len(s30),
        'sold_30d_revenue': sold_30d_revenue,
        'sold_30d_margin': int(round(sold_30d_revenue - sold_30d_cost)),
        'days_to_sell_avg': round(statistics.mean(dts)) if dts else 0,
        'days_to_sell_median': round(statistics.median(dts)) if dts else 0,
        'days_sample': len(dts),
        'undated_sold_n': undated_sold_n,
        'undated_sold_revenue': undated_sold_revenue,
        'stock_avg_age': round(statistics.mean(days_list)) if days_list else 0,
        'oldest_days': max(days_list) if days_list else 0,
        'aged_60_n': len(aged60),
        'aged_60_value': sum(p.price or 0 for p in aged60),
        'aged_90_n': len(aged90),
        'dead_n': len(dead),
        'dead_value': sum(p.price or 0 for p in dead),
        'discount_avg': round(statistics.mean(disc), 1) if disc else 0,
        'categories': categories,
        'months': months_by_period,
        'sales_daily': sales_daily,
        'sell_through_pct': sell_through,
        'gross_margin_pct': gross_margin_pct,
        'net_margin_pct': net_margin_pct,
        'roi_pct': roi_pct,
        'turnover_90d': turnover_90d,
        'inv_begin_90d': int(round(inv_begin)), 'inv_avg_90d': int(round(inv_avg)),
        'cogs_90d': int(round(cogs90)),
        'age_buckets': age_buckets,
        'cat_stats': cat_stats,
        'nocost_items': nocost_items,
        'sizes': sizes,
        'prev_cmp': prev_cmp,
        'todo': todo,
        'abc': abc_stats,
        'abc_top': abc_top,
        'heatmap': heatmap,
        'heatmap_sizes': heatmap_sizes,
        'visits_today': visits_today,
        'visitors_today': visitors_today,
        'online_now': online_now,
        'webapp_today': webapp_today,
        'conversion_pct': conversion_30d,          # P3: по уникальным посетителям за 30 дней
        'conversion_all_pct': conversion_all,      # справочно: за всё время
        'sold_per_views_pct': sold_per_views,      # прежняя метрика, но под честным именем
        'visitors_30d': visitors_30d,
        'visitors_all': visitors_all,
    }


def build_period_summary(period):
    """Пакет 1 (16.11.2026): сводка за выбранный период + сравнение с равным прошлым отрезком.

    period: '7' | '30' | '90' | 'month' | 'all'
    Возвращает суммы по проданному (выручка, себестоимость с долей доставки, расходы, чистая),
    количество продаж, средний чек, посетителей и конверсию, плюс те же цифры за предыдущий
    равный отрезок — из них фронт считает дельты. Плюс список проданных позиций за период
    (для клика по плитке) и дневную серию для спарклайна.
    """
    from datetime import datetime as _dt, timedelta as _td
    from sqlalchemy import func as _f
    from stone.models import SupplyBatch, AdExpense
    now = _dt.utcnow()
    if period == 'month':
        start = _dt(now.year, now.month, 1)
        label = 'этот месяц'
        prev_start = _dt(start.year - 1, 12, 1) if start.month == 1 else _dt(start.year, start.month - 1, 1)
        # честное сравнение: тот же отрезок прошлого месяца (1–16 к 1–16), а не полный месяц
        prev_end = min(prev_start + (now - start), start)
    elif period == 'all':
        first = db.session.query(_f.min(StoneProduct.created_at)).scalar()
        start = first or _dt(2020, 1, 1)
        label = 'всё время'
        prev_start = prev_end = None
    else:
        days = int(period)
        start = now - _td(days=days)
        label = 'последние %d дн' % days
        prev_end = start
        prev_start = start - _td(days=days)

    # доля доставки партии на товар (как в дашборде)
    _counts = dict(db.session.query(StoneProduct.supply_batch_id, _f.count(StoneProduct.id))
                   .filter(StoneProduct.supply_batch_id.isnot(None)).group_by(StoneProduct.supply_batch_id).all())
    _deliv = {b.id: (b.delivery_cost or 0) for b in SupplyBatch.query.all()}

    def _landed(p):
        n = _counts.get(p.supply_batch_id, 0)
        share = (_deliv.get(p.supply_batch_id, 0) / n) if n else 0
        return (p.cost_price or 0) + (p.repair_cost or 0) + (p.avito_cost or 0) + share

    def _sold_between(a, b, include_undated=False):
        q = StoneProduct.query.filter(StoneProduct.status == 'sold')
        if include_undated:
            # «всё время»: продажи без даты тоже наши — иначе сумма не сходится с общей выручкой
            return q.all()
        if a is not None:
            q = q.filter(StoneProduct.sold_at.isnot(None), StoneProduct.sold_at >= a)
        if b is not None:
            q = q.filter(StoneProduct.sold_at < b)
        return q.all()

    def _sums(rows, a, b):
        revenue = sum((p.sold_price or p.price or 0) for p in rows)
        cost = sum(_landed(p) for p in rows)
        eq = AdExpense.query
        if a is not None:
            eq = eq.filter(AdExpense.created_at >= a)
        if b is not None:
            eq = eq.filter(AdExpense.created_at < b)
        expenses = sum((e.amount or 0) for e in eq.all())
        # посетители за период
        vq = db.session.query(VisitorLog.ip).filter(
            ~VisitorLog.path.like('/stone/media/%'),
            ~VisitorLog.path.like('/static/%'),
            ~VisitorLog.path.like('/si-%'),
            VisitorLog.ip != SERVER_IP,
        )
        if a is not None:
            vq = vq.filter(VisitorLog.created_at >= a)
        if b is not None:
            vq = vq.filter(VisitorLog.created_at < b)
        visitors = len({r[0] for r in vq})
        visits = vq.count()
        # сколько дней периода вообще есть в логе посещений (в ноябре был разрыв 2–13)
        _days = db.session.query(_f.count(_f.distinct(_f.strftime('%Y-%m-%d', VisitorLog.created_at)))).filter(
            ~VisitorLog.path.like('/stone/media/%'),
            ~VisitorLog.path.like('/static/%'),
            ~VisitorLog.path.like('/si-%'),
            VisitorLog.ip != SERVER_IP,
        )
        if a is not None:
            _days = _days.filter(VisitorLog.created_at >= a)
        if b is not None:
            _days = _days.filter(VisitorLog.created_at < b)
        visits_days = int(_days.scalar() or 0)
        if a is not None and b is not None:
            period_days = max(1, (b - a).days)
        else:
            _first_v = db.session.query(_f.min(VisitorLog.created_at)).scalar()
            period_days = max(1, (b - _first_v).days) if (b and _first_v) else 1
        # заявки за период: считаем уникальные chat_id (повторные нажатия кнопки дают дубли)
        rq = db.session.query(StonePurchaseRequest.chat_id)
        if a is not None:
            rq = rq.filter(StonePurchaseRequest.created_at >= a)
        if b is not None:
            rq = rq.filter(StonePurchaseRequest.created_at < b)
        requests = len({r[0] for r in rq})
        n = len(rows)
        net = revenue - cost - expenses
        return {
            'revenue': int(round(revenue)), 'cost': int(round(cost)), 'expenses': int(round(expenses)),
            'net': int(round(net)), 'n': n,
            'avg_check': int(round(revenue / n)) if n else 0,
            'visitors': visitors, 'visits': visits, 'requests': requests,
            'visits_days': visits_days, 'period_days': period_days,
            'visits_complete': visits_days >= 0.7 * period_days,
            'conversion': round(100.0 * n / visitors, 1) if visitors else 0,
            'v2r': round(100.0 * requests / visitors, 1) if visitors else 0,
            'r2s': round(100.0 * n / requests, 1) if requests else 0,
        }

    rows = _sold_between(start, now, include_undated=(period == 'all'))
    cur = _sums(rows, start, now)
    if prev_start is not None:
        prev = _sums(_sold_between(prev_start, prev_end), prev_start, prev_end)
    else:
        prev = {'revenue': 0, 'cost': 0, 'expenses': 0, 'net': 0, 'n': 0, 'avg_check': 0,
                'visitors': 0, 'visits': 0, 'requests': 0, 'conversion': 0, 'v2r': 0, 'r2s': 0,
                'visits_days': 0, 'period_days': 0, 'visits_complete': True}

    def _delta(a, b):
        return round(100.0 * (a - b) / abs(b), 1) if b else 0

    cur['delta'] = {k: _delta(cur[k], prev[k]) for k in ('revenue', 'net', 'n', 'avg_check', 'visitors', 'conversion', 'requests', 'visits')}

    # дневная серия выручки для спарклайна (не длиннее 90 точек)
    ser = {}
    for p in rows:
        if not p.sold_at:
            continue
        k = p.sold_at.strftime('%Y-%m-%d')
        ser[k] = ser.get(k, 0) + (p.sold_price or p.price or 0)
    keys = sorted(ser.keys())
    if len(keys) > 90:
        keys = keys[-90:]
    series = [{'d': k, 'v': int(round(ser[k]))} for k in keys]

    items = []
    for p in sorted(rows, key=lambda x: (x.sold_at or _dt(1970, 1, 1)), reverse=True)[:200]:
        items.append({
            'avito_id': p.avito_id, 'title': p.title or '', 'size': p.size or '',
            'price': int(round(p.sold_price or p.price or 0)),
            'cost': int(round(_landed(p))),
            'profit': int(round((p.sold_price or p.price or 0) - _landed(p))),
            'sold_at': p.sold_at.strftime('%d.%m.%y') if p.sold_at else '',
        })

    sources = []
    try:
        sq = db.session.query(VisitorLog.source, _f.count(VisitorLog.id), _f.count(_f.distinct(VisitorLog.ip))).filter(
            ~VisitorLog.path.like('/stone/media/%'),
            ~VisitorLog.path.like('/static/%'),
            ~VisitorLog.path.like('/si-%'),
            VisitorLog.ip != SERVER_IP,
        )
        if period != 'all':
            sq = sq.filter(VisitorLog.created_at >= start)
        _SRC = {'site': 'сайт', 'webapp': 'мини-апп'}
        sources = [{'source': _SRC.get(s0, s0 or 'сайт'), 'visits': int(n0), 'visitors': int(v0)}
                   for s0, n0, v0 in sq.group_by(VisitorLog.source).order_by(_f.count(VisitorLog.id).desc()).all()]
    except Exception:
        logger.warning('sources failed', exc_info=True)

    return {'period': period, 'label': label, 'cur': cur, 'prev': prev,
            'series': series, 'items': items, 'sources': sources,
            'undated_sold_n': sum(1 for p in rows if not p.sold_at)}


@stone_bp.route('/admin/api/undated')
@admin_required
def admin_api_undated():
    """Продажи без даты (импорт из Авито) — список для заполнения sold_at прямо в дашборде."""
    rows = StoneProduct.query.filter(
        StoneProduct.status == 'sold',
        db.or_(StoneProduct.sold_at.is_(None), StoneProduct.sold_at == ''),
    ).order_by(StoneProduct.created_at).all()
    items = [{
        'avito_id': p.avito_id,
        'title': p.title or '',
        'size': p.size or '',
        'price': int(round(p.sold_price or p.price or 0)),
        'created_at': p.created_at.strftime('%Y-%m-%d') if p.created_at else '',
    } for p in rows]
    return jsonify({'count': len(items), 'sum': int(round(sum(i['price'] for i in items))), 'items': items})


@stone_bp.route('/admin/api/sold-date', methods=['POST'])
@admin_required
def admin_api_sold_date():
    """Проставить дату продажи одной позиции. Принимает YYYY-MM-DD или YYYY-MM (тогда 1-е число)."""
    data = request.get_json(silent=True) or {}
    avito_id = str(data.get('avito_id') or '').strip()
    raw = str(data.get('date') or '').strip()
    if not avito_id or not raw:
        return jsonify({'error': 'нужны avito_id и date'}), 400
    try:
        if len(raw) == 7:
            dt = datetime.strptime(raw, '%Y-%m')
        else:
            dt = datetime.strptime(raw[:10], '%Y-%m-%d')
    except ValueError:
        return jsonify({'error': 'дата в формате YYYY-MM-DD или YYYY-MM'}), 400
    if dt.year < 2020 or dt > datetime.utcnow():
        return jsonify({'error': 'дата вне разумного диапазона'}), 400
    # ставим полдень, чтобы часовой пояс не сдвинул месяц
    dt = dt.replace(hour=12, minute=0, second=0, microsecond=0)
    p = StoneProduct.query.filter_by(avito_id=avito_id).first()
    if not p:
        return jsonify({'error': 'позиция не найдена'}), 404
    p.sold_at = dt
    db.session.commit()
    return jsonify({'ok': True, 'avito_id': avito_id, 'sold_at': dt.strftime('%Y-%m-%d')})


@stone_bp.route('/admin/api/period')
@admin_required
def admin_api_period():
    period = (request.args.get('period') or '30').strip()
    if period not in ('7', '30', '90', 'month', 'all'):
        period = '30'
    return jsonify(build_period_summary(period))


@stone_bp.route('/admin/api/dashboard')
@admin_required
def admin_api_dashboard():
    """Тонкая обёртка: числа считает build_dashboard_payload() — им же пользуется аналитик."""
    return jsonify(build_dashboard_payload())


@stone_bp.route('/admin/api/abc')
@admin_required
def admin_api_abc():
    """Вещи класса A/B/C, разбитые по категориям: что за вещь (фото, название, размер, цена)
    и сколько денег принесла каждая категория. Для кликабельных плиток ABC в дашборде."""
    cls = (request.args.get('cls') or 'A').strip().upper()[:1]
    if cls not in ('A', 'B', 'C'):
        return jsonify({'error': 'Неизвестный класс'}), 400
    sold_all = StoneProduct.query.filter(StoneProduct.status == 'sold').all()
    # себестоимость позиции: закупка + ремонт + авито + доля доставки её поставки
    from sqlalchemy import func
    _counts = dict(db.session.query(StoneProduct.supply_batch_id, func.count(StoneProduct.id))
                   .group_by(StoneProduct.supply_batch_id).all())
    _delivery_share = {}
    for _b in SupplyBatch.query.all():
        _n = _counts.get(_b.id) or 0
        if _n:
            _delivery_share[_b.id] = (_b.delivery_cost or 0) / _n
    rev_sorted, cls_of, total_rev = _abc_rank(sold_all)
    items = [(p, v) for p, v in rev_sorted if cls_of.get(p.avito_id) == cls]
    cls_rev = sum(v for _, v in items)
    grouped = {}
    for p, v in items:
        key = p.category or '—'
        g = grouped.setdefault(key, {
            'key': key,
            'name': CATEGORIES.get(key, key) if key != '—' else 'Без категории',
            'count': 0, 'revenue': 0, 'items': [],
        })
        g['count'] += 1
        g['revenue'] += v
        _cost = ((p.cost_price or 0) + (p.repair_cost or 0) + (p.avito_cost or 0)
                 + _delivery_share.get(p.supply_batch_id, 0))
        g['items'].append({
            'avito_id': p.avito_id,
            'title': p.title or '',
            'size': p.size or '',
            'price': int(round(v)),
            'cost': int(round(_cost)),
            'thumb': get_thumbnail(p) or '',
        })
    categories = sorted(grouped.values(), key=lambda x: -x['revenue'])
    for g in categories:
        g['revenue'] = int(round(g['revenue']))
        g['share_pct'] = round(100.0 * g['revenue'] / cls_rev, 1) if cls_rev else 0
    return jsonify({
        'cls': cls,
        'count': len(items),
        'revenue': int(round(cls_rev)),
        'share_pct': round(100.0 * cls_rev / total_rev, 1) if total_rev else 0,
        'categories': categories,
    })


@stone_bp.route('/admin/api/dashboard/segment')
@admin_required
def admin_api_dashboard_segment():
    """Список товаров для кликабельных плиток дашборда (с ценой для правки на месте).
    Отдаёт ВСЕ позиции сегмента (без обрезки), поддерживает поиск и сортировку."""
    name = request.args.get('name', '')
    q = (request.args.get('q') or '').strip().lower()
    sort = (request.args.get('sort') or '').strip()
    now = datetime.utcnow()
    ps = StoneProduct.query.all()
    days = lambda p: (now - p.created_at).days if p.created_at else 0
    instock = lambda p: p.status != 'sold'
    nocost = lambda p: not (p.cost_price or 0)

    if name == 'aged60':
        sel = [p for p in ps if instock(p) and p.created_at and days(p) > 60]
        sel.sort(key=lambda p: -days(p))
    elif name == 'aged90':
        sel = [p for p in ps if instock(p) and p.created_at and days(p) > 90]
        sel.sort(key=lambda p: -days(p))
    elif name == 'dead':
        sel = [p for p in ps if instock(p) and p.created_at and days(p) > 60 and (p.views or 0) < 20]
        sel.sort(key=lambda p: -(p.views or 0))
    elif name == 'instock':
        sel = [p for p in ps if instock(p)]
        sel.sort(key=lambda p: -days(p))
    elif name == 'sold':
        sel = [p for p in ps if p.status == 'sold']
        sel.sort(key=lambda p: -(p.sold_at.timestamp() if p.sold_at else 0))
    elif name == 'views':
        sel = sorted(ps, key=lambda p: -(p.views or 0))
    elif name == 'favs':
        sel = sorted(ps, key=lambda p: -(p.favs or 0))
    elif name == 'sold30':
        from datetime import timedelta
        sel = [p for p in ps if p.status == 'sold' and p.sold_at and p.sold_at >= now - timedelta(days=30)]
        sel.sort(key=lambda p: -(p.sold_at.timestamp() if p.sold_at else 0))
    elif name == 'nocost':
        # все позиции без себестоимости, включая проданные: по проданным маржа уже уехала
        sel = [p for p in ps if nocost(p)]
        sel.sort(key=lambda p: -days(p))
    elif name == 'nobatch':
        # в продаже, но не привязаны к поставке — доставка партии в их себестоимость не попала
        sel = [p for p in ps if instock(p) and not p.supply_batch_id]
        sel.sort(key=lambda p: -days(p))
    elif name == 'all':
        sel = sorted(ps, key=lambda p: -days(p))
    else:
        sel = []

    if q:
        sel = [p for p in sel if q in (p.title or '').lower() or q in (p.avito_id or '').lower()
               or q in (p.size or '').lower() or q in (p.category or '').lower()]

    if sort == 'price':
        sel.sort(key=lambda p: -(p.price or 0))
    elif sort == 'price_asc':
        sel.sort(key=lambda p: (p.price or 0))
    elif sort == 'views':
        sel.sort(key=lambda p: -(p.views or 0))
    elif sort == 'age':
        sel.sort(key=lambda p: -days(p))
    elif sort == 'new':
        sel.sort(key=lambda p: days(p))

    total = len(sel)
    sum_price = sum(p.price or 0 for p in sel)
    sum_cost = sum((p.cost_price or 0) + (p.repair_cost or 0) + (p.avito_cost or 0) for p in sel)
    avg_age = round(sum(days(p) for p in sel) / total) if total else 0
    items = []
    for p in sel:
        try:
            thumb = get_thumbnail(p) or ''
        except Exception:
            thumb = ''
        cost = (p.cost_price or 0) + (p.repair_cost or 0) + (p.avito_cost or 0)
        price = p.price or 0
        items.append({
            'avito_id': p.avito_id,
            'title': p.title or '',
            'price': price,
            'sold_price': p.sold_price or 0,
            'cost': cost,
            'margin': (p.sold_price or price) - cost,
            'days': days(p),
            'views': p.views or 0,
            'favs': p.favs or 0,
            'status': p.status or '',
            'is_active': bool(p.is_active),
            'batch_id': p.supply_batch_id or 0,
            'category': p.category or '',
            'size': p.size or '',
            'thumb': thumb,
        })
    return jsonify({'name': name, 'count': total, 'sum_price': sum_price, 'sum_cost': sum_cost,
                    'avg_age': avg_age, 'items': items,
                    'batches': [{'id': b.id, 'name': b.name or ('Поставка #%d' % b.id)}
                                for b in SupplyBatch.query.order_by(SupplyBatch.id).all()]})


@stone_bp.route('/admin/api/batch', methods=['POST'])
@admin_required
def admin_api_batch_create():
    data = request.json or {}
    count = SupplyBatch.query.count()
    _custom = (data.get('name') or '').strip()[:80]
    _stamp = datetime.utcnow().strftime('%d.%m.%y')
    name = (_custom + ' от ' + _stamp) if _custom else f"Поставка #{count + 1} от {_stamp}"
    b = SupplyBatch(
        name=name,
        delivery_cost=_safe_int(data.get('delivery_cost', 0)),
        notes=data.get('notes', '').strip()
    )
    db.session.add(b)
    db.session.commit()
    return jsonify({'success': True, 'id': b.id, 'name': b.name})


@stone_bp.route('/admin/api/batch/<int:batch_id>', methods=['DELETE'])
@admin_required
def admin_api_batch_delete(batch_id):
    b = SupplyBatch.query.get_or_404(batch_id)
    StoneProduct.query.filter_by(supply_batch_id=batch_id).update({'supply_batch_id': None})
    db.session.delete(b)
    db.session.commit()
    return jsonify({'success': True})


@stone_bp.route('/admin/api/batch/<int:batch_id>', methods=['POST'])
@admin_required
def admin_api_batch_update(batch_id):
    b = SupplyBatch.query.get_or_404(batch_id)
    data = request.json or {}
    if 'delivery_cost' in data:
        try:
            b.delivery_cost = int(data['delivery_cost']) or 0
        except Exception:
            pass
    db.session.commit()
    return jsonify({'success': True})


@stone_bp.route('/admin/api/batch/<int:batch_id>/link', methods=['POST'])
@admin_required
def admin_api_batch_link(batch_id):
    data = request.json or {}
    avito_ids = data.get('avito_ids', [])
    StoneProduct.query.filter(StoneProduct.avito_id.in_(avito_ids)).update(
        {'supply_batch_id': batch_id}, synchronize_session=False
    )
    db.session.commit()
    return jsonify({'success': True})


@stone_bp.route('/admin/api/batch/<int:batch_id>/products')
@admin_required
def admin_api_batch_products(batch_id):
    products = StoneProduct.query.filter_by(supply_batch_id=batch_id).order_by(StoneProduct.created_at.desc()).all()
    result = []
    for p in products:
        thumb = get_thumbnail(p)
        result.append({
            'avito_id': p.avito_id, 'title': p.title,
            'price': p.price, 'sold_price': p.sold_price or 0,
            'cost_price': p.cost_price or 0, 'repair_cost': p.repair_cost or 0,
            'avito_cost': p.avito_cost or 0, 'status': p.status or '',
            'is_active': p.is_active,
            'thumb': thumb,
        })
    return jsonify(result)


@stone_bp.route('/admin/api/ad-expense', methods=['POST'])
@admin_required
def admin_api_ad_expense_add():
    data = request.json or {}
    amount = _safe_int(data.get('amount', 0))
    if not amount:
        return jsonify({'error': 'Укажите сумму'}), 400
    note = data.get('note', '').strip()[:255]
    cat = (data.get('category') or 'ads').strip()[:32] or 'ads'
    if cat not in ('ads', 'pack', 'delivery', 'avito_fee', 'other'):
        cat = 'other'
    exp = AdExpense(amount=amount, note=note, category=cat)
    _d = (data.get('date') or '').strip()
    if _d:
        try:
            exp.created_at = datetime.strptime(_d, '%Y-%m-%d')
        except Exception:
            pass
    db.session.add(exp)
    db.session.commit()
    return jsonify({'success': True, 'id': exp.id})


@stone_bp.route('/admin/api/ad-expense/<int:expense_id>', methods=['DELETE'])
@admin_required
def admin_api_ad_expense_delete(expense_id):
    exp = AdExpense.query.get_or_404(expense_id)
    db.session.delete(exp)
    db.session.commit()
    return jsonify({'success': True})
