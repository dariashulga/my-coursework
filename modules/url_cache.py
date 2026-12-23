# modules/url_cache.py

"""Кэш расшифрованных ссылок Google News: зашифрованный URL → реальный адрес издателя.

Зачем: дешифровка одной ссылки в Selenium стоит 2–5 секунд. Повторный анализ того же
периода или того же инфоповода не должен заново открывать браузер для тех же ссылок.
"""

import os
import sqlite3
from datetime import datetime, timedelta

import sys

sys.path.append(os.path.dirname(os.path.dirname(__file__)))
from config import DATABASE_PATH

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_FILE_PATH = DATABASE_PATH if os.path.isabs(DATABASE_PATH) else os.path.join(_PROJECT_ROOT, DATABASE_PATH)

# Сколько дней хранить соответствие «шифрованная ссылка → реальный адрес».
# Google может менять формат ссылок, поэтому вечно хранить не нужно.
CACHE_TTL_DAYS = 30


def _connect():
    db_dir = os.path.dirname(DB_FILE_PATH)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)
    connection = sqlite3.connect(DB_FILE_PATH, timeout=10)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS url_cache (
            url TEXT PRIMARY KEY,
            real_url TEXT NOT NULL,
            source_domain TEXT,
            resolved_at TEXT NOT NULL
        )
    """)
    return connection


def get_many(urls):
    """Возвращает словарь {шифрованная ссылка: реальный URL} для тех ссылок, что уже в кэше."""
    urls = [u for u in (urls or []) if u]
    if not urls:
        return {}

    threshold = (datetime.now() - timedelta(days=CACHE_TTL_DAYS)).isoformat(timespec='seconds')
    placeholders = ','.join('?' for _ in urls)

    try:
        with _connect() as connection:
            rows = connection.execute(
                f"SELECT url, real_url FROM url_cache "
                f"WHERE resolved_at >= ? AND url IN ({placeholders})",
                [threshold, *urls],
            ).fetchall()
        return {url: real for url, real in rows}
    except sqlite3.Error as error:
        print(f"   [!] Кэш ссылок недоступен: {error}")
        return {}


def put_many(rows):
    """Сохраняет пары (шифрованная ссылка, реальный URL, домен издателя)."""
    prepared = []
    now = datetime.now().isoformat(timespec='seconds')
    for url, real_url, source_domain in rows or []:
        if url and real_url:
            prepared.append((url, real_url, source_domain, now))
    if not prepared:
        return

    try:
        with _connect() as connection:
            connection.executemany(
                "INSERT INTO url_cache (url, real_url, source_domain, resolved_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(url) DO UPDATE SET "
                "real_url = excluded.real_url, "
                "source_domain = excluded.source_domain, "
                "resolved_at = excluded.resolved_at",
                prepared,
            )
    except sqlite3.Error as error:
        print(f"   [!] Не удалось сохранить кэш ссылок: {error}")


def stats():
    """Служебная статистика кэша — удобно показывать в интерфейсе."""
    try:
        with _connect() as connection:
            total = connection.execute("SELECT COUNT(*) FROM url_cache").fetchone()[0]
            fresh_threshold = (datetime.now() - timedelta(days=CACHE_TTL_DAYS)).isoformat(timespec='seconds')
            fresh = connection.execute(
                "SELECT COUNT(*) FROM url_cache WHERE resolved_at >= ?", (fresh_threshold,)
            ).fetchone()[0]
        return {"total": total, "fresh": fresh, "ttl_days": CACHE_TTL_DAYS}
    except sqlite3.Error:
        return {"total": 0, "fresh": 0, "ttl_days": CACHE_TTL_DAYS}
