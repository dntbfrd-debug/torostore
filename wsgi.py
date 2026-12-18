import sys
import os
import logging
from datetime import datetime, timedelta

basedir = '/app'
sys.path.insert(0, basedir)
os.chdir(basedir)

from flask import Flask, redirect, request, send_file, jsonify
from sqlalchemy import text
from werkzeug.utils import safe_join
app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-key')
if not os.environ.get('SECRET_KEY'):
    # Запасной ключ подписывает сессии и позволяет подделать админскую — о таком нельзя молчать.
    logging.getLogger(__name__).error('SECRET_KEY не задан: сессии подписаны запасным ключом!')
app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{os.path.join(basedir, "users.db")}'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
# SQLite: 2 воркера × 4 потока дают короткие блокировки записи; дефолтные 5 с
# истекали и «безобидный» коммит (батч лога посещений) падал как database is locked
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'connect_args': {'timeout': 15}}
app.config['SESSION_COOKIE_SECURE'] = True
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=4)

# Import shared db (uses myapp's models.py since it's first in sys.path? No, basedir is first)
# Actually, we have our own copy of models.py in basedir. But models.py in basedir imports config
# which imports from config.py in basedir. Let's use our local copies.
from db import db, init_db

# Register stone blueprint (импорт моделей регистрирует их в db.metadata)
from stone.routes import stone_bp
app.register_blueprint(stone_bp)

# Корневые /robots.txt и /sitemap.xml: блюпринт stone живёт под /stone, поэтому корень домена
# без этого отдавал 404 (нашла 29.09.2026 — роботы стучались в пустоту).
from stone.routes_modules.seo import seo_bp
app.register_blueprint(seo_bp)

# Создаём таблицы ПОСЛЕ импорта моделей — иначе create_all не видит новые модели
init_db(app)

# Алерты об ошибках в Telegram (ERROR/CRITICAL → владельцу)
from stone.services.error_alert import setup_error_alerts
setup_error_alerts(app)

# Root redirect
@app.route('/')
def index():
    return redirect('/stone/')

# Font routes
@app.route('/font-saira')
def font_saira():
    return send_file(os.path.join(basedir, 'static', 'saira_stencil_one.ttf'), mimetype='font/ttf')


@app.route('/font-ttrounds')
def font_regez():
    return send_file(os.path.join(basedir, 'static', 'TTRoundsNeue-CmdBold.ttf'), mimetype='font/ttf')
@app.route('/font-gi-stencil')
def font_gi():
    return send_file(os.path.join(basedir, 'static', 'gi_stencil_condensed_italic.ttf'), mimetype='font/ttf')

@app.route('/font-onest-400')
def font_onest_400():
    return send_file(os.path.join(basedir, 'static', 'onest-400.ttf'), mimetype='font/ttf')

@app.route('/font-onest-500')
def font_onest_500():
    return send_file(os.path.join(basedir, 'static', 'onest-500.ttf'), mimetype='font/ttf')

@app.route('/font-onest-600')
def font_onest_600():
    return send_file(os.path.join(basedir, 'static', 'onest-600.ttf'), mimetype='font/ttf')

@app.route('/font-onest-700')
def font_onest_700():
    return send_file(os.path.join(basedir, 'static', 'onest-700.ttf'), mimetype='font/ttf')

@app.route('/font-jetbrains-400')
def font_jb_400():
    return send_file(os.path.join(basedir, 'static', 'jetbrains-400.ttf'), mimetype='font/ttf')

@app.route('/font-jetbrains-500')
def font_jb_500():
    return send_file(os.path.join(basedir, 'static', 'jetbrains-500.ttf'), mimetype='font/ttf')

@app.route('/font-jetbrains-700')
def font_jb_700():
    return send_file(os.path.join(basedir, 'static', 'jetbrains-700.ttf'), mimetype='font/ttf')

@app.route('/font-russo-one')
def font_russo():
    return send_file(os.path.join(basedir, 'static', 'russo_one.ttf'), mimetype='font/ttf')

@app.route('/font-airport')
def font_airport():
    return send_file(os.path.join(basedir, 'static', 'airport.otf'), mimetype='font/ttf')

@app.route('/font-inter-400')
def font_inter():
    return send_file(os.path.join(basedir, 'static', 'inter-400.ttf'), mimetype='font/ttf')

@app.route('/font-unbounded-400')
def font_unbounded():
    return send_file(os.path.join(basedir, 'static', 'unbounded-400.ttf'), mimetype='font/ttf')

@app.route('/font-blackops')
def font_blackops():
    return send_file(os.path.join(basedir, 'static', 'blackops.ttf'), mimetype='font/ttf')

@app.route('/font-cattedrale')
def font_cattedrale():
    return send_file(os.path.join(basedir, 'static', 'cattedrale.ttf'), mimetype='font/ttf')

@app.route('/font-manrope')
def font_manrope():
    return send_file(os.path.join(basedir, 'static', 'manrope.ttf'), mimetype='font/ttf')

@app.route('/favicon.ico')
def favicon_ico():
    return send_file(os.path.join(basedir, 'static', 'favicon.png'), mimetype='image/x-icon')

@app.route('/stone-favicon')
def stone_favicon():
    fp = os.path.join(basedir, 'static', 'favicon.png')
    if os.path.exists(fp):
        # max_age: фавикон/лого стоят на каждом экране, а Flask по умолчанию отдавал их с
        # «Cache-Control: no-cache» — браузер перепроверял 27 КБ логотипа на каждом визите.
        # Имя файла неизменно, поэтому в ссылках шаблона стоит ?v= (бамп при смене картинки)
        return send_file(fp, mimetype='image/png', max_age=2592000)
    return send_file(os.path.join(basedir, 'static', 'bull_logo.jpg'), mimetype='image/jpeg', max_age=2592000)

@app.route('/brand-logo')
def brand_logo():
    return send_file(os.path.join(basedir, 'static', 'brand_logo.webp'), mimetype='image/webp', max_age=2592000)

@app.route('/brand-logo-sm')
def brand_logo_sm():
    # уменьшенный логотип для показа в шапке (47px) и архиве (60px): было 27 КБ на 1200px,
    # стало 3.5 КБ на 215px — в 2x к показу. Большой /brand-logo оставлен для og:image.
    return send_file(os.path.join(basedir, 'static', 'brand_logo_sm.webp'),
                     mimetype='image/webp', max_age=2592000)


@app.route('/toro-logo')
def toro_logo():
    return send_file(os.path.join(basedir, 'static', 'toro_logo.webp'), mimetype='image/webp', max_age=2592000)

@app.route('/si-bg')
def si_bg():
    return send_file(os.path.join(basedir, 'static', 'si_bg.webp'), mimetype='image/webp')

@app.route('/si-<path:filename>')
def si_image(filename):
    # Защита от path traversal: safe_join отсекает `..` и абсолютные пути.
    def _cached(resp):
        # Длинный кэш ставит Flask. Замер 25.09.2026: Flask отдавал «no-cache», nginx добавлял
        # своё «public, max-age=31536000, immutable» — два заголовка, и из-за присутствия
        # no-cache браузер перепроверял КАЖДОЕ фото (лишний RTT на каждую картинку каталога).
        resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        resp.headers['Vary'] = 'Accept'   # иначе кэш отдаст avif тому, кто его не понимает
        return resp

    img_dir = os.path.join(basedir, 'static', 'stone_imgs')
    want_thumb = filename.endswith('_thumb')
    name = filename[:-len('_thumb')] if want_thumb else filename
    candidates = [name]
    if '_' in name:
        candidates.append(name.rsplit('_', 1)[0])
    found = None
    for n in candidates:
        for ext in ['.jpg', '.webp', '.png', '']:
            fp = safe_join(img_dir, n + ext)
            if fp and os.path.exists(fp):
                found = fp
                break
        if found:
            break
    if not found:
        return '', 404
    if not want_thumb:
        return _cached(send_file(found))
    # Миниатюра для карточек каталога (webp ~360px), кэшируется на диск.
    # AVIF-вариант отдаём тем, кто его просит (Accept). Замер 25.09.2026: 21 миниатюра
    # webp 710 862 Б → avif 400 258 Б (−44%), на карточку ~19 КБ вместо ~38 КБ.
    wants_avif = 'image/avif' in (request.headers.get('Accept') or '')
    try:
        from PIL import Image
        thumb_cache = os.path.join(img_dir, '_thumbs')
        os.makedirs(thumb_cache, exist_ok=True)
        base = filename.rsplit('/', 1)[-1]
        thumb_path = safe_join(thumb_cache, base + '.webp')
        avif_path = safe_join(thumb_cache, base + '.avif')
        if wants_avif and avif_path:
            if not os.path.exists(avif_path) and thumb_path and os.path.exists(thumb_path):
                try:
                    import pillow_avif  # noqa: F401
                    Image.open(thumb_path).convert('RGB').save(avif_path, 'AVIF', quality=58, speed=6)
                except Exception:
                    app.logger.warning('AVIF-миниатюра не сделана: %s', base, exc_info=True)
            if os.path.exists(avif_path):
                return _cached(send_file(avif_path, mimetype='image/avif'))
        if thumb_path and os.path.exists(thumb_path):
            return _cached(send_file(thumb_path, mimetype='image/webp'))
        if thumb_path:
            im = Image.open(found).convert('RGB')
            w, h = im.size
            nh = max(1, int(h * 360 / w)) if w else h
            im = im.resize((360, nh), Image.Resampling.LANCZOS)
            im.save(thumb_path, 'WEBP', quality=82, method=4)
            return _cached(send_file(thumb_path, mimetype='image/webp'))
    except Exception:
        pass
    return _cached(send_file(found))

@app.route('/privacy')
def privacy():
    return send_file(os.path.join(basedir, 'privacy.html'))

@app.route('/terms')
def terms():
    return send_file(os.path.join(basedir, 'terms.html'))

@app.route('/health')
def health_check():
    try:
        db.session.execute(text('SELECT 1'))
        return jsonify({'status': 'healthy', 'db': 'ok'}), 200
    except Exception:
        # Не раскрываем текст ошибки БД наружу.
        return jsonify({'status': 'unhealthy', 'db': 'error'}), 503

application = app

