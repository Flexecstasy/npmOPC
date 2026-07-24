/* Форматирование значений OPC UA (UA_Variant, UA_DateTime) в строки для
 * консоли и CSV -- общее для режимов Read и Subscription. */
#ifndef VALUE_FORMAT_H
#define VALUE_FORMAT_H

#include <stddef.h>

/* open62541.h -- сторонний код: не даём его предупреждениям (например,
 * неиспользуемый параметр в инлайн-функции UA_LOCK_ASSERT, когда сборка
 * однопоточная) просачиваться в сборку с -Wall -Wextra / W4, которая
 * должна быть чистой для НАШЕГО кода. */
#if defined(_MSC_VER)
#pragma warning(push)
#pragma warning(disable : 4100)
#elif defined(__GNUC__) || defined(__clang__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif
#include "open62541.h"
#if defined(_MSC_VER)
#pragma warning(pop)
#elif defined(__GNUC__) || defined(__clang__)
#pragma GCC diagnostic pop
#endif

/* Форматирует скалярное значение (Double/String/Boolean) в buffer.
 * Boolean форматируется как "True"/"False" -- в том же виде, что пишет
 * Python-шлюз (str(bool)), для прямой сравнимости CSV-выгрузок.
 * Неизвестные/отсутствующие значения дают "<no value>"/"<unsupported type>". */
void format_variant_value(const UA_Variant *value, char *buffer, size_t buflen);

/* Форматирует UA_DateTime (100-нс тики от 1601-01-01 UTC) как ISO 8601 UTC
 * с точностью до микросекунд -- в том же формате, что datetime.isoformat()
 * в Python-компонентах проекта. */
void format_datetime_iso8601(UA_DateTime dt, char *buffer, size_t buflen);

#endif /* VALUE_FORMAT_H */
