# modules/database.py

from sqlalchemy import create_engine, Column, Integer, String, DateTime, Float, Boolean
from sqlalchemy.orm import sessionmaker

try:
    # SQLAlchemy 1.4+/2.0: актуальное расположение declarative_base
    from sqlalchemy.orm import declarative_base
except ImportError:  # совместимость со старыми версиями
    from sqlalchemy.ext.declarative import declarative_base

from datetime import datetime
import os

from config import DATABASE_PATH

# Абсолютный путь к файлу БД: результат не зависит от текущей рабочей директории
# (важно для запуска из PyCharm, из корня проекта и из консоли)
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_FILE_PATH = DATABASE_PATH if os.path.isabs(DATABASE_PATH) else os.path.join(_PROJECT_ROOT, DATABASE_PATH)

# Динамическая инициализация локальной структуры директорий под файл базы данных
db_dir = os.path.dirname(DB_FILE_PATH)
if db_dir and not os.path.exists(db_dir):
    os.makedirs(db_dir)

Base = declarative_base()


class AnalysisResult(Base):
    """
    Декларативное описание схемы таблицы для хранения логов результатов
    комплесного анализа новостных публикаций.
    """
    __tablename__ = 'analysis_results'
    id = Column(Integer, primary_key=True)
    url = Column(String, unique=True)
    domain = Column(String)
    title = Column(String)
    date = Column(DateTime)
    reliability_score = Column(Integer, default=0)
    uniqueness_score = Column(Float, default=0.0)
    is_original_source = Column(Boolean, default=False)
    analysis_date = Column(DateTime, default=datetime.now)
    keyword = Column(String, nullable=True)
    # Откуда взята дата публикации: jsonld / itemprop / meta:... / time / url / rss / newspaper
    date_source = Column(String, nullable=True)

# Инициализация движка базы данных SQLite без дублирования отладочного логирования (echo=False)
engine = create_engine(f'sqlite:///{DB_FILE_PATH}', echo=False)
Base.metadata.create_all(engine)
Session = sessionmaker(bind=engine)


def _migrate_schema():
    """
    Доводит схему существующей БД до актуальной: create_all не добавляет новые
    колонки в уже созданную таблицу, поэтому делаем ALTER TABLE вручную.
    """
    try:
        with engine.begin() as connection:
            columns = [row[1] for row in connection.exec_driver_sql("PRAGMA table_info(analysis_results)")]
            if 'date_source' not in columns:
                connection.exec_driver_sql("ALTER TABLE analysis_results ADD COLUMN date_source VARCHAR")
                print(" БД: добавлена колонка date_source")
    except Exception as error:
        print(f"[!] Миграция схемы БД не выполнена: {error}")


_migrate_schema()

def save_analysis_result(article_data):
    """
    Сохраняет новую запись или выполняет обновление (Upsert) существующих
    метрик уникальности и надежности в базе данных.
    """
    session = Session()
    try:
        existing = session.query(AnalysisResult).filter_by(url=article_data['url']).first()
        if existing:
            # Обновляем не только метрики, но и метаданные: иначе при повторном анализе
            # того же URL остаются старый заголовок, дата и ключевая фраза
            existing.domain = article_data['domain']
            existing.title = article_data['title']
            existing.date = article_data['date']
            existing.reliability_score = article_data['reliability_score']
            existing.uniqueness_score = article_data['uniqueness_score']
            existing.is_original_source = article_data.get('is_original_source', False)
            existing.keyword = article_data.get('keyword')
            existing.date_source = article_data.get('date_source')
            existing.analysis_date = datetime.now()
        else:
            result = AnalysisResult(
                url=article_data['url'],
                domain=article_data['domain'],
                title=article_data['title'],
                date=article_data['date'],
                reliability_score=article_data['reliability_score'],
                uniqueness_score=article_data['uniqueness_score'],
                is_original_source=article_data.get('is_original_source', False),
                keyword=article_data.get('keyword'),
                date_source=article_data.get('date_source'),
            )
            session.add(result)
        session.commit()
    except Exception as e:
        session.rollback()
        print(f"[x] Ошибка сохранения: {e}")
    finally:
        session.close()


def get_all_results():
    """Возвращает полный массив исторических данных анализа."""
    session = Session()
    results = session.query(AnalysisResult).all()
    session.close()
    return results


def get_original_source_for_topic(keyword=None):
    """Выполняет выборку зафиксированного первоисточника по целевому ключевому запросу."""
    session = Session()
    query = session.query(AnalysisResult).filter_by(is_original_source=True)
    if keyword:
        query = query.filter_by(keyword=keyword)
    result = query.first()
    session.close()
    return result


def delete_all_results():
    """Каскадное очищение таблицы результатов (используется для сброса состояния интерфейса)."""
    session = Session()
    try:
        session.query(AnalysisResult).delete()
        session.commit()
    except:
        session.rollback()
    finally:
        session.close()