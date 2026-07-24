"""Веб-дашборд АСУ ТП испытательного стенда (Этап 3): backend на FastAPI.

Дашборд сам не пишет измерения -- только читает БД, которую наполняет
шлюз (Этап 2), и раздаёт статический фронтенд (HTML/CSS/JS без сборщиков).

Состояние (пул БД, реестр тегов, конфиг) хранится в ``app.state`` и
передаётся в обработчики через ``Request``, а не через замыкания -- так
проще добавлять новые маршруты по мере роста файла (Этапы 2.1-2.4).
"""

from __future__ import annotations

import argparse
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from dashboard.config import DashboardConfig, load_config
from dashboard.db import Database
from registry.tags import TagDefinition, load_tag_registry

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Порог "устаревших" данных: если самая свежая запись в measurements старше
# этого порога, считаем, что шлюз (Этап 2) или OPC UA сервер не отвечают.
# Существенно больше периода публикации подписки (500 мс) и периода сброса
# буфера шлюза (по умолчанию 1 с), чтобы не ловить ложные срабатывания на
# нормальной буферизации.
STALE_THRESHOLD_S = 5.0


def create_app(config_path: Path | str | None = None) -> FastAPI:
    """Собирает FastAPI-приложение дашборда."""
    config: DashboardConfig = load_config(config_path) if config_path else load_config()
    tag_defs = load_tag_registry()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(
            dsn=config.database.dsn,
            min_pool_size=config.database.min_pool_size,
            max_pool_size=config.database.max_pool_size,
        )
        await db.connect()
        app.state.db = db
        app.state.config = config
        app.state.tag_defs = tag_defs
        app.state.tags_by_name = {td.name: td for td in tag_defs}
        logger.info("Дашборд готов, %d тегов из реестра", len(tag_defs))
        yield
        await db.close()

    app = FastAPI(title="АСУ ТП испытательного стенда -- дашборд", lifespan=lifespan)

    # -- Этап 2.1: мнемосхема ------------------------------------------------

    @app.get("/api/tags")
    async def get_tags(request: Request) -> list[dict[str, Any]]:
        """Метаданные тегов из реестра -- для подписей на фронте (unit, description)."""
        defs: list[TagDefinition] = request.app.state.tag_defs
        return [
            {"name": td.name, "type": td.type, "unit": td.unit, "description": td.description}
            for td in defs
        ]

    @app.get("/api/current")
    async def get_current(request: Request) -> dict[str, Any]:
        """Текущие значения всех тегов + уровень аларма + индикатор устаревания данных."""
        db: Database = request.app.state.db
        tags_by_name: dict[str, TagDefinition] = request.app.state.tags_by_name
        tag_names = list(tags_by_name.keys())

        values = await db.fetch_current_values(tag_names)
        alarm_levels = await db.fetch_current_alarm_levels(tag_names)

        now = datetime.now(timezone.utc)
        latest_ts = max((cv.ts for cv in values.values()), default=None)
        stale = latest_ts is None or (now - latest_ts).total_seconds() > STALE_THRESHOLD_S

        tags_payload: dict[str, Any] = {}
        for name, td in tags_by_name.items():
            cv = values.get(name)
            alarm = alarm_levels.get(name)
            tags_payload[name] = {
                "value": cv.value if cv else None,
                "value_text": cv.value_text if cv else None,
                "ts": cv.ts.isoformat() if cv else None,
                "unit": td.unit,
                "description": td.description,
                "type": td.type,
                "alarm_level": alarm.level if alarm else "NORMAL",
            }

        return {
            "server_time": now.isoformat(),
            "stale": stale,
            "tags": tags_payload,
        }

    # -- Этап 2.3: графики (история с адаптивной агрегацией) ------------------

    @app.get("/api/history")
    async def get_history(
        request: Request, tags: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """История тегов за период; уровень агрегации выбирается автоматически."""
        if start >= end:
            raise HTTPException(status_code=400, detail="start должен быть раньше end")

        db: Database = request.app.state.db
        history_cfg = request.app.state.config.history
        tag_names = [t for t in tags.split(",") if t]

        points = await db.fetch_history(tag_names, start, end, history_cfg)
        return [
            {
                "ts": p.ts.isoformat(),
                "tag_name": p.tag_name,
                "avg": p.avg,
                "min": p.min,
                "max": p.max,
                "count": p.count,
            }
            for p in points
        ]

    # -- Этап 2.2: журнал аварий -----------------------------------------------

    @app.get("/api/alarms")
    async def get_alarms(
        request: Request,
        level: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        only_unacknowledged: bool = False,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Журнал алармов с фильтрами по уровню, периоду и статусу квитирования."""
        db: Database = request.app.state.db
        alarms = await db.fetch_alarms(
            level=level, start=start, end=end, only_unacknowledged=only_unacknowledged, limit=limit
        )
        return [
            {
                "id": a.id,
                "ts": a.ts.isoformat(),
                "tag_name": a.tag_name,
                "value": a.value,
                "level": a.level,
                "message": a.message,
                "acknowledged": a.acknowledged,
                "ack_ts": a.ack_ts.isoformat() if a.ack_ts else None,
            }
            for a in alarms
        ]

    @app.post("/api/alarms/{alarm_id}/ack")
    async def acknowledge_alarm(request: Request, alarm_id: int) -> dict[str, bool]:
        """Квитирует неподтверждённую аварию по id."""
        db: Database = request.app.state.db
        ok = await db.acknowledge_alarm(alarm_id)
        if not ok:
            raise HTTPException(
                status_code=404, detail="Авария не найдена или уже квитирована"
            )
        return {"acknowledged": True}

    # -- Этап 2.4: история и экспорт --------------------------------------------

    @app.get("/api/export/csv")
    async def export_csv(request: Request, tags: str, start: datetime, end: datetime):
        """Потоковая выгрузка сырых измерений в CSV (timestamp,tag_name,value)."""
        if start >= end:
            raise HTTPException(status_code=400, detail="start должен быть раньше end")

        db: Database = request.app.state.db
        tag_names = [t for t in tags.split(",") if t]
        filename = f"measurements_{start:%Y%m%d%H%M%S}_{end:%Y%m%d%H%M%S}.csv"

        return StreamingResponse(
            db.export_measurements_csv(tag_names, start, end),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # -- статика --------------------------------------------------------------

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="Веб-дашборд АСУ ТП испытательного стенда")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Путь к YAML-файлу конфигурации (по умолчанию config/dashboard_config.yaml)",
    )
    args = parser.parse_args()

    config = load_config(args.config) if args.config else load_config()
    application = create_app(args.config) if args.config else app
    uvicorn.run(application, host=config.server.host, port=config.server.port)


if __name__ == "__main__":
    main()
