"""Загрузка конфигурации веб-дашборда из YAML-файла."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "dashboard_config.yaml"


@dataclass(frozen=True)
class ServerConfig:
    """Параметры HTTP-сервера FastAPI/uvicorn."""

    host: str
    port: int


@dataclass(frozen=True)
class DatabaseConfig:
    """Параметры подключения к PostgreSQL."""

    host: str
    port: int
    database: str
    user: str
    password: str
    min_pool_size: int
    max_pool_size: int

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"


@dataclass(frozen=True)
class HistoryConfig:
    """Границы уровней агрегации истории по ширине запрошенного окна (в секундах)."""

    raw_max_window_s: float
    medium_max_window_s: float
    medium_bucket_s: int
    large_max_window_s: float
    large_bucket_s: int
    huge_bucket_s: int


@dataclass(frozen=True)
class DashboardConfig:
    """Полная конфигурация веб-дашборда."""

    server: ServerConfig
    database: DatabaseConfig
    history: HistoryConfig


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> DashboardConfig:
    """Читает YAML-конфигурацию дашборда и возвращает типизированный DashboardConfig.

    Raises:
        FileNotFoundError: если файл конфигурации не найден.
        ValueError: если в конфигурации отсутствуют обязательные поля.
    """
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Файл конфигурации не найден: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    try:
        server_cfg = ServerConfig(**raw["server"])
        db_cfg = DatabaseConfig(**raw["database"])
        history_cfg = HistoryConfig(**raw["history"])
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Некорректная структура конфигурации {path}: {exc}") from exc

    logger.debug("Конфигурация дашборда загружена из %s", path)
    return DashboardConfig(server=server_cfg, database=db_cfg, history=history_cfg)
