from datetime import datetime
import json
import logging
from db import db

CATEGORIES = {
    'jackets': 'Куртки/пальто',
    'hoodies': 'Худи/Зип худи',
    'sweaters': 'Свитера/свитшоты',
    'polos': 'Поло/футболки',
    'pants': 'Штаны/шорты',
    'accessories': 'Аксессуары',
}



class VisitorLog(db.Model):
    __tablename__ = 'visitor_log'
    id = db.Column(db.Integer, primary_key=True)
    ip = db.Column(db.String(45), nullable=False, index=True)
    path = db.Column(db.String(256), default='')
    source = db.Column(db.String(16), default='site', index=True)
    device = db.Column(db.String(16), default='')
    browser = db.Column(db.String(32), default='')
    os = db.Column(db.String(32), default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class LoginAttempt(db.Model):
    """Неудачные попытки входа в админку (общая для всех воркеров, переживает рестарт)."""
    __tablename__ = 'login_attempt'
    ip = db.Column(db.String(45), primary_key=True)
    count = db.Column(db.Integer, default=0)
    locked_until = db.Column(db.Float, default=0.0)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class SupplyBatch(db.Model):
    __tablename__ = 'supply_batch'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    delivery_cost = db.Column(db.Integer, default=0)
    notes = db.Column(db.Text, default='')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AdExpense(db.Model):
    __tablename__ = 'ad_expense'
    id = db.Column(db.Integer, primary_key=True)
    amount = db.Column(db.Integer, default=0)
    note = db.Column(db.String(255), default='')
    # статья расхода: ads — реклама (исторически единственная), pack — упаковка,
    # delivery — доставка клиенту, avito_fee — комиссия Авито, other — прочее.
    # Все статьи — операционные расходы: вычитаются из маржи один раз, в себестоимость не входят.
    category = db.Column(db.String(32), default='ads', index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

class StoneProduct(db.Model):
    __tablename__ = 'stone_product'

    id = db.Column(db.Integer, primary_key=True)
    avito_id = db.Column(db.String(32), unique=True, nullable=False, index=True)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, default='')
    price = db.Column(db.Integer, default=0, index=True)
    old_price = db.Column(db.Integer, default=0)
    discount_ends_at = db.Column(db.DateTime, nullable=True)
    price_string = db.Column(db.String(64), default='')
    images = db.Column(db.Text, default='[]')
    size = db.Column(db.String(32), default='')
    season = db.Column(db.String(128), default='')
    art = db.Column(db.String(64), default='')
    condition = db.Column(db.String(32), default='')
    measure_a = db.Column(db.String(16), default='')
    measure_b = db.Column(db.String(16), default='')
    measure_c = db.Column(db.String(16), default='')
    measure_d = db.Column(db.String(16), default='')
    defects = db.Column(db.String(512), default='')
    defect_images = db.Column(db.Text, default='[]')
    video_url = db.Column(db.Text, default='')
    video_state = db.Column(db.Text, default='{}')
    accent = db.Column(db.String(160), default='')   # цвет вещи по фото: 'hsl(..)|hsl(..)|hsl(..)' = --accA|--accB|--accC, считается один раз на сервере (25.09.2026)
    category = db.Column(db.String(32), default='', index=True)
    avito_url = db.Column(db.String(512), default='')
    is_active = db.Column(db.Boolean, default=True, index=True)
    is_drop = db.Column(db.Boolean, default=False, index=True)
    drop_release_at = db.Column(db.DateTime, nullable=True)
    status = db.Column(db.String(16), default='', index=True)
    views = db.Column(db.Integer, default=0)
    favs = db.Column(db.Integer, default=0)
    buys = db.Column(db.Integer, default=0)
    sold_price = db.Column(db.Integer, default=0)
    sold_at = db.Column(db.DateTime, nullable=True)
    post_id = db.Column(db.Integer, nullable=True)
    cost_price = db.Column(db.Integer, default=0)
    avito_cost = db.Column(db.Integer, default=0)
    repair_cost = db.Column(db.Integer, default=0)
    supply_batch_id = db.Column(db.Integer, db.ForeignKey('supply_batch.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, index=True)

    # Бренд вещи по тексту карточки (отдельного поля в базе нет): 'si' — Stone Island,
    # 'cp' — C.P. Company, '' — не опознан. Нужен меню каталога: два бренда + фильтр по бренду.
    @property
    def brand(self):
        t = ((self.title or '') + ' ' + (self.description or '')).lower()
        if 'c.p. company' in t or 'c.p company' in t or 'cp company' in t:
            return 'cp'
        if 'stone island' in t or 'stoneisland' in t:
            return 'si'
        return ''

    @property
    def accent_class(self):
        """' has-acc' если цвет вещи уже посчитан — тогда карточка сразу окрашена, JS её не трогает."""
        return ' has-acc' if self.accent else ''

    @property
    def accent_style(self):
        """Готовый inline-стиль с переменными акцента (пусто, если цвета нет)."""
        try:
            a, b, c = self.accent.split('|')
        except Exception:
            return ''
        return '--accA:%s;--accB:%s;--accC:%s' % (a, b, c)

    def category_name(self):
        return CATEGORIES.get(self.category, '')

    def to_dict(self, public=False):
        try:
            imgs = json.loads(self.images) if self.images else []
        except Exception:
            imgs = []
        try:
            defect_imgs = json.loads(self.defect_images) if self.defect_images else []
        except Exception:
            defect_imgs = []
        d = {
            'id': self.id,
            'avito_id': self.avito_id,
            'title': self.title,
            'description': self.description,
            'clean_desc': getattr(self, 'clean_desc', self.description),
            'price': self.price,
            'old_price': self.old_price or 0,
            'discount_ends_at': self.discount_ends_at.isoformat() if self.discount_ends_at else None,
            'price_string': self.price_string,
            'images': imgs,
            'size': self.size,
            'season': self.season,
            'art': self.art,
            'condition': self.condition,
            'measure_a': self.measure_a or '',
            'measure_b': self.measure_b or '',
            'measure_c': self.measure_c or '',
            'measure_d': self.measure_d or '',
            'defects': self.defects,
            'defect_images': defect_imgs,
            'video_url': self.video_url or '',
            'category': self.category,
            'category_name': self.category_name(),
            'avito_url': self.avito_url,
            'is_active': self.is_active,
            'status': self.status or '',
            'views': self.views or 0,
            'favs': self.favs or 0,
            'buys': self.buys or 0,
            'sold_price': self.sold_price or 0,
            'sold_at': self.sold_at.strftime('%d.%m.%y') if self.sold_at else None,
            'cost_price': self.cost_price or 0,
            'avito_cost': self.avito_cost or 0,
            'repair_cost': self.repair_cost or 0,
            'supply_batch_id': self.supply_batch_id,
            'is_drop': self.is_drop or False,
            'drop_release_at': self.drop_release_at.isoformat() if self.drop_release_at else None,
        }
        if public:
            # Не отдаём внутренние финансовые данные публично (закупка/ремонт/
            # цена продажи/счётчик покупок) — их видят только админы.
            for k in ('cost_price', 'avito_cost', 'repair_cost',
                      'sold_price', 'supply_batch_id', 'buys'):
                d.pop(k, None)
        return d

class StoneChatMessage(db.Model):
    __tablename__ = 'stone_chat'
    id = db.Column(db.Integer, primary_key=True)
    avito_id = db.Column(db.String(32), nullable=False, index=True)
    session_token = db.Column(db.String(32), default='')
    user_name = db.Column(db.String(128), default='Гость')
    user_contact = db.Column(db.String(128), default='')
    message = db.Column(db.Text, nullable=False)
    # Служебный JSON-контейнер для встроенного контента (напр. подборка карточек
    # Сони: {"kind":"cards","cards":[{avito_id,title,price,size,thumb}]})
    payload = db.Column(db.Text, default='{}')
    is_owner = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.Index('idx_chat_avito_created', 'avito_id', 'created_at'),)
    def to_dict(self):
        try:
            payload = json.loads(self.payload) if self.payload else {}
        except Exception:
            payload = {}
        return {'id': self.id, 'avito_id': self.avito_id, 'user_name': self.user_name, 'user_contact': self.user_contact, 'message': self.message, 'is_owner': self.is_owner, 'created_at': self.created_at.isoformat() + 'Z' if self.created_at else None, 'payload': payload}


class PendingAsk(db.Model):
    """Промежуточное состояние формы «Задать вопрос»: какой товар и какую тему
    выбрал покупатель, пока он не прислал текст вопроса."""
    __tablename__ = 'pending_ask'
    chat_id = db.Column(db.String(32), primary_key=True)
    avito_id = db.Column(db.String(32), default='')
    category = db.Column(db.String(64), default='')
    user_name = db.Column(db.String(128), default='')
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class StoneAiSession(db.Model):
    """Память диалога бот-секретаря (Сони) с покупателем.

    Хранит накопленный контекст и состояние заявки, чтобы соня могла вести
    клиента до оформления (товар → доставка → оплата) и в нужный момент
    отправить продавцу структурированную заявку.
    state: idle | collecting | order_ready | handed_off
    """
    __tablename__ = 'stone_ai_session'
    chat_id = db.Column(db.String(32), primary_key=True)
    state = db.Column(db.String(16), default='idle', index=True)
    # Выбранный товар: заголовок из пересланной карточки / названный клиентом
    item = db.Column(db.String(255), default='')
    # avito_id выбранного товара (если определяется по карточке/подборке)
    item_avito_id = db.Column(db.String(32), default='')
    # Примерный бюджет клиента (числом или текстом) — спрашиваем в начале диалога
    budget = db.Column(db.String(64), default='')
    # Собранные данные заявки
    delivery = db.Column(db.String(255), default='')
    payment = db.Column(db.String(128), default='')
    contact = db.Column(db.String(255), default='')
    # Краткая история (последние N реплик) — даёт соне контекст без расхода токенов
    history = db.Column(db.Text, default='')
    # Названия карточек, которые соня недавно показывала в этом чате (JSON-список) —
    # чтобы на «вот эти / эта» она понимала, о каком товаре речь
    shown_items = db.Column(db.Text, default='[]')
    order_sent = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def rolling_history(self, limit=6):
        """Последние `limit` строк истории (для подстановки в промпт)."""
        lines = [ln for ln in (self.history or '').split('\n') if ln.strip()]
        return '\n'.join(lines[-limit:])


class StoneAiStat(db.Model):
    """Счётчики качества секретаря по дням — чтобы видеть, как работает Соня.

    orders — заявки продавцу, handoffs — передачи клиента продавцу,
    cards_shown — рич-карточки, отправленные клиенту.
    """
    __tablename__ = 'stone_ai_stat'
    stat_date = db.Column(db.String(10), primary_key=True)   # YYYY-MM-DD
    orders = db.Column(db.Integer, default=0)
    handoffs = db.Column(db.Integer, default=0)
    cards_shown = db.Column(db.Integer, default=0)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @classmethod
    def bump(cls, field, n=1):
        """Инкремент счётчика за сегодня (строкой поверх дня)."""
        from datetime import datetime
        day = datetime.utcnow().strftime('%Y-%m-%d')
        row = cls.query.get(day)
        if not row:
            row = cls(stat_date=day)
            db.session.add(row)
        setattr(row, field, (getattr(row, field) or 0) + n)
        db.session.commit()


class StonePurchaseRequest(db.Model):
    """Журнал ЗАПРОСОВ НА ПОКУПКУ (заявок).

    Зачем: продавец (Денис) может спросить «есть запросы на покупку?» и получить список
    по базе, а не искать в переписке. Раньше заявки жили только в сообщениях Telegram и
    нигде не сохранялись (`/start buy_*` вообще нигде не фиксировался).

    source: bot — кнопка «Купить» в боте, sonya — заявка Сони (бизнес-чат), web — чат на сайте.
    status: new — не отработана, done — закрыта продавцом.
    """
    __tablename__ = 'stone_purchase_request'
    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    source = db.Column(db.String(16), default='bot')
    chat_id = db.Column(db.String(64), default='')
    buyer = db.Column(db.String(255), default='')
    avito_id = db.Column(db.String(64), default='')
    item = db.Column(db.String(255), default='')
    delivery = db.Column(db.String(128), default='')
    payment = db.Column(db.String(128), default='')
    contact = db.Column(db.String(255), default='')
    note = db.Column(db.String(255), default='')
    status = db.Column(db.String(16), default='new', index=True)
    done_at = db.Column(db.DateTime)

    @classmethod
    def log(cls, **kw):
        """Записать запрос. НИКОГДА не бросает исключение: журнал не должен ронять вебхук."""
        try:
            row = cls(**{k: v for k, v in kw.items() if k in cls.__table__.columns})
            db.session.add(row)
            db.session.commit()
            return row
        except Exception as e:
            try:
                db.session.rollback()
            except Exception:
                pass
            logging.getLogger(__name__).warning('purchase request log failed: %s', e)
            return None

    def to_dict(self):
        return {
            'id': self.id,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
            'source': self.source,
            'buyer': self.buyer,
            'avito_id': self.avito_id,
            'item': self.item,
            'delivery': self.delivery,
            'payment': self.payment,
            'contact': self.contact,
            'note': self.note,
            'status': self.status,
        }
class StoneShopState(db.Model):
    """Состояние магазина: офлайн-режим продавца (одна строка).

    Зачем: покупатель жмёт «Купить», а продавец спит — Соня не должна обещать
    «с вами свяжется продавец» и оставлять человека в тишине. Кнопки
    «🔕 Не работаю» / «✅ Снова на связи» в чате продавца переключают флаг,
    и ответ покупателю меняется на «продавец не на связи, напишет позже».
    """
    __tablename__ = 'stone_shop_state'

    id = db.Column(db.Integer, primary_key=True)
    seller_offline = db.Column(db.Integer, nullable=False, default=0)
    offline_since = db.Column(db.DateTime, nullable=True)
    offline_by = db.Column(db.String(64), nullable=True)

    def to_dict(self):
        return {
            'seller_offline': int(self.seller_offline or 0),
            'offline_since': self.offline_since.strftime('%Y-%m-%d %H:%M') if self.offline_since else '',
            'offline_by': self.offline_by or '',
        }
