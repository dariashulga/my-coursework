# modules/analyzer_text.py

import os
import logging
import warnings

# Блокирование избыточных системных логов библиотек HuggingFace и PyTorch до инициализации модулей
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
warnings.filterwarnings("ignore", category=UserWarning)
logging.getLogger("transformers").setLevel(logging.ERROR)

from transformers.utils import logging as transformers_logging
transformers_logging.set_verbosity_error()

import nltk
from nltk.tokenize import sent_tokenize
import sys
import numpy as np

sys.path.append(os.path.dirname(os.path.dirname(__file__)))
import config

_embedding_model = None


def _use_ml():
    """
    Определяет текущий режим анализа в момент вызова, а не в момент импорта модуля.
    Это позволяет переключать режим из интерфейса (чекбокс «Использовать ML»)
    и из переменной окружения без перезапуска процесса.
    """
    env_value = os.getenv("USE_ML_FOR_TEXT")
    if env_value is None:
        return bool(config.USE_ML_FOR_TEXT)
    return env_value.strip().lower() in ("1", "true", "yes", "on")


def get_embedding_model():
    """
    Реализует паттерн Singleton для ленивой загрузки предобученной
    трансформерной модели RuBERT-tiny2.
    """
    global _embedding_model
    if _embedding_model is None and _use_ml():
        try:
            from sentence_transformers import SentenceTransformer
            print(" Загрузка ML модели...")
            _embedding_model = SentenceTransformer('cointegrated/rubert-tiny2')
            print(" ML модель загружена")
        except Exception as e:
            print(f" Ошибка загрузки модели: {e}")
    return _embedding_model


def preprocess_sentences(text):
    """
    Выполняет токенизацию текста на предложения, очистку от пробельных символов
    и приведение к нижнему регистру.
    """
    if not text:
        return []

    try:
        sentences = sent_tokenize(text)
    except:
        # Резервный метод разбиения текста при отсутствии nltk-ресурсов
        sentences = [s.strip() + '.' for s in text.split('.') if len(s.strip()) > 20]

    cleaned = []
    for s in sentences:
        s = s.strip()
        if len(s) > 20:
            cleaned.append(s.lower())
    return cleaned


def count_unique_sentences(articles_texts):
    """
    Алгоритм классического сравнения предложений (Baseline-метод).
    Возвращает долю предложений статьи, которые не встречаются в других статьях
    выборки (значение в диапазоне 0.0–1.0, сопоставимое со шкалой ML-метода).
    """
    all_sentences = [preprocess_sentences(text) for text in articles_texts]

    unique_shares = []
    for i, sentences_i in enumerate(all_sentences):
        other_sentences = set()
        for j, sentences_j in enumerate(all_sentences):
            if j != i:
                other_sentences.update(sentences_j)

        unique = sum(1 for sent in sentences_i if sent not in other_sentences)
        total = len(sentences_i)
        unique_shares.append(unique / total if total else 0.0)

    return unique_shares


def calculate_uniqueness_ml(articles_texts):
    """
    Рассчитывает коэффициент уникальности текста на основе косинусного сходства
    векторных представлений (эмбеддингов), сгенерированных нейросетью.
    """
    model = get_embedding_model()
    if model is None:
        return count_unique_sentences(articles_texts)

    # Генерация векторных эмбеддингов для усеченных текстовых блоков
    embeddings = []
    for text in articles_texts:
        # Берём первые 2000 символов (достаточно для смысла)
        truncated = text[:2000] if text else ""
        emb = model.encode(truncated, normalize_embeddings=True)
        embeddings.append(emb)

    # Вычисление взаимного косинусного сходства векторов (векторное подпространство)
    uniqueness = []
    for i, emb_i in enumerate(embeddings):
        similarities = []
        for j, emb_j in enumerate(embeddings):
            if i != j:
                sim = np.dot(emb_i, emb_j)
                similarities.append(sim)
        avg_sim = np.mean(similarities) if similarities else 0
        # Ограничиваем 0…1: из-за погрешности float может выйти -0.00 или 1.0000001
        uniqueness.append(max(0.0, min(1.0, 1 - avg_sim)))

    return uniqueness


def analyze_texts(articles):
    """
    Главная диспетчерская функция текстового анализа. Выбирает между ML-моделью
    и строковым алгоритмом в зависимости от конфигурационных настроек.
    """
    texts = [art['text'] for art in articles]

    if _use_ml():
        print(" Используем ML для анализа текста...")
        unique_scores = calculate_uniqueness_ml(texts)
    else:
        print(" Используем простое сравнение предложений...")
        unique_scores = count_unique_sentences(texts)

    for i, art in enumerate(articles):
        art['unique_score'] = float(unique_scores[i])
        print(f"   {art['title'][:50]}...: уникальность {art['unique_score']:.2f}")

    return articles