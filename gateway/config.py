"""Загрузка конфигурации шлюза-коллектора из YAML-файла."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from gateway.alarms import TagSetpoint

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "gateway_config.yaml"


@dataclass(frozen=True)
class OpcUaClientConfig:
    """Параметры подключения к OPC UA серверу."""

    endpoint: str
    namespace_uri: str
    subscription_period_ms: int
    reconnect_delay_s: float


@dataclass(frozen=True)
class DatabaseConfig:
    """Параметры подключения к PostgreSQL и буферизации."""

    host: str
    port: int
    database: str
    user: str
    password: str
    min_pool_size: int
    max_pool_size: int
    buffer_max_size: int
    flush_interval_s: float

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"


@dataclass(frozen=True)
class GatewayConfig:
    """Полная конфигурация шлюза-коллектора."""

    opcua: OpcUaClientConfig
    database: DatabaseConfig
    setpoints: dict[str, TagSetpoint] = field(default_factory=dict)


def _parse_setpoints(raw: dict) -> dict[str, TagSetpoint]:
    setpoints: dict[str, TagSetpoint] = {}
    for tag_name, sp_raw in (raw or {}).items():
        setpoints[tag_name] = TagSetpoint(
            warning_high=sp_raw.get("warning_high"),
            alarm_high=sp_raw.get("alarm_high"),
            warning_low=sp_raw.get("warning_low"),
            alarm_low=sp_raw.get("alarm_low"),
            hysteresis=sp_raw.get("hysteresis", 0.0),
        )
    return setpoints


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> GatewayConfig:
    """Читает YAML-конфигурацию шлюза и возвращает типизированный GatewayConfig.

    Args:
        path: путь к YAML-файлу конфигурации.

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
        opcua_cfg = OpcUaClientConfig(**raw["opcua"])
        db_cfg = DatabaseConfig(**raw["database"])
        setpoints = _parse_setpoints(raw.get("alarms", {}).get("setpoints", {}))
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Некорректная структура конфигурации {path}: {exc}") from exc

    logger.debug("Конфигурация шлюза загружена из %s", path)
    return GatewayConfig(opcua=opcua_cfg, database=db_cfg, setpoints=setpoints)
