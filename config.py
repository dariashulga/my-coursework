# config.py

import os
import sys

# Консоль Windows по умолчанию в cp1251, и любой print() с эмодзи или редким
# символом роняет программу с UnicodeEncodeError. Переключаем потоки на UTF-8
# с заменой непечатаемых символов — логи важнее, чем точный символ.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# Настройки парсинга
REQUEST_TIMEOUT = 10
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

DATABASE_PATH = 'data/news.db'

# Режим анализа текста: True — эмбеддинги RuBERT (семантическое сходство),
# False — сравнение предложений (лексический baseline без загрузки ML-модели).
# Значение читается из переменной окружения USE_ML_FOR_TEXT, поэтому режим можно
# переключать из интерфейса и из облака, не меняя код:
#   USE_ML_FOR_TEXT=0 streamlit run ui/streamlit_app.py
USE_ML_FOR_TEXT = os.getenv("USE_ML_FOR_TEXT", "1").strip().lower() in ("1", "true", "yes", "on")

# Пытаться ли доставать дату соцпоста из поисковой выдачи (Google/Bing/Yandex).
# Часто упирается в капчу, поэтому выключается переменной окружения SOCIAL_DATE_SEARCH=0.
SOCIAL_DATE_SEARCH = os.getenv("SOCIAL_DATE_SEARCH", "1").strip().lower() in ("1", "true", "yes", "on")
