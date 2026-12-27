# modules/time_utils.py
"""Единое приведение дат к локальному времени Беларуси (UTC+3)."""

from datetime import datetime, timedelta, timezone

# Беларусь с 2011 года живёт по UTC+3 без перехода на летнее время.
MINSK_TZ = timezone(timedelta(hours=3), name="Europe/Minsk")


def to_minsk_naive(dt: datetime | None) -> datetime | None:
    """Переводит aware-datetime в Минск и убирает tzinfo.

    Naive-datetime не трогаем: у части сайтов время изначально локальное,
    и прибавлять к нему ещё три часа было бы ошибкой.
    """
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(MINSK_TZ)
    return dt.replace(tzinfo=None)
