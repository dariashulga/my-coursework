# modules/collector.py

import requests
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
from newspaper import Article, Config
import trafilatura
from datetime import datetime, timedelta
from urllib.parse import urlparse
import sys
import os
import time
import re
import json
from bs4 import BeautifulSoup


sys.path.append(os.path.dirname(os.path.dirname(__file__)))
from config import REQUEST_TIMEOUT, USER_AGENT
from modules.social_links import is_social

# Месяцы в родительном падеже — для разбора дат вида «20 ноября 2026»
_RU_MONTHS = {
    'января': 1, 'февраля': 2, 'марта': 3, 'апреля': 4, 'мая': 5, 'июня': 6,
    'июля': 7, 'августа': 8, 'сентября': 9, 'октября': 10, 'ноября': 11, 'декабря': 12,
}

# Мета-теги с датой публикации: от самых надёжных к вспомогательным
_DATE_META_KEYS = [
    ('property', 'article:published_time'),
    ('property', 'og:article:published_time'),
    ('property', 'og:published_time'),
    ('name', 'article:published_time'),
    ('name', 'datePublished'),
    ('name', 'publication_date'),
    ('name', 'publish_date'),
    ('name', 'publish-date'),
    ('name', 'pubdate'),
    ('name', 'firstpublished'),
    ('name', 'dc.date.issued'),
    ('name', 'dc.date'),
    ('name', 'sailthru.date'),
    ('name', 'parsely-pub-date'),
    ('name', 'article.published'),
    ('property', 'article:modified_time'),
    ('name', 'date'),
]

# Даты из будущего и «до интернета» отбрасываем — это мусор в разметке
_MIN_PLAUSIBLE_DATE = datetime(1995, 1, 1)


def _parse_date_string(raw):
    """
    Разбирает строку с датой в datetime. Поддерживает ISO 8601 (с таймзоной и без),
    Unix-таймстемпы, европейский и русский форматы.
    """
    if raw is None:
        return None

    if isinstance(raw, (int, float)):
        try:
            value = float(raw)
            if value > 1e12:  # миллисекунды
                value /= 1000.0
            return datetime.fromtimestamp(value)
        except Exception:
            return None

    text = str(raw).strip()
    if not text:
        return None

    # Unix-таймстемп строкой
    if re.fullmatch(r'\d{10}', text) or re.fullmatch(r'\d{13}', text):
        return _parse_date_string(int(text))

    normalized = text.replace('Z', '+00:00')
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed
    except Exception:
        pass

    iso_no_tz = normalized[:19].replace('T', ' ')
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%Y/%m/%d %H:%M:%S", "%Y/%m/%d",
                "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y",
                "%d/%m/%Y", "%Y%m%d%H%M%S", "%Y%m%d"):
        try:
            return datetime.strptime(iso_no_tz.strip(), fmt)
        except Exception:
            continue

    # Русская текстовая дата: «20 ноября 2026», «20 ноября 2026, 14:35»
    match = re.search(r'(\d{1,2})\s+([а-яё]+)\s+(\d{4})(?:[^\d]{0,4}(\d{1,2}):(\d{2}))?', text.lower())
    if match:
        day, month_name, year, hour, minute = match.groups()
        month = _RU_MONTHS.get(month_name)
        if month:
            try:
                return datetime(int(year), month, int(day),
                                int(hour) if hour else 0, int(minute) if minute else 0)
            except ValueError:
                return None

    return None


def _is_plausible(value):
    """Отсекает даты из будущего и слишком старые — типичный мусор в мета-тегах."""
    if value is None:
        return False
    if value < _MIN_PLAUSIBLE_DATE:
        return False
    if value > datetime.now() + timedelta(days=1):
        return False
    return True


def _json_ld_dates(soup):
    """Достаёт даты публикации из структурированных данных JSON-LD (schema.org)."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ('datePublished', 'dateCreated', 'uploadDate') and isinstance(value, str):
                    found.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for entry in node:
                walk(entry)

    for script in soup.find_all('script', attrs={'type': 'application/ld+json'}):
        payload = script.string or script.get_text()
        if not payload:
            continue
        try:
            walk(json.loads(payload))
        except Exception:
            # Битый JSON-LD встречается часто — пробуем вытащить дату регуляркой
            match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', payload)
            if match:
                found.append(match.group(1))
    return found


def _itemprop_date(soup):
    """Дата из микроразметки: itemprop="datePublished" (атрибут content или текст)."""
    for tag in soup.find_all(attrs={'itemprop': re.compile(r'datePublished|dateCreated', re.I)}):
        for attr in ('content', 'datetime'):
            if tag.get(attr):
                return tag[attr]
        text = tag.get_text(strip=True)
        if text:
            return text
    return None


def _time_tag_dates(soup):
    """Все значения из <time datetime="..."> и текст внутри <time>."""
    values = []
    for tag in soup.find_all('time'):
        if tag.get('datetime'):
            values.append(tag['datetime'])
        elif tag.get_text(strip=True):
            values.append(tag.get_text(strip=True))
    return values


def _url_date(url):
    """Дата из структуры URL: /2026/11/20/, -2026-11-20, /20261120/."""
    path = urlparse(url).path
    for pattern, order in (
        (r'(20\d{2})/(\d{2})/(\d{2})', 'ymd'),
        (r'[-_](20\d{2})-(\d{2})-(\d{2})', 'ymd'),
        (r'/(20\d{2})(\d{2})(\d{2})/', 'ymd'),
    ):
        match = re.search(pattern, path)
        if match:
            year, month, day = match.groups()
            try:
                return datetime(int(year), int(month), int(day))
            except ValueError:
                continue
    return None


def extract_date_with_source(html, url):
    """
    Каскад извлечения даты публикации. Возвращает пару (datetime, источник),
    где источник — 'jsonld' | 'itemprop' | 'meta:<key>' | 'time' | 'text' | 'url' | 'htmldate'.

    Порядок специально выстроен от самых точных источников (в них есть время,
    а не только дата) к приблизительным.
    """
    if not html:
        return None, None

    soup = BeautifulSoup(html, 'html.parser')

    # 1. JSON-LD (schema.org) — самый частый и самый точный источник у новостных CMS
    for raw in _json_ld_dates(soup):
        value = _parse_date_string(raw)
        if _is_plausible(value):
            return value, 'jsonld'

    # 2. Микроразметка
    raw = _itemprop_date(soup)
    value = _parse_date_string(raw)
    if _is_plausible(value):
        return value, 'itemprop'

    # 3. Мета-теги
    for attr, key in _DATE_META_KEYS:
        tag = soup.find('meta', attrs={attr: key})
        if tag and tag.get('content'):
            value = _parse_date_string(tag['content'])
            if _is_plausible(value):
                return value, f'meta:{key}'

    # 4. Теги <time>
    for raw in _time_tag_dates(soup):
        value = _parse_date_string(raw)
        if _is_plausible(value):
            return value, 'time'

    # 5. Дата в URL
    value = _url_date(url)
    if _is_plausible(value):
        return value, 'url'

    # 6. htmldate — специализированная библиотека (зависимость Trafilatura).
    # Она сама анализирует текст страницы, поэтому отдельная эвристика по тексту не нужна.
    # Год проверяем отдельно: на страницах-рубрикаторах htmldate часто цепляет
    # копирайт сайта и возвращает дату вроде 1998 года.
    try:
        import htmldate
        raw = htmldate.find_date(html, original_date=True, extensive_search=True,
                                 outputformat='%Y-%m-%d %H:%M:%S', url=url)
        value = _parse_date_string(raw)
        if _is_plausible(value) and value.year >= 2000:
            return value, 'htmldate'
    except Exception:
        pass

    return None, None


def extract_date_from_html(html, url):
    """Совместимая обёртка: возвращает только дату (без источника)."""
    return extract_date_with_source(html, url)[0]


def _decode_html_response(response):
    """
    Корректно декодирует HTML.

    requests для `text/html` без charset в заголовке подставляет ISO-8859-1
    (так требует HTTP), из-за чего кириллица превращается в «Ð...Â» (мойбейк).
    Порядок: charset из Content-Type → <meta charset> → UTF-8 → windows-1251.
    """
    raw = response.content or b""
    content_type = response.headers.get("Content-Type", "")
    match = re.search(r'charset\s*=\s*["\']?([\w-]+)', content_type, re.I)
    declared = match.group(1).lower() if match else None

    if not declared and raw:
        head = raw[:4096].decode("ascii", "ignore")
        match = re.search(r'<meta[^>]+charset\s*=\s*["\']?\s*([\w-]+)', head, re.I)
        if match:
            declared = match.group(1).lower()

    candidates = []
    if declared:
        candidates.append(declared)
    candidates.extend(["utf-8", "windows-1251", "cp1251", "koi8-r"])

    for encoding in candidates:
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue

    return response.text


def fetch_article(url, rss_date=None, source_domain=None, failures=None):
    """
    Многоуровневый загрузчик контента. Скачивает тело статьи, очищает HTML-теги,
    блокирует шум бесконечных новостных лент (Infinite Scroll) и валидирует временные метки.

    source_domain — домен издателя, известный из RSS (<source url="...">) ещё до дешифровки.
    failures — необязательный список: в него добавляются ссылки, которые не удалось
    разобрать (HTTP 451/403, таймаут, ошибка сервера и т. п.), с причиной — для
    отдельного списка ручной проверки.
    """
    domain_lower = urlparse(url).netloc.lower()
    failure_domain = domain_lower[4:] if domain_lower.startswith('www.') else domain_lower

    def note_failure(reason):
        if failures is not None:
            failures.append({
                'url': url,
                'domain': failure_domain,
                'reason': reason,
                'rss_date': rss_date,
                'source_domain': source_domain,
            })

    # Фильтрация нетекстовых медиаплатформ для предотвращения смещения временных рамок анализа
    if any(video_service in domain_lower for video_service in ['youtube.com', 'youtu.be', 'vk.com', 'rutube.ru']):
        print(f"   Пропускаем видеохостинг/соцсеть: {urlparse(url).netloc}")
        return None

    # Страховка: соцсети и мессенджеры разбираются отдельным списком, а не как статьи
    if is_social(url):
        print(f"   Соцсеть — показываем ссылкой без разбора: {urlparse(url).netloc}")
        return None

    if "news.google.com" in url:
        print(f" Обнаружена ссылка Google News, декодируем через экстренный метод...")

    print(f" Загрузка: {url}")

    try:
        config = Config()
        config.browser_user_agent = USER_AGENT
        config.request_timeout = REQUEST_TIMEOUT

        # Предварительно скачиваем HTML через requests с отключенной проверкой SSL (обход ошибок сертификатов)
        headers = {'User-Agent': USER_AGENT}
        resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT, verify=False)

        title = "Без заголовка"
        text = ""
        date = rss_date
        meta_description = ""

        if resp.status_code == 200:
            html_content = _decode_html_response(resp)

            # Парсим контент через newspaper локально из готового HTML
            article = Article(url, config=config)
            article.download_state = 2
            article.html = html_content
            article.parse()

            title = article.title
            text = article.text
            date = article.publish_date
            meta_description = article.meta_description

            # Подтягиваем дату из HTML, если newspaper её не нашел
            if not date or (date and date.date() == datetime.now().date()):
                html_date = extract_date_from_html(html_content, url)
                if html_date:
                    date = html_date
        else:
            print(f"   [!] Ошибка HTTP {resp.status_code} для {url}")
            note_failure(f"HTTP {resp.status_code}")
            return None

        # Модификация 1: Настройка жесткой фильтрации сайдбаров и блоков рекомендаций в trafilatura
        if not text or len(text) < 300:
            print(f"   [!] Мало текста через newspaper, пробую очищенный trafilatura...")
            if html_content:
                text = trafilatura.extract(
                    html_content,
                    url=url,
                    include_comments=False,  # Отсекаем блоки комментариев пользователей
                    include_tables=False,    # Отсекаем таблицы со спортивными результатами и курсами валют
                    no_fallback=True         # Запрещаем парсить всё подряд при разрушении DOM-структуры
                )

        # Модификация 2: Радикальная защита от Infinite Scroll
        # Если длина текста превышает 9000 символов — парсер гарантированно захватил чужие новости на странице.
        if text and len(str(text)) > 9000:
            print(f"   [!] Обнаружен аномальный объем текста ({len(text)} симв.). Защита от бесконечной ленты!")
            if meta_description and len(meta_description.strip()) > 20:
                text = f"{title}. {meta_description}"
                print("   [Успешно] Текст статьи изолирован и заменен на чистые метаданные (Title + Description).")
            else:
                # Если мета-описания нет, берем первые 2000 символов — там гарантированно идет целевой текст новости
                text = text[:2000]
                print("   [Успешно] Текст принудительно обрезан до первых 2000 символов для удаления хвоста ленты.")

        # Валидация даты: каскад по разметке страницы (JSON-LD → микроразметка → мета →
        # <time> → URL → htmldate). HTML уже скачан — повторный запрос не нужен.
        # Перепроверяем, если newspaper дату не нашёл или вернул «сегодня» (типичный баг кэша).
        date_source = 'newspaper' if date else None
        if not date or (date and date.date() == datetime.now().date()):
            html_date, html_source = extract_date_with_source(html_content, url)
            if html_date and (date is None or html_date <= date):
                date = html_date
                date_source = html_source

        # Если дата так и не найдена — берём дату из RSS-потока (менее точная, но стабильная)
        if date is None and rss_date is not None:
            date = rss_date
            date_source = 'rss'
            print(f"   Дата для {urlparse(url).netloc} взята из Google News RSS (fallback)")

        # Перекрёстная проверка с лентой: ссылку мы получили из RSS, значит её pubDate
        # заведомо относится к этому материалу. Если разметка страницы дала дату,
        # расходящуюся с лентой больше чем на 90 дней, — доверяем ленте.
        if rss_date is not None and date is not None:
            try:
                if abs((date - rss_date).days) > 90:
                    print(f"   Дата из разметки ({date:%d.%m.%Y}) расходится с RSS "
                          f"({rss_date:%d.%m.%Y}) — используем дату ленты")
                    date = rss_date
                    date_source = 'rss'
            except TypeError:
                pass

        domain = urlparse(url).netloc
        if domain.startswith('www.'):
            domain = domain[4:]

        # Оценка объема текстовой информации и обработка микроновостей по заголовку
        if not text or len(str(text).strip()) < 30:
            if title and title != 'Без заголовка':
                text = f"Заголовок: {title}. Текст публикации слишком короткий для семантического анализа."
                print(f"   Короткая статья/заметка сохранена по заголовку: {domain}")
            else:
                print(f"   [x] Слишком мало данных, пропускаем: {url}")
                note_failure("не удалось извлечь текст публикации")
                return None

        time.sleep(1)

        if date and hasattr(date, 'tzinfo') and date.tzinfo is not None:
            date = date.replace(tzinfo=None)

        if "google.com" in domain:
            print(f"   [!] Ошибка: Ссылка осталась заблокированной Google. Пропускаем.")
            note_failure("ссылка Google не раскрыта")
            return None

        return {
            'url': url,
            'domain': domain,
            'title': title or 'Без заголовка',
            'text': text,
            'date': date,
            'date_source': date_source or 'нет',
            'source_domain': source_domain,
        }

    except Exception as e:
        print(f" [x] Критическая ошибка загрузки {url}: {e}")
        note_failure(f"{type(e).__name__}: {str(e)[:160]}")
        return None


def _text_fingerprint(text):
    """
    Отпечаток текста для дедупликации: первые 300 символов без пунктуации и регистра.
    Один и тот же материал, пришедший из Google и из Яндекса с разными utm-метками,
    получает одинаковый отпечаток.
    """
    if not text:
        return None
    normalized = re.sub(r'[^0-9a-zа-яё]+', '', str(text).lower())
    return normalized[:300] or None


def _is_same_site(domain_a, domain_b):
    """Один и тот же сайт с учётом поддоменов (m.example.by и example.by)."""
    a = (domain_a or '').lower()
    b = (domain_b or '').lower()
    if a.startswith('www.'):
        a = a[4:]
    if b.startswith('www.'):
        b = b[4:]
    if not a or not b:
        return False
    return a == b or a.endswith('.' + b) or b.endswith('.' + a)


def collect_articles_from_urls(google_news_items, failures=None):
    """
    Загружает статьи по списку ссылок и убирает дубликаты:
    1) по URL;
    2) по содержимому — только в пределах одного сайта (AMP-версия, разные адреса
       одной публикации, дубль из Google и Яндекса).

    Перепечатки с разных доменов НЕ отбрасываются: это и есть цепочка
    распространения, по которой определяется первоисточник.
    """
    articles = []
    seen_urls = set()
    unique_items = []
    for item in google_news_items:
        if item['url'] not in seen_urls:
            seen_urls.add(item['url'])
            unique_items.append(item)

    seen_fingerprints = []  # список пар (отпечаток, домен)
    duplicates = 0

    for item in unique_items:
        url = item['url']
        rss_date = item.get('rss_date')
        source_domain = item.get('source_domain')

        if not (url or '').strip():
            continue

        data = fetch_article(url.strip(), rss_date=rss_date, source_domain=source_domain, failures=failures)
        if not data:
            continue

        fingerprint = _text_fingerprint(data.get('text'))
        if fingerprint:
            duplicate_of = None
            for seen_fp, seen_domain in seen_fingerprints:
                if seen_fp == fingerprint and _is_same_site(seen_domain, data['domain']):
                    duplicate_of = seen_domain
                    break

            if duplicate_of:
                duplicates += 1
                print(f"   Дубликат по содержимому: {data['domain']} совпадает с {duplicate_of}")
                continue

            seen_fingerprints.append((fingerprint, data['domain']))
        articles.append(data)

    if duplicates:
        print(f" Отброшено дубликатов по содержимому: {duplicates}")
    print(f" Собрано {len(articles)} статей")
    return articles