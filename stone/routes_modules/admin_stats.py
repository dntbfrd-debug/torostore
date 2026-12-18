import logging
import json
from flask import jsonify, request
from db import db
from stone.models import StoneChatMessage
from stone.models import StoneProduct, VisitorLog, AdExpense, SupplyBatch, CATEGORIES

# IP самого сервера: его запросы (мониторинг, наши проверки) — не визиты.
SERVER_IP = '127.0.0.1'
from stone.config import STATS_CACHE_SECONDS
from stone.middleware import admin_required
from stone import middleware as _mw
from stone.routes import stone_bp
from datetime import datetime, timedelta
from sqlalchemy import func as _func

logger = logging.getLogger(__name__)

_stats_cache = {'data': None, 'ts': None}


def _query_value(q):
    try:
        return q.scalar() or 0
    except Exception:
        return 0


@stone_bp.route('/admin/api/stats')
@admin_required
def admin_stats():
    now = datetime.utcnow()
    # Батч посещений читаем через модуль: middleware переприсваивает свой _visit_batch
    # после каждого флаша, и импортированная по значению ссылка навсегда оставалась
    # указывать на первый (уже очищенный) список — «онлайн/сегодня» недосчитывали.
    # Сам батч пишем через middleware.flush_pending_visits(): там он под своим замком
    # и словарями, а не ORM-объектами (те давали «already attached to session», 13.10.2026).
    try:
        _mw.flush_pending_visits()
    except Exception:
        pass

    if _stats_cache['data'] and _stats_cache['ts'] and (now - _stats_cache['ts']).seconds < STATS_CACHE_SECONDS:
        return jsonify(_stats_cache['data'])

    # --- Visitors helpers ---
    # Считаем только реальные просмотры страниц: без картинок/статики и без запросов самого
    # сервера (мониторинг и наши проверки). Иначе «визиты» раздуты в разы.
    _REAL = (
        ~VisitorLog.path.like('/stone/media/%'),
        ~VisitorLog.path.like('/static/%'),
        ~VisitorLog.path.like('/si-%'),
        VisitorLog.ip != SERVER_IP,
    )

    def count_ips(source, since, until=None):
        q = db.session.query(_func.count(_func.distinct(VisitorLog.ip))).filter(
            *_REAL, VisitorLog.source == source, VisitorLog.created_at >= since
        )
        if until:
            q = q.filter(VisitorLog.created_at < until)
        return _query_value(q)

    def count_views(source, since, until=None):
        q = VisitorLog.query.filter(*_REAL, VisitorLog.source == source).filter(
            VisitorLog.created_at >= since
        )
        if until:
            q = q.filter(VisitorLog.created_at < until)
        return q.count() or 0

    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    # --- Daily trend (last 7 days) ---
    daily = []
    for d in range(6, -1, -1):
        ds = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=d)
        de = ds + timedelta(days=1)
        daily.append({
            'date': ds.strftime('%d.%m'),
            'site_ips': count_ips('site', ds, de) if ds != today_start else count_ips('site', today_start),
            'wa_ips': count_ips('webapp', ds, de) if ds != today_start else count_ips('webapp', today_start),
        })

    # --- Monthly sales trend (last 6 months) ---
    monthly = []
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def _months_back(d, n):
        for _ in range(n):
            d = (d - timedelta(days=1)).replace(day=1)
        return d

    for m in range(5, -1, -1):
        ms = _months_back(month_start, m)
        me = (month_start + timedelta(days=32)).replace(day=1) if m == 0 else _months_back(month_start, m - 1)
        sold_in_month = StoneProduct.query.filter(
            StoneProduct.status == 'sold', StoneProduct.sold_at >= ms, StoneProduct.sold_at < me
        ).count()
        revenue_in_month = _query_value(
            db.session.query(_func.sum(_func.coalesce(StoneProduct.sold_price, StoneProduct.price))).filter(
                StoneProduct.status == 'sold', StoneProduct.sold_at >= ms, StoneProduct.sold_at < me
            )
        )
        monthly.append({
            'month': ms.strftime('%m.%y'),
            'ym': ms.strftime('%Y-%m'),
            'sold_count': sold_in_month,
            'revenue': revenue_in_month,
        })

    # --- Product & engagement ---
    active_prods = StoneProduct.query.filter_by(is_active=True).count()
    sold_count = StoneProduct.query.filter_by(is_active=False, status='sold').count()
    reserved_count = StoneProduct.query.filter_by(is_active=False, status='reserved').count()
    total_views = _query_value(db.session.query(_func.sum(StoneProduct.views)))
    total_favs = _query_value(db.session.query(_func.sum(StoneProduct.favs)))
    purchases = StoneChatMessage.query.filter_by(is_owner=False).distinct(StoneChatMessage.avito_id).count()
    conversion_rate = round(purchases / total_views * 100, 1) if total_views else 0

    # --- Top products ---
    top_products_db = StoneProduct.query.filter_by(is_active=True).order_by(
        (StoneProduct.views + StoneProduct.favs * 3 + StoneProduct.buys * 10).desc()
    ).limit(8).all()
    top_products = []
    for p in top_products_db:
        thumb = ''
        try:
            imgs = json.loads(p.images) if p.images else []
            thumb = imgs[0] if imgs else ''
        except Exception:
            pass
        top_products.append({
            'avito_id': p.avito_id, 'title': p.title, 'views': p.views or 0,
            'favs': p.favs or 0, 'buys': p.buys or 0, 'price': p.price, 'thumb': thumb,
        })

    # --- Top sold ---
    top_sold_db = StoneProduct.query.filter_by(status='sold').order_by(
        StoneProduct.sold_at.desc()
    ).limit(5).all()
    top_sold = []
    for p in top_sold_db:
        thumb = ''
        try:
            imgs = json.loads(p.images) if p.images else []
            thumb = imgs[0] if imgs else ''
        except Exception:
            pass
        top_sold.append({
            'avito_id': p.avito_id, 'title': p.title,
            'sold_price': p.sold_price or p.price,
            'sold_at': p.sold_at.strftime('%d.%m.%y') if p.sold_at else '',
            'thumb': thumb,
        })

    # --- Categories ---
    cats = db.session.query(StoneProduct.category, _func.count(StoneProduct.id)).filter(
        StoneProduct.is_active == True, StoneProduct.category != ''
    ).group_by(StoneProduct.category).all()
    categories = [{'name': CATEGORIES.get(c, '?'), 'count': n} for c, n in cats]

    # --- Sizes ---
    size_order = ['XS', 'S', 'M', 'L', 'XL', 'XXL', 'XXXL']
    sizes_raw = {}
    active_all = StoneProduct.query.filter_by(is_active=True).all()
    for p in active_all:
        if p.size:
            for token in p.size.upper().replace('(', '').replace(')', '').replace('/', ',').split(','):
                token = token.strip()
                if token:
                    sizes_raw[token] = sizes_raw.get(token, 0) + 1
    sizes = [{'size': k, 'count': v} for k, v in sorted(
        sizes_raw.items(),
        key=lambda x: (size_order.index(x[0]) if x[0] in size_order else 999, x[0])
    )]

    # --- Device analytics (last 30 days) ---
    month_ago = now - timedelta(days=30)
    device_q = db.session.query(
        VisitorLog.device, _func.count(_func.distinct(VisitorLog.ip))
    ).filter(
        *_REAL, VisitorLog.created_at >= month_ago, VisitorLog.device != ''
    ).group_by(VisitorLog.device).all()
    devices = [{'name': d or 'other', 'count': c} for d, c in device_q]

    browser_q = db.session.query(
        VisitorLog.browser, _func.count(_func.distinct(VisitorLog.ip))
    ).filter(
        *_REAL, VisitorLog.created_at >= month_ago, VisitorLog.browser != ''
    ).group_by(VisitorLog.browser).all()
    browsers = [{'name': b or 'other', 'count': c} for b, c in browser_q]

    os_q = db.session.query(
        VisitorLog.os, _func.count(_func.distinct(VisitorLog.ip))
    ).filter(
        *_REAL, VisitorLog.created_at >= month_ago, VisitorLog.os != ''
    ).group_by(VisitorLog.os).all()
    oses = [{'name': o or 'other', 'count': c} for o, c in os_q]

    # --- Today visitors ---
    site_today_ips = count_ips('site', today_start)
    wa_today_ips = count_ips('webapp', today_start)
    site_today_hits = count_views('site', today_start)
    wa_today_hits = count_views('webapp', today_start)

    # --- Online right now (last 5 min) ---
    five_min_ago = now - timedelta(minutes=5)
    online_now = _query_value(
        db.session.query(_func.count(_func.distinct(VisitorLog.ip))).filter(
            *_REAL, VisitorLog.created_at >= five_min_ago
        )
    )

    result = {
        'overview': {'active': active_prods, 'sold': sold_count, 'reserved': reserved_count},
        'engagement': {
            'total_views': total_views, 'total_favs': total_favs,
            'purchases': purchases, 'conversion_rate': conversion_rate,
        },
        'visitors': {
            'site_today_ips': site_today_ips, 'webapp_today_ips': wa_today_ips,
            'site_today_hits': site_today_hits, 'webapp_today_hits': wa_today_hits,
            'online_now': online_now,
        },
        'daily': daily,
        'monthly': monthly,
        'top_products': top_products,
        'top_sold': top_sold,
        'categories': categories,
        'sizes': sizes,
        'devices': devices,
        'browsers': browsers,
        'oses': oses,
    }
    _stats_cache['data'] = result
    _stats_cache['ts'] = now
    return jsonify(result)


@stone_bp.route('/admin/api/month-sold')
@admin_required
def admin_month_sold():
    """Что именно продалось за месяц — клик по столбику «Продажи по месяцам»."""
    ym = (request.args.get('ym') or '').strip()
    try:
        start = datetime.strptime(ym, '%Y-%m').replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    except ValueError:
        return jsonify({'error': 'bad ym'}), 400
    end = (start + timedelta(days=32)).replace(day=1)

    from stone.utils import _fix_img_url

    rows = StoneProduct.query.filter(
        StoneProduct.status == 'sold',
        StoneProduct.sold_at >= start,
        StoneProduct.sold_at < end,
    ).order_by(StoneProduct.sold_at.desc()).all()

    # Полная себестоимость как в дашборде: товар + ремонт + авито + доля доставки партии.
    # Продажи внутри месяца: расходы (реклама) берём за тот же месяц и раскладываем на позиции
    # пропорционально выручке — из этого получается «чистая» прибыль.
    from stone.models import SupplyBatch, AdExpense
    batch_ids = {p.supply_batch_id for p in rows if p.supply_batch_id}
    batches = {}
    batch_sizes = {}
    if batch_ids:
        for b in SupplyBatch.query.filter(SupplyBatch.id.in_(batch_ids)).all():
            batches[b.id] = b
        for bp in StoneProduct.query.filter(StoneProduct.supply_batch_id.in_(batch_ids)).all():
            batch_sizes[bp.supply_batch_id] = batch_sizes.get(bp.supply_batch_id, 0) + 1
    exp_rows = AdExpense.query.filter(
        AdExpense.created_at >= start, AdExpense.created_at < end).all()
    expenses = sum(e.amount or 0 for e in exp_rows)

    items = []
    revenue = 0
    for p in rows:
        price = p.sold_price or p.price or 0
        revenue += price or 0
        _b = batches.get(p.supply_batch_id)
        _n = batch_sizes.get(p.supply_batch_id, 0)
        cost = (p.cost_price or 0) + (p.repair_cost or 0) + (p.avito_cost or 0) + ((_b.delivery_cost / _n) if (_b and _n) else 0)
        thumb = ''
        try:
            imgs = json.loads(p.images) if p.images else []
            thumb = _fix_img_url(imgs[0]) if imgs else ''
        except Exception:
            pass
        items.append({
            'avito_id': p.avito_id,
            'title': p.title or '',
            'price': price,
            'cost': int(round(cost)),
            'profit': int(round(price - cost)),
            'sold_at': p.sold_at.strftime('%d.%m.%y') if p.sold_at else '',
            'thumb': thumb,
            'size': p.size or '',
        })

    cost_total = sum(it['cost'] for it in items)
    profit_total = revenue - cost_total
    for it in items:
        # «чистая»: из фактической прибыли вычитаем долю расходов месяца по выручке позиции
        share = (it['price'] / revenue) if revenue else 0
        it['net'] = int(round(it['profit'] - expenses * share))

    return jsonify({
        'ym': start.strftime('%Y-%m'),
        'label': start.strftime('%m.%y'),
        'count': len(items),
        'revenue': revenue,
        'cost_total': cost_total,
        'profit_total': profit_total,
        'expenses': expenses,
        'net_total': profit_total - expenses,
        'items': items,
    })
