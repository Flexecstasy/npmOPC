"""Выбор уровня агрегации истории измерений по ширине запрошенного окна.

Не зависит от БД -- тестируется изолированно (см. tests/test_aggregation.py).

Период публикации подписки шлюза (Этап 2) -- 500 мс на 8 тегов, то есть
~16 записей в секунду, ~57 600 в час, ~1.4 млн в сутки. Если дашборд
запросит окно в сутки и получит сырые точки как есть, он либо утопит себя
разбором JSON на десятки мегабайт, либо утопит браузер отрисовкой миллиона
точек на графике. Поэтому уровень детализации выбирается по ширине окна
(она известна ДО запроса к БД), а не по фактическому числу строк.

Агрегат всегда содержит avg, min и max за интервал, а не только среднее:
усреднение сглаживает пики, а пики -- это ровно те моменты, где срабатывают
аварии; на графике они обязаны быть видны.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from dashboard.config import HistoryConfig


class AggregationLevel(str, Enum):
    """Уровень детализации истории."""

    RAW = "raw"
    MEDIUM = "medium"
    LARGE = "large"
    HUGE = "huge"


def choose_aggregation_level(
    window_seconds: float, cfg: HistoryConfig
) -> tuple[AggregationLevel, int | None]:
    """Выбирает уровень агрегации и ширину бакета в секундах (None для RAW).

    Границы включают верхний конец своего уровня (окно ровно 5 минут --
    ещё RAW, ровно 1 час -- ещё MEDIUM и т.д.), чтобы не было разрыва на
    стыке уровней.
    """
    if window_seconds <= cfg.raw_max_window_s:
        return AggregationLevel.RAW, None
    if window_seconds <= cfg.medium_max_window_s:
        return AggregationLevel.MEDIUM, cfg.medium_bucket_s
    if window_seconds <= cfg.large_max_window_s:
        return AggregationLevel.LARGE, cfg.large_bucket_s
    return AggregationLevel.HUGE, cfg.huge_bucket_s


@dataclass(frozen=True)
class HistoryPoint:
    """Одна точка истории -- сырая или агрегированная (тогда avg/min/max различаются)."""

    ts: datetime
    tag_name: str
    avg: float
    min: float
    max: float
    count: int
