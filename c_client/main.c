/* Нативный клиент на C (open62541) -- испытательный стенд, Этап 4.
 *
 * Альтернативная клиентская реализация для сравнения с Python-шлюзом
 * (Этап 2). Подключается к тому же OPC UA серверу (Этап 1) и читает те
 * же теги, адресуя узлы по числовым NodeId из сгенерированного реестра
 * (tags_generated.h, см. tools/gen_tags_header.py) -- в отличие от
 * Python-компонентов, которые ищут узлы по browse name.
 *
 * Режимы:
 *   --read       разовый снимок всех тегов (значение, StatusCode, метка времени)
 *   --subscribe  подписка на изменения, период публикации 500 мс
 *
 * Устойчивость: если сервер недоступен при старте -- явное сообщение и
 * ненулевой код возврата (см. connect_to_server). Обрыв связи во время
 * подписки обрабатывается штатным механизмом переподключения клиента
 * open62541 (UA_ClientConfig.noReconnect по умолчанию false, см. README) --
 * наш stateCallback только логирует переходы и различает временный обрыв
 * (библиотека продолжает пытаться восстановить соединение сама) от
 * фатального (клиент "сдался" -- тогда останавливаем цикл подписки с
 * понятным сообщением, не пытаясь реализовать свой собственный retry поверх
 * уже имеющегося в библиотеке).
 */

#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "csv_writer.h"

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

#include "tags_generated.h"
#include "value_format.h"

#define DEFAULT_ENDPOINT "opc.tcp://127.0.0.1:4840"
#define SUBSCRIBE_PERIOD_MS 500.0

typedef enum {
    MODE_NONE,
    MODE_READ,
    MODE_SUBSCRIBE
} ClientMode;

typedef struct {
    ClientMode mode;
    const char *endpoint;
    const char *output_path;
    double duration_s; /* 0 = бесконечно (до Ctrl+C), только для --subscribe */
} CliArgs;

typedef struct {
    size_t tag_index;
    CsvWriter *csv;
    unsigned long long *notification_count;
} MonitorContext;

static volatile sig_atomic_t g_running = 1;

static void handle_sigint(int sig) {
    (void)sig;
    g_running = 0;
}

static void print_usage(const char *prog) {
    fprintf(stderr,
        "Использование: %s (--read | --subscribe) [опции]\n"
        "\n"
        "Режимы (обязателен один из двух):\n"
        "  --read                разовое чтение всех тегов\n"
        "  --subscribe           подписка на изменения (период публикации 500 мс)\n"
        "\n"
        "Опции:\n"
        "  --endpoint URL        адрес сервера (по умолчанию %s)\n"
        "  --duration SECONDS    длительность подписки в секундах (по умолчанию -- до Ctrl+C)\n"
        "  --output FILE         путь к CSV-файлу (timestamp,tag_name,value)\n"
        "  -h, --help            показать эту справку\n",
        prog, DEFAULT_ENDPOINT
    );
}

static int parse_args(int argc, char **argv, CliArgs *args) {
    int i;

    args->mode = MODE_NONE;
    args->endpoint = DEFAULT_ENDPOINT;
    args->output_path = NULL;
    args->duration_s = 0.0;

    for (i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--read") == 0) {
            args->mode = MODE_READ;
        } else if (strcmp(argv[i], "--subscribe") == 0) {
            args->mode = MODE_SUBSCRIBE;
        } else if (strcmp(argv[i], "--endpoint") == 0 && i + 1 < argc) {
            args->endpoint = argv[++i];
        } else if (strcmp(argv[i], "--duration") == 0 && i + 1 < argc) {
            args->duration_s = atof(argv[++i]);
        } else if (strcmp(argv[i], "--output") == 0 && i + 1 < argc) {
            args->output_path = argv[++i];
        } else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
            print_usage(argv[0]);
            exit(0);
        } else {
            fprintf(stderr, "Неизвестный или неполный аргумент: %s\n", argv[i]);
            return -1;
        }
    }

    if (args->mode == MODE_NONE) {
        fprintf(stderr, "Нужно указать ровно один режим: --read или --subscribe\n");
        return -1;
    }
    if (args->duration_s < 0.0) {
        fprintf(stderr, "--duration не может быть отрицательным\n");
        return -1;
    }
    return 0;
}

/* Подключается к серверу. При неудаче печатает понятную причину в stderr
 * и возвращает NULL -- вызывающий код должен завершиться с ненулевым кодом,
 * а не аварийно (это не баг, а недоступный сервер). */
static UA_Client *connect_to_server(const char *endpoint, double *out_connect_ms) {
    UA_Client *client = UA_Client_new();
    if (client == NULL) {
        fprintf(stderr, "Не удалось создать клиент open62541 (нехватка памяти?)\n");
        return NULL;
    }
    UA_ClientConfig_setDefault(UA_Client_getConfig(client));

    UA_DateTime start = UA_DateTime_nowMonotonic();
    UA_StatusCode retval = UA_Client_connect(client, endpoint);
    UA_DateTime elapsed = UA_DateTime_nowMonotonic() - start;
    if (out_connect_ms != NULL) {
        *out_connect_ms = (double)elapsed / (double)UA_DATETIME_MSEC;
    }

    if (retval != UA_STATUSCODE_GOOD) {
        fprintf(stderr, "Не удалось подключиться к %s: %s\n", endpoint, UA_StatusCode_name(retval));
        UA_Client_delete(client);
        return NULL;
    }
    return client;
}

static int do_read(UA_Client *client, CsvWriter *csv, UA_DateTime process_start) {
    UA_ReadValueId ids[TAG_COUNT];
    size_t i;

    for (i = 0; i < TAG_COUNT; i++) {
        UA_ReadValueId_init(&ids[i]);
        ids[i].nodeId = UA_NODEID_NUMERIC(TAG_DEFINITIONS[i].ns_index, TAG_DEFINITIONS[i].identifier);
        ids[i].attributeId = UA_ATTRIBUTEID_VALUE;
    }

    UA_ReadRequest request;
    UA_ReadRequest_init(&request);
    request.timestampsToReturn = UA_TIMESTAMPSTORETURN_SOURCE;
    request.nodesToRead = ids;
    request.nodesToReadSize = TAG_COUNT;

    UA_ReadResponse response = UA_Client_Service_read(client, request);

    if (response.responseHeader.serviceResult != UA_STATUSCODE_GOOD) {
        fprintf(stderr, "Ошибка сервиса Read: %s\n",
                UA_StatusCode_name(response.responseHeader.serviceResult));
        UA_ReadResponse_clear(&response);
        return 1;
    }
    if (response.resultsSize != TAG_COUNT) {
        fprintf(stderr, "Неожиданное число результатов Read: %lu (ожидалось %d)\n",
                (unsigned long)response.resultsSize, TAG_COUNT);
        UA_ReadResponse_clear(&response);
        return 1;
    }

    {
        double ready_ms = (double)(UA_DateTime_nowMonotonic() - process_start) / (double)UA_DATETIME_MSEC;
        printf("[METRIC] ready_ms=%.3f\n", ready_ms);
    }

    /* Заголовки таблицы -- латиницей: printf("%-Ns", ...) считает ширину по
     * байтам, а не по отображаемым символам, и на многобайтовой UTF-8
     * кириллице колонки визуально разъезжаются. */
    printf("%-22s %-14s %-24s %s\n", "Tag", "Value", "StatusCode", "SourceTimestamp");
    for (i = 0; i < TAG_COUNT; i++) {
        UA_DataValue *dv = &response.results[i];
        char ts_buf[64];
        char val_buf[256];
        const char *status_name = dv->hasStatus ? UA_StatusCode_name(dv->status) : "GOOD";

        if (dv->hasSourceTimestamp) {
            format_datetime_iso8601(dv->sourceTimestamp, ts_buf, sizeof(ts_buf));
        } else {
            (void)snprintf(ts_buf, sizeof(ts_buf), "-");
        }
        if (dv->hasValue) {
            format_variant_value(&dv->value, val_buf, sizeof(val_buf));
        } else {
            (void)snprintf(val_buf, sizeof(val_buf), "<no value>");
        }

        printf("%-22s %-14s %-24s %s\n", TAG_DEFINITIONS[i].name, val_buf, status_name, ts_buf);

        if (csv != NULL) {
            csv_writer_write_row(csv, ts_buf, TAG_DEFINITIONS[i].name, val_buf);
        }
    }

    UA_ReadResponse_clear(&response);
    return 0;
}

static void datachange_handler(
    UA_Client *client, UA_UInt32 subId, void *subContext,
    UA_UInt32 monId, void *monContext, UA_DataValue *value
) {
    (void)client;
    (void)subId;
    (void)subContext;
    (void)monId;

    MonitorContext *ctx = (MonitorContext *)monContext;
    const TagDefinition *tag = &TAG_DEFINITIONS[ctx->tag_index];
    char ts_buf[64];
    char val_buf[256];

    if (value->hasSourceTimestamp) {
        format_datetime_iso8601(value->sourceTimestamp, ts_buf, sizeof(ts_buf));
    } else {
        (void)snprintf(ts_buf, sizeof(ts_buf), "-");
    }
    if (value->hasValue) {
        format_variant_value(&value->value, val_buf, sizeof(val_buf));
    } else {
        (void)snprintf(val_buf, sizeof(val_buf), "<no value>");
    }

    printf("%s  %-22s %s\n", ts_buf, tag->name, val_buf);

    if (ctx->csv != NULL) {
        csv_writer_write_row(ctx->csv, ts_buf, tag->name, val_buf);
    }

    (*ctx->notification_count)++;
}

/* Различает временный обрыв связи (библиотека сама переподключается,
 * см. UA_ClientConfig.noReconnect) от фатального ("клиент сдался") --
 * второй случай сигнализируется через connectStatus и клиентский контекст. */
static void state_callback(
    UA_Client *client, UA_SecureChannelState channelState,
    UA_SessionState sessionState, UA_StatusCode connectStatus
) {
    if (connectStatus != UA_STATUSCODE_GOOD) {
        UA_Boolean *fatal = (UA_Boolean *)UA_Client_getContext(client);
        fprintf(stderr, "[WARN] Соединение потеряно окончательно: %s\n",
                UA_StatusCode_name(connectStatus));
        if (fatal != NULL) {
            *fatal = true;
        }
        return;
    }
    if (sessionState == UA_SESSIONSTATE_ACTIVATED) {
        fprintf(stderr, "[INFO] Сессия активна\n");
    } else if (channelState == UA_SECURECHANNELSTATE_CLOSED) {
        fprintf(stderr, "[WARN] Канал связи разорван, ожидание автопереподключения...\n");
    }
}

static int do_subscribe(UA_Client *client, double duration_s, CsvWriter *csv, UA_DateTime process_start) {
    UA_CreateSubscriptionRequest sub_request = UA_CreateSubscriptionRequest_default();
    sub_request.requestedPublishingInterval = SUBSCRIBE_PERIOD_MS;

    UA_CreateSubscriptionResponse sub_response =
        UA_Client_Subscriptions_create(client, sub_request, NULL, NULL, NULL);

    if (sub_response.responseHeader.serviceResult != UA_STATUSCODE_GOOD) {
        fprintf(stderr, "Не удалось создать подписку: %s\n",
                UA_StatusCode_name(sub_response.responseHeader.serviceResult));
        return 1;
    }

    UA_UInt32 subscription_id = sub_response.subscriptionId;
    printf("Подписка создана (id=%u, период публикации=%.0f мс)\n",
           (unsigned int)subscription_id, sub_response.revisedPublishingInterval);

    unsigned long long notification_count = 0;
    MonitorContext mon_contexts[TAG_COUNT];
    size_t created_count = 0;
    size_t i;

    for (i = 0; i < TAG_COUNT; i++) {
        UA_NodeId node_id = UA_NODEID_NUMERIC(TAG_DEFINITIONS[i].ns_index, TAG_DEFINITIONS[i].identifier);
        UA_MonitoredItemCreateRequest item_request = UA_MonitoredItemCreateRequest_default(node_id);
        item_request.requestedParameters.samplingInterval = SUBSCRIBE_PERIOD_MS;

        mon_contexts[i].tag_index = i;
        mon_contexts[i].csv = csv;
        mon_contexts[i].notification_count = &notification_count;

        UA_MonitoredItemCreateResult result = UA_Client_MonitoredItems_createDataChange(
            client, subscription_id, UA_TIMESTAMPSTORETURN_SOURCE, item_request,
            &mon_contexts[i], datachange_handler, NULL
        );

        if (result.statusCode != UA_STATUSCODE_GOOD) {
            fprintf(stderr, "Не удалось подписаться на тег '%s': %s\n",
                    TAG_DEFINITIONS[i].name, UA_StatusCode_name(result.statusCode));
            continue;
        }
        created_count++;
    }

    if (created_count == 0) {
        fprintf(stderr, "Не удалось создать ни одного элемента мониторинга\n");
        (void)UA_Client_Subscriptions_deleteSingle(client, subscription_id);
        return 1;
    }
    printf("Подписка на %lu из %d тегов оформлена. Ctrl+C для остановки.\n",
           (unsigned long)created_count, TAG_COUNT);

    {
        double ready_ms = (double)(UA_DateTime_nowMonotonic() - process_start) / (double)UA_DATETIME_MSEC;
        printf("[METRIC] ready_ms=%.3f\n", ready_ms);
    }

    UA_Boolean fatal_disconnect = false;
    UA_Client_getConfig(client)->clientContext = &fatal_disconnect;
    UA_Client_getConfig(client)->stateCallback = state_callback;

    /* КРИТИЧНО: UA_Client_run_iterate возвращается сразу при наличии
     * событий, а не по истечении переданного таймаута -- отсчитывать
     * длительность числом итераций нельзя (проверено на практике: так
     * "8 секунд" отрабатывали за 2). Длительность меряется реальным
     * временем через UA_DateTime_nowMonotonic(). */
    UA_DateTime start = UA_DateTime_nowMonotonic();
    UA_DateTime deadline = 0;
    if (duration_s > 0.0) {
        deadline = start + (UA_DateTime)(duration_s * (double)UA_DATETIME_SEC);
    }

    while (g_running && !fatal_disconnect) {
        UA_StatusCode retval = UA_Client_run_iterate(client, 100);
        if (retval != UA_STATUSCODE_GOOD && retval != UA_STATUSCODE_GOODNONCRITICALTIMEOUT) {
            fprintf(stderr, "Ошибка в цикле обработки: %s\n", UA_StatusCode_name(retval));
            break;
        }
        if (deadline != 0 && UA_DateTime_nowMonotonic() >= deadline) {
            break;
        }
    }

    UA_DateTime elapsed = UA_DateTime_nowMonotonic() - start;
    double elapsed_s = (double)elapsed / (double)UA_DATETIME_SEC;

    printf("Остановка подписки. Получено уведомлений: %llu за %.2f с\n",
           notification_count, elapsed_s);
    printf("[METRIC] notifications=%llu\n", notification_count);
    printf("[METRIC] duration_s=%.3f\n", elapsed_s);

    (void)UA_Client_Subscriptions_deleteSingle(client, subscription_id);
    return 0;
}

int main(int argc, char **argv) {
    CliArgs args;
    if (parse_args(argc, argv, &args) != 0) {
        print_usage(argv[0]);
        return 2;
    }

    signal(SIGINT, handle_sigint);

    UA_DateTime process_start = UA_DateTime_nowMonotonic();

    double connect_ms = 0.0;
    UA_Client *client = connect_to_server(args.endpoint, &connect_ms);
    if (client == NULL) {
        return 1; /* сообщение уже выведено connect_to_server */
    }
    printf("Подключено к %s за %.2f мс\n", args.endpoint, connect_ms);
    printf("[METRIC] connect_time_ms=%.3f\n", connect_ms);

    CsvWriter csv;
    CsvWriter *csv_ptr = NULL;
    if (args.output_path != NULL) {
        if (csv_writer_open(&csv, args.output_path) != 0) {
            fprintf(stderr, "Не удалось открыть файл для записи: %s\n", args.output_path);
            UA_Client_disconnect(client);
            UA_Client_delete(client);
            return 1;
        }
        csv_ptr = &csv;
    }

    int result;
    if (args.mode == MODE_READ) {
        result = do_read(client, csv_ptr, process_start);
    } else {
        result = do_subscribe(client, args.duration_s, csv_ptr, process_start);
    }

    if (csv_ptr != NULL) {
        csv_writer_close(csv_ptr);
    }

    UA_Client_disconnect(client);
    UA_Client_delete(client);

    return result;
}
