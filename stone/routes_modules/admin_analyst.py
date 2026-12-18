"""Эндпоинты аналитика в админ-дашборде: мгновенные советы и чат с помощником.

Советы считаются правилами по каноничным метрикам (без модели) — вкладка открывается мгновенно и
цифры в ней всегда совпадают с дашбордом. Чат отвечает через подписку OpenCode Go; числа модель
берёт из снимка метрик и из read-only SQL (см. `stone/services/dash_analyst.py`).
"""
import logging

from flask import jsonify, request

from stone.middleware import admin_required
from stone.routes import stone_bp
from stone.routes_modules.admin_dashboard import build_dashboard_payload
from stone.services import dash_analyst

logger = logging.getLogger(__name__)


@stone_bp.route('/admin/api/dash-advice')
@admin_required
def admin_api_dash_advice():
    """Советы «Помощника»: правила по метрикам, без обращения к модели."""
    payload = build_dashboard_payload()
    cards = dash_analyst.advice_cards(payload)
    return jsonify({
        'cards': cards,
        'summary': dash_analyst.advice_summary(payload, cards),
        'net': payload.get('profit_net'),
        'total_revenue': payload.get('total_revenue'),
        'models': dash_analyst.models_note(),
    })


@stone_bp.route('/admin/api/dash-ask', methods=['POST'])
@admin_required
def admin_api_dash_ask():
    """Вопрос аналитику. Ответ строится только на наших числах и на SQL-срезах."""
    data = request.get_json(silent=True) or {}
    question = (data.get('q') or '').strip()[:1000]
    if not question:
        return jsonify({'error': 'пустой вопрос'}), 400
    history = data.get('history')
    if not isinstance(history, list):
        history = []
    history = [h for h in history[-8:] if isinstance(h, dict)]
    deep = bool(data.get('deep'))
    try:
        payload = build_dashboard_payload()
    except Exception:                                    # noqa: BLE001 — аналитик не должен ронять панель
        logger.warning('dash_ask: метрики не собрались', exc_info=True)
        payload = {}
    result = dash_analyst.ask(question, history=history, payload=payload, deep=deep)
    if result.get('error'):
        logger.warning('dash_ask: %s', result.get('error'))
        return jsonify(result), 502
    return jsonify(result)
