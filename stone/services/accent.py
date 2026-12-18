# -*- coding: utf-8 -*-
"""Цвет вещи по фото — считается ОДИН РАЗ на сервере и хранится в товаре.

Раньше цвет искал браузер каждой карточки при каждом заходе: 61 фото × чтение пикселей —
это работа на главном потоке и рывки при прокрутке. Теперь считается здесь (Pillow) при
загрузке/правке товара, кладётся в поле `accent`, и карточка сразу приходит с готовыми
переменными --accA/--accB/--accC. Браузерный расчёт остался только страховкой для товаров,
у которых цвета ещё нет.

Математика ровно как в браузере (app.js): фото уменьшается до ≤512 px, берётся центральная
площадка 30×30 (ткань вещи), считается средний RGB → HSL. Дальше решает сама вещь:
  • цветная (насыщенность ≥12%) — её оттенок, насыщенность зажата в 30…70%, светлота 66/68/58;
  • белая/чёрная/серая — цвет не выдумывается (S=0), идёт светлота вещи: белая = почти белая
    линия, чёрная = графит, серая = светлый серый.
Хранится строкой: "hsl(...)|hsl(...)|hsl(...)" = --accA|--accB|--accC.
"""
import os

try:
    from PIL import Image
except Exception:                                     # Pillow нет — просто не будет акцента
    Image = None

BASE = os.path.join(os.path.dirname(__file__), '..', '..', 'static', 'stone_imgs')
EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.avif')
R = 15                                                # площадка 30×30


def _sample_dirs():
    return [os.path.abspath(BASE)]


def find_file(img_id):
    """'/si-8110887056_0' → путь к исходнику в static/stone_imgs."""
    if not img_id:
        return None
    name = str(img_id).strip().rsplit('/', 1)[-1]
    if name.startswith('si-'):
        name = name[3:]
    name = name.rsplit('.', 1)[0]
    for d in _sample_dirs():
        for ext in EXTS:
            p = os.path.join(d, name + ext)
            if os.path.exists(p):
                return p
    return None


def _hsl_from_rgb(rr, gg, bb):
    M, mi = max(rr, gg, bb), min(rr, gg, bb)
    d = M - mi
    h = 0.0
    s = 0.0
    if d > 8:
        if M == rr:
            h = ((gg - bb) / d + (6 if gg < bb else 0)) % 6
        elif M == gg:
            h = (bb - rr) / d + 2
        else:
            h = (rr - gg) / d + 4
        h *= 60
        s = d / 255.0
    return h, s, (M + mi) / 2 / 255.0 * 100


def accent_from_file(path):
    """Строка 'hsl(..)|hsl(..)|hsl(..)' или '' если не получилось."""
    if not Image or not path or not os.path.exists(path):
        return ''
    try:
        with Image.open(path) as im:
            im = im.convert('RGB')
            w, hgt = im.size
            dw, dh = min(w, 512), min(hgt, 512)
            im = im.resize((dw, dh), Image.LANCZOS)
            cx, cy = (dw >> 1) - R, (dh >> 1) - R
            box = im.crop((cx, cy, cx + R * 2, cy + R * 2))
            data = list(box.getdata())
    except Exception:
        return ''
    if not data:
        return ''
    n = len(data)
    rr = sum(p[0] for p in data) / n
    gg = sum(p[1] for p in data) / n
    bb = sum(p[2] for p in data) / n
    h, s, Lraw = _hsl_from_rgb(rr, gg, bb)
    Sraw = int(round(s * 100))
    Lraw = int(round(Lraw))
    if Sraw < 12:
        S = 0
        if Lraw > 72:
            Lline, Ltitle, Lprice = 94, 96, 90          # белая вещь
        elif Lraw < 22:
            Lline, Ltitle, Lprice = 58, 62, 54          # чёрная вещь
        else:
            Lline, Ltitle, Lprice = 74, 78, 70          # серая вещь
    else:
        S = int(min(max(Sraw, 30), 70))
        Lline, Ltitle, Lprice = 66, 68, 58
    h = int(round(h))
    return 'hsl(%d,%d%%,%d%%)|hsl(%d,%d%%,%d%%)|hsl(%d,%d%%,%d%%)' % (
        h, S, Lline, h, S, Ltitle, h, S, Lprice)


def accent_from_images(images):
    """images — список '/si-<avito_id>_<n>' из товара."""
    if not images:
        return ''
    if isinstance(images, str):
        return accent_from_file(find_file(images))
    for one in images:
        a = accent_from_file(find_file(one))
        if a:
            return a
    return ''


def for_product(p):
    """Пересчитывает акцент у товара (не сохраняет — это делает вызывающий)."""
    try:
        import json
        imgs = json.loads(p.images) if isinstance(p.images, str) else (p.images or [])
    except Exception:
        imgs = []
    a = accent_from_images(imgs)
    if a:
        p.accent = a
    return a
