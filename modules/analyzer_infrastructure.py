import logging
import os
import socket
import ssl
import time
from datetime import datetime, timezone
from functools import lru_cache

import tldextract

try:
    import whois
except ImportError:
    whois = None

# python-whois на сетевых ошибках пишет в лог «Error trying to connect to socket».
# Это ожидаемая ситуация (сервер зоны не ответил), а не сбой программы — не пугаем
# пользователя стектрейсами в консоли.
logging.getLogger("whois.whois").setLevel(logging.CRITICAL)

# Разбор домена без обращения к сети: берём встроенный снимок Public Suffix List.
# Иначе tldextract на первом вызове пытается скачать список, блокирует файл-кэш
# и на медленном/закрытом канале «подвешивает» интерфейс на десятки секунд.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TLD_CACHE_DIR = os.path.join(_PROJECT_ROOT, "data", ".tldextract_cache")
os.makedirs(_TLD_CACHE_DIR, exist_ok=True)

_tld_extractor = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=_TLD_CACHE_DIR)


def _registered_domain(domain_name):
    """Возвращает домен второго уровня (belta.by) без сетевых запросов."""
    try:
        ext = _tld_extractor(domain_name)
        return ext.registered_domain or domain_name
    except Exception:
        return domain_name


@lru_cache(maxsize=512)
def get_domain_whois(domain_name):
    """
    Получает информацию о регистрации домена (Whois): дата создания, регистратор.

    Особенности python-whois, которые здесь учтены:
    * при сетевой ошибке библиотека пишет в лог «Error trying to connect to socket» —
      это не падение приложения, поэтому логируем тихо и возвращаем понятную ошибку;
    * на проблемных зонах (в том числе .by) сервер может не ответить с первого раза,
      поэтому делаем одну повторную попытку.
    """
    if not whois:
        return {"error": "Библиотека python-whois не установлена"}

    registered_domain = _registered_domain(domain_name)

    last_error = None
    for attempt in range(2):
        try:
            # quiet=True глушит вывод библиотеки, timeout ограничивает ожидание
            w = whois.whois(registered_domain, timeout=10, quiet=True)
        except TypeError:
            # Старые версии python-whois не принимают эти аргументы
            try:
                w = whois.whois(registered_domain)
            except Exception as error:
                last_error = error
                break
        except Exception as error:
            last_error = error
            w = None

        if w:
            creation_date = w.get('creation_date')
            if isinstance(creation_date, list):
                creation_date = creation_date[0]

            age_days = None
            if creation_date and isinstance(creation_date, datetime):
                if creation_date.tzinfo is not None:
                    creation_date = creation_date.astimezone(timezone.utc).replace(tzinfo=None)
                age_days = (datetime.now() - creation_date).days

            if creation_date or w.get('registrar'):
                return {
                    "registered_domain": registered_domain,
                    "creation_date": creation_date.strftime('%d.%m.%Y') if creation_date else "Неизвестно",
                    "age_days": age_days,
                    "registrar": w.get('registrar') or "Неизвестно",
                    "org": w.get('org') or "Неизвестно",
                    "is_suspicious_age": (age_days is not None and age_days < 30),
                    "error": None,
                }

        # Пустой ответ — обычно сервер не ответил; пробуем ещё раз
        time.sleep(1)

    return {
        "registered_domain": registered_domain,
        "creation_date": "Не удалось получить",
        "age_days": None,
        "registrar": "WHOIS не ответил",
        "error": str(last_error) if last_error else "WHOIS не вернул данные о домене",
        "is_suspicious_age": False,
    }


@lru_cache(maxsize=512)
def get_ssl_and_ip_info(domain_name):
    """
    Проверяет IP-адрес сервера и наличие/валидность SSL-сертификата (HTTPS).

    Результат различает три разных случая, которые раньше выглядели одинаково:
    * сертификат есть и валиден — has_ssl = True;
    * сертификат невалиден/просрочен — has_ssl = False + error (это признак недоверия);
    * узел недоступен/не резолвится — has_ssl = False + error «нет связи» (это НЕ признак
      отсутствия HTTPS, поэтому в интерфейсе показывается отдельно).
    """
    ext_ok = _registered_domain(domain_name)
    hostname = ext_ok or domain_name

    info = {
        "ip_address": "Не определен",
        "has_ssl": False,
        "ssl_issuer": "Не проверялся",
        "ssl_expires": "Неизвестно",
        "reachable": False,
        "error": None,
    }

    # 1. Определение IP-адреса — заодно проверка, что домен вообще резолвится
    try:
        info["ip_address"] = socket.gethostbyname(hostname)
        info["reachable"] = True
    except socket.gaierror:
        info["error"] = "домен не резолвится (DNS)"
        return info
    except Exception as error:
        info["error"] = f"ошибка DNS: {error}"
        return info

    # 2. Проверка SSL-сертификата
    try:
        context = ssl.create_default_context()
        with socket.create_connection((hostname, 443), timeout=5) as sock:
            with context.wrap_socket(sock, server_hostname=hostname) as ssock:
                cert = ssock.getpeercert()
                info["has_ssl"] = True

                issuer = dict(x[0] for x in cert.get('issuer', []))
                info["ssl_issuer"] = issuer.get('organizationName', issuer.get('commonName', 'Действителен'))

                not_after = cert.get('notAfter')
                if not_after:
                    expire_dt = datetime.strptime(not_after, '%b %d %H:%M:%S %Y %Z')
                    info["ssl_expires"] = expire_dt.strftime('%d.%m.%Y')
    except ssl.SSLCertVerificationError as error:
        info["error"] = f"сертификат не прошёл проверку: {error.verify_message or 'ошибка проверки'}"
    except ssl.SSLError as error:
        info["error"] = f"ошибка TLS: {error.reason or error}"
    except (socket.timeout, TimeoutError):
        info["error"] = "таймаут подключения к 443 порту"
    except ConnectionRefusedError:
        info["error"] = "порт 443 закрыт"
    except socket.gaierror:
        info["error"] = "домен не резолвится (DNS)"
    except Exception as error:
        info["error"] = f"{type(error).__name__}: {error}"

    return info


@lru_cache(maxsize=512)
def analyze_infrastructure(domain_name):
    """
    Комплексная функция OSINT-аудита сетевой инфраструктуры источника.
    """
    whois_info = get_domain_whois(domain_name)
    ssl_info = get_ssl_and_ip_info(domain_name)

    return {
        "domain": domain_name,
        "whois": whois_info,
        "ssl": ssl_info
    }