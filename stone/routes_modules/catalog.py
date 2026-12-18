import logging
import re
import os
from flask import render_template, session, make_response, request
from stone.models import StoneProduct
from stone.utils import normalize_description, extract_color, attach_images_to_products
from stone.config import CHAT_ENABLED
from stone.config import PRODUCTS_PER_PAGE, ARCHIVE_PER_PAGE
from stone.routes import stone_bp
from datetime import datetime
from sqlalchemy import case

logger = logging.getLogger(__name__)

# Скидки вынесены в отдельную вкладку: в общем каталоге сначала новые поступления.

# ── сцена TORO BULL STAGE на главной ────────────────────────────────────────────
# Фрагмент лежит в templates/bull_frag_final_20260921.html.frag и собирается из него
# и черновая /stone/bull-stage. Читаем файл напрямую (в нём есть {{ }} из JS/CSS —
# Jinja его парсить нельзя) и держим в памяти, перечитывая только при изменении файла.
_BULL_FRAG = {'mtime': None, 'html': ''}
_BULL_FRAG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), 'templates', 'bull_frag_final_20260921.html.frag')


def _bull_stage_html():
    try:
        mt = os.path.getmtime(_BULL_FRAG_PATH)
        if mt != _BULL_FRAG['mtime']:
            with open(_BULL_FRAG_PATH, encoding='utf-8') as fh:
                _BULL_FRAG['html'] = fh.read()
            _BULL_FRAG['mtime'] = mt
    except OSError as e:
        logger.warning('bull stage frag недоступен: %s', e)
        return ''
    return _BULL_FRAG['html']



_MOBILE_UA = re.compile(r'Android|iPhone|iPod|iPad|Mobile|TelegramBot', re.I)


def _scene_for_ua(ua):
    """Сцену (превью) в мини-аппе отдаём только десктопу: на телефоне — мобильная
    версия мини-аппы без сцены, иначе телефон тянул бы мегабайты картинок зря."""
    try:
        return '' if _MOBILE_UA.search(ua or '') else _bull_stage_html()
    except Exception:
        return _bull_stage_html()

def _fetch_active_products():
    products = StoneProduct.query.filter_by(is_active=True).order_by(
        StoneProduct.created_at.desc(), StoneProduct.id.desc()
    ).all()
    attach_images_to_products(products)
    for p in products:
        p.color = extract_color(p.description or '')
    return products


@stone_bp.route('/')
def catalog():
    products = _fetch_active_products()
    is_admin = session.get('stone_admin_logged_in', False)
    resp = make_response(render_template('stone_catalog.html', products=products, is_admin=is_admin, chat_enabled=CHAT_ENABLED, now=datetime.utcnow(), bull_stage=_scene_for_ua(request.user_agent.string)))
    # было public,max-age=300: мини-апп и браузер до 5 минут показывали СТАРУЮ страницу,
    # и юзер видел «ничего не изменилось». Главная динамическая — кэш не нужен
    resp.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return resp


@stone_bp.route('/bull-stage')
def bull_stage():
    """Черновая страница редизайна: сцена TORO BULL STAGE (живой бык + блоки 01-04).
    Скрытая: не в меню и с noindex — клиенты её не видят, страница нужна владельцу
    для живого просмотра до решения о выкатке на главную."""
    resp = make_response(render_template('stone_bull.html'))
    resp.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@stone_bp.route('/archive')
def archive_page():
    products = StoneProduct.query.filter_by(is_active=False).order_by(StoneProduct.updated_at.desc()).limit(ARCHIVE_PER_PAGE).all()
    attach_images_to_products(products)
    for p in products:
        p.color = extract_color(p.description or '')
    is_admin = session.get('stone_admin_logged_in', False)
    resp = make_response(render_template('stone_archive.html', products=products, is_admin=is_admin, now=datetime.utcnow()))
    resp.headers['X-Robots-Tag'] = 'noindex'
    return resp


@stone_bp.route('/webapp')
def webapp():
    session['stone_is_webapp'] = True
    products = _fetch_active_products()
    is_admin = session.get('stone_admin_logged_in', False)
    start_id = request.args.get('tgWebAppStartParam') or request.args.get('startapp')
    resp = make_response(render_template('stone_catalog.html', products=products, is_admin=is_admin, is_webapp=True, bull_stage=_scene_for_ua(request.user_agent.string), chat_enabled=CHAT_ENABLED, auto_open_avito=start_id, now=datetime.utcnow()))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


@stone_bp.route('/p/<avito_id>')
def product_page(avito_id):
    from flask import redirect, url_for
    p = StoneProduct.query.filter_by(avito_id=avito_id).first()
    if not p:
        return redirect(url_for('stone.catalog'))
    products = _fetch_active_products()
    for prod in products:
        prod.clean_desc = normalize_description(prod.description, prod.title)
    resp = make_response(render_template('stone_catalog.html', products=products, is_admin=session.get('stone_admin_logged_in', False), chat_enabled=CHAT_ENABLED, auto_open_avito=avito_id, now=datetime.utcnow()))
    resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp


@stone_bp.route('/webapp/p/<avito_id>')
def webapp_product(avito_id):
    from flask import redirect, url_for
    p = StoneProduct.query.filter_by(avito_id=avito_id).first()
    if not p:
        return redirect(url_for('stone.webapp'))
    session['stone_is_webapp'] = True
    products = _fetch_active_products()
    resp = make_response(render_template('stone_catalog.html', products=products, is_admin=session.get('stone_admin_logged_in', False), is_webapp=True, bull_stage=_bull_stage_html(), chat_enabled=CHAT_ENABLED, auto_open_avito=avito_id, now=datetime.utcnow()))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp
