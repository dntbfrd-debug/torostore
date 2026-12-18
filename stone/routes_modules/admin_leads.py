"""Заявки в дашборде: список и отметка «продано» прямо из заявки.

Зачем: Денис пишет покупателю сам в личку, а в базе заявка остаётся «new».
Здесь он видит заявки в админке и одной кнопкой закрывает сделку — товар
становится проданным на сайте, заявка получает статус won и done_at.

Маршруты:
  GET  /stone/admin/api/leads        — список заявок с привязкой к товару
  POST /stone/admin/api/lead/sold    — продано: {id, sold_price?}
  POST /stone/admin/api/lead/lost    — отказ: {id}
"""
from datetime import datetime

import json

from flask import jsonify, request

from stone.models import StoneProduct, StonePurchaseRequest, db
from stone.routes import stone_bp

from stone.middleware import admin_required


def _kind(req, product):
    """Смысл заявки: ждёт, продана после заявки, вещь уже ушла."""
    if not product:
        return 'no_product'
    if not product.sold_at:
        return 'open'
    if req.created_at and product.sold_at >= req.created_at:
        return 'sold_after'
    return 'sold_before'


@stone_bp.route('/admin/api/leads')
@admin_required
def admin_api_leads():
    """Все заявки: покупатель (с ником и ссылкой), вещь (с фото и ссылкой), дата, статус."""
    reqs = StonePurchaseRequest.query.order_by(
        StonePurchaseRequest.created_at.desc()).limit(300).all()
    products = {p.avito_id: p for p in StoneProduct.query.all()}
    out = []
    for r in reqs:
        p = products.get(r.avito_id)
        buyer = (r.buyer or '').strip()
        nick = buyer.lstrip('@') if buyer.startswith('@') else ''
        out.append({
            'id': r.id,
            'buyer': buyer,
            'buyer_nick': nick,
            'buyer_url': ('https://t.me/' + nick) if nick else '',
            'buyer_tg': ('tg://user?id=' + str(r.chat_id)) if (r.chat_id or '').isdigit() else '',
            'chat_id': r.chat_id or '',
            'contact': r.contact or '',
            'item': r.item or (p.title if p else ''),
            'title': p.title if p else '',
            'price': p.price if p else 0,
            'photo': _photo(p),
            'photos': _photos(p),
            'avito_id': r.avito_id or '',
            'product_url': _post_url(p),
            'source': r.source or '',
            'note': r.note or '',
            'status': r.status or 'new',
            'kind': _kind(r, p),
            'created_at': r.created_at.strftime('%d.%m.%Y %H:%M') if r.created_at else '',
            'sold_at': p.sold_at.strftime('%d.%m.%Y') if (p and p.sold_at) else '',
            'has_product': bool(p),
            'in_stock': bool(p and not p.sold_at),
        })
    return jsonify(out)


def _post_url(product):
    """Ссылка на пост в том канале, куда сейчас публикуем (TG_CHANNEL)."""
    if not product or not getattr(product, 'post_id', None):
        return ''
    try:
        from stone.config import TG_CHANNEL
    except Exception:
        TG_CHANNEL = '@storetoro'
    nick = str(TG_CHANNEL or '@storetoro').lstrip('@')
    if nick.lstrip('-').isdigit():
        nick = str(abs(int(nick)))[3:]  # -100… → внутренний id для t.me/c/
        return 'https://t.me/c/%s/%s' % (nick, product.post_id)
    return 'https://t.me/%s/%s' % (nick, product.post_id)


def _photos(product, limit=6):
    """Все фото вещи ссылками (миниатюры CDN), для просмотра в карточке."""
    if not product or not product.images:
        return []
    try:
        from stone.utils import _fix_img_url
        raw = json.loads(product.images) if isinstance(product.images, str) else product.images
        return [u for u in (_fix_img_url(x) for x in (raw or [])[:limit]) if u]
    except Exception:
        return []


def _photo(product):
    """Одна миниатюра для строки списка."""
    pics = _photos(product, limit=1)
    return pics[0] if pics else ''


@stone_bp.route('/stone/admin/api/lead/sold', methods=['POST'])
@admin_required
def admin_api_lead_sold():
    """Заявка закрыта продажей: товар → sold, заявка → won."""
    data = request.json or {}
    req = db.session.get(StonePurchaseRequest, int(data.get('id') or 0))
    if not req:
        return jsonify({'error': 'Заявка не найдена'}), 404
    product = StoneProduct.query.filter_by(avito_id=req.avito_id).first()
    if not product:
        return jsonify({'error': 'Товар этой заявки не найден в базе'}), 404
    if product.sold_at:
        return jsonify({'error': 'Товар уже помечен проданным'}), 400

    price = data.get('sold_price')
    product.is_active = False
    product.status = 'sold'
    product.sold_at = datetime.utcnow()
    product.sold_price = int(price) if price else (product.sold_price or product.price)
    req.status = 'won'
    req.done_at = product.sold_at
    db.session.commit()

    # закрываем остальные открытые заявки по этой же вещи
    others = StonePurchaseRequest.query.filter_by(avito_id=req.avito_id).all()
    closed = 0
    for o in others:
        if o.id != req.id and (o.status or 'new') in ('new', '', None):
            o.status = 'won'
            o.done_at = product.sold_at
            closed += 1
    db.session.commit()

    # метка ПРОДАНО в посте канала — как в обычной архивации
    try:
        from post_to_channel import SOLD_LABEL
        from .admin_crud import _mark_post
        _mark_post(req.avito_id, SOLD_LABEL)
    except Exception:
        pass

    return jsonify({'success': True, 'id': req.id, 'avito_id': req.avito_id,
                    'closed_others': closed, 'sold_price': product.sold_price})


@stone_bp.route('/stone/admin/api/lead/lost', methods=['POST'])
@admin_required
def admin_api_lead_lost():
    """Отказ: человек не купил. Товар остаётся в продаже."""
    data = request.json or {}
    req = db.session.get(StonePurchaseRequest, int(data.get('id') or 0))
    if not req:
        return jsonify({'error': 'Заявка не найдена'}), 404
    req.status = 'lost'
    req.done_at = datetime.utcnow()
    db.session.commit()
    return jsonify({'success': True, 'id': req.id})
