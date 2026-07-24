"""OPC UA сервер -- эмулятор испытательного стенда электромашин (Этап 1).

Публикует теги стенда (см. opcua_server.motor_model) как OPC UA переменные,
доступные клиентам только для чтения -- как значения с реальных датчиков.
Значения обновляются раз в секунду согласно физической модели MotorTestStand.

Узлы создаются РОВНО с NodeId из единого реестра тегов (registry/tags.py,
config/tags.yaml) -- источника истины для всех компонентов проекта. После
создания сервер сверяет фактические узлы с реестром и завершается с явной
ошибкой при любом расхождении: молчаливое расхождение здесь опасно, так как
C-клиент на Этапе 4 адресует узлы по жёстко заданному NodeId, а не по имени.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from asyncua import Server, ua
from asyncua.common.node import Node

from opcua_server.config import AppConfig, load_config
from opcua_server.motor_model import MotorTestStand
from registry.tags import TagDefinition, load_tag_registry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# Соответствие строкового типа из реестра тегов и типа данных OPC UA.
_VARIANT_TYPE_BY_NAME: dict[str, ua.VariantType] = {
    "Double": ua.VariantType.Double,
    "String": ua.VariantType.String,
    "Boolean": ua.VariantType.Boolean,
}


class TagRegistryMismatchError(RuntimeError):
    """Фактические узлы сервера разошлись с реестром тегов (config/tags.yaml)."""


def _initial_values(config: AppConfig) -> dict[str, Any]:
    return {
        "Temperature_Winding": config.stand.ambient_temp_c,
        "Temperature_Bearing": config.stand.ambient_temp_c,
        "Current_Phase": 0.0,
        "Voltage": config.stand.nominal_voltage_v,
        "RPM": 0.0,
        "Vibration": 0.0,
        "TestStage": "IDLE",
        "MotorRunning": False,
    }


async def create_tag_nodes(
    stand_obj: Node,
    ns_idx: int,
    tag_defs: list[TagDefinition],
    initial_values: dict[str, Any],
) -> dict[str, Node]:
    """Создаёт узлы всех тегов реестра РОВНО с их NodeId и сверяет результат.

    Raises:
        TagRegistryMismatchError: если фактический индекс пространства имён
            не совпадает с ns из реестра, если создание узла упало
            (например, из-за конфликта NodeId), или если созданный узел
            получил NodeId, отличный от ожидаемого реестром.
    """
    nodes: dict[str, Node] = {}

    for td in tag_defs:
        if td.ns_index != ns_idx:
            raise TagRegistryMismatchError(
                f"Тег '{td.name}': реестр (config/tags.yaml) задаёт ns={td.ns_index}, "
                f"а фактический индекс пространства имён сервера -- {ns_idx}. "
                "Обновите config/tags.yaml -- иначе клиенты с жёстко заданным NodeId "
                "(C-клиент Этапа 4) будут адресовать не те узлы."
            )

        expected_node_id = ua.NodeId(td.identifier, ns_idx)
        variant_type = _VARIANT_TYPE_BY_NAME[td.type]

        try:
            # Имя узла обязательно как ua.QualifiedName с явным ns_idx: если передать
            # bname простой строкой при явном NodeId (а не int), asyncua интерпретирует
            # её пространство имён как 0, а не ns_idx -- и клиенты, ищущие узел по
            # browse name "{idx}:{tag}" (Этап 2), перестают его находить.
            node = await stand_obj.add_variable(
                expected_node_id,
                ua.QualifiedName(td.name, ns_idx),
                initial_values[td.name],
                varianttype=variant_type,
            )
        except ua.UaError as exc:
            raise TagRegistryMismatchError(
                f"Не удалось создать узел тега '{td.name}' с NodeId {td.node_id}: {exc}. "
                "Проверьте config/tags.yaml на конфликт NodeId."
            ) from exc

        await node.set_writable(False)
        nodes[td.name] = node

    _verify_nodes_match_registry(nodes, ns_idx, tag_defs)
    return nodes


def _verify_nodes_match_registry(
    nodes: dict[str, Node], ns_idx: int, tag_defs: list[TagDefinition]
) -> None:
    for td in tag_defs:
        node = nodes.get(td.name)
        if node is None:
            raise TagRegistryMismatchError(
                f"Тег '{td.name}' есть в реестре (config/tags.yaml), но не был создан на сервере"
            )
        expected = ua.NodeId(td.identifier, ns_idx)
        if node.nodeid != expected:
            raise TagRegistryMismatchError(
                f"Тег '{td.name}': фактический NodeId ({node.nodeid.to_string()}) не совпадает "
                f"с реестром (ожидалось {td.node_id}). Проверьте config/tags.yaml."
            )


async def _setup_server(
    config: AppConfig, tag_defs: list[TagDefinition]
) -> tuple[Server, dict[str, Node], int]:
    """Создаёт и настраивает OPC UA сервер, объект TestStand и его переменные."""
    server = Server()
    await server.init()
    server.set_endpoint(config.opcua.endpoint)
    server.set_server_name("NPO Electromashina Test Stand Emulator")

    idx = await server.register_namespace(config.opcua.namespace_uri)

    objects = server.get_objects_node()
    stand_obj = await objects.add_object(idx, "TestStand")

    nodes = await create_tag_nodes(stand_obj, idx, tag_defs, _initial_values(config))

    return server, nodes, idx


def _log_node_ids(nodes: dict[str, Node]) -> None:
    logger.info("NodeId тегов OPC UA сервера (namespace %s):", "http://npo.electromashina/teststand")
    for tag_name, node in nodes.items():
        logger.info("  %-22s -> %s", tag_name, node.nodeid.to_string())


async def run_server(config_path: Path | str | None = None) -> None:
    """Запускает сервер и цикл обновления значений тегов до отмены (Ctrl+C)."""
    config: AppConfig = load_config(config_path) if config_path else load_config()
    tag_defs = load_tag_registry()

    stand = MotorTestStand(config.stand)
    server, nodes, idx = await _setup_server(config, tag_defs)
    variant_type_by_tag = {td.name: _VARIANT_TYPE_BY_NAME[td.type] for td in tag_defs}

    _log_node_ids(nodes)
    logger.info("Реестр тегов (config/tags.yaml) подтверждён: %d тегов совпадают.", len(tag_defs))

    interval = config.opcua.update_interval_sec
    logger.info("Сервер запущен на %s (namespace idx=%d)", config.opcua.endpoint, idx)
    logger.info("Период обновления тегов: %.2f с. Ctrl+C для остановки.", interval)

    async with server:
        last_time = time.monotonic()
        while True:
            await asyncio.sleep(interval)
            now = time.monotonic()
            dt = now - last_time
            last_time = now

            stand.update(dt)
            values = stand.get_values()

            for tag_name, value in values.items():
                await nodes[tag_name].write_value(value, variant_type_by_tag[tag_name])

            logger.info(
                "stage=%-8s RPM=%6.1f I=%5.1fA U=%5.1fV Tw=%5.1f°C Tb=%5.1f°C "
                "Vib=%4.2fmm/s running=%s",
                values["TestStage"],
                values["RPM"],
                values["Current_Phase"],
                values["Voltage"],
                values["Temperature_Winding"],
                values["Temperature_Bearing"],
                values["Vibration"],
                values["MotorRunning"],
            )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Эмулятор испытательного стенда электромашин (OPC UA сервер)"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Путь к YAML-файлу конфигурации (по умолчанию config/stand_config.yaml)",
    )
    args = parser.parse_args()

    try:
        asyncio.run(run_server(args.config))
    except KeyboardInterrupt:
        logger.info("Сервер остановлен пользователем (Ctrl+C).")


if __name__ == "__main__":
    main()
