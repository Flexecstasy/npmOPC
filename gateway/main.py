"""Шлюз-коллектор АСУ ТП (Этап 2).

Подключается к OPC UA серверу-эмулятору стенда (Этап 1) как клиент,
подписывается на изменение всех тегов, пишет историю в PostgreSQL и ведёт
систему алармов с квитированием. Устойчив к обрыву связи с OPC UA сервером
(переподключение) и к временной недоступности БД (буферизация в памяти).
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from datetime import datetime
from pathlib import Path

from asyncua import Client

from gateway.alarms import AlarmLevel, AlarmManager
from gateway.config import GatewayConfig, load_config
from gateway.db import AlarmRecord, Database, Measurement
from gateway.opcua_client import resolve_tag_nodes, subscribe_tags
from registry.tags import load_tag_registry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Внутренний протокол asyncua на INFO крайне многословен (публикует полное
# содержимое каждого пакета подписки) и заглушает собственные логи шлюза.
logging.getLogger("asyncua").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


def _to_measurement(tag_name: str, value: object, timestamp: datetime) -> tuple[Measurement, float | None]:
    """Преобразует сырое значение тега OPC UA в запись измерения.

    Возвращает саму запись и, отдельно, числовое значение для системы
    алармов (None, если тег не числовой -- TestStage/MotorRunning в алармах
    не участвуют).
    """
    if isinstance(value, bool):
        measurement = Measurement(
            ts=timestamp, tag_name=tag_name, value=1.0 if value else 0.0, value_text=str(value)
        )
        return measurement, None
    if isinstance(value, str):
        measurement = Measurement(ts=timestamp, tag_name=tag_name, value=None, value_text=value)
        return measurement, None

    numeric_value = float(value)
    measurement = Measurement(ts=timestamp, tag_name=tag_name, value=numeric_value, value_text=None)
    return measurement, numeric_value


class BenchmarkCounters:
    """Счётчики для сравнительных замеров (Этап 4, tools/benchmark.py).

    Не используется в обычной работе шлюза -- существует только чтобы дать
    ``--duration``/сравнению с C-клиентом те же метрики (число уведомлений,
    время готовности), которые печатает C-клиент.
    """

    def __init__(self) -> None:
        self.notifications = 0


def _make_data_change_callback(
    db: Database,
    alarm_manager: AlarmManager,
    write_to_db: bool,
    counters: BenchmarkCounters | None = None,
):
    async def on_data_change(tag_name: str, value: object, timestamp: datetime) -> None:
        if counters is not None:
            counters.notifications += 1

        measurement, numeric_value = _to_measurement(tag_name, value, timestamp)
        if write_to_db:
            db.enqueue_measurement(measurement)

        if numeric_value is None:
            return

        event = alarm_manager.evaluate(tag_name, numeric_value, timestamp)
        if event is None:
            return

        if write_to_db:
            db.enqueue_alarm(
                AlarmRecord(
                    ts=event.timestamp,
                    tag_name=event.tag_name,
                    value=event.value,
                    level=event.level.name,
                    message=event.message,
                )
            )
        if event.level is AlarmLevel.NORMAL:
            logger.info("НОРМАЛИЗАЦИЯ: %s", event.message)
        elif event.level is AlarmLevel.WARNING:
            logger.warning("ПРЕДУПРЕЖДЕНИЕ: %s", event.message)
        else:
            logger.error("АВАРИЯ: %s", event.message)

    return on_data_change


async def _run_opcua_session(
    config: GatewayConfig,
    db: Database,
    alarm_manager: AlarmManager,
    tag_names: list[str],
    write_to_db: bool,
    duration_s: float | None,
    counters: BenchmarkCounters | None,
) -> None:
    """Один сеанс подключения к OPC UA серверу: подписка и ожидание.

    Если duration_s задан -- ждёт ровно это время и возвращается (сеанс для
    сравнительных замеров, tools/benchmark.py). Иначе ждёт бесконечно, пока
    задачу не отменят (обычная работа шлюза) или не возникнет фатальная ошибка.
    """
    process_start = time.monotonic()
    client = Client(
        config.opcua.endpoint,
        auto_reconnect=True,
        reconnect_max_delay=max(config.opcua.reconnect_delay_s, 30.0),
    )

    async def on_connection_lost(exc: Exception) -> None:
        logger.warning("Соединение с OPC UA сервером потеряно (%s), выполняется переподключение", exc)

    client.connection_lost_callback = on_connection_lost

    async with client:
        connect_ms = (time.monotonic() - process_start) * 1000.0

        tag_nodes = await resolve_tag_nodes(client, config.opcua.namespace_uri, tag_names)
        callback = _make_data_change_callback(db, alarm_manager, write_to_db, counters)
        await subscribe_tags(client, tag_nodes, config.opcua.subscription_period_ms, callback)

        ready_ms = (time.monotonic() - process_start) * 1000.0
        logger.info(
            "Подписка на %d тегов оформлена (период публикации %d мс)",
            len(tag_nodes),
            config.opcua.subscription_period_ms,
        )
        if counters is not None:
            print(f"[METRIC] connect_time_ms={connect_ms:.3f}")
            print(f"[METRIC] ready_ms={ready_ms:.3f}")

        if duration_s is not None:
            await asyncio.sleep(duration_s)
            return

        # Соединение остаётся открытым: встроенный supervisor asyncua сам
        # восстановит связь и подписки при обрыве. Ждём бесконечно, пока
        # задачу не отменят (остановка шлюза) или не возникнет фатальная ошибка.
        await asyncio.Event().wait()


async def run_gateway(
    config_path: Path | str | None = None,
    no_db: bool = False,
    duration_s: float | None = None,
) -> None:
    config = load_config(config_path) if config_path else load_config()

    db = Database(
        dsn=config.database.dsn,
        min_pool_size=config.database.min_pool_size,
        max_pool_size=config.database.max_pool_size,
        buffer_max_size=config.database.buffer_max_size,
    )
    flush_task: asyncio.Task[None] | None = None
    if not no_db:
        await db.start()
        flush_task = asyncio.create_task(db.run_flush_loop(config.database.flush_interval_s))
    else:
        logger.warning(
            "Режим --no-db: запись в PostgreSQL отключена (только для сравнительных замеров, "
            "см. tools/benchmark.py и docs/client_comparison.md)"
        )

    alarm_manager = AlarmManager(config.setpoints)
    tag_names = [td.name for td in load_tag_registry()]

    counters = BenchmarkCounters() if duration_s is not None else None
    start = time.monotonic()

    try:
        if duration_s is not None:
            # Разовый ограниченный по времени сеанс для сравнительных замеров --
            # без бесконечного retry-цикла обычного режима работы шлюза.
            await _run_opcua_session(
                config, db, alarm_manager, tag_names, not no_db, duration_s, counters
            )
            elapsed_s = time.monotonic() - start
            assert counters is not None
            print(f"[METRIC] notifications={counters.notifications}")
            print(f"[METRIC] duration_s={elapsed_s:.3f}")
            return

        while True:
            try:
                await _run_opcua_session(config, db, alarm_manager, tag_names, not no_db, None, None)
            except Exception as exc:  # noqa: BLE001 - любая ошибка подключения должна вести к повтору
                logger.warning(
                    "Не удалось подключиться к OPC UA серверу (%s). Повтор через %.1f с",
                    exc,
                    config.opcua.reconnect_delay_s,
                )
                await asyncio.sleep(config.opcua.reconnect_delay_s)
    finally:
        if flush_task is not None:
            flush_task.cancel()
        if not no_db:
            await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Шлюз-коллектор АСУ ТП испытательного стенда")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Путь к YAML-файлу конфигурации (по умолчанию config/gateway_config.yaml)",
    )
    parser.add_argument(
        "--no-db",
        action="store_true",
        help="Не писать в PostgreSQL -- только для сравнительных замеров с C-клиентом (Этап 4)",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Остановиться через N секунд и вывести метрики -- только для сравнительных замеров",
    )
    args = parser.parse_args()

    try:
        asyncio.run(run_gateway(args.config, no_db=args.no_db, duration_s=args.duration))
    except KeyboardInterrupt:
        logger.info("Шлюз остановлен пользователем (Ctrl+C).")


if __name__ == "__main__":
    main()
