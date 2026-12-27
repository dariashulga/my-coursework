# modules/telegram_search.py

"""Поиск по публичным Telegram-каналам через веб-превью t.me/s/<канал>.

Почему так, а не через API:
  * Bot API не умеет читать чужие каналы — бота надо добавлять администратором;
  * MTProto (Telethon) требует номер телефона, api_id/api_hash, ловит FloodWait
    и рискует блокировкой аккаунта;
  * веб-превью t.me/s/ отдаёт последние посты любого публичного канала без авторизации,
    с точным временем публикации. Для OSINT-задачи «кто написал первым» этого достаточно.

Ограничения веб-превью: видны только последние посты (по 20 на страницу, листаем назад
через ?before=<id>), нет полнотекстового поиска — фильтруем сами по отпечаткам.
"""

import os
import re
import ssl
import sys
import time
from datetime import datetime

import requests
import urllib3
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

sys.path.append(os.path.dirname(os.path.dirname(__file__)))
from modules.time_utils import to_minsk_naive

PREVIEW_URL = 'https://t.me/s/{channel}'
POSTS_PER_PAGE = 20
DEFAULT_MAX_PAGES = 2
DEFAULT_PAUSE_SEC = 1.0

_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept-Language': 'ru,en;q=0.9',
}

# Служебные и непубличные ссылки, которые не являются каналами
_CHANNEL_NAME_RE = re.compile(r'^[A-Za-z0-9_]{4,64}$')


def normalize_channel(value):
    """Приводит @name, t.me/name, https://t.me/name к виду 'name'. Возвращает None, если это не канал."""
    if not value:
        return None
    name = str(value).strip()
    name = re.sub(r'^https?://', '', name, flags=re.I)
    name = re.sub(r'^(www\.)?(t|telegram)\.me/', '', name, flags=re.I)
    name = name.strip('/').strip()
    if name.startswith('@'):
        name = name[1:]
    name = name.split('?')[0].split('#')[0]
    if name.startswith('+') or name.startswith('joinchat'):
        return None
    return name if _CHANNEL_NAME_RE.match(name) else None


def extract_channels_from_text(*texts):
    """
    Находит упоминания каналов в тексте статей: t.me/<name>, telegram.me/<name>, @name.
    Это автоматическое обнаружение: если публикация ссылается на канал, канал стоит проверить.
    """
    found = []
    for text in texts:
        if not text:
            continue
        for match in re.findall(r'(?:t|telegram)\.me/([A-Za-z0-9_]{4,64})', text):
            channel = normalize_channel(match)
            if channel and channel not in found:
                found.append(channel)
    return found


def _fetch_page(channel, before=None, timeout=20):
    """Скачивает страницу превью канала. before — id поста, с которого листаем назад."""
    url = PREVIEW_URL.format(channel=channel)
    params = {'before': before} if before else None
    try:
        response = requests.get(url, headers=_HEADERS, params=params, timeout=timeout, verify=False)
    except Exception as error:
        print(f"   [!] Telegram: канал {channel} недоступен ({type(error).__name__})")
        return None
    if response.status_code != 200:
        return None
    response.encoding = 'utf-8'
    return response.text


def _parse_text(node):
    """Текст поста: переносы строк сохраняем, HTML-теги убираем."""
    if node is None:
        return ''
    for br in node.find_all('br'):
        br.replace_with('\n')
    text = node.get_text('\n')
    text = re.sub(r'\n{2,}', '\n', text)
    return text.strip()


def parse_posts(html, channel):
    """Разбирает HTML превью и возвращает список постов канала."""
    if not html:
        return []

    soup = BeautifulSoup(html, 'html.parser')
    posts = []

    for block in soup.select('div.tgme_widget_message'):
        data_post = block.get('data-post') or ''
        if not data_post.startswith(f'{channel}/'):
            continue
        try:
            post_id = int(data_post.split('/')[-1])
        except ValueError:
            continue

        time_tag = block.select_one('time[datetime]')
        published_at = None
        if time_tag and time_tag.get('datetime'):
            try:
                published_at = datetime.fromisoformat(time_tag['datetime'].replace('Z', '+00:00'))
                published_at = to_minsk_naive(published_at)
            except ValueError:
                published_at = None

        text = _parse_text(block.select_one('div.tgme_widget_message_text'))
        views_tag = block.select_one('span.tgme_widget_message_views')

        posts.append({
            'channel': channel,
            'id': post_id,
            'url': f'https://t.me/{channel}/{post_id}',
            'date': published_at,
            'text': text,
            'views': views_tag.get_text(strip=True) if views_tag else None,
            'has_media': bool(block.select_one('a.tgme_widget_message_photo_wrap, video, '
                                               'div.tgme_widget_message_video_player')),
        })

    return posts


def fetch_channel(channel, max_pages=DEFAULT_MAX_PAGES, pause=DEFAULT_PAUSE_SEC):
    """Читает последние посты канала, листая назад до max_pages страниц."""
    channel = normalize_channel(channel)
    if not channel:
        return []

    collected = []
    seen_ids = set()
    before = None

    for page in range(max(1, max_pages)):
        html = _fetch_page(channel, before=before)
        if not html:
            break

        posts = parse_posts(html, channel)
        if not posts:
            break

        new_posts = [post for post in posts if post['id'] not in seen_ids]
        if not new_posts:
            break

        for post in new_posts:
            seen_ids.add(post['id'])
        collected.extend(new_posts)

        # Самая старая запись на странице — точка, от которой листаем дальше
        before = min(post['id'] for post in new_posts)

        if page + 1 < max_pages:
            time.sleep(pause)

    collected.sort(key=lambda post: post['id'])
    return collected


def search_channels(channels, needles, since=None, until=None, max_pages=DEFAULT_MAX_PAGES):
    """
    Ищет в каналах посты, содержащие хотя бы один отпечаток (needles) и попадающие в окно дат.

    Возвращает посты в том же формате, что fetch_channel, плюс поле 'matched' —
    какие отпечатки совпали.
    """
    needles = [str(needle).lower().strip() for needle in (needles or []) if len(str(needle).strip()) >= 5]
    if not needles:
        return []

    results = []
    for channel in channels:
        normalized = normalize_channel(channel)
        if not normalized:
            continue

        posts = fetch_channel(normalized, max_pages=max_pages)
        if posts:
            print(f"   Telegram: @{normalized} — прочитано постов: {len(posts)}")

        for post in posts:
            if not post.get('text'):
                continue
            if since and post.get('date') and post['date'] < since:
                continue
            if until and post.get('date') and post['date'] > until:
                continue

            haystack = post['text'].lower()
            matched = [needle for needle in needles if needle in haystack]
            if not matched:
                continue

            post = dict(post)
            post['matched'] = matched
            post['domain'] = f"t.me/{normalized}"
            post['title'] = re.sub(r'\s+', ' ', post['text'])[:120]
            post['source_domain'] = post['domain']
            post['date_source'] = 'telegram'
            results.append(post)

    results.sort(key=lambda post: post.get('date') or datetime.min)
    return results
