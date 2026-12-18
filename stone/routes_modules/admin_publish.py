import logging
from flask import request, jsonify
from stone.models import StoneProduct
from stone.middleware import admin_required
from stone.routes import stone_bp
from db import db
from post_to_channel import publish

logger = logging.getLogger(__name__)


@stone_bp.route('/admin/api/post_to_channel', methods=['POST'])
@admin_required
def admin_api_post_to_channel():
    """Публикует карточку в Telegram-канал @storetoro (кнопка «Опубликовать»)."""
    data = request.get_json(silent=True) or {}
    avito_id = data.get('avito_id', '').strip()
    if not avito_id:
        return jsonify({'error': 'Не указан avito_id'}), 400

    product = StoneProduct.query.filter_by(avito_id=avito_id).first()
    if not product:
        return jsonify({'error': 'Товар не найден'}), 404

    payload = {
        'title': product.title,
        'size': product.size,
        'season': product.season,
        'art': product.art,
        'condition': product.condition,
        'price': product.price,
        'price_string': product.price_string,
        'defects': product.defects,
        'avito_id': product.avito_id,
        'images': product.images or '[]',
        'defect_images': product.defect_images or '[]',
        'video_url': getattr(product, 'video_url', '') or '',
    }

    try:
        result = publish(payload)
    except Exception as e:
        logger.exception('post_to_channel failed for %s', avito_id)
        return jsonify({'success': False, 'error': f'Ошибка публикации: {e}'}), 500

    if result.get('ok'):
        post_id = result.get('post_id')
        if post_id:
            try:
                product.post_id = post_id
                db.session.commit()
            except Exception as e:
                logger.warning('Не удалось сохранить post_id для %s: %s', avito_id, e)
        has_nuances = bool(product.defects or (product.defect_images and product.defect_images != '[]'))
        return jsonify({'success': True, 'avito_id': avito_id,
                        'post_id': post_id,
                        'has_nuances': has_nuances})
    return jsonify({'success': False,
                    'error': result.get('error', 'Ошибка публикации')}), 500
