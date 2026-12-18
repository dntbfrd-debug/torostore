"""Заявка из корзины (отложенные вещи) с сайта и мини-аппы.

Покупатель откладывает вещи, потом в корзине нажимает «Оформить заявку»,
указывает контакт (Telegram или любой аккаунт соцсети), доставку и оплату.
Менеджеры получают одно сообщение в Telegram со списком вещей; каждая вещь
пишется отдельной строкой в журнал заявок (StonePurchaseRequest source='cart'),
чтобы её можно было закрыть кнопкой «Продано» в админке.
"""
import html
import logging
import os

import requests
from flask import jsonify, request

from db import db
from stone.config import BOT_TOKEN_STONE, SELLER_CHAT_IDS, BASE_URL
from stone.models import StoneProduct, StonePurchaseRequest
from stone.routes import stone_bp
from utils import rate_limit

logger = logging.getLogger(__name__)
TG_API = os.environ.get('TG_API_BASE', 'https://api.telegram.org').rstrip('/')


def _fmt_money(v):
    return '{:,}'.format(int(round(v or 0))).replace(',', ' ')


@stone_bp.route('/api/cart-order', methods=['POST'])
@rate_limit(max_per_minute=20)
def api_cart_order():
    data = request.get_json(silent=True) or {}
    raw_ids = data.get('items') or []
    if not isinstance(raw_ids, list):
        return jsonify({'success': False, 'error': 'Некорректный список вещей'}), 400
    ids = []
    for x in raw_ids:
        aid = str(x or '').strip()[:64]
        if aid and aid not in ids:
            ids.append(aid)
    ids = ids[:20]
    contact = str(data.get('contact') or '').strip()[:200]
    delivery = str(data.get('delivery') or '').strip()[:120]
    payment = str(data.get('payment') or '').strip()[:120]
    comment = str(data.get('comment') or '').strip()[:300]
    if not ids:
        return jsonify({'success': False, 'error': 'Корзина пуста'}), 400
    if not contact:
        return jsonify({'success': False,
                        'error': 'Укажите Telegram или другой аккаунт соцсети для связи'}), 400

    products = StoneProduct.query.filter(StoneProduct.avito_id.in_(ids)).all()
    pmap = {p.avito_id: p for p in products}
    accepted, accepted_ids, skipped = [], [], []
    for aid in ids:
        p = pmap.get(aid)
        if not p or not p.is_active or (p.status or '') in ('sold', 'reserved'):
            skipped.append(aid)
            continue
        accepted.append(p)
        accepted_ids.append(aid)
    if not accepted:
        return jsonify({'success': False, 'error': 'Эти вещи уже недоступны',
                        'skipped': skipped}), 409

    total = sum((p.price or 0) for p in accepted)
    esc = html.escape
    lines = [
        '🛒 <b>Заявка из корзины</b>',
        f'👤 Контакт: {esc(contact)}',
    ]
    if delivery:
        lines.append(f'📦 Доставка: {esc(delivery)}')
    if payment:
        lines.append(f'💳 Оплата: {esc(payment)}')
    lines += ['', '<b>Вещи:</b>']
    for p in accepted:
        title = esc(p.title or p.avito_id)
        size = (' · ' + esc(p.size)) if p.size else ''
        link = f"{BASE_URL}/stone/#{p.avito_id}"
        lines.append(f"• <a href=\"{link}\">{title}</a>{size} · {_fmt_money(p.price)} ₽")
    lines.append('')
    lines.append(f'💰 Итого: <b>{_fmt_money(total)} ₽</b> · {len(accepted)} шт')
    if comment:
        lines.append(f'📝 Комментарий: {esc(comment)}')
    if skipped:
        lines.append(f'⚠ Недоступны и не вошли: {len(skipped)} шт')
    text = '\n'.join(lines)

    notified = False
    if BOT_TOKEN_STONE:
        for seller_cid in SELLER_CHAT_IDS:
            try:
                r = requests.post(
                    f'{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage',
                    json={'chat_id': seller_cid, 'text': text, 'parse_mode': 'HTML'},
                    timeout=8,
                )
                if r.ok and (r.json() or {}).get('ok'):
                    notified = True
            except Exception as exc:  # noqa: BLE001
                logger.warning('cart order notify %s failed: %s', seller_cid, exc)

    note_base = 'заявка из корзины · %d шт · %s ₽' % (len(accepted), _fmt_money(total))
    if comment:
        note_base += ' · ' + comment
    first_id = None
    for p in accepted:
        row = StonePurchaseRequest.log(
            source='cart', chat_id='', buyer=contact,
            avito_id=p.avito_id, item=p.title or '',
            delivery=delivery, payment=payment, contact=contact,
            note=note_base[:255],
        )
        if row and first_id is None:
            first_id = row.id
    return jsonify({
        'success': True,
        'accepted': accepted_ids,
        'skipped': skipped,
        'count': len(accepted),
        'total': int(round(total)),
        'notified': notified,
        'request_id': first_id,
    })
