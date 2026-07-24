/* Запись CSV в формате, идентичном экспорту дашборда (Этап 3):
 * timestamp,tag_name,value -- чтобы результаты C-клиента и Python-компонентов
 * можно было сравнивать напрямую. */
#ifndef CSV_WRITER_H
#define CSV_WRITER_H

#include <stdio.h>

typedef struct {
    FILE *file;
} CsvWriter;

/* Открывает файл на запись и пишет заголовок "timestamp,tag_name,value".
 * Возвращает 0 при успехе, -1 при ошибке открытия файла. */
int csv_writer_open(CsvWriter *writer, const char *path);

/* Пишет одну строку. Поля экранируются по правилам CSV (RFC 4180): поле,
 * содержащее запятую, кавычку или перевод строки, заключается в кавычки,
 * а кавычки внутри поля удваиваются. */
void csv_writer_write_row(CsvWriter *writer, const char *timestamp, const char *tag_name, const char *value);

/* Закрывает файл, если он был открыт. Безопасно вызывать на нулевом writer->file. */
void csv_writer_close(CsvWriter *writer);

#endif /* CSV_WRITER_H */
