"""Чтение истории измерений из PostgreSQL с адаптивной агрегацией.

Уровень детализации выбирается функцией dashboard.aggregation.choose_aggregation_level
по ширине запрошенного окна. Для агрегированных уровней группировка по
времени делается арифметикой по эпохе (``floor(extract(epoch from ts) / N) * N``),
а не ``date_trunc`` -- так один и тот же запрос обслуживает бакеты любой
ширины (10 с, 60 с, 300 с), а не только "круглые" единицы времени.

Оба запроса (сырой и агрегированный) фильтруют по ``tag_name = ANY(...) AND
ts BETWEEN ...`` -- ровно под составной индекс ``idx_measurements_tag_ts
(tag_name, ts)`` из db/schema.sql.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime

import asyncpg

from dashboard.aggregation import AggregationLevel, HistoryPoint, choose_aggregation_level
from dashboard.config import HistoryConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CurrentValue:
    """Последнее известное значение тега."""

    tag_name: str
    value: float | None
    value_text: str | None
    ts: datetime
    quality: str


@dataclass(frozen=True)
class TagAlarmState:
    """Текущий уровень аларма по тегу -- последняя запись в журнале alarms.

    Уровень читается как есть из уже посчитанного AlarmManager (шлюз, Этап 2):
    отсутствие записей означает NORMAL (AlarmManager с этого уровня и
    начинает, события пишутся только при смене уровня), а не пересчитывается
    заново на дашборде или на фронте.
    """

    tag_name: str
    level: str
    ts: datetime | None
    acknowledged: bool | None


@dataclass(frozen=True)
class AlarmLogEntry:
    """Одна запись журнала алармов для отображения/фильтрации в дашборде."""

    id: int
    ts: datetime
    tag_name: str
    value: float
    level: str
    message: str
    acknowledged: bool
    ack_ts: datetime | None


_RAW_QUERY = """
    SELECT
        ts AS bucket,
        tag_name,
        value AS avg_value,
        value AS min_value,
        value AS max_value,
        1 AS sample_count
    FROM measurements
    WHERE tag_name = ANY($1::text[]) AND ts >= $2 AND ts < $3 AND value IS NOT NULL
    ORDER BY bucket, tag_name
"""

_CURRENT_VALUES_QUERY = """
    SELECT DISTINCT ON (tag_name) tag_name, ts, value, value_text, quality
    FROM measurements
    WHERE tag_name = ANY($1::text[])
    ORDER BY tag_name, ts DESC
"""

_CURRENT_ALARM_LEVELS_QUERY = """
    SELECT DISTINCT ON (tag_name) tag_name, level, ts, acknowledged
    FROM alarms
    WHERE tag_name = ANY($1::text[])
    ORDER BY tag_name, ts DESC
"""

_BUCKET_QUERY = """
    SELECT
        to_timestamp(floor(extract(epoch FROM ts) / $1::double precision) * $1::double precision)
            AS bucket,
        tag_name,
        avg(value) AS avg_value,
        min(value) AS min_value,
        max(value) AS max_value,
        count(*) AS sample_count
    FROM measurements
    WHERE tag_name = ANY($2::text[]) AND ts >= $3 AND ts < $4 AND value IS NOT NULL
    GROUP BY bucket, tag_name
    ORDER BY bucket, tag_name
"""

_ALARMS_QUERY = """
    SELECT id, ts, tag_name, value, level, message, acknowledged, ack_ts
    FROM alarms
    WHERE ($1::text IS NULL OR level = $1)
      AND ($2::timestamptz IS NULL OR ts >= $2)
      AND ($3::timestamptz IS NULL OR ts < $3)
      AND ($4::boolean IS NOT TRUE OR acknowledged = FALSE)
    ORDER BY ts DESC
    LIMIT $5
"""

_ACKNOWLEDGE_ALARM_QUERY = """
    UPDATE alarms SET acknowledged = TRUE, ack_ts = now()
    WHERE id = $1 AND acknowledged = FALSE
"""

_EXPORT_QUERY = """
    SELECT ts, tag_name, value, value_text
    FROM measurements
    WHERE tag_name = ANY($1::text[]) AND ts >= $2 AND ts < $3
    ORDER BY ts
"""


class Database:
    """Асинхронный доступ к PostgreSQL для чтения (дашборд не пишет измерения сам)."""

    def __init__(self, dsn: str, min_pool_size: int, max_pool_size: int) -> None:
        self._dsn = dsn
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(
            self._dsn, min_size=self._min_pool_size, max_size=self._max_pool_size
        )
        logger.info("Подключение дашборда к PostgreSQL установлено")

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def fetch_history(
        self,
        tag_names: list[str],
        start: datetime,
        end: datetime,
        history_cfg: HistoryConfig,
    ) -> list[HistoryPoint]:
        """Возвращает историю тегов за период с автоматическим выбором агрегации."""
        if self._pool is None:
            raise RuntimeError("Database.connect() ещё не вызван")

        window_seconds = (end - start).total_seconds()
        level, bucket_s = choose_aggregation_level(window_seconds, history_cfg)

        if level is AggregationLevel.RAW:
            rows = await self._pool.fetch(_RAW_QUERY, tag_names, start, end)
        else:
            rows = await self._pool.fetch(_BUCKET_QUERY, float(bucket_s), tag_names, start, end)

        return [
            HistoryPoint(
                ts=row["bucket"],
                tag_name=row["tag_name"],
                avg=row["avg_value"],
                min=row["min_value"],
                max=row["max_value"],
                count=row["sample_count"],
            )
            for row in rows
        ]

    async def fetch_current_values(self, tag_names: list[str]) -> dict[str, CurrentValue]:
        """Последнее известное значение каждого тега (по одной строке на тег)."""
        if self._pool is None:
            raise RuntimeError("Database.connect() ещё не вызван")

        rows = await self._pool.fetch(_CURRENT_VALUES_QUERY, tag_names)
        return {
            row["tag_name"]: CurrentValue(
                tag_name=row["tag_name"],
                value=row["value"],
                value_text=row["value_text"],
                ts=row["ts"],
                quality=row["quality"],
            )
            for row in rows
        }

    async def fetch_current_alarm_levels(self, tag_names: list[str]) -> dict[str, TagAlarmState]:
        """Текущий уровень аларма по каждому тегу.

        Теги без записей в журнале алармов считаются NORMAL -- см. docstring
        TagAlarmState.
        """
        if self._pool is None:
            raise RuntimeError("Database.connect() ещё не вызван")

        rows = await self._pool.fetch(_CURRENT_ALARM_LEVELS_QUERY, tag_names)
        states = {
            row["tag_name"]: TagAlarmState(
                tag_name=row["tag_name"],
                level=row["level"],
                ts=row["ts"],
                acknowledged=row["acknowledged"],
            )
            for row in rows
        }
        for tag_name in tag_names:
            if tag_name not in states:
                states[tag_name] = TagAlarmState(
                    tag_name=tag_name, level="NORMAL", ts=None, acknowledged=None
                )
        return states

    async def fetch_alarms(
        self,
        level: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        only_unacknowledged: bool = False,
        limit: int = 500,
    ) -> list[AlarmLogEntry]:
        """Журнал алармов с фильтрами, новые сверху."""
        if self._pool is None:
            raise RuntimeError("Database.connect() ещё не вызван")

        rows = await self._pool.fetch(
            _ALARMS_QUERY, level, start, end, only_unacknowledged, limit
        )
        return [
            AlarmLogEntry(
                id=row["id"],
                ts=row["ts"],
                tag_name=row["tag_name"],
                value=row["value"],
                level=row["level"],
                message=row["message"],
                acknowledged=row["acknowledged"],
                ack_ts=row["ack_ts"],
            )
            for row in rows
        ]

    async def acknowledge_alarm(self, alarm_id: int) -> bool:
        """Квитирует аварию по id. Возвращает True, если запись была найдена и обновлена."""
        if self._pool is None:
            raise RuntimeError("Database.connect() ещё не вызван")

        result = await self._pool.execute(_ACKNOWLEDGE_ALARM_QUERY, alarm_id)
        return result.endswith(" 1")

    async def export_measurements_csv(
        self, tag_names: list[str], start: datetime, end: datetime
    ) -> AsyncIterator[str]:
        """Потоково отдаёт сырые измерения в формате timestamp,tag_name,value -- без
        загрузки всей выборки в память (используется серверный курсор asyncpg).

        Формат совпадает с тем, что пишет C-клиент на Этапе 4, чтобы результаты
        можно было сравнивать напрямую.
        """
        if self._pool is None:
            raise RuntimeError("Database.connect() ещё не вызван")

        yield "timestamp,tag_name,value\n"
        async with self._pool.acquire() as conn, conn.transaction():
            async for row in conn.cursor(_EXPORT_QUERY, tag_names, start, end):
                value = row["value"] if row["value"] is not None else row["value_text"]
                yield f"{row['ts'].isoformat()},{row['tag_name']},{value}\n"
