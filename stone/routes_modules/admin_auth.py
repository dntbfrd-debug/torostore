from flask import jsonify, request, render_template, session, redirect, url_for
from utils import rate_limit, get_real_ip
from stone.config import ADMIN_PASSWORD_STONE
from stone.middleware import admin_required
from stone.models import LoginAttempt
from db import db
from stone.routes import stone_bp
import secrets
import time
import logging

logger = logging.getLogger(__name__)

# ===== BRUTE FORCE PROTECTION (DB-backed, shared across workers) =====
MAX_FAILED = 5
LOCKOUT_SECONDS = 900  # 15 minutes

# Фолбэк в памяти — на случай ошибки БД (например, SQLite lock).
_fallback = {}


def _get_state(ip):
    """Возвращает {'count': int, 'locked_until': float} для IP."""
    try:
        rec = LoginAttempt.query.get(ip)
        if not rec:
            return {'count': 0, 'locked_until': 0.0}
        return {'count': rec.count or 0, 'locked_until': rec.locked_until or 0.0}
    except Exception:
        return _fallback.get(ip, {'count': 0, 'locked_until': 0.0})


def _set_state(ip, count, locked_until):
    try:
        rec = LoginAttempt.query.get(ip)
        if not rec:
            rec = LoginAttempt(ip=ip, count=0, locked_until=0.0)
            db.session.add(rec)
        rec.count = count
        rec.locked_until = locked_until
        db.session.commit()
    except Exception:
        _fallback[ip] = {'count': count, 'locked_until': locked_until}


def _is_locked_out(ip):
    st = _get_state(ip)
    if st['locked_until'] > time.time():
        return True
    if st['count'] >= MAX_FAILED:
        # Блокировка истекла — сбрасываем счётчик.
        _set_state(ip, 0, 0.0)
    return False


def _record_failure(ip):
    # Атомарный инкремент: при параллельных попытках чтение-запись теряла часть промахов.
    try:
        from sqlalchemy import text as _sql
        db.session.execute(_sql(
            'INSERT INTO login_attempt (ip, count, locked_until) VALUES (:ip, 1, 0.0) '
            'ON CONFLICT(ip) DO UPDATE SET count = login_attempt.count + 1'), {'ip': ip})
        db.session.commit()
        st = _get_state(ip)
        if st['count'] >= MAX_FAILED:
            _set_state(ip, st['count'], time.time() + LOCKOUT_SECONDS)
        return
    except Exception as e:
        logger.warning('admin auth: атомарный счётчик не сработал (%s), старый путь', e)
    st = _get_state(ip)
    count = st['count'] + 1
    locked_until = time.time() + LOCKOUT_SECONDS if count >= MAX_FAILED else 0.0
    _set_state(ip, count, locked_until)


def _clear_failures(ip):
    _set_state(ip, 0, 0.0)


@stone_bp.route('/admin/login', methods=['GET', 'POST'])
@rate_limit(max_per_minute=5)
def admin_login_page():
    if not ADMIN_PASSWORD_STONE:
        return 'Admin panel not configured. Set ADMIN_PASSWORD env var.', 503
    if request.method == 'POST':
        ip = get_real_ip()
        if _is_locked_out(ip):
            remaining = int(_get_state(ip)['locked_until'] - time.time())
            return render_template('stone_admin_login.html', error=f'Слишком много попыток. Подождите {remaining // 60} мин {remaining % 60} сек.')
        pwd = request.form.get('password', '')
        if secrets.compare_digest(pwd, ADMIN_PASSWORD_STONE):
            _clear_failures(ip)
            session['stone_admin_logged_in'] = True
            session['stone_admin_login_at'] = time.time()
            return redirect(url_for('stone.catalog'))
        _record_failure(ip)
        remaining = MAX_FAILED - _get_state(ip)['count']
        msg = f'Неверный пароль. Осталось попыток: {remaining}' if remaining > 0 else 'Слишком много попыток. Подождите 15 минут.'
        return render_template('stone_admin_login.html', error=msg)
    return render_template('stone_admin_login.html', error='')


@stone_bp.route('/admin/api/login', methods=['POST'])
@rate_limit(max_per_minute=10)
def admin_api_login():
    data = request.json or {}
    if not ADMIN_PASSWORD_STONE:
        # Иначе пустой пароль от клиента совпал бы с пустой настройкой и пустил любого.
        return jsonify({'error': 'Admin not configured'}), 503
    ip = get_real_ip()
    if _is_locked_out(ip):
        return jsonify({'error': 'Слишком много попыток. Подождите 15 минут.'}), 429
    pwd = data.get('password', '')
    if secrets.compare_digest(pwd, ADMIN_PASSWORD_STONE):
        _clear_failures(ip)
        session['stone_admin_logged_in'] = True
        session['stone_admin_login_at'] = time.time()
        return jsonify({'success': True})
    _record_failure(ip)
    remaining = MAX_FAILED - _get_state(ip)['count']
    msg = f'Неверный пароль. Осталось попыток: {remaining}' if remaining > 0 else 'Слишком много попыток. Подождите 15 минут.'
    return jsonify({'error': msg}), 401


@stone_bp.route('/admin/logout')
def admin_logout():
    session.pop('stone_admin_logged_in', None)
    session.pop('stone_admin_login_at', None)
    return redirect(url_for('stone.catalog'))
