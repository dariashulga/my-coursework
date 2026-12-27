# modules/investigator.py

"""Режим расследования: по одному материалу найти цепочку публикаций и первоисточник.

Логика:
  1. Берём «затравку» — ссылку на подозрительную публикацию или фрагмент текста.
  2. Извлекаем «отпечатки»: цитаты, числа с единицами, сущности (персоны/организации/
     локации), редкие словосочетания. Это то, что перепечатывают без изменений.
  3. Ищем каждый отпечаток в Google News RSS в узком окне вокруг даты затравки.
  4. Ссылки дедуплицируются, домены чередуются, браузер открывается один раз.
  5. Найденные статьи сравниваются с затравкой по косинусу TF-IDF: в цепочку попадают
     только похожие, остальное — шум поисковой выдачи.
  6. Первоисточник — самая ранняя публикация среди похожих (при равенстве дат — более
     надёжный домен, затем более уникальный текст).
  7. Дело сохраняется в базу: с чем пришли, что искали, что нашли.
"""

import os
import re
import sys
import time
from datetime import datetime, timedelta

sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from modules.collector import collect_articles_from_urls, fetch_article
from modules.news_search import search_news_period_report, decode_urls_with_selenium, _round_robin_by_domain
from modules.analyzer_site import analyze_and_rate_domains
from modules.analyzer_text import analyze_texts
from modules.aggregator import find_original_source
from modules.analyzer_infrastructure import analyze_infrastructure
from modules.graph_builder import build_propagation_graph, get_cosine_similarity
from modules import cases, telegram_search
from modules.social_links import split_social
from modules.social_dates import enrich_social_dates
from config import SOCIAL_DATE_SEARCH

# Слова, которые не несут смысла в поисковой фразе
_STOPWORDS = {
    'это', 'этот', 'эта', 'эти', 'как', 'так', 'что', 'чтобы', 'когда', 'если', 'или',
    'для', 'при', 'над', 'под', 'без', 'про', 'через', 'после', 'перед', 'между', 'также',
    'было', 'были', 'будет', 'есть', 'быть', 'может', 'можно', 'нужно', 'надо', 'очень',
    'который', 'которая', 'которые', 'которого', 'свой', 'свои', 'своих', 'себя',
    'сообщил', 'сообщили', 'заявил', 'заявили', 'отметил', 'отметили', 'рассказал',
    'появилась', 'появилось', 'стало', 'стал', 'стала', 'более', 'менее', 'около',
}

_NUMBER_UNITS = r'(?:тыс[а-яё]*|млн|млрд|руб[а-яё]*|долл[а-яё]*|евро|процент[а-яё]*|%)'


def _clean(value):
    """Убирает лишние пробелы и служебные символы по краям фразы."""
    value = re.sub(r'\s+', ' ', str(value or '')).strip()
    return value.strip(' .,;:!?—–-"\'«»()[]')


def _title_keywords(title, limit=2):
    """2–3 значимых слова из заголовка — чтобы отпечаток не был «про всё сразу»."""
    words = re.findall(r'[а-яёa-z\-]{5,}', (title or '').lower())
    picked = []
    for word in words:
        if word in _STOPWORDS or word in picked:
            continue
        picked.append(word)
        if len(picked) >= limit:
            break
    return picked


def _entities(text):
    """Сущности через Natasha, если она доступна (иначе — пустой результат)."""
    try:
        from modules.ai_analyzer import extract_named_entities
        return extract_named_entities(text)
    except Exception:
        return {"persons": [], "organizations": [], "locations": []}


def extract_fingerprints(text, title="", max_total=5):
    """
    Извлекает поисковые «отпечатки» материала.

    Возвращает список словарей: {kind, value, query, weight}.
    Приоритет: цитаты → числа с единицами → редкое словосочетание → сущности.
    """
    text = text or ""
    title = title or ""
    fingerprints = []
    seen = set()

    def add(kind, value, query, weight):
        value = _clean(value)
        # Запрос не чистим от кавычек: они — часть поискового оператора точной фразы
        query = re.sub(r'\s+', ' ', str(query or '')).strip()
        key = value.lower()
        if not value or not query or key in seen:
            return
        if len(query) < 8 or len(query) > 140:
            return
        seen.add(key)
        fingerprints.append({'kind': kind, 'value': value, 'query': query, 'weight': weight})

    # 1. Цитаты в кавычках — самый точный отпечаток
    for quote in re.findall(r'[«"“]([^»"”]{25,160})[»"”]', text)[:3]:
        add('quote', quote, f'"{_clean(quote)}"', 3)

    # 2. Заголовок: перепечатки часто копируют его дословно, даже если тело переписано
    title_tokens = re.findall(r'[А-Яа-яЁёA-Za-z0-9\-]+', _clean(title))
    if len(title_tokens) >= 4:
        title_head = ' '.join(title_tokens[:7])
        add('title', title_head, f'"{title_head}"', 3)

    # 2. Числа с единицами измерения (суммы, проценты, сроки)
    for match in re.finditer(r'\d{1,6}(?:[.,]\d+)?\s*' + _NUMBER_UNITS, text.lower()):
        phrase = _clean(match.group(0))
        if phrase:
            add('number', phrase, f'"{phrase}"', 2)

    # 3. Редкое словосочетание: НЕПРЕРЫВНЫЙ фрагмент первого предложения.
    # Важно брать слова как есть, а не «выжимку» из значимых слов: иначе фраза
    # не встречается в тексте дословно и никогда не совпадает при проверке.
    first_sentence = re.split(r'(?<=[.!?])\s+', _clean(text[:600]))[0]
    tokens = re.findall(r'[А-Яа-яЁёA-Za-z0-9\-]+', first_sentence)
    for start in range(min(len(tokens), 10)):
        window = tokens[start:start + 6]
        if len(window) < 4:
            break
        phrase_text = ' '.join(window)
        if len(phrase_text) < 20:
            continue
        has_detail = any(token.isdigit() for token in window) or any(token[:1].isupper() for token in window[1:])
        if has_detail:
            add('phrase', phrase_text, f'"{phrase_text}"', 2)
            break

    # 4. Сущности: персона/организация + ключевое слово из заголовка
    entities = _entities(f"{title}. {text[:1500]}")
    keywords = _title_keywords(title)
    keyword_suffix = (' ' + ' '.join(keywords)) if keywords else ''

    # Ролевые слова Natasha иногда принимает за имена («человек», «водитель»).
    # Как отпечаток они бесполезны — совпадут с любой другой новостью.
    generic_persons = {
        'человек', 'люди', 'мужчина', 'женщина', 'водитель', 'водительница',
        'ребенок', 'ребёнок', 'дети', 'пенсионер', 'пенсионерка', 'девушка',
        'пассажир', 'пассажирка', 'пешеход', 'житель', 'жительница',
        'гражданин', 'гражданка', 'сотрудник', 'работник',
    }
    for person in entities.get('persons', [])[:2]:
        if person.strip().lower() in generic_persons:
            continue
        if len(person.split()) >= 2 or len(person) >= 6:
            add('person', person, f'"{person}"{keyword_suffix}', 1)

    for organization in entities.get('organizations', [])[:2]:
        # Названия мессенджеров и соцсетей Natasha иногда принимает за организации,
        # а как отпечаток они бесполезны — встречаются в каждой второй новости
        if organization.lower() in {'telegram', 'телеграм', 'telegram-канале', 'youtube', 'viber',
                                    'instagram', 'tiktok', 'вконтакте', 't.me'}:
            continue
        if len(organization) >= 4:
            add('organization', organization, f'"{organization}"{keyword_suffix}', 1)

    for location in sorted(entities.get('locations', []),
                           key=lambda value: (len(value.split()), len(value)), reverse=True)[:2]:
        if len(location) >= 4:
            extra = [word for word in keywords if word not in location.lower()]
            if extra:
                add('location', location, f'"{location}" {" ".join(extra)}', 1)

    # 5. Страховка для коротких новостей: если цитат и чисел нет, ищем по словам заголовка
    if len(fingerprints) < 2:
        keywords = _title_keywords(title, 3) or _title_keywords(text[:300], 3)
        if keywords:
            add('keywords', ' '.join(keywords), ' '.join(keywords), 1)

    fingerprints.sort(key=lambda item: item['weight'], reverse=True)
    return fingerprints[:max_total]


def _entity_overlap(seed_entities, text):
    """Доля сущностей затравки, найденных в тексте — резервная мера близости."""
    if not seed_entities:
        return 0.0
    found = 0
    for group in ('persons', 'organizations', 'locations'):
        for value in seed_entities.get(group, []):
            if value and value.lower() in (text or '').lower():
                found += 1
    return min(1.0, found / max(1, len(seed_entities.get('persons', []))
                              + len(seed_entities.get('organizations', []))
                              + len(seed_entities.get('locations', []))))


def _select_origin(candidates):
    """
    Выбор первоисточника для расследования.

    Отличие от общего каскада aggregator: здесь сравнивается точное время публикации,
    а не календарный день. Логика: цепочка строится по времени, и площадка, вышедшая
    в 09:30, первичнее надёжной, но перепечатавшей в 10:15.

    Отдельно обрабатываются даты без времени (00:00 — типичный признак того, что сайт
    отдал только дату). Такая публикация не может считаться «самой ранней в 00:00»:
    внутри своего дня она ставится ПОСЛЕ публикаций с известным временем, но раньше
    любых публикаций следующего дня.

    Рейтинг надёжности решает только внутри пятиминутного окна от найденного минимума
    (даты в CMS часто округлены) и как страховка, если точных дат нет вовсе.
    """
    dated = [c for c in candidates if c.get('date')]
    if not dated:
        return find_original_source(candidates)

    def sort_key(article):
        moment = article['date']
        date_only = (moment.hour == 0 and moment.minute == 0 and moment.second == 0)
        return (moment.date(), 1 if date_only else 0, moment.time())

    pool = sorted(dated, key=sort_key)
    earliest = pool[0]

    # В пределах 5 минут решает надёжность; отрицательные разницы не берём
    close = [c for c in pool
             if 0 <= (c['date'] - earliest['date']).total_seconds() <= 300]
    winner = max(close, key=lambda c: ((c.get('reliability_score') or 0), c.get('unique_score') or 0))

    reason = (f"Самая ранняя публикация в цепочке: {winner['domain']} "
              f"({winner['date']:%d.%m.%Y %H:%M}, дата из «{winner.get('date_source') or 'н/д'}»).")
    if winner is not earliest:
        reason += " В пределах 5 минут приоритет отдан более надёжному источнику."
    if winner['date'].hour == 0 and winner['date'].minute == 0:
        reason += " Время публикации на странице не указано — дата определена с точностью до дня."
    return winner, reason


def _match_signals(fingerprints, text):
    """Сколько отпечатков реально встречается в тексте статьи."""
    haystack = (text or '').lower()
    hits = 0
    for fingerprint in fingerprints:
        value = (fingerprint.get('value') or '').lower().strip()
        if len(value) >= 5 and value in haystack:
            hits += 1
    return hits


def _split_generic(fingerprints, articles):
    """
    Делит отпечатки на «различающие» и «общие».

    Общий отпечаток — тот, что встречается почти в каждой найденной статье
    (например, «Республики Беларусь»). Он полезен для поиска, но бесполезен для
    доказательства: по нему нельзя понять, тот это сюжет или другой. Поэтому
    в цепочку отбираем статьи, у которых совпал хотя бы один различающий отпечаток.
    """
    texts = [(article.get('text') or '').lower() for article in articles]
    total = len(texts) or 1

    specific, generic = [], []
    for fingerprint in fingerprints:
        value = (fingerprint.get('value') or '').lower().strip()
        if len(value) < 5:
            continue
        matched = sum(1 for text in texts if value in text)
        if matched / total >= 0.6 and len(fingerprints) > 1:
            generic.append(fingerprint)
        else:
            specific.append(fingerprint)

    return specific, generic


def investigate(seed_url=None, seed_text=None, seed_title=None, lookback_days=7, lookahead_days=3,
                max_links=30, max_queries=6, similarity_threshold=0.12,
                use_telegram=False, telegram_channels=None, telegram_pages=2, progress=None):
    """
    Проводит расследование по затравке (ссылка или текст).

    Возвращает словарь с результатами: seed, fingerprints, articles, winner, reason,
    infra, graph_path, case_id, stats.
    """
    started_at = time.time()
    report = progress or (lambda message: None)

    seed = {'url': None, 'title': seed_title or '', 'domain': None, 'text': seed_text or '',
            'date': None, 'date_source': None}

    # --- 1. Затравка
    if seed_url:
        report("Загружаю исходную публикацию")
        fetched = fetch_article(seed_url)
        if fetched:
            seed.update({
                'url': fetched['url'],
                'title': fetched['title'],
                'domain': fetched['domain'],
                'text': fetched['text'],
                'date': fetched.get('date'),
                'date_source': fetched.get('date_source'),
            })
        else:
            seed['url'] = seed_url

    if not seed['title'] and seed['text']:
        seed['title'] = _clean(seed['text'])[:120]

    seed_date_known = seed['date'] is not None
    if seed['date'] is None:
        seed['date'] = datetime.now()

    # --- 2. Отпечатки
    report("Извлекаю отпечатки текста")

    # Затравка из одного заголовка даёт 1–2 отпечатка и почти нулевое сходство:
    # честнее сказать об этом сразу, чем показать «публикаций в выборке 1»
    if not seed['url'] and len(_clean(seed['text'])) < 120:
        return {
            'seed': seed, 'fingerprints': [], 'articles': [], 'winner': None,
            'reason': 'Затравка слишком короткая. Вставьте 2–3 предложения из статьи '
                      '(цитаты, суммы и имена дают лучшие отпечатки) или укажите ссылку. '
                      'Для поиска по одному заголовку используйте режим «Поиск по фразе».',
            'infra': {}, 'graph_path': None, 'case_id': None,
            'manual_review': [],
            'stats': {'elapsed_sec': round(time.time() - started_at, 1)},
        }

    fingerprints = extract_fingerprints(seed['text'], seed['title'])
    if not fingerprints:
        return {
            'seed': seed, 'fingerprints': [], 'articles': [], 'winner': None,
            'reason': 'Не удалось выделить отпечатки: текст слишком короткий или без цитат и деталей.',
            'infra': {}, 'graph_path': None, 'case_id': None,
            'manual_review': [],
            'stats': {'elapsed_sec': round(time.time() - started_at, 1)},
        }

    # --- 3. Поиск по отпечаткам в окне вокруг даты затравки
    window_from = seed['date'] - timedelta(days=lookback_days)
    window_to = seed['date'] + timedelta(days=lookahead_days) + timedelta(days=1)

    # Telegram: каналы берём из параметров, а если их не передали — из ссылок в затравке
    telegram_posts = []
    channels = []
    for value in (telegram_channels or []):
        normalized = telegram_search.normalize_channel(value)
        if normalized and normalized not in channels:
            channels.append(normalized)
    if use_telegram and not channels:
        channels = telegram_search.extract_channels_from_text(seed.get('text'), seed.get('title'))

    if use_telegram and channels:
        report(f"Проверяю Telegram-каналы ({len(channels)})")
        needles = [fingerprint['value'] for fingerprint in fingerprints]
        telegram_posts = telegram_search.search_channels(
            channels, needles, since=window_from, until=window_to, max_pages=telegram_pages,
        )
        print(f"   Telegram: найдено подходящих постов: {len(telegram_posts)}")

    report(f"Ищу совпадения ({len(fingerprints)} отпечатков)")
    raw_items = []
    queries_done = 0
    for fingerprint in fingerprints:
        if queries_done >= max_queries:
            break
        items, stats = search_news_period_report(
            fingerprint['query'], window_from, window_to,
            decode=False, max_queries=2, time_budget_sec=25,
        )
        queries_done += stats.get('queries', 0)
        fingerprint['found'] = len(items)
        raw_items.extend(items)

    # --- 4. Дедупликация и расшифровка ссылок (один браузер на всё расследование)
    # Если точных отпечатков мало, добавляем запрос без кавычек — Google тогда
    # учитывает словоформы и находит перепечатки с переписанным заголовком
    if len(raw_items) < 5 and seed['title']:
        fallback_query = _clean(seed['title'])[:120]
        print(f"   Мало результатов по отпечаткам — дополнительный запрос: «{fallback_query}»")
        fallback_items, fallback_stats = search_news_period_report(
            fallback_query, window_from, window_to, decode=False, max_queries=1,
        )
        queries_done += fallback_stats.get('queries', 0)
        raw_items.extend(fallback_items)

    unique = {}
    for item in raw_items:
        unique.setdefault(item['url'], item)
    ordered = _round_robin_by_domain(list(unique.values()))

    report(f"Расшифровываю ссылки ({len(ordered)} кандидатов)")
    decoded = decode_urls_with_selenium(ordered, max_results=max(12, max_links * 2))

    # Соцсети не разбираем: без авторизации нет ни текста, ни даты.
    # Но их сохраняем отдельным списком — аналитику важно видеть, где ещё встречался сюжет.
    web_links, social_items = split_social(decoded)

    # Пробуем достать дату соцпоста из поисковой выдачи (best effort: часто капча или
    # посты не проиндексированы — тогда дата остаётся неопределённой, и это честно)
    social_items = enrich_social_dates(social_items, fingerprints, use_search=SOCIAL_DATE_SEARCH)

    social_found = [
        {'url': item['url'], 'domain': item.get('domain'), 'network': item.get('network'),
         'date': item.get('date'), 'date_source': item.get('date_source'),
         'date_precision': item.get('date_precision')}
        for item in social_items
    ]
    if social_found:
        print(f"   Соцсети (без разбора текста): {len(social_found)}")

    # --- 5. Загрузка статей
    report(f"Загружаю публикации ({len(web_links)})")
    manual_review_failures = []
    articles = collect_articles_from_urls(web_links, failures=manual_review_failures)

    # Посты из Telegram добавляем как отдельные публикации: у них свой адрес, дата и текст
    existing_urls = {article['url'] for article in articles}
    for post in telegram_posts:
        if post['url'] in existing_urls:
            continue
        existing_urls.add(post['url'])
        articles.append({
            'url': post['url'],
            'domain': post['domain'],
            'title': post['title'],
            'text': post['text'],
            'date': post.get('date'),
            'date_source': 'telegram',
            'source_domain': post['domain'],
            'telegram_channel': post.get('channel'),
            'views': post.get('views'),
        })

    if seed['url'] and not any(article['url'] == seed['url'] for article in articles):
        articles.append({
            'url': seed['url'],
            'domain': seed['domain'] or 'unknown',
            'title': seed['title'],
            'text': seed['text'],
            'date': seed.get('date'),
            'date_source': seed.get('date_source') or 'seed',
            'source_domain': seed['domain'],
        })

    # Отсекаем материалы вне окна поиска: сайт иногда отдаёт «похожую» статью другого месяца,
    # и по косинусу она проходит, хотя к сюжету отношения не имеет.
    # Для затравки без даты (только текст) окно не применяем — дата неизвестна.
    if seed_date_known and window_from and window_to:
        margin = timedelta(days=1)
        articles = [
            article for article in articles
            if article.get('url') == seed.get('url')
            or (article.get('date') and window_from - margin <= article['date'] <= window_to + margin)
        ]

    if not articles:
        return {
            'seed': seed, 'fingerprints': fingerprints, 'articles': [], 'winner': None,
            'reason': 'По отпечаткам не нашлось ни одной доступной публикации.',
            'infra': {}, 'graph_path': None, 'case_id': None,
            'stats': {'elapsed_sec': round(time.time() - started_at, 1),
                      'links_raw': len(raw_items), 'links_decoded': len(decoded),
                      'social_links': social_found},
            'social_links': social_found,
            'manual_review': manual_review_failures,
        }

    # --- 6. Близость к затравке
    specific, generic = _split_generic(fingerprints, articles)
    for fingerprint in fingerprints:
        fingerprint['generic'] = fingerprint in generic
    distinguishing = specific or fingerprints
    # «Сильные» отпечатки: заголовок, цитата, число, имя, организация/фраза.
    # Одна только общая локация (улица/район) слишком легко совпадает с другой
    # новостью, поэтому для попадания в цепочку её недостаточно.
    strong_fingerprints = [fp for fp in distinguishing if fp.get('kind') != 'location']

    seed_for_compare = _clean(seed['text'])[:3000]
    seed_entities = _entities(seed['text'][:2000])

    for article in articles:
        article['is_seed'] = (article.get('url') == seed.get('url'))
        body = article.get('text') or ''

        # Слишком короткий текст (заглушка, «доступ ограничен», меню) сравнивать бессмысленно
        if len(body) >= 300:
            article['similarity'] = get_cosine_similarity(seed_for_compare, body[:3000])
        else:
            article['similarity'] = 0.0

        article['signals'] = _match_signals(distinguishing, body)
        article['signals_all'] = _match_signals(fingerprints, body)
        article['strong_signals'] = _match_signals(strong_fingerprints, body)

        if article['similarity'] < similarity_threshold and not article['is_seed']:
            article['similarity'] = max(article['similarity'],
                                        _entity_overlap(seed_entities, body))

    # В цепочку берём: затравку; статью с совпавшим «сильным» отпечатком
    # (заголовок, цитата, число, имя, организация); текст с очень сильным
    # пересечением (>= 0.55) — так ловятся рерайты без цитат; либо текст с
    # несколькими отпечатками (например, локация + общий) при умеренной
    # похожести (>= 0.2). Одной только локации недостаточно: улица/район
    # легко совпадает с другой новостью.
    similar = [
        article for article in articles
        if article.get('is_seed')
        or article.get('strong_signals', 0) >= 1
        or article['similarity'] >= 0.55
        or (article['signals_all'] >= 2 and article['similarity'] >= 0.2)
    ]
    if not similar:
        similar = [article for article in articles if article.get('is_seed')] or articles

    # --- 7. Метрики и выбор первоисточника
    report("Считаю надёжность доменов и уникальность текстов")

    # Telegram-каналы оцениваются отдельно: Whois/SSL к мессенджеру неприменимы,
    # юридических признаков и редакции нет — базовое доверие 1/5.
    web_articles = [article for article in similar if not article['domain'].startswith('t.me/')]
    telegram_articles = [article for article in similar if article['domain'].startswith('t.me/')]

    domain_scores = analyze_and_rate_domains(web_articles) if web_articles else {}
    for article in telegram_articles:
        article['reliability_score'] = 1
        domain_scores[article['domain']] = 1
    for article in similar:
        if 'reliability_score' not in article:
            article['reliability_score'] = domain_scores.get(article['domain'], 1)

    similar = analyze_texts(similar)

    # Краткая выжимка для каждой публикации цепочки (в режимах «Ссылки» и «Фраза»
    # она считалась в интерфейсе, а здесь конвейер другой — добавляем явно)
    try:
        from modules.ai_analyzer import generate_ai_summary
        for article in similar:
            article['ai_summary'] = generate_ai_summary(article.get('text', ''))
    except Exception as error:
        print(f"   [!] Выжимка недоступна: {error}")

    candidates = [article for article in similar
                  if article.get('date') is not None
                  and article.get('reliability_score') is not None
                  and article.get('unique_score') is not None]

    winner, reason = _select_origin(candidates or similar)

    # --- 8. Инфраструктура и граф
    report("Строю карту распространения")
    if winner and winner['domain'].startswith('t.me/'):
        infra = {
            'domain': winner['domain'],
            'whois': {},
            'ssl': {},
            'error': 'мессенджер-канал: Whois и SSL к нему неприменимы, '
                     'доверие оценено как 1/5 по формальным признакам',
        }
    else:
        infra = analyze_infrastructure(winner['domain']) if winner else {}
    graph_path = build_propagation_graph(similar, winner) if similar else None

    # --- 9. Сохранение дела
    stats = {
        'queries': queries_done,
        'links_raw': len(raw_items),
        'links_decoded': len(decoded),
        'articles': similar,
        'similar': len(similar),
        'telegram_posts': len(telegram_posts),
        'social_links': social_found,
        'telegram_channels': channels,
        'elapsed_sec': round(time.time() - started_at, 1),
    }
    case_id = None
    try:
        case_id = cases.create_case(
            seed=seed,
            fingerprints=fingerprints,
            period={'from': window_from.isoformat(timespec='seconds'),
                    'to': window_to.isoformat(timespec='seconds')},
            winner=winner,
            stats=stats,
        )
    except Exception as error:
        print(f"[!] Не удалось сохранить дело: {error}")

    return {
        'seed': seed,
        'fingerprints': fingerprints,
        'articles': similar,
        'winner': winner,
        'reason': reason,
        'infra': infra,
        'graph_path': graph_path,
        'domain_scores': domain_scores,
        'case_id': case_id,
        'social_links': social_found,
        'manual_review': manual_review_failures,
        'window': {'from': window_from, 'to': window_to},
        'stats': stats,
    }
