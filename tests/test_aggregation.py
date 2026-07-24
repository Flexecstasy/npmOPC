"""Unit-тесты выбора уровня агрегации истории (без БД)."""

from __future__ import annotations

from dashboard.aggregation import AggregationLevel, choose_aggregation_level
from dashboard.config import HistoryConfig

CFG = HistoryConfig(
    raw_max_window_s=300,
    medium_max_window_s=3600,
    medium_bucket_s=10,
    large_max_window_s=86400,
    large_bucket_s=60,
    huge_bucket_s=300,
)


def test_short_window_is_raw() -> None:
    level, bucket = choose_aggregation_level(60, CFG)
    assert level is AggregationLevel.RAW
    assert bucket is None


def test_boundary_at_five_minutes_is_still_raw() -> None:
    level, bucket = choose_aggregation_level(300, CFG)
    assert level is AggregationLevel.RAW
    assert bucket is None


def test_just_above_five_minutes_is_medium() -> None:
    level, bucket = choose_aggregation_level(301, CFG)
    assert level is AggregationLevel.MEDIUM
    assert bucket == 10


def test_boundary_at_one_hour_is_still_medium() -> None:
    level, bucket = choose_aggregation_level(3600, CFG)
    assert level is AggregationLevel.MEDIUM
    assert bucket == 10


def test_just_above_one_hour_is_large() -> None:
    level, bucket = choose_aggregation_level(3601, CFG)
    assert level is AggregationLevel.LARGE
    assert bucket == 60


def test_boundary_at_24_hours_is_still_large() -> None:
    level, bucket = choose_aggregation_level(86400, CFG)
    assert level is AggregationLevel.LARGE
    assert bucket == 60


def test_just_above_24_hours_is_huge() -> None:
    level, bucket = choose_aggregation_level(86401, CFG)
    assert level is AggregationLevel.HUGE
    assert bucket == 300


def test_week_long_window_is_huge() -> None:
    level, bucket = choose_aggregation_level(7 * 86400, CFG)
    assert level is AggregationLevel.HUGE
    assert bucket == 300


def test_zero_window_is_raw() -> None:
    level, bucket = choose_aggregation_level(0, CFG)
    assert level is AggregationLevel.RAW
    assert bucket is None
