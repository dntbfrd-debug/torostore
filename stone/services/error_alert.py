
import os as _tg_os
TG_API = _tg_os.environ.get('TG_API_BASE', 'https://api.telegram.org').rstrip('/')
"""Алерты об ошибках в Telegram.

Подключает logging.Handler, который отправляет записи уровня ERROR/CRITICAL
владельцу в личку через Telegram-бота. Есть rate-limit (по умолчанию 1 сообщение
в минуту) и отправка в фоновом потоке, чтобы не блокировать обработку запроса.
"""
import logging
import threading
import time

import requests


class TelegramErrorHandler(logging.Handler):
    """Шлёт ERROR/CRITICAL логи в Telegram (rate-limit + фоновый поток)."""

    def __init__(self, token, chat_id, min_interval_seconds=60, max_len=3500):
        super().__init__(level=logging.ERROR)
        self.token = token
        self.chat_id = chat_id
        self.min_interval = min_interval_seconds
        self.max_len = max_len
        self._last_sent = 0.0
        self._lock = threading.Lock()
        self.setFormatter(logging.Formatter(
            '%(asctime)s [%(name)s] %(levelname)s\n%(message)s'))

    def emit(self, record):
        try:
            text = self.format(record)
        except Exception:
            text = record.getMessage()
        now = time.time()
        with self._lock:
            if now - self._last_sent < self.min_interval:
                return
            self._last_sent = now
        threading.Thread(target=self._send, args=(text,), daemon=True).start()

    def _send(self, text):
        try:
            body = f"🚨 torostore — ошибка:\n\n{text[:self.max_len]}"
            requests.post(
                f"{TG_API}/bot{self.token}/sendMessage",
                json={"chat_id": self.chat_id, "text": body},
                timeout=5,
            )
        except Exception:
            pass


def setup_error_alerts(app):
    """Подключает Telegram-алерты на ошибки (если заданы токен и chat_id)."""
    from stone.config import (BOT_TOKEN_STONE, ERROR_ALERT_CHAT_ID,
                              ERROR_ALERT_MIN_INTERVAL)
    if not BOT_TOKEN_STONE or not ERROR_ALERT_CHAT_ID:
        return
    root = logging.getLogger()
    if any(isinstance(h, TelegramErrorHandler) for h in root.handlers):
        return  # уже подключён
    handler = TelegramErrorHandler(
        BOT_TOKEN_STONE, ERROR_ALERT_CHAT_ID,
        min_interval_seconds=ERROR_ALERT_MIN_INTERVAL,
    )
    root.addHandler(handler)
    app.logger.info("Telegram error alerts enabled -> chat %s", ERROR_ALERT_CHAT_ID)
