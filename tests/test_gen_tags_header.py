"""Тесты генератора C-заголовка тегов (tools/gen_tags_header.py).

Ключевой тест -- ``test_committed_header_matches_registry`` -- защищает от
рассинхрона: если кто-то поменял config/tags.yaml и забыл перегенерировать
c_client/tags_generated.h, C-клиент будет молча собираться со старыми
NodeId. Тест сравнивает закоммиченный файл с тем, что генератор выдал бы
сейчас, и явно указывает перегенерировать при расхождении.
"""

from __future__ import annotations

import pytest

from registry.tags import TagDefinition
from tools.gen_tags_header import DEFAULT_OUTPUT_PATH, generate_header, load_tag_registry

SAMPLE_TAGS = [
    TagDefinition(
        name="Temperature_Winding",
        node_id="ns=2;i=2",
        ns_index=2,
        identifier=2,
        type="Double",
        unit="°C",
        description="Температура обмотки статора",
    ),
    TagDefinition(
        name="TestStage",
        node_id="ns=2;i=8",
        ns_index=2,
        identifier=8,
        type="String",
        unit="",
        description="Текущая стадия испытания",
    ),
]


def test_header_has_include_guard_and_warning() -> None:
    text = generate_header(SAMPLE_TAGS)
    assert "АВТОСГЕНЕРИРОВАННЫЙ ФАЙЛ. НЕ РЕДАКТИРОВАТЬ ВРУЧНУЮ." in text
    assert "#ifndef TEST_STAND_TAGS_GENERATED_H" in text
    assert "#define TEST_STAND_TAGS_GENERATED_H" in text
    assert text.rstrip().endswith("#endif /* TEST_STAND_TAGS_GENERATED_H */")


def test_header_contains_correct_struct_fields() -> None:
    text = generate_header(SAMPLE_TAGS)
    assert '{ "Temperature_Winding", 2, 2, TAG_TYPE_DOUBLE, "\\u00b0C" },' in text
    assert '{ "TestStage", 2, 8, TAG_TYPE_STRING, "" },' in text
    assert "#define TAG_COUNT 2" in text


def test_non_ascii_is_escaped_as_universal_character_name() -> None:
    text = generate_header(SAMPLE_TAGS)
    # Шапка-комментарий -- обычный читаемый UTF-8 текст (как и везде в проекте).
    # А вот массив TAG_DEFINITIONS -- код, где корректность не должна зависеть
    # от кодировки, в которой компилятор трактует файл: там не-ASCII обязан
    # быть экранирован как \uXXXX, а не попадать сырыми байтами.
    struct_array = text.split("static const TagDefinition TAG_DEFINITIONS", 1)[1]
    assert all(ord(ch) < 128 for ch in struct_array)
    assert "\\u00b0C" in struct_array


def test_quotes_and_backslashes_are_escaped() -> None:
    tricky = [
        TagDefinition(
            name="Weird",
            node_id="ns=2;i=99",
            ns_index=2,
            identifier=99,
            type="String",
            unit='qu"ote\\slash',
            description="",
        )
    ]
    text = generate_header(tricky)
    assert '\\"ote\\\\slash' in text


def test_committed_header_matches_registry() -> None:
    """Если это падает -- запустите: python -m tools.gen_tags_header"""
    if not DEFAULT_OUTPUT_PATH.exists():
        pytest.fail(
            f"{DEFAULT_OUTPUT_PATH} не найден -- запустите python -m tools.gen_tags_header"
        )

    committed = DEFAULT_OUTPUT_PATH.read_text(encoding="utf-8")
    expected = generate_header(load_tag_registry())

    assert committed == expected, (
        "c_client/tags_generated.h устарел относительно config/tags.yaml -- "
        "запустите: python -m tools.gen_tags_header"
    )
