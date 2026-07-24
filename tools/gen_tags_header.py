"""Генератор C-заголовка тегов стенда из единого реестра (config/tags.yaml).

C-клиент (Этап 4) адресует узлы OPC UA по числовым NodeId и не должен
хранить их отдельной копией -- парсить YAML в C неоправданно, поэтому
реестр транслируется в C-заголовок этим скриптом. Сгенерированный файл
коммитится в репозиторий (чтобы клиент собирался без Python на машине
сборки) и перегенерируется вручную при изменении config/tags.yaml.

Строки (unit) экранируются как \\uXXXX (universal character name, C99),
а не как сырые байты -- так корректность не зависит от кодировки, в
которой компилятор трактует исходный файл (особенно важно для MSVC,
который без флага /utf-8 использует локальную кодовую страницу). Для
корректной трактовки \\uXXXX компилятором требуется execution charset
UTF-8 -- см. флаг /utf-8 в CMakeLists.txt.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from registry.tags import TagDefinition, load_tag_registry

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parent.parent / "c_client" / "tags_generated.h"

_TYPE_ENUM_BY_NAME = {
    "Double": "TAG_TYPE_DOUBLE",
    "String": "TAG_TYPE_STRING",
    "Boolean": "TAG_TYPE_BOOLEAN",
}

_HEADER_GUARD = "TEST_STAND_TAGS_GENERATED_H"


def _escape_c_string(value: str) -> str:
    """Экранирует строку под C string literal: непечатаемые/не-ASCII -- как \\uXXXX."""
    out: list[str] = []
    for ch in value:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif code < 0x20:
            out.append(f"\\x{code:02x}")
        elif code > 0x7E:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return "".join(out)


def _c_literal(value: str) -> str:
    return f'"{_escape_c_string(value)}"'


def generate_header(tag_defs: list[TagDefinition]) -> str:
    """Строит текст C-заголовка по списку определений тегов из реестра."""
    lines: list[str] = [
        "/*",
        " * АВТОСГЕНЕРИРОВАННЫЙ ФАЙЛ. НЕ РЕДАКТИРОВАТЬ ВРУЧНУЮ.",
        " *",
        " * Сгенерировано из config/tags.yaml скриптом tools/gen_tags_header.py.",
        " * Перегенерировать: python tools/gen_tags_header.py",
        " */",
        f"#ifndef {_HEADER_GUARD}",
        f"#define {_HEADER_GUARD}",
        "",
        "#include <stdint.h>",
        "",
        "typedef enum {",
        "    TAG_TYPE_DOUBLE,",
        "    TAG_TYPE_STRING,",
        "    TAG_TYPE_BOOLEAN,",
        "} TagType;",
        "",
        "typedef struct {",
        "    const char *name;",
        "    uint16_t ns_index;",
        "    uint32_t identifier;",
        "    TagType type;",
        "    const char *unit;",
        "} TagDefinition;",
        "",
        f"#define TAG_COUNT {len(tag_defs)}",
        "",
        "static const TagDefinition TAG_DEFINITIONS[TAG_COUNT] = {",
    ]

    for td in tag_defs:
        type_enum = _TYPE_ENUM_BY_NAME[td.type]
        lines.append(
            f"    {{ {_c_literal(td.name)}, {td.ns_index}, {td.identifier}, "
            f"{type_enum}, {_c_literal(td.unit)} }},"
        )

    lines.extend(
        [
            "};",
            "",
            f"#endif /* {_HEADER_GUARD} */",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Генерирует c_client/tags_generated.h из config/tags.yaml"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Путь для сгенерированного заголовка (по умолчанию c_client/tags_generated.h)",
    )
    args = parser.parse_args()

    tag_defs = load_tag_registry()
    header_text = generate_header(tag_defs)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(header_text, encoding="utf-8", newline="\n")
    logger.info("Сгенерирован %s (%d тегов)", args.output, len(tag_defs))


if __name__ == "__main__":
    main()
