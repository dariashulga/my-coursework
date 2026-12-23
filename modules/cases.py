# modules/cases.py

"""Хранилище «дел» — результатов расследований.

Отличие от analysis_results: там просто лог всех проанализированных статей,
а здесь — конкретное расследование одного инфоповода: с чем пришли, какие
отпечатки искали, кто оказался первоисточником.
"""

import json
import os
import sqlite3
import sys
from datetime import datetime

sys.path.append(os.path.dirname(os.path.dirname(__file__)))
from config import DATABASE_PATH

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_FILE_PATH = DATABASE_PATH if os.path.isabs(DATABASE_PATH) else os.path.join(_PROJECT_ROOT, DATABASE_PATH)


def _connect():
    db_dir = os.path.dirname(DB_FILE_PATH)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)

    connection = sqlite3.connect(DB_FILE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("""
        CREATE TABLE IF NOT EXISTS cases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            seed_url TEXT,
            seed_title TEXT,
            seed_domain TEXT,
            seed_text TEXT,
            fingerprints TEXT,
            period_from TEXT,
            period_to TEXT,
            winner_url TEXT,
            winner_domain TEXT,
            stats TEXT
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS case_articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            case_id INTEGER NOT NULL,
            url TEXT,
            domain TEXT,
            title TEXT,
            published_at TEXT,
            date_source TEXT,
            reliability INTEGER,
            uniqueness REAL,
            similarity REAL,
            is_original INTEGER DEFAULT 0
        )
    """)
    return connection


def create_case(seed, fingerprints, period, winner, stats):
    """Сохраняет дело и его статьи. Возвращает id дела."""
    now = datetime.now().isoformat(timespec='seconds')
    with _connect() as connection:
        cursor = connection.execute(
            "INSERT INTO cases (created_at, seed_url, seed_title, seed_domain, seed_text, "
            "fingerprints, period_from, period_to, winner_url, winner_domain, stats) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                now,
                seed.get('url'),
                seed.get('title'),
                seed.get('domain'),
                (seed.get('text') or '')[:2000],
                json.dumps(fingerprints, ensure_ascii=False),
                period.get('from'),
                period.get('to'),
                (winner or {}).get('url'),
                (winner or {}).get('domain'),
                json.dumps(stats, ensure_ascii=False, default=str),
            ),
        )
        case_id = cursor.lastrowid

        rows = []
        for article in stats.get('articles', []):
            rows.append((
                case_id,
                article.get('url'),
                article.get('domain'),
                article.get('title'),
                article.get('date').isoformat() if article.get('date') else None,
                article.get('date_source'),
                article.get('reliability_score'),
                article.get('unique_score'),
                article.get('similarity'),
                1 if article.get('url') == (winner or {}).get('url') else 0,
            ))
        if rows:
            connection.executemany(
                "INSERT INTO case_articles (case_id, url, domain, title, published_at, date_source, "
                "reliability, uniqueness, similarity, is_original) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
    return case_id


def list_cases(limit=20):
    """Последние дела — для вкладки «История»."""
    with _connect() as connection:
        rows = connection.execute(
            "SELECT id, created_at, seed_title, seed_domain, winner_domain, "
            "(SELECT COUNT(*) FROM case_articles WHERE case_id = cases.id) AS article_count "
            "FROM cases ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_case(case_id):
    """Дело целиком: метаданные + статьи."""
    with _connect() as connection:
        case_row = connection.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
        if case_row is None:
            return None
        articles = connection.execute(
            "SELECT * FROM case_articles WHERE case_id = ? ORDER BY published_at", (case_id,)
        ).fetchall()

    case = dict(case_row)
    try:
        case['fingerprints'] = json.loads(case.get('fingerprints') or '[]')
    except json.JSONDecodeError:
        case['fingerprints'] = []
    case['articles'] = [dict(row) for row in articles]
    return case


def delete_case(case_id):
    """Удаляет дело и связанные статьи."""
    with _connect() as connection:
        connection.execute("DELETE FROM case_articles WHERE case_id = ?", (case_id,))
        connection.execute("DELETE FROM cases WHERE id = ?", (case_id,))
