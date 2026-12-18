import logging
import re
import threading
import time
from datetime import datetime
from functools import wraps
from flask import request, jsonify, session, redirect, url_for
from db import db
from stone.models import VisitorLog
from stone.config import ADMIN_PASSWORD_STONE, VISIT_BATCH_SIZE
from utils import get_real_ip

logger = logging.getLogger(__name__)

_visit_batch = []
_visit_counter = 0
_visit_ip_times = {}  # {ip: last_logged_timestamp}
_visit_lock = threading.Lock()  # батч посещений пишут несколько потоков gunicorn
VISIT_IP_MAX = 5000             # словарь IP не должен расти бесконечно
VISIT_IP_COOLDOWN = 5  # seconds between visits from same IP

_BOT_PATTERNS = re.compile(
    r'bot|crawl|spider|scrap|curl|wget|python|java|http|scan|'
    r'checker|monitor|uptime|yandex|googlebot|bingbot|slurp|'
    r'duckduck|baidu|facebook|twitter|linkedin|whatsapp|'
    r'telegrambot|vk|ahrefs|semrush|majestic|rogerbot|'
    r'dotbot|pinterest|applebot|petal|sogou|yisou',
    re.IGNORECASE,
)

_BOT_IPS = {'127.0.0.1', '::1', '0.0.0.0'}

# Адрес самого сервера: с него идут http-проверки, мониторинг и наши же тесты сайта.
# Такие запросы — не посетители, иначе статистика врёт (в сентябре 2026 было ~40% мусора).
_SELF_IPS = {'127.0.0.1'}

# Не считаем визитами запросы картинок/статики: они раздували «визиты» в разы.
_SKIP_VISIT_PREFIXES = ('/stone/media/', '/static/', '/si-', '/favicon', '/robots.txt', '/sitemap')
_SKIP_VISIT_EXT = ('.png', '.jpg', '.jpeg', '.webp', '.avif', '.gif', '.svg', '.ico', '.css',
                   '.js', '.map', '.json', '.woff', '.woff2', '.ttf', '.mp4', '.txt')


def _is_automation():
    """Наши собственные автопроверки (playwright/headless) — не посетители."""
    ua = (request.headers.get('User-Agent') or '').lower()
    return 'headlesschrome' in ua or 'playwright' in ua or 'lighthouse' in ua


def _is_bot():
    ua = request.headers.get('User-Agent', '')
    if not ua or len(ua) < 20:
        return True
    if _BOT_PATTERNS.search(ua):
        return True
    ip = get_real_ip()
    if ip in _BOT_IPS or ip in _SELF_IPS:
        return True

    if ip.startswith(('10.', '192.168.', '172.16.', '172.17.', '172.18.',
                      '172.19.', '172.20.', '172.21.', '172.22.', '172.23.',
                      '172.24.', '172.25.', '172.26.', '172.27.', '172.28.',
                      '172.29.', '172.30.', '172.31.')):
        return True
    return False


def _parse_ua(ua):
    dev = 'desktop'
    br = 'other'
    os = 'other'
    if not ua:
        return dev, br, os
    low = ua.lower()
    if 'mobile' in low or 'android' in low and 'tablet' not in low:
        dev = 'phone'
    elif 'tablet' in low or 'ipad' in low:
        dev = 'tablet'
    if 'iphone' in low or 'ipad' in low or 'ipod' in low:
        os = 'iOS'
    elif 'android' in low:
        os = 'Android'
    elif 'windows' in low:
        os = 'Windows'
    elif 'macintosh' in low or 'mac os' in low:
        os = 'macOS'
    elif 'linux' in low:
        os = 'Linux'
    if 'chrome' in low and 'edg' not in low:
        br = 'Chrome'
    elif 'firefox' in low:
        br = 'Firefox'
    elif 'safari' in low and 'chrome' not in low:
        br = 'Safari'
    elif 'edg' in low:
        br = 'Edge'
    elif 'opera' in low or 'opr' in low:
        br = 'Opera'
    elif 'yandex' in low:
        br = 'Yandex'
    return dev, br, os


def track_visit():
    global _visit_counter, _visit_batch
    if request.path.startswith('/stone/api/') or request.path.startswith('/stone/admin/api/'):
        return
    # только настоящие страницы: картинки и статика визитами не считаются
    _p = request.path.lower()
    if _p.startswith(_SKIP_VISIT_PREFIXES) or _p.endswith(_SKIP_VISIT_EXT):
        return
    if _is_automation() or _is_bot():
        return
    ip = get_real_ip()

    # Rate-limit: max 1 visit per IP per VISIT_IP_COOLDOWN seconds
    now = time.time()
    # Проверка кулдауна и запись времени — под одним замком: иначе два запроса с одного
    # IP успевали пройти проверку одновременно и визит засчитывался дважды.
    with _visit_lock:
        if ip in _visit_ip_times and now - _visit_ip_times[ip] < VISIT_IP_COOLDOWN:
            return
        _visit_ip_times[ip] = now
        if len(_visit_ip_times) > VISIT_IP_MAX:
            _cut = now - VISIT_IP_COOLDOWN
            for _k in [k for k, v in list(_visit_ip_times.items()) if v < _cut]:
                _visit_ip_times.pop(_k, None)

    is_webapp = '/webapp' in request.path or session.get('stone_is_webapp', False)
    source = 'webapp' if is_webapp else 'site'
    ua = request.headers.get('User-Agent', '')
    dev, br, os_ = _parse_ua(ua)
    # В батч кладём СЛОВАРЬ, а не ORM-объект: батч общий для всех потоков gunicorn, а объект,
    # вложенный в сессию одного потока, второй поток вложить уже не может — отсюда алерт
    # 13.10.2026 «Failed to flush visit batch … Object '<VisitorLog>' is already attached
    # to session '2048' (this is '2049')». Ядровый INSERT такой привязки не создаёт.
    visit_time = datetime.utcnow()   # время визита, а не время записи батча
    with _visit_lock:
        _visit_batch.append({
            'ip': ip, 'path': request.path[:200], 'source': source,
            'device': dev, 'browser': br, 'os': os_, 'created_at': visit_time,
        })
        _visit_counter += 1
        # Порог, своп батча и сброс счётчика — под ОДНИМ замком: иначе два потока уходили
        # во flush с одними и теми же записями (дубли и «already attached») и затирали
        # записи, добавленные вторым потоком, пока шла запись.
        batch = None
        if _visit_counter >= VISIT_BATCH_SIZE:
            batch, _visit_batch = _visit_batch, []
            _visit_counter = 0
    if batch is None:
        return
    if not _flush_visits(batch):
        with _visit_lock:
            if len(_visit_batch) > VISIT_BATCH_SIZE * 4:
                # защита от неограниченного роста, если БД стабильно недоступна
                logger.error("Dropping %d visit records after repeated failures", len(_visit_batch))
            else:
                _visit_batch[:0] = batch   # записи не теряем — возвращаем в очередь


def flush_pending_visits():
    """Записать всё, что накопилось (админка: «онлайн» и «сегодня» показывают и несохранённое).

    Забирает батч под замком: иначе админка и запрос посетителя флашат один и тот же список.
    """
    global _visit_counter
    with _visit_lock:
        batch, _visit_batch = _visit_batch, []
        _visit_counter = 0
    return _flush_visits(batch)


def _flush_visits(batch, attempts=3):
    """Пишет батч посещений, переживая временные блокировки SQLite.

    Записи — обычные словари и ядровый INSERT (db.session.execute(db.insert(...))): ORM-объекты
    тут не годятся, потому что батч общий для потоков gunicorn (см. коммент в track_visit).
    Возвращает True при успехе. Батч НЕ очищается здесь: вызывающий решает,
    оставить ли записи для следующей попытки (потеря данных в логе посещений
    ничем не оправдана, а `database is locked` при 2 воркерах × 4 потока —
    штатная ситуация, она лечится повтором, а не потерей батча).
    """
    if not batch:
        return True
    delay = 0.2
    for attempt in range(1, attempts + 1):
        try:
            db.session.execute(db.insert(VisitorLog), batch)
            db.session.commit()
            if attempt > 1:
                logger.warning("Visit batch flushed on attempt %d", attempt)
            return True
        except Exception:
            db.session.rollback()
            # exc_info обязателен: без трейсбека ошибку невозможно диагностировать
            logger.error("Failed to flush visit batch (attempt %d/%d)", attempt, attempts, exc_info=True)
            if attempt < attempts:
                time.sleep(delay)
                delay *= 3
    return False


ADMIN_SESSION_MAX_AGE = 14400  # 4 hours

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not ADMIN_PASSWORD_STONE:
            return jsonify({'error': 'Admin not configured'}), 503
        if not session.get('stone_admin_logged_in'):
            return redirect(url_for('stone.admin_login_page'))
        login_at = session.get('stone_admin_login_at', 0)
        if time.time() - login_at > ADMIN_SESSION_MAX_AGE:
            session.pop('stone_admin_logged_in', None)
            session.pop('stone_admin_login_at', None)
            return redirect(url_for('stone.admin_login_page'))
        return f(*args, **kwargs)
    return decorated

def admin_origin_check():
    """Защита админских запросов от чужого сайта.

    Браузер сам прикладывает Origin (или Referer). Если хост не наш - отклоняем.
    Запросы без этих заголовков не ломаем: CSRF-защита не должна мешать работе.
    """
    try:
        if request.method not in ('POST', 'PUT', 'PATCH', 'DELETE'):
            return None
        if not request.path.startswith('/stone/admin/'):
            return None
        origin = request.headers.get('Origin') or request.headers.get('Referer') or ''
        if not origin:
            return None
        from urllib.parse import urlparse
        from stone.config import BASE_URL
        host = urlparse(origin).netloc
        good = urlparse(BASE_URL).netloc
        if host and good and host != good:
            logger.warning('admin API: чужой Origin %s на %s', host, request.path)
            return jsonify({'error': 'forbidden'}), 403
    except Exception:
        return None
