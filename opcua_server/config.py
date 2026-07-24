"""Загрузка конфигурации эмулятора стенда и OPC UA сервера из YAML-файла."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "stand_config.yaml"


@dataclass(frozen=True)
class OpcUaConfig:
    """Параметры OPC UA сервера."""

    endpoint: str
    namespace_uri: str
    update_interval_sec: float


@dataclass(frozen=True)
class StandConfig:
    """Физические параметры и параметры цикла испытания стенда."""

    ambient_temp_c: float
    nominal_rpm: float
    nominal_current_a: float
    nominal_voltage_v: float
    overload_current_factor: float
    startup_inrush_factor: float
    startup_slip_factor: float
    winding_thermal_tau_s: float
    bearing_thermal_tau_s: float
    winding_k_c_per_a2: float
    bearing_k_c: float
    vibration_base_k: float
    vibration_resonance_rpm: float
    vibration_resonance_width: float
    vibration_resonance_amp: float
    voltage_sag_per_amp: float
    measurement_noise_std: float
    stage_durations_s: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class AppConfig:
    """Полная конфигурация приложения (сервер + модель стенда)."""

    opcua: OpcUaConfig
    stand: StandConfig


def load_config(path: Path | str = DEFAULT_CONFIG_PATH) -> AppConfig:
    """Читает YAML-конфигурацию и возвращает типизированный объект AppConfig.

    Args:
        path: путь к YAML-файлу конфигурации.

    Returns:
        Заполненный AppConfig.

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
        opcua_cfg = OpcUaConfig(**raw["opcua"])
        stand_cfg = StandConfig(**raw["stand"])
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Некорректная структура конфигурации {path}: {exc}") from exc

    logger.debug("Конфигурация загружена из %s", path)
    return AppConfig(opcua=opcua_cfg, stand=stand_cfg)
