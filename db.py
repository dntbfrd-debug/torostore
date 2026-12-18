from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def init_db(app):
    db.init_app(app)
    with app.app_context():
        db.create_all()
        # Миграции новых колонок (create_all их НЕ добавляет в существующие таблицы)
        try:
            from sqlalchemy import inspect
            cols = [c['name'] for c in inspect(db.engine).get_columns('stone_ai_session')]
            if 'shown_items' not in cols:
                db.session.execute(db.text('ALTER TABLE stone_ai_session ADD COLUMN shown_items TEXT DEFAULT "[]"'))
                db.session.commit()
            if 'item_avito_id' not in cols:
                db.session.execute(db.text('ALTER TABLE stone_ai_session ADD COLUMN item_avito_id VARCHAR(32) DEFAULT ""'))
                db.session.commit()
            if 'budget' not in cols:
                db.session.execute(db.text('ALTER TABLE stone_ai_session ADD COLUMN budget VARCHAR(64) DEFAULT ""'))
                db.session.commit()
        except Exception:
            pass
