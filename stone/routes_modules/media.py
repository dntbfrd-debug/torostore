import os as _os
import re
from flask import send_from_directory, abort, request, make_response
from stone.routes import stone_bp

SAFE_FILENAME = re.compile(r'^[a-zA-Z0-9_\-\.]+$')

def _is_safe_filename(filename):
    if not filename:
        return False
    if '..' in filename or '/' in filename or '\\' in filename:
        return False
    return bool(SAFE_FILENAME.match(filename))


def _cached(resp):
    """Длинный кэш картинки ставим во Flask, а не только в nginx.

    Замер 25.09.2026: Flask по умолчанию отдавал «Cache-Control: no-cache», nginx добавлял
    своё «public, max-age=31536000, immutable» — уходило ДВА заголовка, и из-за присутствия
    no-cache браузер перепроверял КАЖДОЕ фото (лишний RTT на каждую картинку каталога).
    Имя файла содержит id и суффикс размера, то есть картинка неизменяема — можно смело 1 год.
    """
    resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    resp.headers['Vary'] = 'Accept'
    return resp


@stone_bp.route('/static/stone_imgs/<path:filename>')
def stone_img(filename):
    if not _is_safe_filename(filename.rsplit('/', 1)[-1] if '/' in filename else filename):
        abort(400)
    return _cached(send_from_directory(_os.path.join(_os.path.dirname(__file__), '..', '..', 'static', 'stone_imgs'), filename))


@stone_bp.route('/media/<path:filename>')
def serve_stone_media(filename):
    img_dir = _os.path.join(_os.path.dirname(__file__), '..', '..', 'static', 'stone_imgs')
    basename = filename.rsplit('/', 1)[-1] if '/' in filename else filename
    if not _is_safe_filename(basename):
        abort(400)
    mime = None
    if not _os.path.splitext(filename)[1]:
        # AVIF ~ в полтора раза легче webp при том же кадре. Отдаём его, если браузер
        # сам сказал, что понимает (старые Android WebView получают webp — как раньше).
        wants_avif = 'image/avif' in (request.headers.get('Accept') or '')
        exts = ('.avif', '.webp', '.png') if wants_avif else ('.webp', '.png')
        for ext in exts:
            if _os.path.exists(_os.path.join(img_dir, filename + ext)):
                filename = filename + ext
                break
        if filename.endswith('.avif'):
            mime = 'image/avif'
    resp = send_from_directory(img_dir, filename, mimetype=mime) if mime else send_from_directory(img_dir, filename)
    return _cached(resp)

