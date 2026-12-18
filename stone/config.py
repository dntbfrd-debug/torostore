import os

BOT_TOKEN_STONE = os.environ.get('BOT_TOKEN_STONE', os.environ.get('BOT_TOKEN', ''))
ADMIN_CHAT_ID = os.environ.get('ADMIN_CHAT_ID', '0')
SELLER_CHAT_ID = os.environ.get('SELLER_CHAT_ID') or ADMIN_CHAT_ID
SELLER_CHAT_IDS = [x.strip() for x in os.environ.get('SELLER_CHAT_IDS', '').split(',') if x.strip()] or [SELLER_CHAT_ID]
ERROR_ALERT_CHAT_ID = os.environ.get('ERROR_CHAT_ID', ADMIN_CHAT_ID)
ERROR_ALERT_MIN_INTERVAL = int(os.environ.get('ERROR_ALERT_MIN_INTERVAL', '60'))
ADMIN_PASSWORD_STONE = os.environ.get('ADMIN_PASSWORD', '')
if not ADMIN_PASSWORD_STONE:
    print('[stone] WARNING: ADMIN_PASSWORD not set, admin panel disabled')

BASE_URL = os.environ.get('BASE_URL', 'https://torostore.ru')
CDN_BASE_URL = os.environ.get('CDN_BASE_URL', '').rstrip('/')
TG_CHANNEL = os.environ.get('TG_CHANNEL', '@storetoro')
TG_SELLER = os.environ.get('TG_SELLER', '@denayme')
DENAYME_CHAT_ID = os.environ.get('DENAYME_CHAT_ID', '0')
DRAFT_CHANNEL_ID = int(os.environ.get('DRAFT_CHANNEL_ID', '0'))
WEBHOOK_SECRET = os.environ.get('STONE_WEBHOOK_SECRET', os.environ.get('TG_WEBHOOK_SECRET', ''))

PRODUCTS_PER_PAGE = int(os.environ.get('PRODUCTS_PER_PAGE', '50'))
ARCHIVE_PER_PAGE = int(os.environ.get('ARCHIVE_PER_PAGE', '200'))
VISIT_BATCH_SIZE = int(os.environ.get('VISIT_BATCH_SIZE', '20'))
STATS_CACHE_SECONDS = int(os.environ.get('STATS_CACHE_SECONDS', '15'))

IMAGE_QUALITY = int(os.environ.get('IMAGE_QUALITY', '92'))
IMAGE_THUMB_QUALITY = int(os.environ.get('IMAGE_THUMB_QUALITY', '75'))

# Веб-чат с Соней на сайте («Купить» → оверлей → чат). '0' полностью убирает чат
# с сайта (кнопка «Купить» ведёт сразу в Telegram); '1' — включает. Менять в .env + рестарт.
CHAT_ENABLED = os.environ.get('CHAT_ENABLED', '1') != '0'
