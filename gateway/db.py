"""Запись данных шлюза в PostgreSQL.

Измерения и события алармов сначала складываются в буфер в памяти
(`enqueue_*`, никогда не блокирует и не бросает исключение), а затем
периодически сбрасываются в БД фоновой задачей `run_flush_loop`. Если БД
недоступна, буфер продолжает копиться (до `buffer_max_size`, после чего
старые записи вытесняются новыми с предупреждением в лог) и досылается,
как только соединение восстановится.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime

import asyncpg

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Measurement:
    """Одна запись истории измерений."""

    ts: datetime
    tag_name: str
    value: float | None
    value_text: str | None
    quality: str = "Good"


@dataclass(frozen=True)
class AlarmRecord:
    """Одна запись журнала алармов (событие смены уровня)."""

    ts: datetime
    tag_name: str
    value: float
    level: str
    message: str


class Database:
    """Пул соединений с PostgreSQL и буферизация на случай её недоступности."""

    def __init__(self, dsn: str, min_pool_size: int, max_pool_size: int, buffer_max_size: int) -> None:
        self._dsn = dsn
        self._min_pool_size = min_pool_size
        self._max_pool_size = max_pool_size
        self._pool: asyncpg.Pool | None = None
        self._measurement_buffer: deque[Measurement] = deque(maxlen=buffer_max_size)
        self._alarm_buffer: deque[AlarmRecord] = deque(maxlen=buffer_max_size)

    async def start(self) -> None:
        """Пытается установить пул соединений; при неудаче работает в буферизующем режиме."""
        try:
            self._pool = await asyncpg.create_pool(
                self._dsn, min_size=self._min_pool_size, max_size=self._max_pool_size
            )
            logger.info("Подключение к PostgreSQL установлено")
        except (OSError, asyncpg.PostgresError) as exc:
            logger.warning("PostgreSQL недоступна при старте (%s), данные будут буферизоваться", exc)
            self._pool = None

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def enqueue_measurement(self, m: Measurement) -> None:
        if len(self._measurement_buffer) == self._measurement_buffer.maxlen:
            logger.warning("Буфер измерений переполнен, старейшая запись вытеснена")
        self._measurement_buffer.append(m)

    def enqueue_alarm(self, a: AlarmRecord) -> None:
        if len(self._alarm_buffer) == self._alarm_buffer.maxlen:
            logger.warning("Буфер алармов переполнен, старейшая запись вытеснена")
        self._alarm_buffer.append(a)

    @property
    def buffered_measurement_count(self) -> int:
        return len(self._measurement_buffer)

    @property
    def buffered_alarm_count(self) -> int:
        return len(self._alarm_buffer)

    async def flush(self) -> None:
        """Пытается сбросить всё содержимое буферов в БД одной транзакцией на каждый буфер."""
        if self._pool is None:
            await self._try_reconnect()
        if self._pool is None:
            return

        await self._flush_measurements()
        await self._flush_alarms()

    async def _try_reconnect(self) -> None:
        try:
            self._pool = await asyncpg.create_pool(
                self._dsn, min_size=self._min_pool_size, max_size=self._max_pool_size
            )
            logger.info("Соединение с PostgreSQL восстановлено")
        except (OSError, asyncpg.PostgresError):
            self._pool = None

    async def _flush_measurements(self) -> None:
        if not self._measurement_buffer or self._pool is None:
            return
        rows = list(self._measurement_buffer)
        try:
            async with self._pool.acquire() as conn:
                await conn.executemany(
                    "INSERT INTO measurements (ts, tag_name, value, value_text, quality) "
                    "VALUES ($1, $2, $3, $4, $5)",
                    [(m.ts, m.tag_name, m.value, m.value_text, m.quality) for m in rows],
                )
            for _ in rows:
                self._measurement_buffer.popleft()
        except (OSError, asyncpg.PostgresError) as exc:
            logger.warning("Не удалось записать измерения в БД, оставляю в буфере: %s", exc)
            self._pool = None

    async def _flush_alarms(self) -> None:
        if not self._alarm_buffer or self._pool is None:
            return
        rows = list(self._alarm_buffer)
        try:
            async with self._pool.acquire() as conn:
                await conn.executemany(
                    "INSERT INTO alarms (ts, tag_name, value, level, message) VALUES ($1, $2, $3, $4, $5)",
                    [(a.ts, a.tag_name, a.value, a.level, a.message) for a in rows],
                )
            for _ in rows:
                self._alarm_buffer.popleft()
        except (OSError, asyncpg.PostgresError) as exc:
            logger.warning("Не удалось записать алармы в БД, оставляю в буфере: %s", exc)
            self._pool = None

    async def run_flush_loop(self, interval_s: float) -> None:
        """Периодически сбрасывает буферы в БД. Работает бесконечно, пока не отменена задача.

        Любая непредвиденная ошибка внутри одной итерации логируется и не должна
        останавливать цикл -- иначе шлюз навсегда потеряет запись в БД, продолжая
        молча копить данные в буфере.
        """
        while True:
            await asyncio.sleep(interval_s)
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Непредвиденная ошибка при сбросе буферов в БД")

    async def acknowledge_alarm(self, alarm_id: int) -> bool:
        """Квитирует аварию по id. Возвращает True, если запись была найдена и обновлена."""
        if self._pool is None:
            logger.warning("Квитирование аварии id=%s невозможно: БД недоступна", alarm_id)
            return False
        result = await self._pool.execute(
            "UPDATE alarms SET acknowledged = TRUE, ack_ts = now() "
            "WHERE id = $1 AND acknowledged = FALSE",
            alarm_id,
        )
        return result.endswith(" 1")
