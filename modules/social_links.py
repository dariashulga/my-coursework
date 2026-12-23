# modules/social_links.py

"""Соцсети и мессенджеры как ссылки-источники без разбора текста.

Почему отдельно: у Instagram, TikTok, Facebook и подобных нет ни RSS, ни сайтмапа,
веб-версия поста чаще всего закрыта логином, а дата публикации отдаётся только
относительной («13 часов назад») в выдаче Google. Поэтому такие ссылки:
  * не участвуют в сравнении текстов и в выборе первоисточника;
  * показываются отдельным списком с пометкой «дата не определена»;
  * сохраняются в деле, чтобы аналитик видел, где ещё встречался сюжет.
"""

from urllib.parse import urlparse

# домен → человекочитаемое название сети
SOCIAL_HOSTS = {
    'instagram.com': 'Instagram',
    'instagr.am': 'Instagram',
    'tiktok.com': 'TikTok',
    'facebook.com': 'Facebook',
    'fb.com': 'Facebook',
    'x.com': 'X (Twitter)',
    'twitter.com': 'X (Twitter)',
    'vk.com': 'ВКонтакте',
    'vk.ru': 'ВКонтакте',
    'vk.me': 'ВКонтакте',
    'vkvideo.ru': 'VK Видео',
    'ok.ru': 'Одноклассники',
    'youtube.com': 'YouTube',
    'youtu.be': 'YouTube',
    'rutube.ru': 'RuTube',
    'dzen.ru': 'Дзен',
    'zen.yandex.ru': 'Дзен',
    't.me': 'Telegram',
    'telegram.me': 'Telegram',
}


def normalize_host(url):
    """Домен без www и в нижнем регистре."""
    try:
        host = urlparse(url or '').netloc.lower()
    except Exception:
        return ''
    return host[4:] if host.startswith('www.') else host


def social_network(url):
    """Возвращает название соцсети или None, если это обычный сайт."""
    host = normalize_host(url)
    if not host:
        return None
    for domain, name in SOCIAL_HOSTS.items():
        if host == domain or host.endswith('.' + domain):
            return name
    return None


def is_social(url):
    return social_network(url) is not None


def split_social(items):
    """
    Делит список ссылок на обычные сайты и соцсети.

    items — список словарей с ключом 'url' (формат поиска или расследования).
    Возвращает (web_items, social_items), где social_items дополнены полями
    domain и network.
    """
    web, social = [], []
    for item in items or []:
        url = item.get('url')
        network = social_network(url)
        if network is None:
            web.append(item)
            continue

        social_item = dict(item)
        social_item['network'] = network
        social_item['domain'] = normalize_host(url)
        social.append(social_item)

    return web, social
