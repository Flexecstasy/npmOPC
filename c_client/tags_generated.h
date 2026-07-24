/*
 * АВТОСГЕНЕРИРОВАННЫЙ ФАЙЛ. НЕ РЕДАКТИРОВАТЬ ВРУЧНУЮ.
 *
 * Сгенерировано из config/tags.yaml скриптом tools/gen_tags_header.py.
 * Перегенерировать: python tools/gen_tags_header.py
 */
#ifndef TEST_STAND_TAGS_GENERATED_H
#define TEST_STAND_TAGS_GENERATED_H

#include <stdint.h>

typedef enum {
    TAG_TYPE_DOUBLE,
    TAG_TYPE_STRING,
    TAG_TYPE_BOOLEAN,
} TagType;

typedef struct {
    const char *name;
    uint16_t ns_index;
    uint32_t identifier;
    TagType type;
    const char *unit;
} TagDefinition;

#define TAG_COUNT 8

static const TagDefinition TAG_DEFINITIONS[TAG_COUNT] = {
    { "Temperature_Winding", 2, 2, TAG_TYPE_DOUBLE, "\u00b0C" },
    { "Temperature_Bearing", 2, 3, TAG_TYPE_DOUBLE, "\u00b0C" },
    { "Current_Phase", 2, 4, TAG_TYPE_DOUBLE, "\u0410" },
    { "Voltage", 2, 5, TAG_TYPE_DOUBLE, "\u0412" },
    { "RPM", 2, 6, TAG_TYPE_DOUBLE, "\u043e\u0431/\u043c\u0438\u043d" },
    { "Vibration", 2, 7, TAG_TYPE_DOUBLE, "\u043c\u043c/\u0441" },
    { "TestStage", 2, 8, TAG_TYPE_STRING, "" },
    { "MotorRunning", 2, 9, TAG_TYPE_BOOLEAN, "" },
};

#endif /* TEST_STAND_TAGS_GENERATED_H */
