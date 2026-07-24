"""Тесты буферизации Database при недоступности PostgreSQL (без реальной БД).

Регрессионный тест на баг: если запись измерений в БД падает и обнуляет
пул соединений, последующая попытка записать алармы в той же итерации
`flush()` не должна падать с AttributeError на `None.acquire()` -- иначе
фоновая задача `run_flush_loop` молча умирает и шлюз навсегда перестаёт
писать в БД, даже после восстановления соединения.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from gateway.db import AlarmRecord, Database, Measurement

TS = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _FailingAcquireContext:
    async def __aenter__(self):
        raise OSError("подключение недоступно (симуляция)")

    async def __aexit__(self, *_exc_info: object) -> bool:
        return False


class _FailingPool:
    """Пул, у которого acquire() всегда падает -- имитация обрыва связи с БД."""

    def acquire(self):
        return _FailingAcquireContext()


@pytest.mark.asyncio
async def test_flush_survives_measurement_failure_before_alarm_flush() -> None:
    db = Database(dsn="postgresql://unused", min_pool_size=1, max_pool_size=1, buffer_max_size=100)
    db._pool = _FailingPool()  # имитируем "подключены, но БД отвечает ошибкой"

    db.enqueue_measurement(Measurement(ts=TS, tag_name="RPM", value=1500.0, value_text=None))
    db.enqueue_alarm(AlarmRecord(ts=TS, tag_name="RPM", value=1500.0, level="WARNING", message="test"))

    # Раньше это падало с AttributeError, т.к. _flush_measurements обнулял self._pool,
    # а _flush_alarms безусловно вызывал self._pool.acquire() на None.
    await db.flush()

    assert db.buffered_measurement_count == 1
    assert db.buffered_alarm_count == 1
    assert db._pool is None


@pytest.mark.asyncio
async def test_run_flush_loop_survives_unexpected_exception(monkeypatch) -> None:
    db = Database(dsn="postgresql://unused", min_pool_size=1, max_pool_size=1, buffer_max_size=100)

    call_count = 0

    async def flaky_flush() -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("непредвиденная ошибка")

    monkeypatch.setattr(db, "flush", flaky_flush)

    task = asyncio.create_task(db.run_flush_loop(0.01))
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass

    assert call_count >= 2  # цикл пережил первое падение и продолжил работать
