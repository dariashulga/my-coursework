# modules/social_dates.py

"""Дата публикации для соцсетей — насколько её вообще можно получить.

Проблема: у Instagram/TikTok/Facebook нет ни RSS, ни сайтмапа, страница поста отдаёт
JS-оболочку или окно логина, а дата видна только в поисковой выдаче в относительном
виде («13 часов назад»).

Что делает модуль:
  1. разбирает относительные и абсолютные даты из текста сниппета;
  2. пытается вытащить дату из выдачи Google/Bing/Yandex (best effort);
  3. если ничего не вышло — возвращает None, и в интерфейсе остаётся «дата не определена».

Важно: поисковики не любят автоматические запросы и могут отдавать капчу. Это не ошибка
кода, поэтому любые сбои здесь глушатся и не ломают расследование.
"""

import os
import re
import sys
import time
from datetime import datetime, timedelta

sys.path.append(os.path.dirname(os.path.dirname(__file__)))

try:
    from bs4 import BeautifulSoup
except ImportError:  # на случай запуска без зависимостей
    BeautifulSoup = None

from modules.social_links import normalize_host, social_network

# Точность полученной даты: час (относительная), день (абсолютная), None
RELATIVE_RE = re.compile(
    r'(\d+|один|одну|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|'
    r'несколько|пару|час|минуту|минуты|минут|минута)\s*'
    r'(минут|минуты|минуту|мин|час|часа|часов|ч|день|дня|дней|сутки|недел\w*|месяц\w*|год\w*)\s*назад',
    re.IGNORECASE,
)

NUMBER_WORDS = {
    'один': 1, 'одну': 1, 'час': 1, 'минуту': 1, 'минута': 1, 'пару': 2,
    'два': 2, 'две': 2, 'несколько': 3, 'три': 3, 'четыре': 4, 'пять': 5,
    'шесть': 6, 'семь': 7, 'восемь': 8, 'девять': 9, 'десять': 10,
}

RU_MONTHS = {
    'янв': 1, 'фев': 2, 'мар': 3, 'апр': 4, 'ма': 5, 'мая': 5, 'июн': 6, 'июл': 7,
    'авг': 8, 'сен': 9, 'окт': 10, 'ноя': 11, 'дек': 12,
}

MONTH_SECONDS = {
    'минут': 60, 'мин': 60, 'час': 3600, 'ч': 3600,
    'день': 86400, 'дня': 86400, 'дней': 86400, 'сутки': 86400,
}


def _unit_seconds(unit):
    unit = unit.lower()
    if unit.startswith('минут') or unit == 'мин':
        return 60
    if unit.startswith('час') or unit in ('ч',):
        return 3600
    if unit.startswith('дн') or unit.startswith('сут'):
        return 86400
    if unit.startswith('недел'):
        return 7 * 86400
    if unit.startswith('месяц'):
        return 30 * 86400
    if unit.startswith('год'):
        return 365 * 86400
    return None


def parse_relative_date(text, now=None):
    """
    Разбирает относительную дату из строки («13 часов назад», «вчера», «2 дня назад»).
    Возвращает (datetime, точность) или (None, None). Точность — 'hour' | 'day'.
    """
    if not text:
        return None, None

    now = now or datetime.now()
    lowered = text.lower().replace('ё', 'е')

    # «вчера», «сегодня», «позавчера»
    if 'позавчера' in lowered:
        return (now - timedelta(days=2)).replace(hour=12, minute=0, second=0, microsecond=0), 'day'
    if re.search(r'\bвчера\b', lowered):
        return (now - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0), 'day'
    if re.search(r'\bсегодня\b', lowered):
        return now.replace(second=0, microsecond=0), 'hour'

    # «час назад», «минуту назад», «только что» — без числа
    for phrase, seconds in (('только что', 60), ('минуту назад', 60), ('час назад', 3600)):
        if phrase in lowered:
            value = now - timedelta(seconds=seconds)
            return value.replace(minute=0, second=0, microsecond=0), 'hour'

    match = RELATIVE_RE.search(lowered)
    if match:
        number_text, unit = match.groups()
        amount = NUMBER_WORDS.get(number_text)
        if amount is None:
            try:
                amount = int(number_text)
            except ValueError:
                amount = 1
        seconds = _unit_seconds(unit)
        if seconds:
            # Точность: до суток — час, дальше — день
            precision = 'hour' if seconds < 86400 else 'day'
            value = now - timedelta(seconds=amount * seconds)
            return value.replace(minute=0, second=0, microsecond=0), precision

    # Числовая дата: 28.11.2026, 28/11/2026, 28-11-2026
    match = re.search(r'(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2,4})', lowered)
    if match:
        day, month, year = match.groups()
        year = int(year)
        if year < 100:
            year += 2000
        try:
            return datetime(year, int(month), int(day)), 'day'
        except ValueError:
            pass

    # Абсолютная дата в русском формате: «28 нояб. 2026 г.»
    match = re.search(r'(\d{1,2})\s+([а-я]{3,})\.?\s*(\d{4})', lowered)
    if match:
        day, month_name, year = match.groups()
        month = RU_MONTHS.get(month_name[:3])
        if month:
            try:
                return datetime(int(year), month, int(day)), 'day'
            except ValueError:
                pass

    return None, None


def _extract_from_html(html, target_host):
    """Ищет в HTML выдачи ссылку на нужный домен и дату рядом с ней."""
    if not html or BeautifulSoup is None:
        return None, None

    soup = BeautifulSoup(html, 'html.parser')
    wish = normalize_host(target_host)

    for link in soup.find_all('a', href=True):
        href = link['href']
        if wish and wish not in href:
            continue
        container = link
        for _ in range(4):
            if container.parent is None:
                break
            container = container.parent
        text = container.get_text(' ', strip=True)[:600]
        date, precision = parse_relative_date(text)
        if date:
            return date, precision

    # Если ссылку найти не удалось — берём первую дату из выдачи
    page_text = soup.get_text(' ', strip=True)[:5000]
    date, precision = parse_relative_date(page_text)
    return date, precision


def _serp_html(driver, url, pause):
    try:
        driver.get(url)
        time.sleep(pause)
        return driver.page_source
    except Exception:
        return None


def find_date_in_search(link_url, query, driver=None, pause=2.0):
    """
    Best effort: пытается найти дату поста в выдаче Google, Bing или Yandex.

    Возвращает (datetime, точность, источник) или (None, None, None).
    Любая блокировка (капча, пустая выдача) тихо игнорируется.
    """
    from urllib.parse import quote

    engines = [
        ('google', 'https://www.google.com/search?hl=ru&num=20&q=' + quote(query)),
        ('bing', 'https://www.bing.com/search?setlang=ru&q=' + quote(query)),
        ('yandex', 'https://yandex.by/search/?text=' + quote(query)),
    ]

    own_driver = driver is None
    if own_driver:
        try:
            from modules.news_search import get_selenium_driver
            driver = get_selenium_driver()
        except Exception:
            return None, None, None

    host = normalize_host(link_url)
    try:
        for name, url in engines:
            html = _serp_html(driver, url, pause)
            if not html:
                continue
            lowered = html.lower()
            if 'captcha' in lowered or 'unusual traffic' in lowered or 'подтвердите' in lowered:
                print(f"   [{name}] капча — дату соцсети получить не удалось")
                continue
            date, precision = _extract_from_html(html, host)
            if date:
                print(f"   [{name}] дата соцпоста: {date:%d.%m.%Y %H:%M} (точность: {precision})")
                return date, precision, name
    finally:
        if own_driver:
            try:
                driver.quit()
            except Exception:
                pass

    return None, None, None


def enrich_social_dates(social_items, fingerprints, use_search=True, max_items=2):
    """
    Добавляет к соцссылкам приблизительную дату, если её удалось найти.

    use_search=False — только разбор уже имеющихся данных, без обращения к поисковикам
    (например, при демонстрации без риска капчи).
    """
    if not social_items:
        return social_items

    query_base = ''
    for fingerprint in fingerprints or []:
        value = (fingerprint.get('value') or '').strip()
        if len(value) >= 12:
            query_base = value
            break

    for item in social_items[:max_items]:
        network = social_network(item.get('url'))
        item['date'] = None
        item['date_source'] = None
        item['date_precision'] = None

        if not use_search or not query_base or not network:
            continue

        query = f'site:{normalize_host(item["url"])} "{query_base}"'
        date, precision, engine = find_date_in_search(item['url'], query)
        if date:
            item['date'] = date
            item['date_precision'] = precision
            item['date_source'] = f'{engine} (сниппет)'

    return social_items
