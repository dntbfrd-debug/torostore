#!/usr/bin/env python3
"""
Add a StoneProduct to the toro store DB, converting photos to webp (full + thumb).

Designed to be called by the Агент agent when the owner says
"бро хочу добавить товар" and sends photos.

Usage:
  /app/venv/bin/python3 add_product.py \
      --title "1/4 zip Stone Island" --price 11500 --category sweaters \
      --size L --condition "8.5/10" --defects "Растянуты локти" \
      --description "..." \
      --cover cover.jpg --modal modal.jpg --defect d1.jpg --defect d2.jpg
"""
import argparse
import json
import os
import secrets
import sqlite3
from datetime import datetime

IMGS_DIR = '/app/static/stone_imgs'
DB_PATH = '/app/users.db'
IMG_QUALITY = 92
THUMB_QUALITY = 75


def process_image(src, name_full, name_thumb):
    """Convert one image to webp full (2000px) + thumb (800px). Returns media URL."""
    from PIL import Image
    img = Image.open(src)
    if img.mode in ('RGBA', 'P'):
        img = img.convert('RGBA')
    else:
        img = img.convert('RGB')
    thumb = img.copy()
    thumb.thumbnail((800, 800), Image.LANCZOS)
    tp = os.path.join(IMGS_DIR, name_thumb)
    thumb.save(tp, 'WEBP', quality=THUMB_QUALITY, method=6)
    # AVIF-варианты для каталога (800 / 600 / 480): тот же кадр, вес меньше ~40%.
    try:
        import pillow_avif  # noqa: F401
        for _w, _sfx in ((800, ''), (600, '600'), (480, '480')):
            v = thumb.copy().convert('RGB')
            if v.width > _w:
                v = v.resize((_w, max(1, round(v.height * _w / v.width))), Image.LANCZOS)
            ap = os.path.join(IMGS_DIR, name_thumb.replace('.webp', _sfx + '.avif'))
            v.save(ap, 'AVIF', quality=62, speed=6)
            os.chmod(ap, 0o644)
    except Exception:
        pass
    os.chmod(tp, 0o644)
    fp = os.path.join(IMGS_DIR, name_full)
    img.thumbnail((2000, 2000), Image.LANCZOS)
    img.save(fp, 'WEBP', quality=IMG_QUALITY, method=6)
    os.chmod(fp, 0o644)
    return '/stone/media/' + name_thumb.replace('.webp', '')


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--title', required=True)
    p.add_argument('--price', type=int, required=True)
    p.add_argument('--category', default='')
    p.add_argument('--size', default='')
    p.add_argument('--season', default='')
    p.add_argument('--condition', default='')
    p.add_argument('--art', default='')
    p.add_argument('--defects', default='')
    p.add_argument('--description', default='')
    p.add_argument('--cover', action='append', default=[])
    p.add_argument('--modal', action='append', default=[])
    p.add_argument('--defect', action='append', default=[])
    p.add_argument('--inactive', action='store_true')
    args = p.parse_args()

    ts = datetime.now().strftime('%y%m%d%H%M%S%f')
    rnd = secrets.token_hex(3)

    # Gallery: cover photo(s) first, then modal photo(s).
    ordered = args.cover + args.modal
    gallery = []
    for i, src in enumerate(ordered):
        name = f'upload_{ts}_{rnd}_{i}.webp'
        name_thumb = f'upload_{ts}_{rnd}_{i}_thumb.webp'
        gallery.append(process_image(src, name, name_thumb))

    defect_urls = []
    for j, src in enumerate(args.defect):
        idx = len(ordered) + j
        name = f'upload_{ts}_{rnd}_{idx}.webp'
        name_thumb = f'upload_{ts}_{rnd}_{idx}_thumb.webp'
        defect_urls.append(process_image(src, name, name_thumb))

    avito_id = 'st' + datetime.now().strftime('%y%m%d%H%M%S')
    price_string = f"{args.price:,} ₽".replace(',', '.')
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')

    con = sqlite3.connect(DB_PATH)
    cur = con.cursor()
    cur.execute(
        """INSERT INTO stone_product
           (avito_id, title, description, price, price_string, images, size, season,
            art, condition, defects, defect_images, category, is_active, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (avito_id, args.title.strip(), args.description.strip(), args.price, price_string,
         json.dumps(gallery, ensure_ascii=False), args.size.strip(), args.season.strip(),
         args.art.strip(), args.condition.strip(), args.defects.strip(),
         json.dumps(defect_urls, ensure_ascii=False), args.category.strip(),
         0 if args.inactive else 1, now, now),
    )
    con.commit()
    new_id = cur.lastrowid
    con.close()

    print(f"OK avito_id={avito_id} id={new_id} price={price_string}")
    print("images:", json.dumps(gallery, ensure_ascii=False))
    print("defect_images:", json.dumps(defect_urls, ensure_ascii=False))


if __name__ == '__main__':
    main()
