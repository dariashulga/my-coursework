"""OSINT-интерфейс верификации первоисточников.

Тёмная тема: графит/чёрный + фиолетовый акцент.
Логика конвейера: сбор → скоринг доменов → уникальность → каскад выбора → граф → БД/экспорт.
"""

import html
import json
import logging
import os
import re
import sys
import warnings
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

# Настройка системных путей для импорта внутренних модулей проекта
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from modules.collector import collect_articles_from_urls
from modules.database import save_analysis_result
from modules.analyzer_site import analyze_and_rate_domains
from modules.analyzer_text import analyze_texts
from modules.aggregator import find_original_source
from modules.news_search import (search_news_by_keyword, search_news_in_yandex,
                                 search_news_period_report)
from modules.analyzer_infrastructure import analyze_infrastructure, get_ssl_and_ip_info
from modules.graph_builder import build_propagation_graph
from modules.ai_analyzer import extract_named_entities, generate_ai_summary
from modules.investigator import investigate
from modules.social_links import split_social
from modules.social_search import search_social_by_phrase
from modules.time_utils import to_minsk_naive

warnings.filterwarnings("ignore", category=UserWarning)
logging.getLogger("transformers").setLevel(logging.ERROR)


def esc(value):
    """Экранирует текст для вставки в HTML-блоки."""
    return html.escape(str(value if value is not None else ""))


st.set_page_config(
    page_title="OSINT · Поиск первоисточника",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------- ОФОРМЛЕНИЕ

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@300;400;500;600;700&display=swap');

:root{
  --bg:#08080B; --surface:#0E0E13; --surface-2:#12121A; --line:#1E1E28;
  --text:#EDEDF2; --muted:#8A8A9E; --violet:#7C5CFF; --violet-soft:#A78BFA; --violet-dim:#4C3A8F;
}

html, body, .stApp { background:var(--bg) !important; color:var(--text); }
.stApp * { font-family:'Inter','Segoe UI',system-ui,-apple-system,sans-serif; }

/* убираем «браузерный» хром Streamlit */
header[data-testid="stHeader"], #MainMenu, footer, [data-testid="stToolbar"],
[data-testid="stDecoration"], [data-testid="stStatusWidget"] { display:none !important; }
[data-testid="collapsedControl"]{ display:flex !important; color:var(--muted) !important; }

.block-container{ max-width:1180px; padding:2.2rem 2rem 4rem; }

/* ---------- боковая панель ---------- */
section[data-testid="stSidebar"]{
  background:linear-gradient(180deg,#0A0A0F 0%,#0C0C13 100%) !important;
  border-right:1px solid var(--line);
}
section[data-testid="stSidebar"] .block-container{ padding-top:1.6rem; }
section[data-testid="stSidebar"] *{ color:var(--text); }
section[data-testid="stSidebar"] label p{ color:var(--muted) !important; font-size:12px; letter-spacing:.06em; text-transform:uppercase; }
section[data-testid="stSidebar"] hr{ border-color:var(--line); }

/* ---------- типографика ---------- */
h1,h2,h3,h4{ color:var(--text) !important; letter-spacing:-0.02em; font-weight:600; }
h1{ font-size:44px; line-height:1.05; margin:.2rem 0 1rem; }
h2{ font-size:22px; margin:1.6rem 0 .8rem; }
h3{ font-size:16px; }
p, li, span, div{ color:var(--text); }
a{ color:var(--violet-soft) !important; text-decoration:none; }
a:hover{ color:#C4B5FD !important; }
hr{ border:none; border-top:1px solid var(--line); margin:1.6rem 0; }

/* ---------- поля ввода ---------- */
div[data-baseweb="input"], div[data-baseweb="base-input"], textarea,
div[data-baseweb="select"] > div{
  background:var(--surface) !important; border:1px solid var(--line) !important;
  border-radius:10px !important; color:var(--text) !important;
}
div[data-baseweb="input"]:focus-within, textarea:focus,
div[data-baseweb="select"] > div:focus-within{ border-color:var(--violet-dim) !important; }
input, textarea{ background:transparent !important; color:var(--text) !important; }
[data-testid="stFileUploaderDropzone"], [data-testid="stFileUploadDropzone"]{
  background:var(--surface) !important; border:1px dashed var(--line) !important; border-radius:12px;
  padding:14px !important;
}
[data-testid="stFileUploaderDropzone"] span, [data-testid="stFileUploadDropzone"] span,
[data-testid="stFileUploaderDropzone"] small, [data-testid="stFileUploadDropzone"] small{
  color:var(--muted) !important; font-size:12px !important;
}
[data-testid="stFileUploaderDropzone"] button, [data-testid="stFileUploadDropzone"] button,
[data-testid="stFileUploader"] button{
  background:var(--surface-2) !important; color:var(--text) !important;
  border:1px solid var(--line) !important; border-radius:8px !important;
  font-size:12px !important; padding:6px 12px !important;
}
[data-testid="stFileUploader"] svg{ fill:var(--muted) !important; }
[data-testid="stFileUploader"] [data-testid="stBaseButton-secondary"],
[data-testid="stFileUploadDropzone"] [data-testid="stBaseButton-secondary"],
[data-testid="stFileUploaderDropzone"] [data-testid="stBaseButton-secondary"]{
  background:var(--surface-2) !important; color:var(--text) !important;
  border:1px solid var(--line) !important; border-radius:8px !important;
}
button[data-testid="stSidebarCollapseButton"]{ color:var(--muted) !important; }

/* ---------- кнопки ---------- */
.stButton > button, .stDownloadButton > button{
  width:100%; background:var(--violet) !important; color:#0B0B10 !important;
  border:1px solid var(--violet) !important; border-radius:10px !important;
  font-weight:600 !important; letter-spacing:.01em; padding:.55rem 1rem !important;
  transition:all .18s ease;
}
.stButton > button:hover, .stDownloadButton > button:hover{
  background:var(--violet-soft) !important; border-color:var(--violet-soft) !important;
  box-shadow:0 0 0 4px rgba(124,92,255,.14);
}
.stDownloadButton > button{ background:transparent !important; color:var(--violet-soft) !important; }

/* ---------- радиокнопки-«пилюли» ---------- */
[role="radiogroup"]{ gap:6px; }
[role="radiogroup"] label{
  background:var(--surface); border:1px solid var(--line); border-radius:999px;
  padding:6px 12px; margin:0; transition:all .15s ease;
}
[role="radiogroup"] label:hover{ border-color:var(--violet-dim); }
[role="radiogroup"] label p{ font-size:12.5px !important; text-transform:none !important; letter-spacing:0 !important; color:var(--text) !important; }
[role="radiogroup"] label:has(input:checked){
  background:rgba(124,92,255,.14); border-color:var(--violet);
}

/* ---------- вкладки ---------- */
.stTabs [data-baseweb="tab-list"]{
  gap:4px; border-bottom:1px solid var(--line); padding-bottom:0; background:transparent;
}
.stTabs [data-baseweb="tab"]{
  background:transparent; border:none; border-radius:8px 8px 0 0;
  padding:10px 18px; color:var(--muted); font-size:13.5px; font-weight:500;
}
.stTabs [data-baseweb="tab"]:hover{ color:var(--text); background:var(--surface); }
.stTabs [aria-selected="true"]{
  color:var(--text) !important; background:var(--surface) !important;
  box-shadow:inset 0 -2px 0 var(--violet);
}
.stTabs [data-baseweb="tab-highlight"], .stTabs [data-baseweb="tab-border"]{ display:none; }

/* ---------- метрики, таблицы, раскрывашки ---------- */
[data-testid="stMetric"]{
  background:var(--surface); border:1px solid var(--line); border-radius:14px; padding:16px 18px;
}
[data-testid="stMetricLabel"] p{ color:var(--muted) !important; font-size:11px !important;
  letter-spacing:.12em; text-transform:uppercase; }
[data-testid="stMetricValue"]{ color:var(--text) !important; font-size:26px !important; font-weight:600; }

[data-testid="stDataFrame"]{ border:1px solid var(--line); border-radius:12px; overflow:hidden; }
[data-testid="stExpander"]{
  background:var(--surface) !important; border:1px solid var(--line) !important; border-radius:12px !important;
}
[data-testid="stExpander"] summary{ color:var(--text) !important; font-size:13.5px; }
[data-testid="stExpander"] summary:hover{ color:var(--violet-soft) !important; }

/* ---------- уведомления ---------- */
[data-testid="stAlert"]{
  background:var(--surface) !important; border:1px solid var(--line) !important;
  border-left:2px solid var(--violet) !important; border-radius:10px !important; color:var(--text) !important;
}

/* ---------- собственные блоки ---------- */
.brand{ font-size:13px; letter-spacing:.28em; text-transform:uppercase; color:var(--text); font-weight:600; }
.brand-dot{ color:var(--violet); margin:0 .35em; }
.brand-sub{ display:block; margin-top:6px; font-size:11px; letter-spacing:.16em;
  text-transform:uppercase; color:var(--muted); }

.hero{ padding:1.2rem 0 2rem; border-bottom:1px solid var(--line); margin-bottom:1.8rem; }
.hero h1{ margin:.9rem 0 .9rem; }
.hero p{ max-width:640px; color:var(--muted); font-size:14.5px; line-height:1.65; }
.hero.compact{ padding:.4rem 0 1.2rem; margin-bottom:1.2rem; }
.hero.compact h1{ font-size:30px; margin:.7rem 0 .2rem; }

.sec{ display:flex; align-items:baseline; gap:10px; margin:2.2rem 0 .9rem;
  font-size:11px; letter-spacing:.18em; text-transform:uppercase; color:var(--muted); }
.sec-num{ color:var(--violet); font-weight:600; }

.grid{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; }
.card{ background:var(--surface); border:1px solid var(--line); border-radius:14px; padding:18px 20px; }
.card .k{ font-size:10.5px; letter-spacing:.16em; text-transform:uppercase; color:var(--muted); }
.card .v{ font-size:15px; margin-top:8px; color:var(--text); line-height:1.45; word-break:break-word; }
.card .v.big{ font-size:22px; font-weight:600; }
.card .v.mono{ font-family:'JetBrains Mono','Consolas',monospace; font-size:13px; }

.verdict{ position:relative; background:linear-gradient(135deg,#121019 0%,#0C0C12 60%);
  border:1px solid #2A2340; border-radius:18px; padding:26px 28px; overflow:hidden; }
.verdict::after{ content:''; position:absolute; right:-60px; top:-60px; width:220px; height:220px;
  background:radial-gradient(circle,rgba(124,92,255,.28),transparent 65%); pointer-events:none; }
.verdict .badge{ display:inline-block; font-size:10px; letter-spacing:.2em; text-transform:uppercase;
  color:#0B0B10; background:var(--violet-soft); border-radius:4px; padding:4px 8px; font-weight:700; }
.verdict h2{ font-size:24px; line-height:1.3; margin:14px 0 6px; max-width:760px; }
.verdict .dom{ color:var(--violet-soft); font-size:13px; font-family:'JetBrains Mono','Consolas',monospace; }
.chips{ display:flex; flex-wrap:wrap; gap:8px; margin-top:18px; }
.chip{ background:rgba(255,255,255,.03); border:1px solid var(--line); border-radius:999px;
  padding:6px 12px; font-size:12px; color:var(--muted); }
.chip b{ color:var(--text); font-weight:600; }

.steps{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin-top:8px; }
.step{ background:var(--surface); border:1px solid var(--line); border-radius:14px; padding:18px; }
.step .n{ font-size:11px; color:var(--violet); letter-spacing:.16em; }
.step .t{ margin-top:10px; font-size:14px; font-weight:600; }
.step .d{ margin-top:8px; font-size:12.5px; color:var(--muted); line-height:1.55; }

.block{ background:var(--surface); border:1px solid var(--line); border-radius:14px;
  padding:18px 20px; margin-top:12px; font-size:13.5px; line-height:1.6; color:var(--text);
  white-space:pre-line; }
.block .label{ display:block; font-size:10.5px; letter-spacing:.16em; text-transform:uppercase;
  color:var(--muted); margin-bottom:10px; }

.foot{ margin-top:3rem; padding-top:1.4rem; border-top:1px solid var(--line);
  display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px;
  font-size:11px; letter-spacing:.1em; text-transform:uppercase; color:var(--muted); }

/* ---------- iframe (граф) без белой рамки ---------- */
iframe, [data-testid="stIFrame"]{ border:none !important; background:var(--bg) !important; }

/* ---------- скроллбар ---------- */
::-webkit-scrollbar{ width:10px; height:10px; }
::-webkit-scrollbar-track{ background:var(--bg); }
::-webkit-scrollbar-thumb{ background:#242433; border-radius:6px; }
::-webkit-scrollbar-thumb:hover{ background:var(--violet-dim); }
</style>
"""

st.markdown(CSS, unsafe_allow_html=True)


def section_label(number, text):
    st.markdown(f'<div class="sec"><span class="sec-num">{esc(number)}</span>{esc(text)}</div>',
                unsafe_allow_html=True)


def card(key, value, big=False, mono=False):
    cls = "v big" if big else ("v mono" if mono else "v")
    return (f'<div class="card"><div class="k">{esc(key)}</div>'
            f'<div class="{cls}">{esc(value)}</div></div>')


def calculate_relevance_rate(article_text, keyword, article_title=""):
    """Доля значимых слов фразы, найденных в заголовке и тексте (0…1)."""
    if not keyword:
        return 0.0

    combined_text = f"{article_title} {article_text}".lower()
    raw_words = re.findall(r'[а-яа-ёa-z0-9\-]+', keyword.lower())
    significant_words = [w for w in raw_words if len(w) > 2] or raw_words
    if not significant_words:
        return 0.0

    def get_word_base(word):
        if len(word) <= 3:
            return word
        return re.sub(r'(ами|ями|ов|ев|ей|ия|ие|ий|ый|ому|ему|ах|ях|ом|ем|а|я|о|е|и|ы|у|ь)$', '', word)

    word_bases = [get_word_base(w) for w in significant_words]
    matched = sum(1 for base in word_bases if base in combined_text)
    return matched / len(significant_words)


# ---------------------------------------------------------------- ПЕРИОДЫ

PERIOD_PRESETS = {
    "За час": timedelta(hours=1),
    "За 24 часа": timedelta(days=1),
    "За 3 дня": timedelta(days=3),
    "За неделю": timedelta(days=7),
    "За месяц": timedelta(days=30),
    "За год": timedelta(days=365),
    "За всё время": None,
    "Свой период": "custom",
}

# ---------------------------------------------------------------- ШАПКА

if st.session_state.get('articles') or st.session_state.get('run_analysis'):
    # На странице результатов шапка компактная: место нужно карточке вердикта
    st.markdown("""
    <div class="hero compact">
      <div class="brand">ORIGIN<span class="brand-dot">·</span>SCOPE</div>
      <h1>Результат анализа</h1>
    </div>
    """, unsafe_allow_html=True)
else:
    st.markdown("""
    <div class="hero">
      <div class="brand">ORIGIN<span class="brand-dot">·</span>SCOPE</div>
      <div class="brand-sub">OSINT-система верификации первоисточников</div>
      <h1>Найти первоисточник<br>новости</h1>
      <p>Сервис собирает публикации об одном событии из Google News и Яндекс.Поиска, оценивает
      надёжность площадки и семантическую уникальность текста, после чего по формальным признакам
      определяет наиболее вероятный первоисточник и строит карту распространения материала.</p>
    </div>
    """, unsafe_allow_html=True)

# ---------------------------------------------------------------- БОКОВАЯ ПАНЕЛЬ

with st.sidebar:
    st.markdown('<div class="brand">Параметры</div><div class="brand-sub">запрос и настройки</div>',
                unsafe_allow_html=True)
    st.markdown("---")

    input_method = st.radio("Способ ввода", ["Ссылки", "Поиск по фразе", "Расследование"], horizontal=False)

    if input_method == "Ссылки":
        uploaded_file = st.file_uploader("TXT-файл со ссылками", type=["txt"])
        urls_text = st.text_area(
            "Ссылки на публикации (по одной в строке)",
            height=170,
            placeholder="https://belta.by/...\nhttps://grodnonews.by/...",
        )

        if st.button("Анализировать", type="primary"):
            final_urls = []
            if uploaded_file is not None:
                file_contents = uploaded_file.read().decode("utf-8")
                final_urls.extend(line.strip() for line in file_contents.splitlines() if line.strip())
            if urls_text:
                final_urls.extend(line.strip() for line in urls_text.splitlines() if line.strip())
            final_urls = list(dict.fromkeys(final_urls))

            if final_urls:
                st.session_state['urls'] = [{'url': u, 'rss_date': None} for u in final_urls]
                st.session_state['run_analysis'] = True
                st.session_state['input_method_snapshot'] = "Ссылки"
            else:
                st.warning("Добавьте ссылки в поле или загрузите TXT-файл.")

    elif input_method == "Поиск по фразе":
        keyword = st.text_input("Ключевая фраза", key="keyword_input", placeholder="например: последний звонок Гродно")
        search_engine = st.selectbox("Поисковая система", ["Google News", "Яндекс Поиск", "Google + Яндекс"])
        if "Яндекс" in search_engine:
            st.caption("Яндекс — экспериментальный канал: его выдача часто требует капчу, а ссылки "
                       "не содержат даты публикации (дата берётся со страницы статьи). "
                       "На сервере в headless-режиме при капче результатов не будет. "
                       "Основной канал — Google News RSS.")

        period_choice = st.selectbox("Период публикаций", list(PERIOD_PRESETS.keys()), index=3)

        custom_start = custom_end = None
        if period_choice == "Свой период":
            today = date.today()
            col_a, col_b = st.columns(2)
            custom_start = col_a.date_input("С", today - timedelta(days=14), max_value=today)
            custom_end = col_b.date_input("По", today, max_value=today)

        limit_mode = st.radio("Объём выборки", ["Точный лимит", "Все найденные"], horizontal=False)
        max_links = None
        if limit_mode == "Точный лимит":
            max_links = st.number_input("Сколько публикаций разобрать", min_value=5, max_value=200, value=30, step=5)

        use_social = st.checkbox(
            "Искать в соцсетях",
            value=False,
            help="Telegram — надёжно, с точным временем. Instagram/TikTok/VK — как получится: "
                 "поисковики часто отвечают капчей и не индексируют посты.",
        )
        social_channels_input = ""
        if use_social:
            social_channels_input = st.text_input(
                "Telegram-каналы через запятую",
                placeholder="nashaniva, onlinerby",
            )

        if st.button("Найти и проанализировать", type="primary"):
            if not keyword:
                st.warning("Введите ключевую фразу.")
            else:
                st.session_state['run_analysis'] = True
                st.session_state['input_method_snapshot'] = "Поиск по фразе"
                st.session_state['search_engine'] = search_engine
                st.session_state['period_choice'] = period_choice
                st.session_state['limit_value'] = max_links
                st.session_state['custom_range'] = (custom_start, custom_end)
                st.session_state['use_social_search'] = bool(use_social)
                st.session_state['social_channels'] = [
                    part.strip() for part in social_channels_input.split(',') if part.strip()
                ]

    else:
        st.markdown('<div class="brand-sub">поиск цепочки публикаций</div>', unsafe_allow_html=True)
        seed_mode = st.radio("Затравка", ["Ссылка", "Текст"], horizontal=True)

        seed_url_input = seed_text_input = None
        if seed_mode == "Ссылка":
            seed_url_input = st.text_input(
                "Ссылка на подозрительную публикацию",
                placeholder="https://grodnonews.by/news/...",
            )
        else:
            seed_text_input = st.text_area(
                "Фрагмент текста (можно скопировать абзац из новости)",
                height=170,
                placeholder="Вставьте 3–5 предложений: цитаты и цифры дадут лучшие отпечатки",
            )

        col_days_1, col_days_2 = st.columns(2)
        lookback_days = col_days_1.number_input("Искать до, дней", min_value=1, max_value=90, value=7)
        lookahead_days = col_days_2.number_input("Искать после, дней", min_value=0, max_value=30, value=3)
        inv_limit = st.number_input("Сколько публикаций разобрать", min_value=5, max_value=100, value=25, step=5)

        use_telegram = st.checkbox("Искать в Telegram-каналах", value=False)
        telegram_channels_input = ""
        if use_telegram:
            telegram_channels_input = st.text_input(
                "Каналы через запятую",
                placeholder="nashaniva, onlinerby",
                help="Можно оставить пустым — тогда каналы будут взяты из ссылок t.me/... внутри затравки.",
            )

        if st.button("Начать расследование", type="primary"):
            if (seed_url_input or '').strip() or (seed_text_input or '').strip():
                st.session_state['run_investigation'] = True
                st.session_state['seed_url'] = (seed_url_input or '').strip() or None
                st.session_state['seed_text'] = seed_text_input or None
                st.session_state['inv_params'] = {
                    'lookback_days': int(lookback_days),
                    'lookahead_days': int(lookahead_days),
                    'max_links': int(inv_limit),
                    'use_telegram': bool(use_telegram),
                    'telegram_channels': [part.strip() for part in telegram_channels_input.split(',')
                                          if part.strip()],
                }
            else:
                st.warning("Укажите ссылку или вставьте фрагмент текста.")

    if input_method == "Поиск по фразе":
        st.caption("Длинный период опрашивается частями — так обходится лимит выдачи RSS "
                   "(около 30 ссылок на один запрос).")
    elif input_method == "Расследование":
        st.caption("Ищем по отпечаткам: цитаты, суммы, имена, редкие словосочетания.")

    st.markdown("---")
    st.markdown('<div class="brand">Анализ</div>', unsafe_allow_html=True)
    use_ml = st.checkbox(
        "Семантическая модель (RuBERT)",
        value=True,
        help="Выключите, чтобы сравнивать тексты по предложениям — быстрее и без загрузки модели.",
    )
    os.environ['USE_ML_FOR_TEXT'] = 'True' if use_ml else 'False'

# ---------------------------------------------------------------- РАССЛЕДОВАНИЕ

if st.session_state.get('run_investigation'):
    params = st.session_state.get('inv_params') or {}
    progress_box = st.empty()
    progress_lines = []

    def _progress(message):
        progress_lines.append(message)
        progress_box.markdown(
            '<div class="block"><span class="label">Ход расследования</span>'
            + '<br>'.join(esc(line) for line in progress_lines[-7:]) + '</div>',
            unsafe_allow_html=True,
        )

    with st.spinner("Расследование: поиск цепочки публикаций…"):
        investigation = investigate(
            seed_url=st.session_state.get('seed_url'),
            seed_text=st.session_state.get('seed_text'),
            lookback_days=int(params.get('lookback_days', 7)),
            lookahead_days=int(params.get('lookahead_days', 3)),
            max_links=int(params.get('max_links', 25)),
            use_telegram=bool(params.get('use_telegram')),
            telegram_channels=params.get('telegram_channels') or None,
            progress=_progress,
        )

    found_articles = investigation.get('articles') or []
    inv_winner = investigation.get('winner')

    if not inv_winner or not found_articles:
        st.error(investigation.get('reason') or "Расследование не дало результатов.")
        st.session_state['run_investigation'] = False
        st.stop()

    inv_scores = investigation.get('domain_scores') or {}
    for article in found_articles:
        save_analysis_result({
            'url': article['url'],
            'domain': article['domain'],
            'title': article['title'],
            'date': article.get('date'),
            'reliability_score': article.get('reliability_score', 1),
            'uniqueness_score': article.get('unique_score', 0.0),
            'is_original_source': article['url'] == inv_winner['url'],
            'keyword': None,
            'date_source': article.get('date_source'),
        })

    inv_window = investigation.get('window') or {}
    inv_period = (f"{inv_window['from']:%d.%m.%Y} — {inv_window['to']:%d.%m.%Y}"
                  if inv_window.get('from') else "")

    st.session_state.update({
        'articles': found_articles,
        'winner': inv_winner,
        'reason': investigation.get('reason'),
        'domain_scores': inv_scores,
        'infra_info': investigation.get('infra') or {},
        'graph_html_path': investigation.get('graph_path') or '',
        'winner_entities': extract_named_entities(inv_winner.get('text', '')),
        'analysis_period': inv_period,
        'links_found': (investigation.get('stats') or {}).get('links_raw', 0),
        'search_stats': investigation.get('stats') or {},
        'fingerprints': investigation.get('fingerprints') or [],
        'case_id': investigation.get('case_id'),
        'social_links': investigation.get('social_links') or [],
        'manual_review': investigation.get('manual_review') or [],
        'selection_stats': {},
        'seed': investigation.get('seed') or {},
        'analysis_keyword': None,
        'input_method_snapshot': 'Расследование',
        'run_investigation': False,
    })

# ---------------------------------------------------------------- КОНВЕЙЕР

if st.session_state.get('run_analysis'):
    with st.spinner("Сбор публикаций и анализ…"):
        analysis_start_time = datetime.now()
        method_snapshot = st.session_state.get('input_method_snapshot', "Ссылки")
        keyword_val = st.session_state.get('keyword_input') if method_snapshot == "Поиск по фразе" else None

        # Период: пресет → абсолютный диапазон
        start_dt = end_dt = None
        period_label = "весь доступный период"
        if method_snapshot == "Поиск по фразе":
            st.session_state['analysis_keyword'] = keyword_val
            chosen_period = st.session_state.get('period_choice', "За неделю")
            preset = PERIOD_PRESETS.get(chosen_period, timedelta(days=7))

            if preset is None:
                start_dt = end_dt = None
                period_label = "за всё время"
            elif preset == "custom":
                custom_start, custom_end = st.session_state.get('custom_range') or (None, None)
                if custom_start and custom_end:
                    start_dt = datetime.combine(custom_start, datetime.min.time())
                    end_dt = datetime.combine(custom_end + timedelta(days=1), datetime.min.time())
                else:
                    start_dt = datetime.now() - timedelta(days=7)
                    end_dt = datetime.now()
                period_label = (f"{(start_dt or datetime.now()):%d.%m.%Y} — "
                                f"{(end_dt or datetime.now()):%d.%m.%Y}")
            else:
                end_dt = datetime.now()
                start_dt = end_dt - preset
                period_label = f"{(end_dt - preset):%d.%m.%Y} — {end_dt:%d.%m.%Y}"

        # Поиск ссылок
        found_urls = []
        search_stats = {}
        if method_snapshot == "Поиск по фразе" and keyword_val:
            engine = st.session_state.get('search_engine', "Google News")
            limit = st.session_state.get('limit_value')

            g_start = start_dt.date() if start_dt else None
            g_end = (end_dt - timedelta(days=1)).date() if end_dt else None

            if engine in ("Google News", "Google + Яндекс"):
                if start_dt and end_dt:
                    period_links, search_stats = search_news_period_report(
                        keyword_val, start_dt, end_dt, max_results=limit
                    )
                    found_urls += period_links
                else:
                    found_urls += search_news_by_keyword(keyword_val, max_results=limit)

            if engine in ("Яндекс Поиск", "Google + Яндекс"):
                if g_start and g_end:
                    found_urls += search_news_in_yandex(keyword_val, start_date=g_start, end_date=g_end,
                                                        max_results=limit)
                else:
                    found_urls += search_news_in_yandex(keyword_val, max_results=limit)

            # Дедупликация между движками
            seen = set()
            unique_urls = []
            for item in found_urls:
                if item['url'] not in seen:
                    seen.add(item['url'])
                    unique_urls.append(item)
            found_urls = unique_urls

            if found_urls:
                st.session_state['urls'] = found_urls

        # Соцсети в цепочку не берём: без авторизации нет текста и даты, но показываем их списком
        incoming_items = st.session_state.get('urls') or []
        web_items, social_items = split_social(incoming_items)

        # Дополнительный поиск по соцсетям и Telegram — только в режиме «Поиск по фразе»
        if method_snapshot == "Поиск по фразе" and keyword_val and st.session_state.get('use_social_search'):
            with st.spinner("Ищу упоминания в соцсетях и Telegram…"):
                social_items.extend(search_social_by_phrase(
                    keyword_val,
                    since=start_dt,
                    until=end_dt,
                    telegram_channels=st.session_state.get('social_channels') or [],
                    use_serp=True,
                ))

        # Дедупликация соцссылок по адресу
        seen_social = set()
        deduped_social = []
        for item in social_items:
            if item['url'] in seen_social:
                continue
            seen_social.add(item['url'])
            deduped_social.append(item)
        social_items = deduped_social

        st.session_state['social_links'] = social_items
        if social_items:
            st.info(f"Ссылок на соцсети и мессенджеры: {len(social_items)} — они показаны отдельным "
                    f"списком и не участвуют в выборе первоисточника.")

        failures = []
        raw_articles = collect_articles_from_urls(web_items, failures=failures)
        loaded_count = len(raw_articles)

        if not raw_articles:
            st.error("Не удалось загрузить ни одной публикации. Проверьте ссылки или измените параметры поиска.")
            st.session_state['run_analysis'] = False
            st.stop()

        articles = []
        if method_snapshot == "Поиск по фразе" and keyword_val:
            raw_kw_words = re.findall(r'[а-яа-ёa-z0-9\-]+', keyword_val.lower())
            sig_kw_words = [w for w in raw_kw_words if len(w) > 2] or raw_kw_words
            stem = r'(ами|ями|ов|ев|ей|ия|ие|ий|ый|ому|ему|ах|ях|ом|ем|а|я|о|е|и|ы|у|ь)$'

            for art in raw_articles:
                relevance_rate = calculate_relevance_rate(art['text'], keyword_val, art['title'])
                title_lower = art['title'].lower()
                title_matches = sum(1 for w in sig_kw_words if re.sub(stem, '', w) in title_lower)
                title_coverage = title_matches / len(sig_kw_words) if sig_kw_words else 0.0
                title_match = title_coverage >= 0.5

                if relevance_rate >= 0.4 or title_match:
                    art['relevance_rate'] = relevance_rate
                    art['title_match'] = title_match
                    articles.append(art)
        else:
            for art in raw_articles:
                art['relevance_rate'] = 1.0
                articles.append(art)

        if not articles and raw_articles:
            st.warning("Ни одна публикация не прошла порог релевантности — показаны все найденные материалы.")
            for art in raw_articles:
                art['relevance_rate'] = 1.0
                articles.append(art)

        relevant_count = len(articles)

        cleaned_articles = []
        for art in articles:
            url_lower = art['url'].lower()
            title_lower = art['title'].lower()

            if any(trash in url_lower for trash in
                   ["bing.com/search", "google.com/search", "yandex.by/search", "reklama", "promo"]):
                continue
            if "date:" in title_lower or "after:" in title_lower or "before:" in title_lower:
                continue

            if art.get('date'):
                art['date'] = to_minsk_naive(art['date'])

                time_diff = abs((art['date'] - analysis_start_time).total_seconds())
                art['is_date_fake'] = (time_diff < 120.0)

                if method_snapshot == "Поиск по фразе" and start_dt and end_dt:
                    if not (start_dt.date() <= art['date'].date() <= end_dt.date()):
                        continue
            else:
                art['is_date_fake'] = False
                art['date_missing'] = True

            cleaned_articles.append(art)

        articles = cleaned_articles
        selected_count = len(articles)

        missing_dates = sum(1 for a in articles if a.get('date_missing'))
        if missing_dates:
            st.warning(f"{missing_dates} публикаций без даты (обычно выдача Яндекса): они участвуют в анализе, "
                       f"но не могут претендовать на роль первоисточника.")

        # Проблемные ссылки храним отдельно. Для их доменов проверяем TLS-сертификат,
        # чтобы в списке ручной проверки была видна причина (блокировка, сертификат и т. п.).
        if failures:
            try:
                tls_cache = {}
                for item in failures:
                    domain_name = item.get('domain') or ''
                    if not domain_name:
                        continue
                    if domain_name not in tls_cache:
                        tls_cache[domain_name] = get_ssl_and_ip_info(domain_name)
                    ssl_info = tls_cache[domain_name] or {}
                    if ssl_info and not ssl_info.get('has_ssl') and ssl_info.get('error'):
                        item['tls_error'] = ssl_info['error']
            except Exception as error:
                print(f"[!] TLS-проверка проблемных ссылок недоступна: {error}")

        domain_scores = analyze_and_rate_domains(articles)
        for art in articles:
            art['reliability_score'] = domain_scores.get(art['domain'], 1)

        articles = analyze_texts(articles)

        for art in articles:
            art['ai_summary'] = generate_ai_summary(art.get('text', ''))

        if not articles:
            st.error("В выбранном периоде не нашлось релевантных публикаций.")
            st.session_state['run_analysis'] = False
            st.stop()

        # Каскад: самая ранняя дата → наибольшая надёжность → наибольшая уникальность
        candidates = [a for a in articles if not a.get('is_date_fake')] or articles
        winner, reason = find_original_source(candidates)

        if winner is None:
            winner = max(articles, key=lambda a: a.get('relevance_rate', 0.0))
            reason = "Недостаточно метаданных для каскадного выбора — выбран наиболее релевантный материал."

        infra_info = analyze_infrastructure(winner['domain'])
        graph_html_path = build_propagation_graph(articles, winner)
        winner_entities = extract_named_entities(winner.get('text', ''))

        for art in articles:
            save_analysis_result({
                'url': art['url'],
                'domain': art['domain'],
                'title': art['title'],
                'date': art['date'],
                'reliability_score': art['reliability_score'],
                'uniqueness_score': art['unique_score'],
                'is_original_source': art['url'] == winner['url'],
                'keyword': keyword_val,
                'date_source': art.get('date_source'),
            })

        st.session_state.update({
            'articles': articles,
            'winner': winner,
            'reason': reason,
            'domain_scores': domain_scores,
            'infra_info': infra_info,
            'graph_html_path': graph_html_path,
            'winner_entities': winner_entities,
            'analysis_period': period_label,
            'links_found': len(st.session_state.get('urls') or []),
            'search_stats': search_stats,
            'selection_stats': {
                'mode': method_snapshot,
                'found': len(incoming_items),
                'loaded': loaded_count,
                'selected': selected_count,
            },
            'manual_review': failures,
            'run_analysis': False,
        })

# ---------------------------------------------------------------- РЕЗУЛЬТАТЫ

if 'articles' in st.session_state:
    articles = st.session_state['articles']
    winner = st.session_state['winner']
    domain_scores = st.session_state.get('domain_scores', {})
    infra_info = st.session_state.get('infra_info', {})
    graph_html_path = st.session_state.get('graph_html_path', '')
    reason = st.session_state.get('reason', '')
    keyword_val = st.session_state.get('analysis_keyword')
    entities = st.session_state.get('winner_entities') or {"persons": [], "organizations": [], "locations": []}
    period_label = st.session_state.get('analysis_period', '')
    links_found = st.session_state.get('links_found', 0)

    winner_date = winner['date'].strftime('%d.%m.%Y %H:%M') if winner.get('date') else "не определена"
    stats = st.session_state.get('search_stats') or {}
    date_source = winner.get('date_source') or 'н/д'
    fingerprints = st.session_state.get('fingerprints') or []
    case_id = st.session_state.get('case_id')
    selection_stats = st.session_state.get('selection_stats') or {}

    section_label("01", "Итог анализа")
    coverage_chip = ""
    if 'coverage' in stats:
        coverage_percent = int(round(stats.get('coverage', 1.0) * 100))
        coverage_chip = (f'<span class="chip">Покрытие периода <b>{coverage_percent}%</b></span>'
                         f'<span class="chip">Запросов к RSS <b>{stats.get("queries", 0)}</b></span>')
    elif stats.get('links_raw'):
        coverage_chip = (f'<span class="chip">Ссылок найдено <b>{stats.get("links_raw", 0)}</b></span>'
                         f'<span class="chip">Разобрано <b>{stats.get("links_decoded", 0)}</b></span>')
    case_chip = f'<span class="chip">Дело № <b>{case_id}</b></span>' if case_id else ""
    telegram_chip = (f'<span class="chip">Telegram-постов <b>{stats["telegram_posts"]}</b></span>'
                     if stats.get('telegram_posts') else "")
    funnel_chip = ""
    if selection_stats:
        stage_label = "после фильтра" if selection_stats.get('mode') == "Поиск по фразе" else "в выборке"
        funnel_chip = (f'<span class="chip">{selection_stats.get("found", 0)} найдено → '
                       f'{selection_stats.get("loaded", 0)} загружено → '
                       f'{selection_stats.get("selected", 0)} {esc(stage_label)}</span>')

    # Собираем все чипы в одну строку. Пустые необязательные плашки раньше
    # оставляли пустые строки в HTML-блоке, из-за чего последний чип (воронка)
    # мог выводиться как обычный текст с тегами.
    chips_html = ''.join([
        f'<span class="chip">Надёжность <b>{esc(winner.get("reliability_score", 1))}/5</b></span>',
        f'<span class="chip">Уникальность <b>{winner.get("unique_score", 0.0):.2f}</b></span>',
        f'<span class="chip">Опубликовано <b>{esc(winner_date)}</b></span>',
        f'<span class="chip">Дата из <b>{esc(date_source)}</b></span>',
        f'<span class="chip">Объём <b>{len(winner.get("text", ""))} симв.</b></span>',
        f'<span class="chip">Период поиска <b>{esc(period_label)}</b></span>',
        f'<span class="chip">Ссылок собрано <b>{esc(links_found)}</b></span>',
        f'<span class="chip">Публикаций в выборке <b>{len(articles)}</b></span>',
        coverage_chip,
        case_chip,
        telegram_chip,
        funnel_chip,
    ])

    st.markdown(f"""
    <div class="verdict">
      <span class="badge">Первоисточник</span>
      <h2>{esc(winner['title'])}</h2>
      <div class="dom">{esc(winner['domain'])}</div>
      <div class="chips">{chips_html}</div>
      <div style="margin-top:18px">
        <a href="{esc(winner['url'])}" target="_blank">Открыть публикацию →</a>
      </div>
    </div>
    """, unsafe_allow_html=True)

    if stats.get('truncated'):
        st.warning(
            f"Выборка неполная: покрыто {stats.get('covered_days')} из {stats.get('total_days')} дней "
            f"(сделано {stats.get('queries')} запросов к RSS). Для полного покрытия сузьте период "
            f"или увеличьте бюджет запросов."
        )

    if fingerprints:
        labels = {
            'quote': 'цитата', 'number': 'число', 'phrase': 'словосочетание',
            'person': 'персона', 'organization': 'организация', 'location': 'локация',
        }
        section_label("02", "Отпечатки, по которым искали")
        chips_html = ''.join(
            f'<span class="chip">{esc(labels.get(fp.get("kind"), fp.get("kind")))}: '
            f'{esc(str(fp.get("value", ""))[:90])} <b>· {fp.get("found", 0)}</b></span>'
            for fp in fingerprints
        )
        st.markdown(f'<div class="chips">{chips_html}</div>', unsafe_allow_html=True)
        st.caption("Число после точки — сколько ссылок дал этот отпечаток в поиске.")

    social_links = st.session_state.get('social_links') or []
    if social_links:
        section_label("03", "Найдено в соцсетях и Telegram")
        st.caption("Telegram-посты — с точным временем публикации. Instagram, TikTok, VK и подобные — "
                   "только ссылки: текста без авторизации нет, дата приблизительная (из выдачи) "
                   "или не определена. В выборе первоисточника эти записи не участвуют.")

        winner_moment = winner.get('date')

        # Сначала записи с датой (свежие сверху), затем без даты.
        # Через timestamp не сортируем: datetime.min на Windows даёт OSError.
        dated_social = sorted(
            [item for item in social_links if item.get('date')],
            key=lambda item: item['date'],
            reverse=True,
        )
        undated_social = [item for item in social_links if not item.get('date')]
        ordered_social = dated_social + undated_social

        for item in ordered_social[:8]:
            network = item.get('network') or 'соцсеть'
            moment = item.get('date')

            if moment:
                line = f"- **{network}** · ≈ {moment:%d.%m.%Y %H:%M}"
                if item.get('date_source'):
                    line += f" ({item['date_source']})"
                if winner_moment:
                    delta = (moment - winner_moment).total_seconds()
                    if abs(delta) >= 60:
                        hours = int(abs(delta) // 3600)
                        minutes = int((abs(delta) % 3600) // 60)
                        span = f"{hours} ч {minutes:02d} мин" if hours else f"{minutes} мин"
                        relation = "позже" if delta > 0 else "раньше"
                        line += f" — {relation} первоисточника на {span}"
            else:
                line = f"- **{network}** · дата не определена"

            snippet = (item.get('snippet') or '').strip()
            if snippet:
                line += f" — «{esc(snippet[:110])}»"

            st.markdown(f"{line} · [{item['url']}]({item['url']})")

        if len(social_links) > 8:
            st.caption(f"Показаны первые 8 из {len(social_links)}. Остальные сохранены в JSON-отчёте.")

    manual_review = st.session_state.get('manual_review') or []
    if manual_review:
        section_label("04", "Требуют ручной проверки")
        st.caption(
            "Эти ссылки не удалось разобрать автоматически — они не участвуют в выборе "
            "первоисточника и графе. Причина может быть в блокировке, ошибке сертификата "
            "или недоступности сайта. Содержимое системой не проверено; переход — на ваш риск."
        )
        with st.expander(f"Ссылки для ручной проверки ({len(manual_review)})", expanded=False):
            review_rows = []
            for item in manual_review:
                moment = item.get('rss_date')
                when = moment.strftime('%d.%m.%Y %H:%M') if hasattr(moment, 'strftime') else ''
                review_rows.append({
                    'Домен': item.get('domain') or '',
                    'Причина': item.get('reason') or 'ошибка загрузки',
                    'TLS': item.get('tls_error') or '',
                    'Дата из RSS': when,
                    'Ссылка': item.get('url') or '',
                })
            st.dataframe(
                pd.DataFrame(review_rows),
                use_container_width=True,
                hide_index=True,
                column_config={"Ссылка": st.column_config.LinkColumn("Ссылка")},
            )
            st.caption("Ссылки открываются вручную, в новой вкладке. Автоматически они не загружаются.")
            txt_lines = []
            for item in manual_review:
                parts = [item.get('url') or '', item.get('domain') or '', item.get('reason') or '']
                if item.get('tls_error'):
                    parts.append(f"TLS: {item['tls_error']}")
                txt_lines.append(' | '.join(part for part in parts if part))
            col_txt, col_json = st.columns(2)
            col_txt.download_button(
                "Скачать ссылки (TXT)",
                "\n".join(txt_lines),
                file_name="manual_review_links.txt",
                mime="text/plain",
            )
            col_json.download_button(
                "Скачать список (JSON)",
                json.dumps(manual_review, ensure_ascii=False, indent=2, default=str),
                file_name="manual_review_links.json",
                mime="application/json",
            )

    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
        "Первоисточник", "Граф", "Инфраструктура", "Рейтинг", "Уникальность", "Статьи",
    ])

    with tab1:
        col_left, col_right = st.columns([1.35, 1], gap="large")

        with col_left:
            st.markdown(f'<div class="block"><span class="label">Обоснование выбора</span>{esc(reason)}</div>',
                        unsafe_allow_html=True)
            st.markdown(f'<div class="block"><span class="label">Краткая выжимка</span>{esc(winner.get("ai_summary", ""))}</div>',
                        unsafe_allow_html=True)

        with col_right:
            st.markdown('<div class="block"><span class="label">Сущности в тексте</span>'
                        f'Персоны: {esc(", ".join(entities["persons"]) or "не обнаружены")}<br>'
                        f'Организации: {esc(", ".join(entities["organizations"]) or "не обнаружены")}<br>'
                        f'Локации: {esc(", ".join(entities["locations"]) or "не обнаружены")}</div>',
                        unsafe_allow_html=True)

            st.markdown('<div class="block"><span class="label">Экспорт</span>'
                        'Отчёт в JSON: первоисточник, метрики, инфраструктура, сущности.</div>',
                        unsafe_allow_html=True)

            export_data = {
                "analysis_date": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
                "method": st.session_state.get('input_method_snapshot'),
                "query_keyword": keyword_val,
                "period": period_label,
                "links_found": links_found,
                "detected_original_source": {
                    "title": winner['title'],
                    "url": winner['url'],
                    "domain": winner['domain'],
                    "publication_date": winner_date,
                    "reliability_score": winner.get('reliability_score', 1),
                    "uniqueness_score": round(winner.get('unique_score', 0.0), 4),
                    "infrastructure": infra_info,
                    "ai_summary": winner.get('ai_summary', ''),
                    "entities": entities,
                },
                "selection_reason": reason,
                "case_id": case_id,
                "fingerprints": fingerprints,
                "social_links": social_links,
                "manual_review": st.session_state.get('manual_review') or [],
                "selection_stats": st.session_state.get('selection_stats') or {},
                "search_stats": {k: v for k, v in stats.items() if k != 'articles'},
                "articles": [
                    {
                        "domain": art['domain'],
                        "title": art['title'],
                        "url": art['url'],
                        "published_at": art['date'].strftime('%d.%m.%Y %H:%M') if art.get('date') else None,
                        "date_source": art.get('date_source'),
                        "similarity": round(art.get('similarity', 0.0), 4),
                        "reliability_score": art.get('reliability_score'),
                        "is_original": art['url'] == winner['url'],
                    }
                    for art in articles
                ],
            }
            st.download_button(
                "Скачать отчёт JSON",
                data=json.dumps(export_data, ensure_ascii=False, indent=4, default=str),
                file_name=f"osint_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json",
                mime="application/json",
            )

        st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)
        m1, m2, m3 = st.columns(3)
        uniqueness_value = (f"{winner.get('unique_score', 0.0):.2f}" if len(articles) > 1 else "—")
        m1.metric("Надёжность источника", f"{winner.get('reliability_score', 1)} / 5")
        m2.metric("Семантическая уникальность", uniqueness_value)
        m3.metric("Объём текста", f"{len(winner.get('text', ''))} симв.")

    with tab2:
        st.markdown('<div class="block"><span class="label">Как читать граф</span>'
                    'Слева — первоисточник сюжета. Стрелки идут к перепечаткам, на ребре — задержка публикации '
                    'и лексическое сходство текстов (косинус TF-IDF). Одиночные новости не связаны с сюжетом.</div>',
                    unsafe_allow_html=True)

        if graph_html_path and os.path.exists(graph_html_path):
            with open(graph_html_path, 'r', encoding='utf-8') as f:
                components.html(f.read(), height=650, scrolling=False)
        else:
            st.warning("Граф не сформирован.")

    with tab3:
        all_domains = list(dict.fromkeys([art['domain'] for art in articles]))
        default_index = all_domains.index(winner['domain']) if winner['domain'] in all_domains else 0

        selected_domain = st.selectbox("Домен для аудита", all_domains, index=default_index)
        current_infra = analyze_infrastructure(selected_domain)

        w_data = current_infra.get('whois', {})
        ssl_data = current_infra.get('ssl', {})
        domain_rank = domain_scores.get(selected_domain, 1)

        if w_data.get('is_suspicious_age'):
            st.error("Домену меньше 30 дней — высокий риск фишинга или фейкового вброса.")

        # Три разных состояния SSL: есть / сертификат невалиден / узел недоступен
        if ssl_data.get('has_ssl'):
            ssl_status = "действителен"
        elif ssl_data.get('error') and not ssl_data.get('reachable'):
            ssl_status = "нет связи"
        elif ssl_data.get('error'):
            ssl_status = "невалиден"
        else:
            ssl_status = "отсутствует"

        st.markdown(
            '<div class="grid">'
            + card("Домен", w_data.get('registered_domain') or "—")
            + card("Создан", w_data.get('creation_date') or "неизвестно")
            + card("Возраст", f"{w_data.get('age_days')} дней" if w_data.get('age_days') is not None else "н/д")
            + card("Регистратор", w_data.get('registrar') or "—")
            + card("SSL", ssl_status)
            + card("Издатель", ssl_data.get('ssl_issuer') or "—")
            + card("Действителен до", ssl_data.get('ssl_expires') or "—")
            + card("IP-адрес", ssl_data.get('ip_address') or "—", mono=True)
            + card("Рейтинг доверия", f"{domain_rank} / 5", big=True)
            + '</div>', unsafe_allow_html=True)

        # Пояснения вместо пустых полей: что именно не удалось получить и почему
        notes = []
        if w_data.get('error'):
            notes.append(f"WHOIS: {w_data['error']}. Дата регистрации и регистратор недоступны — "
                         f"показатели возраста домена в рейтинге не участвуют.")
        if ssl_data.get('error'):
            notes.append(f"TLS/сеть: {ssl_data['error']}.")
        if notes:
            st.info(" ".join(notes))

    with tab4:
        df_reliability = pd.DataFrame([
            {"Домен": domain, "Рейтинг (1-5)": score}
            for domain, score in domain_scores.items()
        ]).sort_values("Рейтинг (1-5)", ascending=False)
        st.dataframe(df_reliability, use_container_width=True, hide_index=True)

        st.markdown('<div class="block"><span class="label">Модель рейтинга</span>'
                    'База 1 · SSL +1 · возраст домена больше года +1 · раздел «О нас» или контакты +1 · '
                    'юридическая информация или упоминание редакции +1. Для верифицированных СМИ '
                    'применяется экспертный белый список. Итог ограничен диапазоном 1–5.</div>',
                    unsafe_allow_html=True)

    with tab5:
        df_unique = pd.DataFrame([
            {"Источник": art['domain'], "Уникальность": round(art.get('unique_score', 0.0), 3),
             "Заголовок": (art['title'][:70] + "…") if len(art['title']) > 70 else art['title']}
            for art in articles
        ]).sort_values("Уникальность", ascending=False)
        st.bar_chart(df_unique.set_index("Источник")["Уникальность"], height=320)
        st.dataframe(df_unique, use_container_width=True, hide_index=True)

    with tab6:
        st.markdown(f'<div class="block"><span class="label">Выборка</span>Публикаций: {len(articles)}. '
                    'Собственные выжимки и метрики по каждой статье.</div>', unsafe_allow_html=True)

        for index, art in enumerate(articles, start=1):
            art_date = art['date'].strftime('%d.%m.%Y %H:%M') if art.get('date') else "дата не определена"
            title = f"{index:02d} · {art['domain']} · {art_date}"
            with st.expander(title):
                st.markdown(f"**{esc(art['title'])}**")
                st.markdown(f"Надёжность: {art.get('reliability_score', 1)}/5 · "
                            f"уникальность: {art.get('unique_score', 0.0):.2f} · "
                            f"сходство с затравкой: {art.get('similarity', 0.0):.2f} · "
                            f"дата из `{esc(art.get('date_source') or 'н/д')}` · "
                            f"[открыть публикацию]({art['url']})")
                st.markdown(f'<div class="block"><span class="label">Выжимка</span>{esc(art.get("ai_summary", ""))}</div>',
                            unsafe_allow_html=True)
                preview = art.get('text', '')[:600]
                st.markdown(f'<div class="block" style="white-space:pre-wrap">{esc(preview)}…</div>',
                            unsafe_allow_html=True)

    st.markdown("""<div class="foot">
      <span>OSINT · верификация первоисточников</span>
    </div>""", unsafe_allow_html=True)

else:
    section_label("01", "Как это работает")
    st.markdown("""
    <div class="steps">
      <div class="step"><div class="n">01</div><div class="t">Сбор публикаций</div>
        <div class="d">Ссылки из Google News RSS и Яндекс.Поиска; диапазон дат дробится на части,
        чтобы обойти ограничение выдачи.</div></div>
      <div class="step"><div class="n">02</div><div class="t">Очистка текста</div>
        <div class="d">Newspaper3k и Trafilatura убирают навигацию, рекламу и ленты;
        дата извлекается из метатегов, URL и микроразметки.</div></div>
      <div class="step"><div class="n">03</div><div class="t">Метрики</div>
        <div class="d">Рейтинг доверия домена по формальным признакам и семантическая
        уникальность текста через эмбеддинги.</div></div>
      <div class="step"><div class="n">04</div><div class="t">Вердикт</div>
        <div class="d">Каскад «дата → надёжность → уникальность» и карта распространения
        материала с задержками публикаций.</div></div>
    </div>
    """, unsafe_allow_html=True)

    section_label("02", "С чего начать")
    st.markdown('<div class="block">В боковой панели выберите способ ввода: вставьте список ссылок '
                'или задайте ключевую фразу и период. Затем нажмите «Анализировать» — '
                'результат появится на этой странице.</div>', unsafe_allow_html=True)

    st.markdown("""<div class="foot">
      <span>OSINT · верификация первоисточников</span>
    </div>""", unsafe_allow_html=True)
