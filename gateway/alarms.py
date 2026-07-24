"""Система алармов шлюза-коллектора.

Не зависит от OPC UA или БД -- может тестироваться изолированно
(см. tests/test_alarms.py). Реализует конфигурируемые уставки
(WARNING/ALARM) с гистерезисом, защищающим от "дребезга" аварий на границе
уставки: эскалация уровня происходит немедленно при пересечении границы,
а деэскалация -- только после того, как значение отступит от границы не
менее чем на величину гистерезиса.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum


class AlarmLevel(IntEnum):
    """Уровень состояния тега. Целочисленный порядок используется для сравнения тяжести."""

    NORMAL = 0
    WARNING = 1
    ALARM = 2


@dataclass(frozen=True)
class TagSetpoint:
    """Уставки одного тега.

    Достаточно задать одну из пар (warning_high/alarm_high) или
    (warning_low/alarm_low) -- в зависимости от того, что физически имеет
    смысл для тега (например, для напряжения интересна просадка -- нижние
    границы, для температуры -- перегрев -- верхние).
    """

    warning_high: float | None = None
    alarm_high: float | None = None
    warning_low: float | None = None
    alarm_low: float | None = None
    hysteresis: float = 0.0


@dataclass(frozen=True)
class AlarmEvent:
    """Событие смены уровня аларма по тегу (для записи в журнал алармов)."""

    tag_name: str
    timestamp: datetime
    value: float
    level: AlarmLevel
    message: str


def _exceeds(value: float, limit: float, is_high: bool) -> bool:
    return value > limit if is_high else value < limit


def _receded_past_hysteresis(value: float, limit: float, hysteresis: float, is_high: bool) -> bool:
    return value < limit - hysteresis if is_high else value > limit + hysteresis


def _level_for_side(
    value: float,
    warning: float | None,
    alarm: float | None,
    hysteresis: float,
    current: AlarmLevel,
    is_high: bool,
) -> AlarmLevel:
    """Вычисляет уровень для одной стороны границы (верхней или нижней) с гистерезисом."""
    if warning is None and alarm is None:
        return AlarmLevel.NORMAL

    if alarm is not None and _exceeds(value, alarm, is_high):
        return AlarmLevel.ALARM

    if current is AlarmLevel.ALARM:
        if alarm is not None and not _receded_past_hysteresis(value, alarm, hysteresis, is_high):
            return AlarmLevel.ALARM

    if warning is not None and _exceeds(value, warning, is_high):
        return AlarmLevel.WARNING

    if current in (AlarmLevel.WARNING, AlarmLevel.ALARM):
        if warning is not None and not _receded_past_hysteresis(value, warning, hysteresis, is_high):
            return AlarmLevel.WARNING

    return AlarmLevel.NORMAL


def _build_message(tag_name: str, value: float, level: AlarmLevel, sp: TagSetpoint) -> str:
    if level is AlarmLevel.NORMAL:
        return f"{tag_name}: значение {value:.2f} вернулось в норму"
    if level is AlarmLevel.ALARM:
        if sp.alarm_high is not None and value > sp.alarm_high:
            return f"{tag_name}: значение {value:.2f} превышает аварийную границу {sp.alarm_high:.2f}"
        if sp.alarm_low is not None and value < sp.alarm_low:
            return f"{tag_name}: значение {value:.2f} ниже аварийной границы {sp.alarm_low:.2f}"
        return f"{tag_name}: аварийный уровень, значение {value:.2f}"
    # WARNING
    if sp.warning_high is not None and value > sp.warning_high:
        return f"{tag_name}: значение {value:.2f} превышает предупредительную границу {sp.warning_high:.2f}"
    if sp.warning_low is not None and value < sp.warning_low:
        return f"{tag_name}: значение {value:.2f} ниже предупредительной границы {sp.warning_low:.2f}"
    return f"{tag_name}: предупредительный уровень, значение {value:.2f}"


class AlarmManager:
    """Отслеживает текущий уровень аларма по каждому тегу и генерирует события смены уровня."""

    def __init__(self, setpoints: dict[str, TagSetpoint]) -> None:
        self._setpoints = setpoints
        self._current_level: dict[str, AlarmLevel] = {tag: AlarmLevel.NORMAL for tag in setpoints}

    def current_level(self, tag_name: str) -> AlarmLevel:
        return self._current_level.get(tag_name, AlarmLevel.NORMAL)

    def evaluate(self, tag_name: str, value: float, timestamp: datetime) -> AlarmEvent | None:
        """Оценивает новое значение тега и возвращает AlarmEvent при смене уровня, иначе None."""
        sp = self._setpoints.get(tag_name)
        if sp is None:
            return None

        current = self._current_level.get(tag_name, AlarmLevel.NORMAL)

        level_high = _level_for_side(value, sp.warning_high, sp.alarm_high, sp.hysteresis, current, True)
        level_low = _level_for_side(value, sp.warning_low, sp.alarm_low, sp.hysteresis, current, False)
        new_level = max(level_high, level_low)

        if new_level == current:
            return None

        self._current_level[tag_name] = new_level
        message = _build_message(tag_name, value, new_level, sp)
        return AlarmEvent(
            tag_name=tag_name, timestamp=timestamp, value=value, level=new_level, message=message
        )
