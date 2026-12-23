# modules/social_search.py

"""Поиск упоминаний фразы в соцсетях и мессенджерах — для режима «Поиск по фразе».

Два канала:
  1. Telegram — через публичное веб-превью t.me/s/<канал>. Работает надёжно, отдаёт
     текст и точное время публикации.
  2. Instagram / TikTok / ВКонтакте / Facebook / X — через поисковую выдачу
     (`site:<домен> "<фраза>"`). Часто упирается в капчу и не индексирует посты —
     тогда результат пустой, и это честно показывается как «ничего не найдено».

Найденное не участвует в выборе первоисточника: у соцсетей нет ни инфраструктуры
(Whois/SSL к площадке неприменимы), ни полноценного текста. Это отдельный список
для ручной проверки.
"""

import os
import re
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import quote, unquote

sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from bs4 import BeautifulSoup

from modules.social_dates import parse_relative_date
from modules.social_links import normalize_host, social_network

try:
    from modules import telegram_search
except ImportError:
    telegram_search = None

# Площадки, которые имеет смысл искать через выдачу
SERP_NETWORKS = {
    'instagram.com': 'Instagram',
    'tiktok.com': 'TikTok',
    'vk.com': 'ВКонтакте',
    'facebook.com': 'Facebook',
    'x.com': 'X (Twitter)',
}

_SERP_PATTERNS = [
    ('google', 'https://www.google.com/search?hl=ru&num=20&q={query}'),
    ('bing', 'https://www.bing.com/search?setlang=ru&q={query}'),
    ('yandex', 'https://yandex.by/search/?text={query}'),
]


def _clean_url(href, network_host):
    """Достаёт реальный адрес поста из ссылки выдачи (Google отдаёт /url?q=...)."""
    if not href:
        return None
    if href.startswith('/url?q='):
        href = unquote(href[len('/url?q='):].split('&')[0])
    if href.startswith('//'):
        href = 'https:' + href
    if network_host not in href:
        return None
    if not href.startswith('http'):
        return None
    return href.split('&')[0]


def _parse_serp(html, network_host, network_name, limit=4):
    """Разбирает выдачу: ссылки на посты нужной сети и даты из сниппетов."""
    if not html:
        return []

    soup = BeautifulSoup(html, 'html.parser')
    results = []
    seen = set()

    for link in soup.find_all('a', href=True):
        url = _clean_url(link['href'], network_host)
        if not url or url in seen:
            continue
        seen.add(url)

        # Поднимаемся по родителям, пока не найдём блок с датой.
        # Важно остановиться на ближайшем контейнере, иначе дата «прилипает»
        # от соседнего результата (вся страница как один блок).
        snippet_text, date, precision = '', None, None
        node = link
        for _ in range(4):
            node = node.parent
            if node is None:
                break

            text = node.get_text(' ', strip=True)
            if not text:
                continue
            if len(text) > 1200:  # это уже не карточка результата
                break

            found_date, found_precision = parse_relative_date(text)
            if found_date:
                date, precision = found_date, found_precision
                snippet_text = text
                break
            if not snippet_text and 40 <= len(text) <= 700:
                snippet_text = text

        results.append({
            'url': url,
            'network': network_name,
            'domain': network_host,
            'date': date,
            'date_precision': precision,
            'date_source': 'сниппет выдачи' if date else None,
            'snippet': re.sub(r'\s+', ' ', snippet_text)[:160],
            'source': 'serp',
        })
        if len(results) >= limit:
            break

    return results


def _serp_html(driver, url, pause):
    try:
        driver.get(url)
        time.sleep(pause)
        return driver.page_source
    except Exception:
        return None


def search_social_by_phrase(phrase, since=None, until=None, telegram_channels=None,
                            use_serp=True, max_per_network=4, pause=2.0, progress=None):
    """
    Ищет фразу в Telegram-каналах и (best effort) в соцсетях через выдачу.

    phrase — ключевая фраза; since/until — окно дат (datetime | None).
    Возвращает список найденного: url, network, date, snippet, source.
    """
    report = progress or (lambda message: None)
    found = []

    # --- Telegram
    channels = []
    for value in (telegram_channels or []):
        if telegram_search is None:
            break
        normalized = telegram_search.normalize_channel(value)
        if normalized and normalized not in channels:
            channels.append(normalized)

    if channels and telegram_search is not None:
        report(f"Ищу в Telegram ({len(channels)} каналов)")
        needles = [phrase] if phrase else []
        posts = telegram_search.search_channels(channels, needles, since=since, until=until, max_pages=2)
        for post in posts:
            found.append({
                'url': post['url'],
                'network': f"Telegram · @{post['channel']}",
                'domain': f"t.me/{post['channel']}",
                'date': post.get('date'),
                'date_precision': 'minute',
                'date_source': 'telegram',
                'snippet': re.sub(r'\s+', ' ', post.get('text') or '')[:160],
                'source': 'telegram',
            })

    # --- Соцсети через выдачу
    if use_serp and phrase:
        driver = None
        try:
            from modules.news_search import get_selenium_driver
            report("Проверяю Instagram, TikTok, ВКонтакте через выдачу")
            driver = get_selenium_driver()
        except Exception:
            driver = None

        if driver is not None:
            try:
                for network_host, network_name in SERP_NETWORKS.items():
                    query = f'site:{network_host} "{phrase}"'
                    for engine_name, template in _SERP_PATTERNS:
                        html = _serp_html(driver, template.format(query=quote(query)), pause)
                        if not html:
                            continue
                        lowered = html.lower()
                        if 'captcha' in lowered or 'unusual traffic' in lowered:
                            continue
                        items = _parse_serp(html, network_host, network_name, limit=max_per_network)
                        if items:
                            for item in items:
                                item['engine'] = engine_name
                            found.extend(items)
                            break
            finally:
                try:
                    driver.quit()
                except Exception:
                    pass

    # Отсекаем то, что не попадает в окно дат (если дата известна)
    filtered = []
    for item in found:
        moment = item.get('date')
        if moment and since and moment < since:
            continue
        if moment and until and moment > until:
            continue
        filtered.append(item)

    # Дедупликация по адресу
    unique = {}
    for item in filtered:
        unique.setdefault(item['url'], item)

    result = list(unique.values())
    result.sort(key=lambda item: item.get('date') or datetime.min)
    return result
