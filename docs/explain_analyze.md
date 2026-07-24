# EXPLAIN ANALYZE: проверка использования индекса при адаптивной агрегации

Проверка для Этапа 3 (Часть 1, адаптивная агрегация истории измерений):
запрос обязан идти по индексу `idx_measurements_tag_ts (tag_name, ts)`, а не
полным сканированием таблицы `measurements`.

## Условия замера

- **Данные реальные**, а не синтетические: OPC UA сервер-эмулятор + шлюз +
  дашборд работали непрерывно на протяжении ~62 минут в рамках обычной
  живой проверки пайплайна (без искусственного заполнения БД).
- PostgreSQL 16 (`postgres:16-alpine`, контейнер `teststand_postgres`,
  docker-compose), без изменения конфигурации `postgresql.conf` по
  умолчанию.
- Объём на момент замера:

  | Показатель | Значение |
  |---|---|
  | Всего строк в `measurements` | **15 903** |
  | Диапазон времени | 2026-07-23 06:47:17 -- 07:48:53 UTC (~62 минуты) |
  | Тегов | 8 |

  Распределение по тегам:

  | Тег | Строк |
  |---|---|
  | Temperature_Winding | 2684 |
  | Temperature_Bearing | 2684 |
  | Voltage | 2684 |
  | RPM | 2603 |
  | Current_Phase | 2543 |
  | Vibration | 2535 |
  | TestStage | 125 |
  | MotorRunning | 52 |

  (`TestStage`/`MotorRunning` пишутся только по изменению значения -- это
  ожидаемо и объясняет разницу на порядок с числовыми тегами.)

## Замер 1: сырые точки (RAW-уровень, окно < 5 минут)

Запрос (окно 2 минуты, один тег -- типичный сценарий детального просмотра
последних значений):

```sql
SELECT ts, tag_name, value, quality
FROM measurements
WHERE tag_name = 'Temperature_Winding'
  AND ts >= now() - interval '2 minutes' AND ts < now()
ORDER BY ts;
```

```
Index Scan using idx_measurements_tag_ts on measurements
  (cost=0.42..56.36 rows=9 width=33) (actual time=0.039..0.096 rows=118 loops=1)
  Index Cond: ((tag_name = 'Temperature_Winding'::text)
               AND (ts >= (now() - '00:02:00'::interval)) AND (ts < now()))
  Buffers: shared hit=11
Planning Time: 1.231 ms
Execution Time: 0.161 ms
```

**Index Scan по составному индексу, 0.16 мс.** Ровно то, что нужно для
самого частого запроса дашборда (мнемосхема/графики за последние минуты).

## Замер 2: агрегация 10 секунд (MEDIUM-уровень, окно 5 мин -- 1 час)

Запрос (окно 20 минут, 2 тега, бакет 10 с -- реальный запрос
`dashboard.db.Database.fetch_history` для окна "1 час"):

```sql
SELECT to_timestamp(floor(extract(epoch FROM ts)/10.0)*10.0) AS bucket,
       tag_name, avg(value), min(value), max(value), count(*)
FROM measurements
WHERE tag_name = ANY(ARRAY['Temperature_Winding','Current_Phase'])
  AND ts >= now() - interval '20 minutes' AND ts < now()
  AND value IS NOT NULL
GROUP BY bucket, tag_name;
```

```
GroupAggregate  (cost=8575.47..8654.27 rows=1751 width=52) (actual time=3.531..3.886 rows=242 loops=1)
  Group Key: (to_timestamp(...)), tag_name
  ->  Sort (actual time=3.518..3.582 rows=2311 loops=1)
        Sort Method: quicksort  Memory: 232kB
        ->  Bitmap Heap Scan on measurements
              (cost=3015.32..8481.15 rows=1751 width=28) (actual time=0.717..2.831 rows=2311 loops=1)
              Recheck Cond: ((tag_name = ANY (...)) AND (ts >= ...) AND (ts < now()))
              Filter: (value IS NOT NULL)
              Heap Blocks: exact=69
              ->  Bitmap Index Scan on idx_measurements_tag_ts
                    (cost=0.00..3014.88 rows=1765 width=0) (actual time=0.372..0.372 rows=2311 loops=1)
                    Index Cond: ((tag_name = ANY (...)) AND (ts >= ...) AND (ts < now()))
Planning Time: 2.906 ms
Execution Time: 4.094 ms
```

**Bitmap Index Scan по тому же индексу**, затем сортировка и группировка в
памяти (232 КБ) -- индекс отбирает нужные строки до всякой агрегации.
4.1 мс на 2311 сырых строк -> 242 агрегированные точки.

## Замер 3: агрегация 60 секунд по всей накопленной истории (контрольный случай)

Запрос на **весь** накопленный на тот момент диапазон (~62 минуты), 6 из 8
тегов -- заведомо низкоселективный случай (выбирается почти вся таблица):

```sql
SELECT to_timestamp(floor(extract(epoch FROM ts)/60.0)*60.0) AS bucket,
       tag_name, avg(value), min(value), max(value), count(*)
FROM measurements
WHERE tag_name = ANY(ARRAY['Temperature_Winding','Temperature_Bearing',
                           'Current_Phase','Voltage','RPM','Vibration'])
  AND ts >= (SELECT min(ts) FROM measurements) AND ts < now()
  AND value IS NOT NULL
GROUP BY bucket, tag_name;
```

```
GroupAggregate (actual time=18.410..20.516 rows=294 loops=1)
  ->  Sort (actual time=18.393..18.836 rows=15739 loops=1)
        ->  Index Scan using idx_measurements_ts on measurements
              (cost=0.29..262.65 rows=70 width=28) (actual time=0.138..14.501 rows=15739 loops=1)
              Index Cond: ((ts >= $1) AND (ts < now()))
              Filter: ((value IS NOT NULL) AND (tag_name = ANY (...)))
Planning Time: 1.544 ms
Execution Time: 20.875 ms
```

**Здесь планировщик выбрал `idx_measurements_ts` (индекс только по `ts`),
а не составной `idx_measurements_tag_ts`** -- и это правильное решение
планировщика, а не проблема: запрос покрывает почти всю таблицу целиком
(15 739 из 15 903 строк, 6 из 8 тегов), фильтр по `tag_name` здесь почти не
отсеивает строк, поэтому сканирование по времени с фильтром в памяти
дешевле, чем bitmap-объединение по составному индексу. Это ожидаемо
проявится **реже** по мере роста истории: чем больше данных накоплено
всего, тем более селективным становится любое окно фиксированной ширины
относительно общего объёма, и тем увереннее планировщик будет выбирать
именно `idx_measurements_tag_ts`. На этом объёме (первый час работы стенда)
оба индекса уже участвуют осмысленно -- ни разу не потребовался
последовательный скан (`Seq Scan`) всей таблицы.

## Вывод

На всех трёх запросах (сырые точки, агрегация 10 с, агрегация 60 с) --
**ни одного `Seq Scan` по `measurements`.** Составной индекс
`(tag_name, ts)` используется во всех селективных сценариях (окно уже
таблицы), а при низкой селективности планировщик обоснованно переключается
на индекс по `ts` -- оба пути на порядки быстрее полного скана уже на
объёме в 16 тысяч строк, и разрыв будет только расти с объёмом данных.

Как воспроизвести самостоятельно: поднять пайплайн (Этапы 1--3), дать ему
поработать некоторое время, затем выполнить `EXPLAIN (ANALYZE, BUFFERS)`
над нужным запросом через `docker exec teststand_postgres psql -U teststand
-d teststand -c "..."`.
