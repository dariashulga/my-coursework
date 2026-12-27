import os
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlparse

import requests
from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from modules import url_cache
except ImportError:  # запуск из папки modules
    import url_cache
from modules.time_utils import to_minsk_naive

# Практический предел выдачи Google News RSS на один запрос — 100 позиций.
# Порог «лента упёрлась в потолок»: при таком количестве результат почти наверняка обрезан.
RSS_CHUNK_CAP = 95

# Страховка от «разгона»: больше этого числа запросов к RSS за один анализ не делаем
MAX_RSS_QUERIES = 40


def _build_chrome_driver(options):
    """
    Создаёт экземпляр webdriver.Chrome:
    - на Linux (например, Streamlit Cloud) использует системные chromium и chromedriver;
    - на Windows/локально использует webdriver-manager.
    """
    chromium_path = shutil.which("chromium") or shutil.which("chromium-browser")
    chromedriver_path = shutil.which("chromedriver")

    if chromium_path and chromedriver_path:
        options.binary_location = chromium_path
        service = Service(chromedriver_path)
        return webdriver.Chrome(service=service, options=options)

    service = Service(ChromeDriverManager().install())
    return webdriver.Chrome(service=service, options=options)


def get_selenium_driver():
    """
    Конфигурирует изолированный экземпляр браузера Chrome в режиме Headless
    с персистентным профилем для обхода редиректов и блокировок веб-ресурсов.
    """
    chrome_options = Options()
    chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--disable-gpu")
    chrome_options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )

    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(current_dir)
    bot_profile_path = os.path.join(project_root, "data", "bot_chrome_profile")

    chrome_options.add_argument(f"--user-data-dir={bot_profile_path}")
    chrome_options.add_argument("--profile-directory=BotProfile")

    try:
        return _build_chrome_driver(chrome_options)
    except Exception as e:
        print(f"[!] Ошибка изолированного браузера ({e}), запускаю чистый headless...")
        fallback_options = Options()
        fallback_options.add_argument("--headless=new")
        fallback_options.add_argument("--no-sandbox")
        fallback_options.add_argument("--disable-dev-shm-usage")
        fallback_options.add_argument("--disable-gpu")
        return _build_chrome_driver(fallback_options)


def parse_rss_date(pub_date_str):
    """Преобразует дату RSS (обычно GMT) в локальное время Минска без tzinfo."""
    if not pub_date_str:
        return None
    try:
        return to_minsk_naive(parsedate_to_datetime(pub_date_str.strip()))
    except Exception:
        try:
            return datetime.strptime(pub_date_str[:25].strip(), "%a, %d %b %Y %H:%M:%S")
        except Exception:
            return None


def decode_urls_with_selenium(google_news_items, max_results=None, driver=None, close_driver=True,
                              use_cache=True):
    """
    Декодирует зашифрованные внутренние URL-адреса Google News (news.google.com/articles/...)
    в реальные ссылки целевых новостных изданий посредством эмуляции редиректа в браузере.

    Если передан готовый driver, он переиспользуется (важно при поиске по частям диапазона:
    один запуск браузера на весь анализ вместо запуска на каждый подинтервал).
    Результаты складываются в кэш url_cache, а уже известные ссылки не открываются повторно —
    браузер вообще не запускается, если все ссылки в кэше.
    """
    if not google_news_items:
        return []

    cached = url_cache.get_many([item.get("url") for item in google_news_items]) if use_cache else {}
    has_pending = any(item.get("url") not in cached for item in google_news_items)

    own_driver = False
    driver_ready = False
    decoded_list = []
    consent_accepted = False
    new_cache_rows = []

    if has_pending:
        own_driver = driver is None
        if own_driver:
            print(" Запуск браузера для дешифровки...")
            driver = get_selenium_driver()
        try:
            driver.set_page_load_timeout(15)
        except Exception:
            pass
        driver_ready = True
    else:
        print(f" Все {len(google_news_items)} ссылок взяты из кэша — браузер не нужен.")

    def resolve_link(url):
        """
        Одна попытка раскрыть ссылку Google News: заходим, при необходимости закрываем
        окно согласия, ждём ухода с google.com. Возвращает реальный адрес или None.
        """
        nonlocal consent_accepted

        driver.get(url)

        if not consent_accepted:
            try:
                xpath_btn = ("//button[contains(., 'Принять') or contains(., 'Accept') "
                             "or contains(., 'agree') or contains(., 'согласен')]")
                consent_button = WebDriverWait(driver, 3).until(
                    EC.element_to_be_clickable((By.XPATH, xpath_btn))
                )
                consent_button.click()
                consent_accepted = True
                print(" Окно согласия Google закрыто.")
                time.sleep(1)
            except Exception:
                pass

        try:
            WebDriverWait(driver, 8).until(lambda d: "google.com" not in d.current_url)
        except TimeoutException:
            pass

        final_url = driver.current_url
        if "google.com" in final_url:
            return None
        return final_url

    def remember(item, final_url):
        """Фиксирует успешную расшифровку и готовит строку для кэша."""
        decoded_list.append({
            "url": final_url,
            "rss_date": item.get("rss_date"),
            "source_domain": item.get("source_domain"),
            "from_cache": False,
        })
        new_cache_rows.append((item["url"], final_url, item.get("source_domain")))
        print(f" Раскрыто ({len(decoded_list)}): {final_url}")

    try:
        failed_items = []

        for item in google_news_items:
            if max_results and len(decoded_list) >= max_results:
                print(f" Достигнут лимит в {max_results} успешных ссылок.")
                break

            url = item["url"]
            rss_date = item.get("rss_date")
            source_domain = item.get("source_domain")

            if url in cached:
                decoded_list.append({
                    "url": cached[url],
                    "rss_date": rss_date,
                    "source_domain": source_domain,
                    "from_cache": True,
                })
                continue

            if not driver_ready:
                own_driver = driver is None
                if own_driver:
                    print(" Запуск браузера для дешифровки...")
                    driver = get_selenium_driver()
                try:
                    driver.set_page_load_timeout(15)
                except Exception:
                    pass
                driver_ready = True

            try:
                final_url = resolve_link(url)
                if final_url:
                    remember(item, final_url)
                else:
                    print(f" Не удалось пробиться через: {url[:50]}...")
                    failed_items.append(item)

            except (KeyboardInterrupt, SystemExit):
                print("\n  Остановлено пользователем (Ctrl+C). Закрываем браузер...")
                raise

            except Exception as e:
                err_name = type(e).__name__
                if err_name in ("ScriptRunnerStopException", "StopException"):
                    print(" Пользователь принудительно остановил выполнение в Streamlit! Выходим...")
                    raise e

                err_msg = str(e)
                if any(marker in err_msg for marker in ["localhost", "10061", "Max retries exceeded"]):
                    print(" Связь с браузером потеряна (Streamlit был остановлен). Прерываем цикл.")
                    break

                print(f"[x] Ошибка на ссылке: {e}")
                failed_items.append(item)

        # Вторая попытка для ссылок, которые не раскрылись: часть сбоев — временные
        # (редирект не успел, окно согласия, кратковременный таймаут)
        if failed_items:
            retry_items = failed_items[:8]
            print(f" Повторная попытка для {len(retry_items)} ссылок...")
            time.sleep(1.5)
            for item in retry_items:
                if max_results and len(decoded_list) >= max_results:
                    break
                try:
                    final_url = resolve_link(item["url"])
                    if final_url:
                        remember(item, final_url)
                        failed_items.remove(item)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception:
                    continue

            if failed_items:
                print(f" Не раскрыто после повтора: {len(failed_items)}")
    finally:
        if new_cache_rows and use_cache:
            url_cache.put_many(new_cache_rows)
            print(f" В кэш сохранено новых ссылок: {len(new_cache_rows)}")

        if own_driver and close_driver:
            try:
                driver.quit()
                print(" Процесс браузера успешно очищен и закрыт.")
            except Exception:
                pass

    return decoded_list


def search_news_by_keyword(keyword, start_date=None, end_date=None, max_results=None):
    """
    Выполняет синтаксический разбор новостного RSS-потока Google News с использованием
    расширенных поисковых операторов (before/after) для фильтрации временного диапазона.
    """
    query = keyword

    if start_date and end_date:
        print(f" Строгий поиск в Google RSS для фразы: '{keyword}' в диапазоне с {start_date} по {end_date}")
        start_str = start_date.strftime("%Y-%m-%d")
        end_str = end_date.strftime("%Y-%m-%d")
        query = f"{keyword} after:{start_str} before:{end_str}"
    else:
        print(f" Запрос к Google RSS для фразы: '{keyword}' за всё время (глубокий поиск)")

    encoded_query = quote(query)
    rss_url = f"https://news.google.com/rss/search?q={encoded_query}&hl=ru&gl=BY&ceid=BY:ru"

    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        response = requests.get(rss_url, headers=headers, timeout=15)
        if response.status_code != 200:
            return []

        root = ET.fromstring(response.content)

        google_news_items = []
        for item in root.findall(".//item"):
            link_elem = item.find("link")
            pub_date_elem = item.find("pubDate")
            if link_elem is None or not link_elem.text:
                continue

            parsed_date = parse_rss_date(pub_date_elem.text if pub_date_elem is not None else None)
            google_news_items.append({
                "url": link_elem.text,
                "rss_date": parsed_date,
                "source_domain": _source_domain_from_rss(item),
            })

        print(f" Найдено {len(google_news_items)} сырых ссылок в RSS.")
        return decode_urls_with_selenium(google_news_items, max_results=max_results)
    except Exception as e:
        print(f"[x] Ошибка RSS: {e}")
        return []


def search_news_in_yandex(keyword, start_date=None, end_date=None, max_results=None):
    """
    Экспериментальный парсинг Яндекс.Поиска с поддержкой временных диапазонов
    и защитой от блокировок. Если дата в метаданных страницы не найдена,
    rss_date остаётся None (без подстановки текущей даты).
    """
    query = keyword
    if start_date and end_date:
        start_str = start_date.strftime("%d.%m.%Y")
        end_str = end_date.strftime("%d.%m.%Y")
        print(f"  Запрос к Яндекс Поиску для фразы: '{keyword}' в диапазоне с {start_str} по {end_str}")
        query = f"{keyword} date:{start_str}..{end_str}"
    else:
        print(f"  Запрос к Яндекс Поиску для фразы: '{keyword}' за всё время")

    encoded_query = quote(query)
    web_url = f"https://yandex.by/search/?text={encoded_query}&lr=157&ft=rev"

    print("  Запуск браузера для поиска в Яндексе...")

    is_linux = shutil.which("chromium") or shutil.which("chromium-browser")

    chrome_options = Options()
    if is_linux:
        chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    chrome_options.add_argument("--disable-gpu")
    chrome_options.add_argument("--disable-blink-features=AutomationControlled")
    chrome_options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )

    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(current_dir)
    bot_profile_path = os.path.join(project_root, "data", "bot_chrome_profile")
    chrome_options.add_argument(f"--user-data-dir={bot_profile_path}")
    chrome_options.add_argument("--profile-directory=YandexBotProfile")

    try:
        driver = _build_chrome_driver(chrome_options)
    except Exception as e:
        print(f" [!] Ошибка профиля, запускаем чистый Chrome: {e}")
        fallback_options = Options()
        if is_linux:
            fallback_options.add_argument("--headless=new")
        fallback_options.add_argument("--no-sandbox")
        fallback_options.add_argument("--disable-dev-shm-usage")
        fallback_options.add_argument("--disable-blink-features=AutomationControlled")
        driver = _build_chrome_driver(fallback_options)

    yandex_news_items = []

    try:
        # Яндекс с тяжёлой выдачей: лимит загрузки, чтобы не ждать по 300 секунд
        try:
            driver.set_page_load_timeout(25)
        except Exception:
            pass

        driver.get(web_url)
        time.sleep(3)
        page_source = driver.page_source.lower()
        if "captcha" in page_source or "робот" in page_source or "checkbox" in page_source:
            if is_linux:
                print(" [x] Яндекс вывел капчу в headless-режиме на сервере. Пропускаем.")
                return []

            print("\n  [ВНИМАНИЕ] Яндекс вывел капчу!")
            print("  У тебя есть 20 секунд, чтобы КЛИКНУТЬ по чекбоксу 'Я не робот' в открывшемся окне браузера...")

            for _ in range(20):
                time.sleep(1)
                if "captcha" not in driver.page_source.lower() and "робот" not in driver.page_source.lower():
                    print("  Капча успешно пройдена! Продолжаем сбор данных.")
                    break
            else:
                print(" [x] Время истекло. Капча не была разгадана. Пропускаем сессию.")
                return []

        elements = driver.find_elements(By.CSS_SELECTOR, "a.OrganicTitle-Link, a.Link")
        seen_urls = set()

        trash_domains_or_ext = [
            "yandex.", "ya.ru", "pasport", "viber", "telegram",
            "vk.com", "zen.yandex", "google.", "bing.", ".pdf"
        ]

        for elem in elements:
            try:
                url = elem.get_attribute("href")
                if not url:
                    continue

                url_lower = url.lower()
                if any(trash in url_lower for trash in trash_domains_or_ext):
                    continue

                if url not in seen_urls and url.startswith("http"):
                    seen_urls.add(url)
                    yandex_news_items.append({
                        "url": url,
                        "rss_date": None
                    })
            except Exception:
                continue

        print(f" Успешно извлечено {len(yandex_news_items)} уникальных новостных ссылок из Яндекса.")

        if max_results:
            yandex_news_items = yandex_news_items[:max_results]

        return yandex_news_items

    except Exception as e:
        print(f" [x] Ошибка при работе с Яндексом: {e}")
        return []
    finally:
        try:
            driver.quit()
            print(" Браузер Яндекса успешно закрыт.")
        except Exception:
            pass


def _source_domain_from_rss(item):
    """
    Домен издателя из RSS-элемента (<source url="https://vgr.by">Гродненская правда</source>).
    Позволяет знать площадку ещё до дешифровки ссылки в браузере.
    """
    try:
        source_elem = item.find("source")
        if source_elem is not None and source_elem.attrib.get("url"):
            host = urlparse(source_elem.attrib["url"]).netloc.lower()
            return host[4:] if host.startswith("www.") else (host or None)
    except Exception:
        pass
    return None


def _fetch_google_rss(query):
    """
    Один запрос к Google News RSS: возвращает сырые (ещё зашифрованные) ссылки
    с датами из ленты. Используется как «кирпич» для поиска по частям диапазона.
    """
    encoded_query = quote(query)
    rss_url = f"https://news.google.com/rss/search?q={encoded_query}&hl=ru&gl=BY&ceid=BY:ru"

    try:
        response = requests.get(rss_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        if response.status_code != 200:
            return []

        try:
            root = ET.fromstring(response.content)
        except ET.ParseError:
            return []

        items = []
        for item in root.findall(".//item"):
            link_elem = item.find("link")
            pub_date_elem = item.find("pubDate")
            if link_elem is None or not link_elem.text:
                continue
            items.append({
                "url": link_elem.text,
                "rss_date": parse_rss_date(pub_date_elem.text if pub_date_elem is not None else None),
                "source_domain": _source_domain_from_rss(item),
            })
        return items
    except Exception as e:
        print(f"[x] Ошибка RSS: {e}")
        return []


def _round_robin_by_domain(items):
    """
    Перемешивает ссылки так, чтобы площадки чередовались: сначала по одной ссылке
    с каждого домена, потом вторые и т.д. Так один агрегатор не занимает всю
    первую десятку декодированных ссылок, и выборка получается разнообразнее.
    """
    buckets = {}
    order = []
    for item in items:
        domain = item.get('source_domain') or urlparse(item.get('url', '')).netloc or 'unknown'
        if domain not in buckets:
            buckets[domain] = []
            order.append(domain)
        buckets[domain].append(item)

    result = []
    while True:
        added = False
        for domain in order:
            bucket = buckets[domain]
            if bucket:
                result.append(bucket.pop(0))
                added = True
        if not added:
            break
    return result


def search_news_period(keyword, start_dt=None, end_dt=None, max_results=None,
                       chunk_cap=RSS_CHUNK_CAP, prefer_newest=True):
    """Совместимая обёртка: возвращает только список ссылок."""
    return search_news_period_report(
        keyword, start_dt=start_dt, end_dt=end_dt, max_results=max_results,
        chunk_cap=chunk_cap, prefer_newest=prefer_newest,
    )[0]


def search_news_period_report(keyword, start_dt=None, end_dt=None, max_results=None,
                              chunk_cap=RSS_CHUNK_CAP, max_queries=MAX_RSS_QUERIES,
                              time_budget_sec=90, prefer_newest=True, decode=True):
    """
    Поиск новостей за произвольный период с обходом лимита выдачи RSS.

    Логика (адаптивное дробление):
      1. Сначала весь диапазон опрашивается ОДНИМ запросом.
      2. Если вернулось меньше chunk_cap (95 из 100) — считаем, что диапазон покрыт,
         и дробить не нужно. Для узких тем это буквально один запрос, даже за год.
      3. Если выдача упёрлась в потолок — делим интервал пополам и повторяем,
         пока не дойдём до одного дня (дробить сутки уже нечем).
      4. Бюджет: не больше max_queries запросов и time_budget_sec секунд.
         Если бюджет кончился — возвращаем то, что успели, и честно сообщаем покрытие.

    Возвращает (ссылки, статистика): статистика содержит число запросов, покрытые дни,
    долю покрытия и признак того, что выборка неполная.
    """
    started_at = datetime.now()

    if start_dt is None:
        start_dt = started_at - timedelta(days=7)
    if end_dt is None:
        end_dt = started_at

    span = end_dt - start_dt
    total_days = max(1.0, span.total_seconds() / 86400.0)
    day = timedelta(days=1)

    queries = 0
    covered_days = 0.0
    saturated_chunks = 0
    raw_items = []
    budget_exhausted = False

    def budget_left():
        if queries >= max_queries:
            return False
        if (datetime.now() - started_at).total_seconds() >= time_budget_sec:
            return False
        return True

    # Очень короткие периоды: относительный оператор when: точнее диапазона дат
    if span <= timedelta(hours=2):
        print(f" Поиск за последний час по фразе '{keyword}'")
        raw_items = _fetch_google_rss(f"{keyword} when:1h")
        queries = 1
        covered_days = total_days
    elif span <= timedelta(days=1, hours=2):
        print(f" Поиск за последние 24 часа по фразе '{keyword}'")
        raw_items = _fetch_google_rss(f"{keyword} when:1d")
        queries = 1
        covered_days = total_days
    else:
        def collect(chunk_start, chunk_end, depth=0):
            """Рекурсивно обходит подинтервал, дробя его только при переполнении выдачи."""
            nonlocal queries, covered_days, saturated_chunks, budget_exhausted, raw_items

            if not budget_left():
                budget_exhausted = True
                return

            queries += 1
            query = (f"{keyword} after:{chunk_start.strftime('%Y-%m-%d')} "
                     f"before:{chunk_end.strftime('%Y-%m-%d')}")
            got = _fetch_google_rss(query)
            chunk_days = max(0.0, (chunk_end - chunk_start).total_seconds() / 86400.0)

            can_split = (chunk_end - chunk_start) > day and depth < 7
            if len(got) >= chunk_cap:
                saturated_chunks += 1
                if can_split and budget_left():
                    middle = chunk_start + (chunk_end - chunk_start) / 2
                    # Приоритет бюджета: свежая половина первой (или старая — если ищем
                    # именно ранние публикации, как в режиме расследования)
                    if prefer_newest:
                        collect(middle, chunk_end, depth + 1)
                        collect(chunk_start, middle, depth + 1)
                    else:
                        collect(chunk_start, middle, depth + 1)
                        collect(middle, chunk_end, depth + 1)
                    return
                # Дробить некуда — интервал покрыт лишь частично
                covered_days += chunk_days / 2.0
                raw_items.extend(got)
                return

            covered_days += chunk_days
            raw_items.extend(got)

        # Порядок обхода: свежие интервалы первыми (их важнее успеть при бюджете)
        collect(start_dt, end_dt)

    # Дедупликация по адресу
    unique = {}
    for item in raw_items:
        unique.setdefault(item["url"], item)

    ordered = sorted(
        unique.values(),
        key=lambda x: x["rss_date"] or datetime.min,
        reverse=prefer_newest
    )
    ordered = _round_robin_by_domain(ordered)

    coverage = min(1.0, covered_days / total_days) if total_days else 0.0
    stats = {
        'queries': queries,
        'links_raw': len(raw_items),
        'links_unique': len(ordered),
        'total_days': round(total_days, 1),
        'covered_days': round(covered_days, 1),
        'coverage': round(coverage, 3),
        'saturated_chunks': saturated_chunks,
        'truncated': bool(budget_exhausted or coverage < 0.999),
        'elapsed_sec': round((datetime.now() - started_at).total_seconds(), 1),
    }

    print(f" RSS: запросов {queries}, интервалов «под потолок» {saturated_chunks}, "
          f"покрытие {covered_days:.1f}/{total_days:.1f} дн. ({coverage * 100:.0f}%), "
          f"уникальных ссылок {len(ordered)}.")
    if stats['truncated']:
        print(" Внимание: выборка неполная — диапазон не покрыт целиком.")

    if not decode:
        return ordered, stats

    links = decode_urls_with_selenium(ordered, max_results=max_results)
    return links, stats