# -*- coding: utf-8 -*-
"""Серверная генерация картинки с замерами (стрелки поверх обложки).

Используется ботом: при нажатии «Купить» покупателю отправляется фото с замерами.
Стиль повторяет фронтовую SVG-оверлей: золотые стрелки, пунктирные указатели,
бейджи с названием и значением (квадрат со скошенным верхним правым углом).
"""
import os
import io
import json
import math

from PIL import Image, ImageDraw, ImageFont, ImageEnhance

BASE = '/app'
IMG_DIR = os.path.join(BASE, 'static', 'stone_imgs')
FONT_DIR = os.path.join(BASE, 'static')

MEASURE_COLORS = {'A': '#CFC7B4', 'B': '#DED7C4', 'C': '#BFB7A4', 'D': '#C97A45'}

MEASURE_SCHEMES = {
    'tops': {
        'labels': {'A': 'Плечи', 'B': 'Грудь', 'C': 'Длина', 'D': 'Рукав'},
        'items': {
            'A': {'x1': 0.14, 'y1': 0.20, 'x2': 0.86, 'y2': 0.20, 'bx': 0.30, 'by': 0.08, 'tx': 0.36, 'ty': 0.20},
            'B': {'x1': 0.17, 'y1': 0.40, 'x2': 0.83, 'y2': 0.40, 'bx': 0.76, 'by': 0.30, 'tx': 0.68, 'ty': 0.40},
            'C': {'x1': 0.50, 'y1': 0.12, 'x2': 0.50, 'y2': 0.88, 'bx': 0.32, 'by': 0.70, 'tx': 0.50, 'ty': 0.74},
            'D': {'x1': 0.80, 'y1': 0.20, 'x2': 0.95, 'y2': 0.55, 'bx': 0.88, 'by': 0.70, 'tx': 0.90, 'ty': 0.55},
        },
    },
    'pants': {
        'labels': {'A': 'Пояс', 'B': 'По боку', 'C': 'Внутр. шов', 'D': 'Низ'},
        'items': {
            'A': {'x1': 0.30, 'y1': 0.12, 'x2': 0.70, 'y2': 0.12, 'bx': 0.50, 'by': 0.24, 'tx': 0.50, 'ty': 0.12},
            'B': {'x1': 0.28, 'y1': 0.12, 'x2': 0.28, 'y2': 0.88, 'bx': 0.12, 'by': 0.50, 'tx': 0.28, 'ty': 0.50},
            'C': {'x1': 0.55, 'y1': 0.44, 'x2': 0.55, 'y2': 0.88, 'bx': 0.72, 'by': 0.62, 'tx': 0.55, 'ty': 0.66},
            'D': {'x1': 0.24, 'y1': 0.88, 'x2': 0.76, 'y2': 0.88, 'bx': 0.50, 'by': 0.78, 'tx': 0.50, 'ty': 0.88},
        },
    },
}


def _scheme_for(category):
    if category in ('jackets', 'hoodies', 'sweaters'):
        return MEASURE_SCHEMES['tops']
    if category == 'pants':
        return MEASURE_SCHEMES['pants']
    return None


def _resolve_cover(images):
    for raw in images:
        name = (raw or '').strip()
        if not name:
            continue
        for prefix in ('/stone/media/', '/stone/static/stone_imgs/', '/si-'):
            if name.startswith(prefix):
                name = name[len(prefix):]
                break
        name = name.replace('_thumb', '')
        for cand in (name + '.webp', name + '.jpg', name + '.png', name):
            p = os.path.join(IMG_DIR, cand)
            # Имя приходит из данных товара: не даём выйти за папку картинок.
            if not os.path.abspath(p).startswith(os.path.abspath(IMG_DIR) + os.sep):
                continue
            if os.path.exists(p):
                return p
    return None


def _rgb(h):
    h = h.lstrip('#')
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _dim(h, f):
    r, g, b = _rgb(h)
    return (int(r * f), int(g * f), int(b * f))


def _fmt(v):
    v = (v or '').strip()
    if not v:
        return ''
    if 'см' in v or 'cm' in v:
        return v
    if v and v[0].isdigit():
        return v + ' см'
    return v


def _arrow(draw, x, y, ux, uy, color, ah, aw):
    tip = (x + ux * ah, y + uy * ah)
    b1 = (x - uy * aw, y + ux * aw)
    b2 = (x + uy * aw, y - ux * aw)
    draw.polygon([tip, b1, b2], fill=color)


def _dashed_line(draw, x1, y1, x2, y2, color, width=2, dash=7, gap=4):
    length = math.hypot(x2 - x1, y2 - y1)
    if length <= 0:
        return
    ux = (x2 - x1) / length
    uy = (y2 - y1) / length
    pos = 0.0
    while pos < length:
        end = min(pos + dash, length)
        draw.line([x1 + ux * pos, y1 + uy * pos, x1 + ux * end, y1 + uy * end],
                  fill=color, width=width)
        pos += dash + gap


def _badge(draw, cx, cy, name, value, fs, name_fs, color, font_val, font_name):
    pad_x = int(fs * 0.55)
    pad_y = int(fs * 0.4)
    name_h = int(name_fs * 1.25)
    line_h = int(fs * 1.25)
    w_name = draw.textlength(name, font=font_name)
    w_value = draw.textlength(value, font=font_val)
    bw = int(max(w_name, w_value) + pad_x * 2)
    bh = pad_y * 2 + name_h + line_h
    x = cx - bw / 2.0
    y = cy - bh / 2.0
    cut = min(int(bh * 0.45), 12)
    pts = [(x, y), (x + bw - cut, y), (x + bw, y + cut), (x + bw, y + bh), (x, y + bh)]
    draw.polygon(pts, fill=(10, 10, 8), outline=color)
    draw.text((cx, y + pad_y), name, font=font_name, fill=(237, 232, 220), anchor='ma')
    draw.text((cx, y + pad_y + name_h), value, font=font_val, fill=color, anchor='ma')


def generate_measurement_image(product):
    """product — StoneProduct. Возвращает JPEG-байты или None."""
    try:
        imgs = json.loads(product.images or '[]')
    except Exception:
        imgs = []
    src = _resolve_cover(imgs)
    if not src:
        return None
    scheme = _scheme_for(product.category)
    if not scheme:
        return None
    vals = {
        'A': (product.measure_a or '').strip(),
        'B': (product.measure_b or '').strip(),
        'C': (product.measure_c or '').strip(),
        'D': (product.measure_d or '').strip(),
    }
    if not any(vals.values()):
        return None

    img = Image.open(src).convert('RGB')
    img = ImageEnhance.Brightness(img).enhance(0.62)
    W, H = img.size
    draw = ImageDraw.Draw(img)

    fs = max(13, int(W * 0.024))
    name_fs = max(8, int(fs * 0.62))
    sw = max(2, int(W * 0.0022))
    glow_w = max(4, int(W * 0.006))
    ah = max(7, int(W * 0.012))
    aw = max(4, int(W * 0.006))

    font_val = None
    font_name = None
    for fp in ('jetbrains-700.ttf', 'onest-700.ttf'):
        p = os.path.join(FONT_DIR, fp)
        if os.path.exists(p):
            font_val = ImageFont.truetype(p, fs)
            break
    for fp in ('jetbrains-400.ttf', 'onest-400.ttf'):
        p = os.path.join(FONT_DIR, fp)
        if os.path.exists(p):
            font_name = ImageFont.truetype(p, name_fs)
            break
    if font_val is None:
        font_val = ImageFont.load_default()
    if font_name is None:
        font_name = font_val

    for k, v in vals.items():
        if not v:
            continue
        it = scheme['items'].get(k)
        if not it:
            continue
        color = _rgb(MEASURE_COLORS[k])
        label = scheme['labels'][k]
        value = _fmt(v)
        x1 = it['x1'] * W
        y1 = it['y1'] * H
        x2 = it['x2'] * W
        y2 = it['y2'] * H
        dx = x2 - x1
        dy = y2 - y1
        length = math.hypot(dx, dy)
        if length <= 0:
            continue
        ux = dx / length
        uy = dy / length
        # свечение
        draw.line([x1, y1, x2, y2], fill=_dim(MEASURE_COLORS[k], 0.35), width=glow_w)
        # основная линия
        draw.line([x1, y1, x2, y2], fill=color, width=sw)
        # наконечники
        _arrow(draw, x1, y1, -ux, -uy, color, ah, aw)
        _arrow(draw, x2, y2, ux, uy, color, ah, aw)
        # пунктирная линия-указатель
        bx = it['bx'] * W
        by = it['by'] * H
        tx = it['tx'] * W
        ty = it['ty'] * H
        _dashed_line(draw, bx, by, tx, ty, color, width=2, dash=7, gap=4)
        # бейдж
        _badge(draw, bx, by, label, value, fs, name_fs, color, font_val, font_name)

    buf = io.BytesIO()
    img.save(buf, 'JPEG', quality=92)
    return buf.getvalue()
