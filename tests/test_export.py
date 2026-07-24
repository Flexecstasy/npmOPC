"""Тесты формата CSV-экспорта истории измерений (dashboard.db.Database.export_measurements_csv).

Требует поднятой БД (как и tests/test_history_query.py) -- потоковый экспорт
использует серверный курсор asyncpg, который не имеет смысла подделывать
фейковым объектом. Пропускается, если PostgreSQL недоступна.

Формат обязан совпадать с тем, что будет писать C-клиент на Этапе 4:
timestamp,tag_name,value -- чтобы результаты обоих клиентов можно было
сравнивать напрямую.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from dashboard.config import load_config
from dashboard.db import Database

SYNTH_TAG = "__test_export_tag__"
SYNTH_STRING_TAG = "__test_export_string_tag__"


@pytest.fixture
async def db_with_sample_rows():
    dsn = load_config().database.dsn
    try:
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=2, timeout=3)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"PostgreSQL недоступна ({exc}) -- запустите docker compose up -d postgres")

    base = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    rows = [
        (base, SYNTH_TAG, 12.5, None, "Good"),
        (base + timedelta(seconds=1), SYNTH_TAG, 13.25, None, "Good"),
        (base + timedelta(seconds=2), SYNTH_STRING_TAG, None, "NOMINAL", "Good"),
    ]
    async with pool.acquire() as conn:
        await conn.executemany(
            "INSERT INTO measurements (ts, tag_name, value, value_text, quality) "
            "VALUES ($1, $2, $3, $4, $5)",
            rows,
        )

    db = Database(dsn="unused", min_pool_size=1, max_pool_size=1)
    db._pool = pool

    try:
        yield db, base
    finally:
        async with pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM measurements WHERE tag_name = ANY($1::text[])",
                [SYNTH_TAG, SYNTH_STRING_TAG],
            )
        await pool.close()


@pytest.mark.asyncio
async def test_export_header_and_row_format(db_with_sample_rows) -> None:
    db, base = db_with_sample_rows
    start = base - timedelta(seconds=1)
    end = base + timedelta(seconds=10)

    lines = [line async for line in db.export_measurements_csv([SYNTH_TAG, SYNTH_STRING_TAG], start, end)]

    assert lines[0] == "timestamp,tag_name,value\n"
    assert lines[1] == f"{base.isoformat()},{SYNTH_TAG},12.5\n"
    assert lines[2] == f"{(base + timedelta(seconds=1)).isoformat()},{SYNTH_TAG},13.25\n"
    # Строковый тег экспортируется через value_text, когда value NULL.
    assert lines[3] == f"{(base + timedelta(seconds=2)).isoformat()},{SYNTH_STRING_TAG},NOMINAL\n"
    assert len(lines) == 4


@pytest.mark.asyncio
async def test_export_filters_by_tag_and_time(db_with_sample_rows) -> None:
    db, base = db_with_sample_rows
    # Окно, покрывающее только первую строку.
    start = base
    end = base + timedelta(milliseconds=500)

    lines = [line async for line in db.export_measurements_csv([SYNTH_TAG], start, end)]

    assert lines == ["timestamp,tag_name,value\n", f"{base.isoformat()},{SYNTH_TAG},12.5\n"]


@pytest.mark.asyncio
async def test_export_empty_range_returns_only_header(db_with_sample_rows) -> None:
    db, base = db_with_sample_rows
    start = base + timedelta(hours=1)
    end = base + timedelta(hours=2)

    lines = [line async for line in db.export_measurements_csv([SYNTH_TAG], start, end)]

    assert lines == ["timestamp,tag_name,value\n"]
