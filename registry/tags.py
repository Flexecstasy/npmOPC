"""Единый реестр тегов OPC UA стенда -- источник истины для всех компонентов.

Не зависит от asyncua/OPC UA: хранит только имя, NodeId, тип (как строку),
единицу измерения и описание. Каждый компонент (сервер, шлюз, дашборд)
преобразует поле ``type`` в свой собственный формат (например, в
``ua.VariantType`` для asyncua) самостоятельно -- реестр остаётся
переиспользуемым и вне контекста конкретной OPC UA библиотеки.

Формат ``node_id`` -- строка ``"ns=<N>;i=<N>"`` (см. config/tags.yaml).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent.parent / "config" / "tags.yaml"

_NODE_ID_RE = re.compile(r"^ns=(\d+);i=(\d+)$")
_VALID_TYPES = ("Double", "String", "Boolean")


class TagRegistryError(ValueError):
    """Ошибка структуры или содержимого реестра тегов."""


@dataclass(frozen=True)
class TagDefinition:
    """Определение одного тега стенда."""

    name: str
    node_id: str
    ns_index: int
    identifier: int
    type: str  # "Double" | "String" | "Boolean"
    unit: str
    description: str


def _parse_node_id(tag_name: str, node_id: str) -> tuple[int, int]:
    match = _NODE_ID_RE.match(node_id.strip())
    if match is None:
        raise TagRegistryError(
            f"Тег '{tag_name}': некорректный формат node_id '{node_id}', "
            "ожидается 'ns=<N>;i=<N>'"
        )
    return int(match.group(1)), int(match.group(2))


def load_tag_registry(path: Path | str = DEFAULT_REGISTRY_PATH) -> list[TagDefinition]:
    """Читает реестр тегов из YAML и возвращает список TagDefinition (в порядке файла).

    Raises:
        FileNotFoundError: если файл реестра не найден.
        TagRegistryError: если реестр повреждён, содержит дубликаты имён/NodeId,
            неизвестный тип тега или тег с несогласованным индексом пространства имён.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Реестр тегов не найден: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    tags_raw = raw.get("tags") if isinstance(raw, dict) else None
    if not tags_raw:
        raise TagRegistryError(f"Реестр тегов {path} пуст или не содержит ключ 'tags'")

    definitions: list[TagDefinition] = []
    seen_names: set[str] = set()
    seen_node_ids: set[str] = set()

    for entry in tags_raw:
        try:
            name = entry["name"]
            node_id = entry["node_id"]
            tag_type = entry["type"]
        except (KeyError, TypeError) as exc:
            raise TagRegistryError(f"Некорректная запись реестра тегов: {entry!r} ({exc})") from exc
        unit = entry.get("unit", "") if isinstance(entry, dict) else ""
        description = entry.get("description", "") if isinstance(entry, dict) else ""

        if name in seen_names:
            raise TagRegistryError(f"Повторяющееся имя тега в реестре: {name}")
        if node_id in seen_node_ids:
            raise TagRegistryError(f"Повторяющийся node_id в реестре: {node_id} (тег {name})")
        if tag_type not in _VALID_TYPES:
            raise TagRegistryError(
                f"Тег '{name}': неизвестный тип '{tag_type}', ожидается один из {_VALID_TYPES}"
            )
        seen_names.add(name)
        seen_node_ids.add(node_id)

        ns_index, identifier = _parse_node_id(name, node_id)
        definitions.append(
            TagDefinition(
                name=name,
                node_id=node_id,
                ns_index=ns_index,
                identifier=identifier,
                type=tag_type,
                unit=unit,
                description=description,
            )
        )

    ns_indexes = {td.ns_index for td in definitions}
    if len(ns_indexes) > 1:
        raise TagRegistryError(
            f"Все теги реестра должны использовать один и тот же индекс пространства имён, "
            f"обнаружено несколько: {sorted(ns_indexes)}"
        )

    return definitions
