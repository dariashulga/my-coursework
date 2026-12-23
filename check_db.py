import os
import sqlite3

import pandas as pd

# Абсолютный путь к БД проекта: не зависит от текущей рабочей директории
_PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(_PROJECT_ROOT, 'data', 'news.db')


def view_database():
    """Выполняет прямое чтение и табличное форматирование исторических логов из СУБД."""
    if not os.path.exists(DB_PATH):
        print(f"База данных не найдена: {DB_PATH}")
        print("Сначала выполните анализ: streamlit run ui/streamlit_app.py или python main.py")
        return

    conn = sqlite3.connect(DB_PATH)
    try:
        df = pd.read_sql_query("SELECT * FROM analysis_results", conn)
    except Exception as e:
        print(f"Не удалось прочитать таблицу analysis_results: {e}")
        return
    finally:
        conn.close()

    # Выводим данные в консоль
    if df.empty:
        print("База данных пока пуста.")
    else:
        pd.set_option('display.max_columns', None)
        pd.set_option('display.width', 1000)
        print(df.tail(45))


if __name__ == "__main__":
    view_database()
