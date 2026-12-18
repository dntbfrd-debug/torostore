"""Публикация карточки юзерботом через MTProxy (когда прямой MTProto заблокирован).

Отличие от publish_text.py: клиент берётся из ub_connect.connect_userbot —
сначала пробуется прямое соединение, затем публичные MTProxy. Вид поста
полностью совпадает с обычным текстовым публикатором (премиум-эмодзи, альбом).

Использование: /app/venv/bin/python3 publish_text_proxy.py <avito_id>
Печатает JSON {'ok': true, 'post_id': N, 'via': 'direct'|'host:port'}.
"""
import asyncio
import json
import sys

sys.path.insert(0, '/app')
import publish_text as pt  # noqa: E402
from ub_connect import connect_userbot  # noqa: E402


async def publish(product, verbose=True):
    images = pt.resolve_images(product)
    defect_imgs = pt.resolve_defect_images(product)
    defects_text = (product.get('defects') or '').strip()
    has_nuances = bool(defects_text or defect_imgs)
    caption = pt.build_caption(product, has_nuances)
    entities = pt.custom_emoji_entities(caption)

    client, via = await connect_userbot(pt.API_ID, pt.API_HASH, pt.SESSION, verbose=verbose)
    try:
        ch = await client.get_entity(pt.CHANNEL)
        send_paths, tmp = pt._prepare_photos(images)
        try:
            if not send_paths:
                return {'ok': False, 'error': 'нет валидных фото'}
            if len(send_paths) == 1:
                msg = await client.send_file(ch, send_paths[0], caption=caption,
                                             formatting_entities=entities)
                post_id = msg.id
            else:
                msgs = await client.send_file(ch, send_paths, caption=caption,
                                              formatting_entities=entities)
                post_id = msgs[0].id
        finally:
            pt._cleanup(tmp)

        result = {'ok': True, 'post_id': post_id, 'via': via}
        if has_nuances:
            try:
                group = await pt._get_linked_group(client)
                group_id = await pt._detect_autofwd(client, group, post_id)
                if group_id:
                    await pt._send_defect_photos(client, group, group_id, defect_imgs,
                                                 pt.build_defects_caption(defects_text))
                    result['defects_ok'] = True
                    result['group_id'] = group_id
                else:
                    result['defects_ok'] = False
                    result['error'] = 'авто-пересылка не найдена — комментарий не отправлен'
            except Exception as ex:  # noqa: BLE001
                result['defects_ok'] = False
                result['error'] = f'нюансы не отправлены: {type(ex).__name__}: {str(ex)[:120]}'
        return result
    finally:
        await client.disconnect()


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if not args:
        print(json.dumps({'ok': False, 'error': 'нет avito_id'}, ensure_ascii=False))
        return 1
    product = pt.get_product(args[0])
    if not product:
        print(json.dumps({'ok': False, 'error': 'товар не найден'}, ensure_ascii=False))
        return 1
    result = asyncio.run(publish(product))
    if result.get('ok') and result.get('post_id'):
        pt.save_post_id(args[0], result['post_id'])
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
