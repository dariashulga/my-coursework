"""Проверка шагов 1–4: даты, дедупликация, кэш ссылок, адаптивный поиск."""

import json
import os
import sys
from datetime import datetime, timedelta

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(PROJ)
sys.path.insert(0, PROJ)

results = {}


def check(name, condition, detail=""):
    results[name] = {"ok": bool(condition), "detail": str(detail)[:300]}


# ---------------------------------------------------------------- 1. ДАТЫ
import modules.collector as collector

cases = {
    "jsonld": (
        '<html><head><script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"NewsArticle",'
        '"datePublished":"2026-11-20T09:15:00+03:00","headline":"x"}'
        '</script></head><body></body></html>',
        "https://example.by/news/1", datetime(2026, 11, 20, 9, 15), "jsonld"),
    "itemprop": (
        '<html><body><span itemprop="datePublished" content="2026-11-19T18:40:00+03:00"></span></body></html>',
        "https://example.by/news/2", datetime(2026, 11, 19, 18, 40), "itemprop"),
    "meta": (
        '<html><head><meta property="article:published_time" content="2026-11-18T11:05:00+03:00"></head></html>',
        "https://example.by/news/3", datetime(2026, 11, 18, 11, 5), "meta"),
    "time_utc": (
        '<html><body><time datetime="2026-11-18T10:00:00Z">18 ноября</time></body></html>',
        "https://example.by/news/4", None, "time"),
    "url_date": (
        '<html><body>нет даты</body></html>',
        "https://vgr.by/2026/10/12/article/", datetime(2026, 10, 12, 0, 0), "url"),
    "timestamp_meta": (
        '<html><head><meta name="date" content="1795000000"></head></html>',
        "https://example.by/news/5", None, "meta:date"),
    "future_rejected": (
        '<html><head><meta property="article:published_time" content="2030-01-01T00:00:00"></head></html>',
        "https://example.by/news/6", None, None),
    "garbage_rejected": (
        '<html><head><meta name="date" content="0"></head></html>',
        "https://example.by/news/7", None, None),
}

for name, (html, url, expected_dt, expected_source) in cases.items():
    dt, source = collector.extract_date_with_source(html, url)
    if expected_dt is not None:
        ok = dt == expected_dt
        detail = f"получено {dt} ({source}), ожидалось {expected_dt}"
    elif name == "future_rejected":
        ok = dt is None or dt.year < 2030
        detail = f"получено {dt} ({source}) — дата из будущего должна быть отброшена"
    elif name == "garbage_rejected":
        ok = dt is None
        detail = f"получено {dt} ({source}) — мусор должен давать None"
    else:
        ok = dt is not None and (source == expected_source or source.startswith(expected_source))
        detail = f"получено {dt} ({source})"
    check(f"date:{name}", ok, detail)

# Локальное время проекта — Минск (UTC+3). Переводим только даты с явной таймзоной;
# naive-даты не сдвигаем, иначе поедут даты сайтов, которые уже отдают локальное время.
from modules.news_search import parse_rss_date
check(
    "tz:iso_utc_to_minsk",
    collector._parse_date_string("2026-12-24T14:21:19+00:00") == datetime(2026, 12, 24, 17, 21, 19),
    collector._parse_date_string("2026-12-24T14:21:19+00:00"),
)
check(
    "tz:iso_naive_unchanged",
    collector._parse_date_string("2026-12-24 14:21:19") == datetime(2026, 12, 24, 14, 21, 19),
    collector._parse_date_string("2026-12-24 14:21:19"),
)
check(
    "tz:rss_gmt_to_minsk",
    parse_rss_date("Sun, 27 Dec 2026 22:43:00 GMT") == datetime(2026, 12, 28, 1, 43, 0),
    parse_rss_date("Sun, 27 Dec 2026 22:43:00 GMT"),
)

# Проверка реальных страниц по сети в офлайн-набор не входит: тесты должны
# быть стабильными и не зависеть от доступности сайтов.

# ---------------------------------------------------------------- 1.1 КОДИРОВКА HTML
class FakeResponse:
    """Имитирует requests.Response там, где важно только декодирование."""

    def __init__(self, raw, content_type="text/html"):
        self.content = raw
        self.headers = {"Content-Type": content_type}
        self.text = raw.decode("latin-1")  # как requests при отсутствии charset


# UTF-8 без charset в заголовке, но с <meta charset> — именно этот случай давал «Ð...»
utf8_no_header = '<meta charset="UTF-8"><title>В Гродно</title>'.encode("utf-8")
decoded = collector._decode_html_response(FakeResponse(utf8_no_header))
check("encoding:meta_utf8", "В Гродно" in decoded, decoded[:80])

# windows-1251 без объявления — определяется перебором кодировок
cp1251_no_meta = '<title>Привет</title>'.encode("cp1251")
decoded = collector._decode_html_response(FakeResponse(cp1251_no_meta))
check("encoding:cp1251_fallback", "Привет" in decoded, decoded[:80])

# windows-1251, указанная в заголовке Content-Type
cp1251_header = '<title>Привет</title>'.encode("windows-1251")
decoded = collector._decode_html_response(
    FakeResponse(cp1251_header, "text/html; charset=windows-1251")
)
check("encoding:header_charset", "Привет" in decoded, decoded[:80])

# ---------------------------------------------------------------- 1.2 ПРОБЛЕМНЫЕ ССЫЛКИ
class _FakeStatusResponse:
    def __init__(self, status_code):
        self.status_code = status_code


_original_get = collector.requests.get
collector.requests.get = lambda *args, **kwargs: _FakeStatusResponse(451)
_failures = []
try:
    _failed_result = collector.fetch_article(
        "https://news.zerkalo.io/accidents/143190.html", failures=_failures
    )
finally:
    collector.requests.get = _original_get
check("failures:http451",
      _failed_result is None and len(_failures) == 1 and "451" in _failures[0].get("reason", ""),
      _failures)

# ---------------------------------------------------------------- 2. ДЕДУП
original_fetch = collector.fetch_article
fake_text = ("Сотрудники милиции в Гродно задержали курьера, который забрал у пенсионерки 54 тысячи рублей. "
             "Возбуждено уголовное дело по статье мошенничество.")


def fake_fetch(url, rss_date=None, source_domain=None, failures=None):
    domain = url.split("//")[1].split("/")[0]
    return {
        'url': url, 'domain': domain, 'title': 'Одинаковый заголовок',
        'text': fake_text, 'date': datetime(2026, 11, 20, 9, 0),
        'date_source': 'jsonld', 'source_domain': source_domain,
    }


collector.fetch_article = fake_fetch
deduped = collector.collect_articles_from_urls([
    {'url': 'https://belta.by/a', 'rss_date': None, 'source_domain': 'belta.by'},
    {'url': 'https://grodnonews.by/a', 'rss_date': None, 'source_domain': 'grodnonews.by'},
    {'url': 'https://belta.by/a', 'rss_date': None, 'source_domain': 'belta.by'},
    {'url': 'https://belta.by/amp/a', 'rss_date': None, 'source_domain': 'belta.by'},
])
collector.fetch_article = original_fetch
check("dedup:cross_site_kept", len(deduped) == 2,
      f"осталось {len(deduped)} из 4: перепечатка с другого домена сохранена, AMP-дубль убран")

# ---------------------------------------------------------------- 3. КЭШ
import modules.url_cache as url_cache

url_cache.put_many([
    ("https://news.google.com/rss/articles/AAA", "https://belta.by/real-1", "belta.by"),
    ("https://news.google.com/rss/articles/BBB", "https://vgr.by/real-2", "vgr.by"),
])
hits = url_cache.get_many(["https://news.google.com/rss/articles/AAA",
                          "https://news.google.com/rss/articles/ZZZ"])
check("cache:hit", hits.get("https://news.google.com/rss/articles/AAA") == "https://belta.by/real-1",
      f"{hits}")
check("cache:miss", "https://news.google.com/rss/articles/ZZZ" not in hits, "неизвестная ссылка не найдена")
check("cache:stats", url_cache.stats()["total"] >= 2, url_cache.stats())

# ---------------------------------------------------------------- 4. ПОИСК
import modules.news_search as ns

calls = []


def make_fetch(items_per_call):
    def fake_fetch_rss(query):
        calls.append(query)
        count = items_per_call(query)
        base = datetime(2026, 11, 20, 12, 0)
        return [{"url": f"https://news.google.com/rss/articles/{len(calls)}_{i}",
                 "rss_date": base - timedelta(hours=i),
                 "source_domain": f"dom{i % 3}.by"} for i in range(count)]
    return fake_fetch_rss


ns.decode_urls_with_selenium = lambda items, max_results=None, **kwargs: items[:max_results] if max_results else items
ns.url_cache = type("C", (), {"get_many": staticmethod(lambda urls: {}), "put_many": staticmethod(lambda rows: None)})()

# 4.1 узкая тема: всегда мало результатов → один запрос на весь год
calls.clear()
ns._fetch_google_rss = make_fetch(lambda q: 5)
links, stats = ns.search_news_period_report("узкая тема", datetime(2025, 11, 1), datetime(2026, 11, 1))
check("period:narrow_one_query", stats["queries"] == 1, stats)
check("period:narrow_full_coverage", stats["coverage"] >= 0.999, stats["coverage"])

# 4.2 широкая тема: всегда «под потолок» → дробление, бюджет, неполное покрытие
calls.clear()
ns._fetch_google_rss = make_fetch(lambda q: 100)
links, stats = ns.search_news_period_report("широкая тема", datetime(2026, 1, 1), datetime(2026, 11, 1),
                                            max_queries=15, time_budget_sec=120)
check("period:broad_budget", stats["queries"] == 15, stats)
check("period:broad_truncated", stats["truncated"] is True, stats)
check("period:broad_not_full", stats["coverage"] < 0.999, stats["coverage"])
check("period:first_query_whole_range", calls and "after:2026-01-01" in calls[0], calls[:1])

# 4.3 бюджет по количеству ссылок
calls.clear()
ns._fetch_google_rss = make_fetch(lambda q: 20)
links, stats = ns.search_news_period_report("лимит", datetime(2026, 11, 1), datetime(2026, 11, 20),
                                            max_results=7)
check("period:max_results", len(links) == 7, f"{len(links)} ссылок")

# 4.4 короткие периоды через when:
calls.clear()
ns._fetch_google_rss = make_fetch(lambda q: 3)
links, stats = ns.search_news_period_report("час", datetime(2026, 11, 20, 11), datetime(2026, 11, 20, 12))
check("period:hour_when", calls == ["час when:1h"], calls)

calls.clear()
ns._fetch_google_rss = make_fetch(lambda q: 3)
links, stats = ns.search_news_period_report("сутки", datetime(2026, 11, 19, 12), datetime(2026, 11, 20, 12))
check("period:day_when", calls == ["сутки when:1d"], calls)

# 4.5 чередование доменов
items = [{"url": f"u{i}", "rss_date": None, "source_domain": "a.by" if i < 5 else "b.by"} for i in range(8)]
shuffled = ns._round_robin_by_domain(items)
domains = [i["source_domain"] for i in shuffled[:4]]
check("period:round_robin", domains[:2] == ["a.by", "b.by"], domains)

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "step1_test.json"), "w", encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=2)

failed = [name for name, value in results.items() if not value["ok"]]
print("FAILED:", failed if failed else "нет")
