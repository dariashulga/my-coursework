"""Проверка режима расследования (шаг 5)."""

import json
import os
import sys
from datetime import datetime

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(PROJ)
sys.path.insert(0, PROJ)

results = {}


def check(name, condition, detail=""):
    results[name] = {"ok": bool(condition), "detail": str(detail)[:400]}


import modules.investigator as inv

TEXT = (
    'Жительница Гродно перевела мошенникам 54 тысячи рублей. Об этом сообщила официальный '
    'представитель УВД Гродненской области. По её словам, женщине позвонил неизвестный, '
    'который представился «сотрудником службы безопасности банка». '
    '«Она перевела деньги на так называемый безопасный счёт, после чего связь прервалась», — '
    'рассказали в милиции. Возбуждено уголовное дело по статье «Мошенничество».'
)
TITLE = 'В Гродно пенсионерка перевела мошенникам 54 тысячи рублей'

# 1. Отпечатки
fp = inv.extract_fingerprints(TEXT, TITLE)
kinds = [item['kind'] for item in fp]
check("fp:not_empty", len(fp) > 0, f"{len(fp)} отпечатков: {[(f['kind'], f['query'][:40]) for f in fp]}")
check("fp:quote_first", kinds and kinds[0] == 'quote', kinds)
check("fp:has_number", 'number' in kinds, kinds)
check("fp:queries_quoted", any(f['query'].startswith('"') for f in fp), [f['query'][:40] for f in fp])

# 2. Заглушки сети
inv.fetch_article = lambda url, rss_date=None, source_domain=None: {
    'url': url, 'domain': 'grodnonews.by', 'title': TITLE, 'text': TEXT,
    'date': datetime(2026, 11, 20, 11, 0), 'date_source': 'jsonld', 'source_domain': 'grodnonews.by',
}

raw_counter = {'n': 0}


def fake_search(query, start, end, **kwargs):
    raw_counter['n'] += 1
    base = [{'url': f'https://news.google.com/rss/articles/{i}', 'rss_date': datetime(2026, 11, 20, 9, 0),
             'source_domain': 'belta.by' if i % 2 == 0 else 'vgr.by'} for i in range(3)]
    return base, {'queries': 1}


inv.search_news_period_report = fake_search
inv.decode_urls_with_selenium = lambda items, max_results=None, **kwargs: [
    {'url': f'https://site{i}.by/article', 'rss_date': item.get('rss_date'),
     'source_domain': item.get('source_domain')} for i, item in enumerate(items[:6])
]

fake_articles = [
    {'url': 'https://vgr.by/a', 'domain': 'vgr.by', 'title': 'В Гродно пенсионерка отдала мошенникам 54 тысячи рублей',
     'text': TEXT, 'date': datetime(2026, 11, 20, 9, 30), 'date_source': 'jsonld'},
    {'url': 'https://belta.by/b', 'domain': 'belta.by', 'title': 'Пенсионерка из Гродно перевела 54 тысячи рублей мошенникам',
     'text': TEXT, 'date': datetime(2026, 11, 20, 10, 15), 'date_source': 'meta'},
    {'url': 'https://shum.by/c', 'domain': 'shum.by', 'title': 'Совсем другая новость про спорт',
     'text': 'Сборная Беларуси выиграла турнир по хоккею.', 'date': datetime(2026, 11, 20, 12, 0),
     'date_source': 'url'},
]
inv.collect_articles_from_urls = lambda items, failures=None: list(fake_articles)
inv.analyze_and_rate_domains = lambda articles: {
    a['domain']: {'vgr.by': 3, 'belta.by': 5, 'shum.by': 2}.get(a['domain'], 4) for a in articles
}
inv.analyze_texts = lambda articles: [a.update({'unique_score': 0.4}) or a for a in articles]
inv.build_propagation_graph = lambda articles, winner: 'data/propagation_graph.html'
inv.analyze_infrastructure = lambda domain: {'domain': domain, 'whois': {}, 'ssl': {}}
saved = {}


def fake_create_case(**kwargs):
    saved.update(kwargs)
    return 42


inv.cases.create_case = fake_create_case

report = inv.investigate(seed_url='https://grodnonews.by/seed', lookback_days=3, lookahead_days=2, max_links=10)

check("inv:winner", (report.get('winner') or {}).get('domain') == 'vgr.by',
      f"победитель: {(report.get('winner') or {}).get('domain')}")
check("inv:reason", bool(report.get('reason')), report.get('reason'))
check("inv:fingerprints_used", len(report.get('fingerprints', [])) > 0, len(report.get('fingerprints', [])))
check("inv:noise_filtered", all(a['domain'] != 'shum.by' for a in report.get('articles', [])),
      [a['domain'] for a in report.get('articles', [])])
check("inv:case_saved", report.get('case_id') == 42, report.get('case_id'))
check("inv:stats", report.get('stats', {}).get('queries', 0) > 0, report.get('stats', {}).get('queries'))
check("inv:seed_added", any(a.get('is_seed') for a in report.get('articles', [])),
      [(a['domain'], a.get('is_seed')) for a in report.get('articles', [])])

# 3. Затравка без ссылки (только текст) — не должно падать
report2 = inv.investigate(seed_text=TEXT, seed_title=TITLE)
check("inv:text_only", report2.get('winner') is not None, (report2.get('winner') or {}).get('domain'))

# 4. Пустой текст — понятная ошибка, без исключения
report3 = inv.investigate(seed_text="", seed_title="")
check("inv:empty", report3.get('winner') is None and bool(report3.get('reason')), report3.get('reason'))

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "investigation_test.json"), "w",
          encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=2)

failed = [name for name, value in results.items() if not value["ok"]]
print("FAILED:", failed if failed else "нет")
