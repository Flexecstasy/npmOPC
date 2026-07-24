"""OPC UA клиент-часть шлюза: подписка на теги стенда из Этапа 1.

Использует встроенный в asyncua supervisor автопереподключения
(``Client(..., auto_reconnect=True)``), который следит за состоянием
транспорта и сам восстанавливает соединение и подписки при обрыве связи.
Наш собственный цикл переподключения (в gateway.main) отвечает только за
случай, когда сервер недоступен уже в момент первого подключения -- именно
тогда supervisor ещё не запущен и `connect()` бросает исключение напрямую.

Узлы ищутся по browse name (а не по жёстко заданному NodeId), поэтому
Python-шлюз не зависит от конкретных числовых идентификаторов узлов сервера
(в отличие от C-клиента на Этапе 4, которому NodeId нужны явно). Список
имён тегов берётся из единого реестра (registry/tags.py, config/tags.yaml),
а не хранится здесь отдельной копией.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from asyncua import Client
from asyncua.common.node import Node

logger = logging.getLogger(__name__)

STAND_OBJECT_NAME = "TestStand"

DataChangeCallback = Callable[[str, object, datetime], Awaitable[None]]


class _DataChangeHandler:
    """Сопоставляет уведомления об изменении данных с именами тегов и вызывает callback.

    Соответствует протоколу ``DataChangeNotificationHandlerAsync`` из
    ``asyncua.common.subscription`` структурно (по наличию метода
    ``datachange_notification``), без явного наследования.
    """

    def __init__(self, node_id_to_tag: dict[str, str], callback: DataChangeCallback) -> None:
        self._node_id_to_tag = node_id_to_tag
        self._callback = callback

    async def datachange_notification(self, node, val, data) -> None:  # noqa: ANN001 - типы из asyncua
        tag_name = self._node_id_to_tag.get(node.nodeid.to_string())
        if tag_name is None:
            return
        timestamp = data.monitored_item.Value.SourceTimestamp or datetime.now(timezone.utc)
        try:
            await self._callback(tag_name, val, timestamp)
        except Exception:
            logger.exception("Ошибка обработки изменения тега %s", tag_name)


async def resolve_tag_nodes(
    client: Client, namespace_uri: str, tag_names: list[str]
) -> dict[str, Node]:
    """Находит узлы тегов стенда по browse name под объектом TestStand.

    Args:
        tag_names: имена тегов для поиска -- обычно берутся из реестра
            (``[td.name for td in load_tag_registry()]``), а не заданы здесь.
    """
    idx = await client.get_namespace_index(namespace_uri)
    objects = client.get_objects_node()
    stand_node = await objects.get_child([f"{idx}:{STAND_OBJECT_NAME}"])

    tag_nodes: dict[str, Node] = {}
    for tag_name in tag_names:
        tag_nodes[tag_name] = await stand_node.get_child([f"{idx}:{tag_name}"])
    return tag_nodes


async def subscribe_tags(
    client: Client,
    tag_nodes: dict[str, Node],
    publishing_interval_ms: float,
    callback: DataChangeCallback,
):
    """Создаёт подписку на изменение данных всех переданных узлов тегов."""
    node_id_to_tag = {node.nodeid.to_string(): tag for tag, node in tag_nodes.items()}
    handler = _DataChangeHandler(node_id_to_tag, callback)
    subscription = await client.create_subscription(publishing_interval_ms, handler)
    await subscription.subscribe_data_change(list(tag_nodes.values()))
    return subscription
