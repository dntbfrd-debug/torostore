#!/usr/bin/env python3
"""Скидка на все активные карточки.

apply <процент> <дней>  — поставить скидку (цена = -процент%, округление до 100 ₽,
                          old_price = прежняя цена, discount_ends_at = срок).
undo                    — вернуть цены из снимка.
auto                    — вернуть цены, если срок снимка истёк (для cron).
"""
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta

DB = '/app/users.db'
SNAP = '/app/state/discount_snapshot.json'


def price_str(n):
    return f'{n:,} ₽'.replace(',', '.')


def write(db, aid, price, old, ps, ends):
    db.execute(
        'update stone_product set price=?, old_price=?, price_string=?, discount_ends_at=? '
        'where avito_id=?', (price, old, ps, ends, aid))


def do_apply(pct, days):
    if os.path.exists(SNAP):
        sys.exit(f'скидка уже стоит: {SNAP} существует, сначала undo')
    until = datetime.utcnow() + timedelta(days=days)
    ends = until.strftime('%Y-%m-%d %H:%M:%S.%f')
    db = sqlite3.connect(DB)
    items, total_old, total_new = [], 0, 0
    for aid, price, old, ps, old_ends in db.execute(
            'select avito_id, price, old_price, price_string, discount_ends_at '
            'from stone_product where is_active=1').fetchall():
        items.append({'avito_id': aid, 'price': price, 'old_price': old,
                      'price_string': ps, 'discount_ends_at': old_ends})
        new = int(round(price * (100 - pct) / 100 / 100)) * 100
        write(db, aid, new, price, price_str(new), ends)
        total_old += price
        total_new += new
    db.commit()
    with open(SNAP, 'w') as f:
        json.dump({'until': ends, 'pct': pct, 'items': items}, f, ensure_ascii=False)
    print(f'скидка -{pct}% до {ends} UTC: {len(items)} карточек, '
          f'{price_str(total_old)} -> {price_str(total_new)}')


def do_undo():
    if not os.path.exists(SNAP):
        print('снимка нет, откатывать нечего')
        return
    snap = json.load(open(SNAP))
    db = sqlite3.connect(DB)
    for s in snap['items']:
        write(db, s['avito_id'], s['price'], s['old_price'], s['price_string'],
              s['discount_ends_at'])
    db.commit()
    os.remove(SNAP)
    print(f'откачено {len(snap["items"])} карточек')


def do_auto():
    if not os.path.exists(SNAP):
        return
    snap = json.load(open(SNAP))
    if datetime.utcnow() >= datetime.fromisoformat(snap['until']):
        do_undo()


if __name__ == '__main__':
    cmd = sys.argv[1:2]
    if cmd == ['apply']:
        do_apply(int(sys.argv[2]), int(sys.argv[3]))
    elif cmd == ['undo']:
        do_undo()
    elif cmd == ['auto']:
        do_auto()
    else:
        sys.exit(__doc__)
