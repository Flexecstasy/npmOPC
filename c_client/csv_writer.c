#include "csv_writer.h"

static void write_escaped_field(FILE *f, const char *field) {
    int needs_quotes = 0;
    const char *p;

    for (p = field; *p != '\0'; p++) {
        if (*p == ',' || *p == '"' || *p == '\n' || *p == '\r') {
            needs_quotes = 1;
            break;
        }
    }

    if (!needs_quotes) {
        fputs(field, f);
        return;
    }

    fputc('"', f);
    for (p = field; *p != '\0'; p++) {
        if (*p == '"') {
            fputc('"', f); /* удвоенная кавычка внутри поля */
        }
        fputc(*p, f);
    }
    fputc('"', f);
}

int csv_writer_open(CsvWriter *writer, const char *path) {
    writer->file = fopen(path, "w");
    if (writer->file == NULL) {
        return -1;
    }
    fputs("timestamp,tag_name,value\n", writer->file);
    return 0;
}

void csv_writer_write_row(CsvWriter *writer, const char *timestamp, const char *tag_name, const char *value) {
    write_escaped_field(writer->file, timestamp);
    fputc(',', writer->file);
    write_escaped_field(writer->file, tag_name);
    fputc(',', writer->file);
    write_escaped_field(writer->file, value);
    fputc('\n', writer->file);
}

void csv_writer_close(CsvWriter *writer) {
    if (writer->file != NULL) {
        fclose(writer->file);
        writer->file = NULL;
    }
}
