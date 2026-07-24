"""Проверка сходимости данных между C-клиентом и Python-шлюзом (Этап 4, Часть 4).

Сравнивает CSV-выгрузку C-клиента (--subscribe --output ...) с измерениями,
которые независимо записал Python-шлюз в PostgreSQL за то же самое время.
Оба клиента подписаны на одни и те же узлы одного и того же сервера, поэтому
для одной и той же метки времени источника (SourceTimestamp) должны получать
абсолютно одинаковое значение -- это одно и то же событие записи на сервере,
разосланное всем подписчикам, а не два независимых замера физической модели.

Не входит в автоматический набор тестов (pytest): требует одновременно
запущенных сервера и шлюза, пишущих в реальном времени -- это одноразовая
проверка "вживую", а не регрессионный тест CI.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from datetime import datetime, timedelta
from pathlib import Path

import asyncpg

from gateway.config import load_config as load_gateway_config


def _parse_csv(path: Path) -> list[tuple[datetime, str, str]]:
    rows: list[tuple[datetime, str, str]] = []
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ts = datetime.fromisoformat(row["timestamp"])
            rows.append((ts, row["tag_name"], row["value"]))
    return rows


async def verify(csv_path: Path, tolerance_ms: float) -> int:
    rows = _parse_csv(csv_path)
    if not rows:
        print("CSV пуст -- нечего проверять.")
        return 1

    dsn = load_gateway_config().database.dsn
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2)

    matched = 0
    mismatched = 0
    missing = 0
    tolerance = timedelta(milliseconds=tolerance_ms)

    async with pool.acquire() as conn:
        for ts, tag_name, c_value in rows:
            row = await conn.fetchrow(
                """
                SELECT ts, value, value_text
                FROM measurements
                WHERE tag_name = $1 AND ts >= $2 AND ts <= $3
                ORDER BY abs(extract(epoch FROM (ts - $4)))
                LIMIT 1
                """,
                tag_name, ts - tolerance, ts + tolerance, ts,
            )
            if row is None:
                missing += 1
                print(
                    f"[MISSING] {tag_name} @ {ts.isoformat()} -- в БД шлюза нет записи "
                    f"в пределах {tolerance_ms} мс"
                )
                continue

            # value_text -- приоритетный источник для String/Boolean тегов (шлюз
            # дублирует Boolean и в value как 1.0/0.0 для удобства графиков --
            # но C-клиент печатает "True"/"False", поэтому сравнивать нужно
            # с value_text, если он вообще заполнен).
            db_value = row["value_text"] if row["value_text"] is not None else row["value"]
            db_value_str = f"{db_value:.6f}" if isinstance(db_value, float) else str(db_value)

            if _values_match(c_value, db_value_str):
                matched += 1
            else:
                mismatched += 1
                print(
                    f"[MISMATCH] {tag_name} @ {ts.isoformat()}: "
                    f"C-клиент={c_value!r} шлюз(ts={row['ts'].isoformat()})={db_value_str!r}"
                )

    await pool.close()

    total = matched + mismatched + missing
    print(
        f"\nИтого: {total} строк CSV, совпало {matched}, расхождений {mismatched}, "
        f"не найдено в БД {missing}"
    )
    return 0 if (mismatched == 0 and missing == 0) else 1


def _values_match(a: str, b: str) -> bool:
    try:
        return abs(float(a) - float(b)) < 1e-6
    except ValueError:
        return a == b


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Сверяет CSV-выгрузку C-клиента с измерениями шлюза в PostgreSQL"
    )
    parser.add_argument("csv_path", type=Path, help="CSV-файл, записанный C-клиентом (--output)")
    parser.add_argument(
        "--tolerance-ms", type=float, default=50.0,
        help="Допуск по времени при поиске соответствующей записи в БД, мс",
    )
    args = parser.parse_args()

    exit_code = asyncio.run(verify(args.csv_path, args.tolerance_ms))
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
