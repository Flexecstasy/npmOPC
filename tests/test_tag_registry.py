"""Тесты единого реестра тегов (registry/tags.py) и его согласованности с сервером.

Ключевой тест — ``test_server_nodes_match_registry`` — прогоняет ту же
логику создания узлов, что и реальный сервер (``opcua_server.server``),
без запуска сетевого listener'а (``Server.init()`` достаточно для работы
с адресным пространством), и проверяет, что фактические NodeId совпадают
с реестром. Это защищает от ситуации, когда сервер и C-клиент (Этап 4,
адресующий узлы по жёстко заданному NodeId) расходятся.
"""

from __future__ import annotations

import pytest
import yaml
from asyncua import Server, ua

from opcua_server.server import TagRegistryMismatchError, create_tag_nodes
from registry.tags import DEFAULT_REGISTRY_PATH, TagDefinition, TagRegistryError, load_tag_registry


def test_load_real_registry_has_all_eight_tags() -> None:
    tags = load_tag_registry()
    names = {td.name for td in tags}
    assert names == {
        "Temperature_Winding",
        "Temperature_Bearing",
        "Current_Phase",
        "Voltage",
        "RPM",
        "Vibration",
        "TestStage",
        "MotorRunning",
    }
    for td in tags:
        assert td.ns_index == 2
        assert td.type in ("Double", "String", "Boolean")


def test_duplicate_tag_name_rejected(tmp_path) -> None:
    path = tmp_path / "tags.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "tags": [
                    {"name": "A", "node_id": "ns=2;i=2", "type": "Double"},
                    {"name": "A", "node_id": "ns=2;i=3", "type": "Double"},
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TagRegistryError, match="Повторяющееся имя"):
        load_tag_registry(path)


def test_duplicate_node_id_rejected(tmp_path) -> None:
    path = tmp_path / "tags.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "tags": [
                    {"name": "A", "node_id": "ns=2;i=2", "type": "Double"},
                    {"name": "B", "node_id": "ns=2;i=2", "type": "Double"},
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TagRegistryError, match="Повторяющийся node_id"):
        load_tag_registry(path)


def test_malformed_node_id_rejected(tmp_path) -> None:
    path = tmp_path / "tags.yaml"
    path.write_text(
        yaml.safe_dump({"tags": [{"name": "A", "node_id": "not-a-node-id", "type": "Double"}]}),
        encoding="utf-8",
    )
    with pytest.raises(TagRegistryError, match="некорректный формат"):
        load_tag_registry(path)


def test_unknown_type_rejected(tmp_path) -> None:
    path = tmp_path / "tags.yaml"
    path.write_text(
        yaml.safe_dump({"tags": [{"name": "A", "node_id": "ns=2;i=2", "type": "Weird"}]}),
        encoding="utf-8",
    )
    with pytest.raises(TagRegistryError, match="неизвестный тип"):
        load_tag_registry(path)


def test_inconsistent_namespace_index_rejected(tmp_path) -> None:
    path = tmp_path / "tags.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "tags": [
                    {"name": "A", "node_id": "ns=2;i=2", "type": "Double"},
                    {"name": "B", "node_id": "ns=3;i=3", "type": "Double"},
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TagRegistryError, match="один и тот же индекс"):
        load_tag_registry(path)


def test_missing_file_raises() -> None:
    with pytest.raises(FileNotFoundError):
        load_tag_registry("does/not/exist.yaml")


@pytest.mark.asyncio
async def test_server_nodes_match_registry() -> None:
    """Прогоняет реальную логику создания узлов сервера (без сети) против реестра."""
    tag_defs = load_tag_registry()
    initial_values = {
        "Temperature_Winding": 25.0,
        "Temperature_Bearing": 25.0,
        "Current_Phase": 0.0,
        "Voltage": 380.0,
        "RPM": 0.0,
        "Vibration": 0.0,
        "TestStage": "IDLE",
        "MotorRunning": False,
    }

    server = Server()
    await server.init()
    idx = await server.register_namespace("http://npo.electromashina/teststand")
    objects = server.get_objects_node()
    stand_obj = await objects.add_object(idx, "TestStand")

    nodes = await create_tag_nodes(stand_obj, idx, tag_defs, initial_values)

    assert set(nodes.keys()) == {td.name for td in tag_defs}
    for td in tag_defs:
        assert nodes[td.name].nodeid == ua.NodeId(td.identifier, idx)
        assert nodes[td.name].nodeid.to_string() == td.node_id


@pytest.mark.asyncio
async def test_created_nodes_are_findable_by_browse_name() -> None:
    """Регрессия: узлы, созданные с явным NodeId, должны оставаться доступны
    по browse name "{idx}:{tag}" -- именно так их находит gateway.opcua_client
    (client.get_child). При явном ua.NodeId в качестве nodeid и обычной строке
    в качестве bname asyncua тихо присваивает browse name пространство имён 0
    вместо ns_idx, и get_child по "{idx}:{tag}" перестаёт находить узел.
    """
    tag_defs = load_tag_registry()
    initial_values = {td.name: (0.0 if td.type == "Double" else ("" if td.type == "String" else False))
                      for td in tag_defs}

    server = Server()
    await server.init()
    idx = await server.register_namespace("http://npo.electromashina/teststand")
    objects = server.get_objects_node()
    stand_obj = await objects.add_object(idx, "TestStand")

    await create_tag_nodes(stand_obj, idx, tag_defs, initial_values)

    for td in tag_defs:
        found = await stand_obj.get_child([f"{idx}:{td.name}"])
        assert found.nodeid == ua.NodeId(td.identifier, idx)


@pytest.mark.asyncio
async def test_namespace_index_mismatch_raises_clear_error() -> None:
    """Если реестр рассинхронизирован с фактическим ns сервера, сервер должен упасть явно."""
    tag_defs = [
        TagDefinition(
            name="Temperature_Winding",
            node_id="ns=99;i=2",
            ns_index=99,
            identifier=2,
            type="Double",
            unit="°C",
            description="test",
        )
    ]

    server = Server()
    await server.init()
    idx = await server.register_namespace("http://npo.electromashina/teststand")
    objects = server.get_objects_node()
    stand_obj = await objects.add_object(idx, "TestStand")

    with pytest.raises(TagRegistryMismatchError, match="фактический индекс пространства имён"):
        await create_tag_nodes(stand_obj, idx, tag_defs, {"Temperature_Winding": 25.0})


@pytest.mark.asyncio
async def test_missing_tag_from_registry_raises_clear_error() -> None:
    """Если для тега реестра не задано начальное значение, создание узла должно упасть явно."""
    tag_defs = [
        TagDefinition(
            name="Ghost_Tag",
            node_id="ns=2;i=42",
            ns_index=2,
            identifier=42,
            type="Double",
            unit="",
            description="test",
        )
    ]

    server = Server()
    await server.init()
    idx = await server.register_namespace("http://npo.electromashina/teststand")
    objects = server.get_objects_node()
    stand_obj = await objects.add_object(idx, "TestStand")

    with pytest.raises(KeyError):
        await create_tag_nodes(stand_obj, idx, tag_defs, {})


def test_default_registry_path_points_to_config_tags_yaml() -> None:
    assert DEFAULT_REGISTRY_PATH.name == "tags.yaml"
    assert DEFAULT_REGISTRY_PATH.parent.name == "config"
