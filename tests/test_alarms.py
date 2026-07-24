"""Unit-тесты системы алармов шлюза-коллектора (без OPC UA и без БД)."""

from __future__ import annotations

from datetime import datetime, timezone

from gateway.alarms import AlarmLevel, AlarmManager, TagSetpoint

TS = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_no_setpoint_never_alarms() -> None:
    manager = AlarmManager({})
    assert manager.evaluate("Unknown_Tag", 99999.0, TS) is None
    assert manager.current_level("Unknown_Tag") is AlarmLevel.NORMAL


def test_escalation_to_warning_then_alarm_high_side() -> None:
    sp = TagSetpoint(warning_high=100.0, alarm_high=130.0, hysteresis=3.0)
    manager = AlarmManager({"Temperature_Winding": sp})

    assert manager.evaluate("Temperature_Winding", 50.0, TS) is None  # в норме

    event = manager.evaluate("Temperature_Winding", 105.0, TS)
    assert event is not None
    assert event.level is AlarmLevel.WARNING
    assert manager.current_level("Temperature_Winding") is AlarmLevel.WARNING

    # Дальнейший рост в пределах WARNING не порождает повторного события.
    assert manager.evaluate("Temperature_Winding", 110.0, TS) is None

    event = manager.evaluate("Temperature_Winding", 135.0, TS)
    assert event is not None
    assert event.level is AlarmLevel.ALARM
    assert "аварийную границу" in event.message


def test_hysteresis_prevents_chatter_on_deescalation() -> None:
    sp = TagSetpoint(warning_high=100.0, alarm_high=130.0, hysteresis=3.0)
    manager = AlarmManager({"Temperature_Winding": sp})

    manager.evaluate("Temperature_Winding", 135.0, TS)  # -> ALARM
    assert manager.current_level("Temperature_Winding") is AlarmLevel.ALARM

    # Чуть ниже аварийной границы, но ещё не отступило на hysteresis -- уровень должен остаться ALARM.
    assert manager.evaluate("Temperature_Winding", 128.0, TS) is None
    assert manager.current_level("Temperature_Winding") is AlarmLevel.ALARM

    # Значение прямо на границе (alarm_high - hysteresis) -- всё ещё не считается "отступившим".
    assert manager.evaluate("Temperature_Winding", 127.0, TS) is None

    # Отступило более чем на hysteresis от аварийной границы, но выше предупредительной -> WARNING.
    event = manager.evaluate("Temperature_Winding", 120.0, TS)
    assert event is not None
    assert event.level is AlarmLevel.WARNING

    # Аналогично для деэскалации WARNING -> NORMAL.
    assert manager.evaluate("Temperature_Winding", 98.0, TS) is None  # ещё не отступило от 100 на 3
    event = manager.evaluate("Temperature_Winding", 90.0, TS)
    assert event is not None
    assert event.level is AlarmLevel.NORMAL


def test_low_side_thresholds_for_voltage_sag() -> None:
    sp = TagSetpoint(warning_low=340.0, alarm_low=300.0, hysteresis=5.0)
    manager = AlarmManager({"Voltage": sp})

    assert manager.evaluate("Voltage", 380.0, TS) is None  # норма

    event = manager.evaluate("Voltage", 320.0, TS)
    assert event is not None
    assert event.level is AlarmLevel.WARNING

    event = manager.evaluate("Voltage", 290.0, TS)
    assert event is not None
    assert event.level is AlarmLevel.ALARM

    # Не отступило достаточно от аварийной границы (300 + 5 = 305).
    assert manager.evaluate("Voltage", 302.0, TS) is None

    event = manager.evaluate("Voltage", 310.0, TS)
    assert event is not None
    assert event.level is AlarmLevel.WARNING


def test_direct_jump_from_normal_to_alarm() -> None:
    sp = TagSetpoint(warning_high=60.0, alarm_high=75.0, hysteresis=2.0)
    manager = AlarmManager({"Current_Phase": sp})

    event = manager.evaluate("Current_Phase", 200.0, TS)  # пусковой бросок тока сразу выше alarm_high
    assert event is not None
    assert event.level is AlarmLevel.ALARM


def test_repeated_same_value_does_not_reemit_event() -> None:
    sp = TagSetpoint(warning_high=100.0, alarm_high=130.0, hysteresis=3.0)
    manager = AlarmManager({"Temperature_Winding": sp})

    manager.evaluate("Temperature_Winding", 105.0, TS)
    assert manager.evaluate("Temperature_Winding", 105.0, TS) is None
    assert manager.evaluate("Temperature_Winding", 106.0, TS) is None
