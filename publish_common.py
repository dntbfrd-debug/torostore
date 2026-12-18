# -*- coding: utf-8 -*-
"""Общие помощники публикации товаров в Telegram-канал (publish_text.py / post_to_channel.py)."""
import json
import os

BASE = '/app'
IMG_DIR = os.path.join(BASE, 'static', 'stone_imgs')
MAX_MEDIA = 10


def _json_list(raw):
    try:
        v = json.loads(raw or '[]')
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _resolve_name(name):
    for prefix in ('/stone/media/', '/stone/static/stone_imgs/', '/si-'):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    full = name.replace('_thumb', '')
    for cand in (full + '.webp', full + '.jpg', full + '.png',
                 name + '.webp', name + '.jpg', name + '.png', full):
        p = os.path.join(IMG_DIR, cand)
        if os.path.exists(p):
            return p
    return None


def resolve_images(product):
    out = []
    for name in _json_list(product['images']):
        p = _resolve_name(name)
        if p and p not in out:
            out.append(p)
    return out[:MAX_MEDIA]


def resolve_defect_images(product):
    out = []
    for name in _json_list(product.get('defect_images')):
        p = _resolve_name(name)
        if p and p not in out:
            out.append(p)
    return out[:MAX_MEDIA]


def price_display(price):
    return '{:,}'.format(int(price or 0)).replace(',', ' ')


def build_defects_caption(defects_text):
    defects_text = (defects_text or '').strip()
    return f'⚠ Нюансы: {defects_text}' if defects_text else '⚠ Нюансы'
