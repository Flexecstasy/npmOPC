#include <stdio.h>
#include <string.h>

#include "value_format.h"

void format_variant_value(const UA_Variant *value, char *buffer, size_t buflen) {
    if (value == NULL || value->data == NULL || !UA_Variant_isScalar(value)) {
        (void)snprintf(buffer, buflen, "<no value>");
        return;
    }

    if (value->type == &UA_TYPES[UA_TYPES_DOUBLE]) {
        UA_Double v = *(UA_Double *)value->data;
        (void)snprintf(buffer, buflen, "%.6f", v);
    } else if (value->type == &UA_TYPES[UA_TYPES_BOOLEAN]) {
        UA_Boolean v = *(UA_Boolean *)value->data;
        (void)snprintf(buffer, buflen, "%s", v ? "True" : "False");
    } else if (value->type == &UA_TYPES[UA_TYPES_STRING]) {
        UA_String v = *(UA_String *)value->data;
        size_t n = v.length;
        if (n > buflen - 1) {
            n = buflen - 1;
        }
        memcpy(buffer, v.data, n);
        buffer[n] = '\0';
    } else {
        (void)snprintf(buffer, buflen, "<unsupported type>");
    }
}

void format_datetime_iso8601(UA_DateTime dt, char *buffer, size_t buflen) {
    UA_DateTimeStruct s = UA_DateTime_toStruct(dt);
    (void)snprintf(
        buffer, buflen, "%04d-%02d-%02dT%02d:%02d:%02d.%03d%03d+00:00",
        (int)s.year, (int)s.month, (int)s.day, (int)s.hour, (int)s.min, (int)s.sec,
        (int)s.milliSec, (int)s.microSec
    );
}
