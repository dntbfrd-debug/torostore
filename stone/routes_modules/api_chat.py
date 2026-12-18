
import os as _tg_os
TG_API = _tg_os.environ.get('TG_API_BASE', 'https://api.telegram.org').rstrip('/')
import logging
import json
import re
from flask import jsonify, request, session
from stone.models import StoneProduct, StoneChatMessage, StoneAiSession, StoneAiStat, StonePurchaseRequest
from db import db

from utils import rate_limit
from stone.config import BOT_TOKEN_STONE, SELLER_CHAT_IDS, BASE_URL
from stone.routes import stone_bp
from stone.middleware import admin_required
from stone.services.ai_lead import lead_turn, _is_greeting
import requests

logger = logging.getLogger(__name__)


def _safe_int(v, default=0):
    """Число из тела запроса: мусор не должен давать 500 на оформлении заявки."""
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default

XSS_PATTERN = re.compile(r'<script.*?>|</script>|javascript:|on\w+\s*=', re.IGNORECASE)

def _sanitize(text, max_len=500):
    if not text:
        return ''
    text = str(text)[:max_len]
    text = XSS_PATTERN.sub('', text)
    return text.strip()


def _web_cards_payload(turn):
    """Когда Соня поставила show_cards — находим товары и отдаём фронту карточки
    (миниатюры для подборки в чате + чекбоксы выбора клиента). Логика поиска —
    как в _send_product_cards (telegram.py)."""
    from stone.services.ai_manager import search_products
    from stone.services.telegram import normalize_size
    sc = (turn.get('show_cards') or {}) or {}
    skey = (sc.get('keyword') or '').strip()
    scat = (sc.get('category') or '').strip()
    ssize = normalize_size(sc.get('size') or '')
    sseas = (sc.get('season') or '').strip()
    try:
        prods = search_products(size=ssize or None, category=scat or None,
                                keyword=skey or None, season=sseas or None, limit=8)
        if not prods and (scat or ssize):
            prods = search_products(size=ssize or None, category=scat or None,
                                    season=sseas or None, limit=8)
    except Exception as e:
        logger.warning('web chat cards search: %s', e)
        prods = []
    cards = []
    for p in prods:
        cards.append({
            'avito_id': p.get('avito_id') or '', 'title': p.get('title') or '',
            'price': p.get('price') or 0, 'size': p.get('size') or '',
            'thumb': _first_img(p.get('images') or ''),
        })
    return cards


def _first_img(images_json):
    """Первый url из JSON-строки images товара (миниатюра подборки)."""
    try:
        arr = json.loads(images_json) if images_json else []
        return arr[0] if arr else ''
    except Exception:
        return ''


def _remember_shown_web(chat_id, cards):
    """Запоминаем показанные карточки в сессии Сони, чтобы «вот эти/эта» понимались."""
    from stone.models import StoneAiSession
    try:
        session = StoneAiSession.query.get(str(chat_id))
        if not session:
            session = StoneAiSession(chat_id=str(chat_id))
            db.session.add(session)
        session.shown_items = json.dumps(
            [{'avito_id': c['avito_id'], 'title': c['title']} for c in cards])
        if session.state not in ('order_ready',):
            session.state = 'collecting'
        db.session.commit()
    except Exception as e:
        logger.warning('web chat _remember_shown: %s', e)

def _last_shown_card_ids(avito_id, token):
    """avito_id'ы последней подборки карточек, уже показанной этой сессии (или None)."""
    try:
        msgs = StoneChatMessage.query.filter_by(
            avito_id=avito_id, is_owner=True, session_token=(token or '')
        ).order_by(StoneChatMessage.id.desc()).limit(12).all()
        for m in msgs:
            try:
                p = json.loads(m.payload or '{}')
            except Exception:
                continue
            if p.get('kind') == 'cards' and p.get('cards'):
                return {(c.get('avito_id') or '') for c in p['cards']}
    except Exception as e:
        logger.warning('web chat _last_shown_card_ids: %s', e)
    return None


@stone_bp.route('/api/chat/<avito_id>', methods=['GET'])
def api_chat_get(avito_id):
    avito_id = avito_id[:64]
    token = request.args.get('token', '')[:64]
    rows = StoneChatMessage.query.filter_by(avito_id=avito_id).order_by(StoneChatMessage.created_at.asc()).limit(50).all()
    if not token:
        # Без токена раньше отдавались ВСЕ сообщения товара — включая чужие диалоги и контакты
        # покупателей. Теперь так может только админ (у него есть сессия), остальным — служебные.
        if session.get('stone_admin_logged_in'):
            return jsonify([m.to_dict() for m in rows])
        public = []
        for m in rows:
            if m.is_owner and (m.session_token or '') in ('system', 'admin_reply'):
                d = m.to_dict()
                d.pop('user_contact', None)
                public.append(d)
        return jsonify(public)
    # Изоляция сессии: клиент видит только сообщения СВОЕГО диалога + служебные (admin/system).
    # ВАЖНО: у токена без истории — новый чат → НЕ показываем чужие/старые сообщения
    # («Чат завершён», подборки Сони из других диалогов этого товара).
    has_own = any((m.session_token or '') == token for m in rows)
    if not has_own:
        return jsonify([])
    # Ответ админа хранится с общим токеном admin_reply: адресуем его тому, кто
    # писал последним перед ответом. Иначе ответ видели бы все покупатели товара.
    _allowed_replies = set()
    _last_buyer = None
    for m in rows:
        _tok = m.session_token or ''
        if not m.is_owner and _tok:
            _last_buyer = _tok
        elif m.is_owner and _tok == 'admin_reply' and _last_buyer == token:
            _allowed_replies.add(m.id)

    last_user_at = None
    for m in rows:
        if (m.session_token or '') == token and not m.is_owner:
            last_user_at = m.created_at
    visible = []
    for m in rows:
        if (m.session_token or '') == token:
            visible.append(m)
        elif m.is_owner and ((m.session_token or '') == 'system'
                             or ((m.session_token or '') == 'admin_reply' and m.id in _allowed_replies)):
            # «Чат завершён» (system) актуален, только если создан ПОСЛЕ последнего
            # сообщения клиента (завершение именно этого диалога), а не старого чата.
            if m.session_token == 'system' and last_user_at and m.created_at < last_user_at:
                continue
            visible.append(m)
    return jsonify([m.to_dict() for m in visible])


@stone_bp.route('/api/chat/<avito_id>', methods=['POST'])
@rate_limit(max_per_minute=10)
def api_chat_post(avito_id):
    avito_id = avito_id[:64]
    data = request.json
    if not data:
        return jsonify({'error': 'no data'}), 400
    message = data.get('message', '')
    if not message or not message.strip():
        return jsonify({'error': 'message required'}), 400
    product = StoneProduct.query.filter_by(avito_id=avito_id).first()
    if not product:
        return jsonify({'error': 'product not found'}), 404
    # Если клиент нажал «Купить» на карточке — он уже выбрал товар: несём в чат
    # миниатюру карточки (payload kind:"card"), Соня увидит выбор и уточнит.
    buy_card = data.get('buy_card') if isinstance(data.get('buy_card'), dict) else None
    msg_payload = None
    if buy_card:
        msg_payload = json.dumps({
            'kind': 'card',
            'card': {
                'avito_id': _sanitize(buy_card.get('avito_id', ''), 32),
                'title': _sanitize(buy_card.get('title', ''), 120),
                'price': _safe_int(buy_card.get('price') or 0),
                'size': _sanitize(buy_card.get('size', ''), 16),
                'thumb': _sanitize(buy_card.get('thumb', ''), 500),
            }
        })
    msg = StoneChatMessage(
        avito_id=avito_id,
        session_token=_sanitize(data.get('session_token', ''), 64),
        user_name=_sanitize(data.get('user_name', 'Гость'), 120),
        user_contact=_sanitize(data.get('user_contact', ''), 120),
        message=_sanitize(message, 500),
        payload=msg_payload,
        is_owner=False
    )
    # Дедупликация: если то же сообщение от того же токена уже сохранено за последние 8 сек —
    # это повторный POST (случайный двойной клик/событие) — отдаём уже сохранённое, не дублируем.
    from datetime import datetime, timedelta
    dup = StoneChatMessage.query.filter_by(
        avito_id=avito_id, session_token=msg.session_token, message=msg.message, is_owner=False
    ).filter(StoneChatMessage.created_at >= datetime.utcnow() - timedelta(seconds=8)).first()
    if dup:
        return jsonify(dup.to_dict()), 201
    db.session.add(msg)
    db.session.commit()

    ptitle = product.title if product else avito_id

    # --- СОНЯ ВЕДЁТ ДИАЛОГ В ВЕБ-ЧАТЕ ---
    # Память сессии привязываем к session_token клиента (префикс web: — отдельно от Telegram)
    sonya_reply = None
    turn = None
    web_chat_id = 'web:' + (msg.session_token or 'anon')

    # Клиент выбрал товар кнопкой «Купить» (buy_card) — сразу фиксируем карточку в сессии
    # Сони, чтобы она вела ПОКУПКУ этой вещи (доставка/оплата), а не знакомилась с клиентом.
    if buy_card:
        try:
            ses = StoneAiSession.query.get(web_chat_id)
            if not ses:
                ses = StoneAiSession(chat_id=web_chat_id)
                db.session.add(ses)
            if not ses.item:
                ses.item = (buy_card.get('title') or '')[:255]
            if not ses.item_avito_id:
                ses.item_avito_id = (buy_card.get('avito_id') or '')[:32]
            ses.state = 'collecting'
            db.session.commit()
        except Exception as e:
            logger.warning('web-chat buy_card session: %s', e)

    try:
        turn = lead_turn(
            chat_id=web_chat_id,
            user_text=msg.message,
            user_name=msg.user_name or 'Гость',
            rich_text='',
        )
        sonya_reply = turn['reply']
    except Exception as e:
        logger.warning('web-chat Соня ошибка: %s', e)

    # --- ПОДБОРКА КАРТОЧЕК В ВЕБ-ЧАТЕ (миниатюры + чекбоксы выбора клиента) ---
    # Дедупликация: карточки рендерим, только если набор товаров изменился относительно
    # последней показанной подборки этой сессии. Иначе Соня на каждый ход «копипастит»
    # одни и те же миниатюры (lead_turn ставит show_cards на много ходов подряд).
    web_cards = []
    if turn and turn.get('show_cards') and not _is_greeting(msg.message):
        web_cards = _web_cards_payload(turn)
        if web_cards:
            prev_ids = _last_shown_card_ids(avito_id, msg.session_token)
            cur_ids = {c['avito_id'] for c in web_cards}
            if prev_ids is not None and cur_ids == prev_ids:
                # та же подборка уже показана — не дублируем миниатюры, остаётся текст Сони
                web_cards = []
            else:
                _remember_shown_web(web_chat_id, web_cards)

    # Ответ Сони сохраняем как сообщение от владельца → клиент видит его через GET
    if sonya_reply and str(sonya_reply).strip():
        srep = StoneChatMessage(
            avito_id=avito_id,
            session_token='system' if not msg.session_token else msg.session_token,
            user_name='Соня',
            message=_sanitize(str(sonya_reply), 500),
            payload=json.dumps({'kind': 'cards', 'cards': web_cards}) if web_cards else None,
            is_owner=True
        )
        db.session.add(srep)
        db.session.commit()

    # --- УВЕДОМЛЕНИЕ ПРОДАВЦУ ---
    # Пока Соня ведёт диалог сама — продавца не спамим на каждый ход.
    # Уведомление продавцу шлём ТОЛЬКО когда заявка готова или соня передаёт клиента.
    if turn and turn.get('order_ready'):
        session = StoneAiSession.query.get(web_chat_id)
        if not (session and session.order_sent):
            if session:
                session.order_sent = True
                db.session.commit()
            aid = turn.get('item_avito_id') or ''
            a_link = f"{BASE_URL}/stone/#{aid}" if aid else ''
            # Контакт клиента: приоритет у того, что собрала Соня в диалоге, затем — из формы
            client_contact = (turn.get('contact') or '').strip() or (msg.user_contact or '').strip()
            contact_line = f"📞 Контакт: {client_contact}" if client_contact else "📞 Контакт: не указан"
            order_text = (
                f"🛍 <b>Соня: новая заявка (с сайта)</b>\n"
                f"👤 Клиент: {msg.user_name or 'Гость'}"
                + f"\n{contact_line}"
                + f"\n🧥 Товар: {turn.get('item') or ptitle}"
                + (f"\n🔗 Карточка: <a href='{a_link}'>#{aid}</a>" if a_link else "")
                + f"\n📦 Доставка: {turn.get('delivery') or '—'}"
                f"\n💳 Оплата: {turn.get('payment') or '—'}\n"
                f"📄 Товар на сайте: <a href='{BASE_URL}/stone/#{avito_id}'>#{avito_id}</a>"
            )
            for seller_cid in SELLER_CHAT_IDS:
                try:
                    requests.post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={"chat_id": seller_cid, "text": order_text, "parse_mode": "HTML"},
                        timeout=5
                    )
                except Exception as e:
                    logger.error('Уведомление продавцу о заявке не ушло (chat %s): %s', seller_cid, e, exc_info=True)
            try:
                StoneAiStat.bump('orders')
            except Exception:
                pass
            # Журнал заявок (веб-чат выключен флагом CHAT_ENABLED, но код общий)
            StonePurchaseRequest.log(
                source='web', chat_id=str(web_chat_id),
                buyer=msg.user_name or 'Гость', avito_id=aid or avito_id,
                item=turn.get('item') or ptitle,
                delivery=turn.get('delivery') or '', payment=turn.get('payment') or '',
                contact=client_contact, note='чат на сайте',
            )
    elif turn and turn.get('handed_off'):
        cc = (turn.get('contact') or '').strip() or (msg.user_contact or '').strip()
        passed = (
            f"🎙 <b>Соня: передала клиента (чат на сайте)</b>\n"
            f"👤 {msg.user_name or 'Гость'}"
            + (f"\n📞 Контакт: {cc}" if cc else "")
            + f"\n🧥 Товар: {ptitle}\n"
            f"🗣 Последнее: {msg.message[:200]}\n"
            f"🔗 <a href='{BASE_URL}/stone/#{avito_id}'>Открыть чат на сайте</a>"
        )
        for seller_cid in SELLER_CHAT_IDS:
            try:
                requests.post(
                    f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                    json={"chat_id": seller_cid, "text": passed, "parse_mode": "HTML"},
                    timeout=5
                )
            except Exception:
                pass
        try:
            StoneAiStat.bump('handoffs')
        except Exception:
            pass
    else:
        # Обычный ход Сони — только первое сообщение клиента уведомляет продавца
        total = StoneChatMessage.query.filter_by(avito_id=avito_id, is_owner=False).count()
        if total == 1:
            owner_msg = (
                f"🆕 <b>Новый диалог в чате на сайте</b>\n\n"
                f"👤 {msg.user_name}\n"
                f"📦 {ptitle}\n"
                f"💬 {msg.message[:200]}\n\n"
                f"🔗 <a href='{BASE_URL}/stone/#{avito_id}'>Открыть на сайте</a>\n"
                f"🤖 Ведёт Соня — заявка придёт, когда готова."
            )
            for seller_cid in SELLER_CHAT_IDS:
                try:
                    requests.post(
                        f"{TG_API}/bot{BOT_TOKEN_STONE}/sendMessage",
                        json={"chat_id": seller_cid, "text": owner_msg, "parse_mode": "HTML"},
                        timeout=5
                    )
                except Exception:
                    pass

    payload = msg.to_dict()
    if sonya_reply:
        payload['sonya_reply'] = str(sonya_reply)
    if web_cards:
        payload['sonya_cards'] = web_cards
    return jsonify(payload), 201



# --- ADMIN CHAT ENDPOINTS ---

@stone_bp.route('/admin/api/chats', methods=['GET'])
@admin_required
def admin_api_chats():
    """List all unique chats (active product conversations)"""
    from sqlalchemy import func, distinct
    chats = db.session.query(
        StoneChatMessage.avito_id,
        func.max(StoneChatMessage.created_at).label('last_msg'),
        func.count(StoneChatMessage.id).label('msg_count')
    ).filter_by(is_owner=False).group_by(StoneChatMessage.avito_id).order_by(func.max(StoneChatMessage.created_at).desc()).limit(100).all()
    result = []
    for c in chats:
        product = StoneProduct.query.filter_by(avito_id=c.avito_id).first()
        last = StoneChatMessage.query.filter_by(avito_id=c.avito_id).order_by(StoneChatMessage.created_at.desc()).first()
        result.append({
            'avito_id': c.avito_id,
            'product_title': product.title if product else c.avito_id,
            'product_price': product.price_string if product else '',
            'msg_count': c.msg_count,
            'last_msg': last.message[:80] if last else '',
            'last_time': last.created_at.isoformat() if last else None,
            'product_img': (json.loads(product.images)[0] if product and product.images else ''),
            'user_name': last.user_name if last else '',
            'user_contact': last.user_contact if last else '',
        })
    return jsonify(result)


@stone_bp.route('/admin/api/chat/<avito_id>/reply', methods=['POST'])
@admin_required
def admin_api_chat_reply(avito_id):
    """Admin replies to a chat from the admin panel"""
    avito_id = avito_id[:64]
    data = request.json
    message = (data.get('message') or '').strip()
    if not message:
        return jsonify({'error': 'message required'}), 400
    msg = StoneChatMessage(
        avito_id=avito_id,
        session_token='admin_reply',
        user_name='Продавец',
        message=_sanitize(message, 500),
        is_owner=True
    )
    db.session.add(msg)
    db.session.commit()
    return jsonify({'success': True, 'msg': msg.to_dict()})


@stone_bp.route('/admin/api/chat/<avito_id>/close', methods=['POST'])
@admin_required
def admin_api_chat_close(avito_id):
    """Close chat - add closure message then delete"""
    avito_id = avito_id[:64]
    # Add a "closed" message that users will see
    msg = StoneChatMessage(
        avito_id=avito_id,
        session_token='system',
        user_name='Система',
        message='Чат завершён продавцом. По всем вопросам: @torostore_bot',
        is_owner=True
    )
    db.session.add(msg)
    db.session.commit()
    # Delete all other messages
    StoneChatMessage.query.filter(StoneChatMessage.avito_id == avito_id, StoneChatMessage.id != msg.id).delete()
    db.session.commit()
    return jsonify({'success': True})
