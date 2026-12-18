import logging
import time
from flask import jsonify, request
from stone.models import StoneProduct
from db import db
from stone.utils import normalize_description, _fix_img_url
from utils import rate_limit
from stone.config import PRODUCTS_PER_PAGE, ARCHIVE_PER_PAGE
from stone.routes import stone_bp
from sqlalchemy import case, or_

logger = logging.getLogger(__name__)

# Скидки вынесены в отдельную вкладку: в общем каталоге сначала новые поступления.


# ---- In-memory batching of view/fav counters ----
# Reduces SQLite write transactions: instead of a commit() per click,
# increments are accumulated in memory and flushed in a single batch
# (same pattern as visitor tracking in stone/middleware.py).
_counter_batch = {}          # avito_id -> {'views': int, 'favs': int}
_counter_last_flush = time.time()
COUNTER_FLUSH_SECONDS = 10   # flush interval
COUNTER_FLUSH_MAX = 200      # force flush when many distinct products pending


def _bump_counter(avito_id, field, delta):
    global _counter_batch, _counter_last_flush
    e = _counter_batch.setdefault(avito_id, {'views': 0, 'favs': 0, 'buys': 0})
    e[field] += delta
    now = time.time()
    if len(_counter_batch) >= COUNTER_FLUSH_MAX or (now - _counter_last_flush) >= COUNTER_FLUSH_SECONDS:
        _flush_counters()


def _flush_counters():
    global _counter_batch, _counter_last_flush
    if not _counter_batch:
        return
    batch = _counter_batch
    _counter_batch = {}
    _counter_last_flush = time.time()
    try:
        for avito_id, deltas in batch.items():
            p = StoneProduct.query.filter_by(avito_id=avito_id).first()
            if not p:
                continue
            if deltas['views']:
                p.views = (p.views or 0) + deltas['views']
            if deltas['favs']:
                p.favs = (p.favs or 0) + deltas['favs']
            if deltas['buys']:
                p.buys = (p.buys or 0) + deltas['buys']
        db.session.commit()
    except Exception:
        db.session.rollback()
        logger.error("Failed to flush counter batch", exc_info=True)


@stone_bp.route('/api/products')
@rate_limit(max_per_minute=120)
def api_products():
    products = StoneProduct.query.filter(StoneProduct.is_active == True, or_(StoneProduct.is_drop != True, StoneProduct.is_drop == None)).order_by(StoneProduct.created_at.desc(), StoneProduct.id.desc()).all()
    for p in products:
        p.clean_desc = normalize_description(p.description, p.title)
    return jsonify([p.to_dict(public=True) for p in products])


@stone_bp.route('/api/archived')
@rate_limit(max_per_minute=60)
def api_archived():
    products = StoneProduct.query.filter(StoneProduct.is_active == False, or_(StoneProduct.is_drop != True, StoneProduct.is_drop == None)).order_by(StoneProduct.updated_at.desc()).limit(ARCHIVE_PER_PAGE).all()
    for p in products:
        p.clean_desc = normalize_description(p.description, p.title)
    return jsonify([p.to_dict(public=True) for p in products])


@stone_bp.route('/api/track/view/<avito_id>', methods=['POST'])
@rate_limit(max_per_minute=120)
def api_track_view(avito_id):
    _bump_counter(avito_id, 'views', 1)
    return jsonify({'ok': True})


@stone_bp.route('/api/track/fav/<avito_id>', methods=['POST'])
@rate_limit(max_per_minute=120)
def api_track_fav(avito_id):
    data = request.json or {}
    if data.get('active'):
        _bump_counter(avito_id, 'favs', 1)
    return jsonify({'ok': True})


@stone_bp.route('/api/track/buy/<avito_id>', methods=['POST'])
@rate_limit(max_per_minute=120)
def api_track_buy(avito_id):
    _bump_counter(avito_id, 'buys', 1)
    return jsonify({'ok': True})


@stone_bp.route('/api/product/<int:product_id>')
@rate_limit(max_per_minute=120)
def api_product(product_id):
    p = StoneProduct.query.get_or_404(product_id)
    # Раньше по прямому id отдавались любые товары: черновики, скрытые, зарезервированные.
    if not (getattr(p, 'is_active', False) or getattr(p, 'is_drop', False)):
        return jsonify({'error': 'not found'}), 404
    return jsonify(p.to_dict(public=True))


@stone_bp.route('/api/drops')
@rate_limit(max_per_minute=60)
def api_drops():
    products = StoneProduct.query.filter_by(is_drop=True).order_by(StoneProduct.created_at.desc()).all()
    return jsonify([p.to_dict(public=True) for p in products])
