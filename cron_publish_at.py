"""Отложенная публикация карточки в @storetoro в заданное время (МСК).

Запускается кроном no_agent: печатает итог всегда — успех или текст ошибки.

    publish_at.py <avito_id> [--expect-title "…"] [--expect-price N]

Порядок: хранитель жив → карточка совпадает с заказом → publish() → отчёт.
"""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request

VENV = '/app/venv/bin/python'
PROJ = '/app'

PRELUDE = (
    'import sys, types, json;'
    'stub = types.ModuleType("stone.services.rich_card");'
    'stub.build = lambda *a, **k: {};'
    'sys.modules["stone.services.rich_card"] = stub;'
    'sys.path.insert(0, "/app");'
    'import post_to_channel as p;'
)


def log(msg):
    print('[%s] %s' % (time.strftime('%H:%M:%S'), msg), flush=True)


def py(code, timeout=120):
    env = dict(os.environ)
    env['PYTHONPATH'] = ''
    return subprocess.run([VENV, '-c', code], cwd=PROJ, env=env,
                          capture_output=True, text=True, timeout=timeout)


def last_json(stdout, prefix='RESULT '):
    for line in (stdout or '').splitlines()[::-1]:
        if line.startswith(prefix):
            try:
                return json.loads(line[len(prefix):])
            except Exception:  # noqa: BLE001
                return None
        if prefix == '' and line.strip().startswith('{'):
            try:
                return json.loads(line)
            except Exception:  # noqa: BLE001
                return None
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('target')
    ap.add_argument('--expect-title', default='')
    ap.add_argument('--expect-price', type=int, default=0)
    args = ap.parse_args()

    try:
        with urllib.request.urlopen('http://127.0.0.1:9131/status', timeout=10) as r:
            st = json.load(r)
    except Exception as exc:  # noqa: BLE001
        log('НЕ ВЫЛОЖЕНА: хранитель недоступен (%s)' % exc)
        return 1
    log('хранитель: connected=%s via=%s premium=%s'
        % (st.get('connected'), st.get('via'), st.get('premium')))
    if not st.get('connected'):
        log('НЕ ВЫЛОЖЕНА: юзербот не на связи (%s)' % (st.get('last_error') or '—'))
        return 1

    chk = py(PRELUDE +
             'pr = dict(p.get_product("%s"));'
             'print(json.dumps({"title": pr["title"], "price": pr["price"], "size": pr["size"]}, ensure_ascii=False))'
             % args.target)
    data = last_json(chk.stdout, prefix='')
    if not data:
        log('НЕ ВЫЛОЖЕНА: карточка не читается\n%s' % (chk.stderr or '')[-500:])
        return 1
    log('карточка: %s · %s ₽ · размер %s'
        % (data.get('title'), data.get('price'), data.get('size')))
    if args.expect_title and data.get('title') != args.expect_title:
        log('НЕ ВЫЛОЖЕНА: название не совпало с заказом')
        return 1
    if args.expect_price and int(data.get('price') or 0) != args.expect_price:
        log('НЕ ВЫЛОЖЕНА: цена не совпала с заказом')
        return 1

    out = py(PRELUDE +
             'row = p.get_product("%s");'
             'product = {k: row[k] for k in row.keys()};'
             'print("RESULT " + json.dumps(p.publish(product), ensure_ascii=False))' % args.target,
             timeout=420)
    res = last_json(out.stdout)
    if not res:
        log('НЕ ВЫЛОЖЕНА: публикатор не вернул результат\nstdout=%s\nstderr=%s'
            % ((out.stdout or '')[-300:], (out.stderr or '')[-500:]))
        return 1
    if not res.get('ok'):
        log('НЕ ВЫЛОЖЕНА: %s (%s)' % (res.get('error'), res.get('detail') or '—'))
        return 1
    pid = res.get('post_id')
    defects = res.get('defects') or {}
    log('ВЫЛОЖЕНА: пост %s · https://t.me/storetoro/%s' % (pid, pid))
    if pid:
        try:
            c = sqlite3.connect(os.path.join(PROJ, 'users.db'))
            c.execute('UPDATE stone_product SET post_id=? WHERE avito_id=?', (pid, args.target))
            c.commit(); c.close()
        except Exception as exc:  # noqa: BLE001
            log('post_id не сохранён: %s' % exc)
    log('нюансы: %s' % ('фото ушли комментарием' if defects.get('ok')
                        else 'НЕ прикрепились: %s' % (defects.get('error') or '—')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
