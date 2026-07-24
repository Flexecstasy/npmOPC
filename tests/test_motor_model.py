"""Unit-тесты физической модели испытательного стенда (без OPC UA)."""

from __future__ import annotations

import random

import pytest

from opcua_server.config import StandConfig
from opcua_server.motor_model import MotorTestStand, Stage


def make_config(**overrides) -> StandConfig:
    """Собирает тестовую конфигурацию с короткими стадиями для быстрых тестов."""
    base = dict(
        ambient_temp_c=25.0,
        nominal_rpm=1500.0,
        nominal_current_a=45.0,
        nominal_voltage_v=380.0,
        overload_current_factor=1.6,
        startup_inrush_factor=6.0,
        startup_slip_factor=0.02,
        winding_thermal_tau_s=5.0,
        bearing_thermal_tau_s=10.0,
        winding_k_c_per_a2=0.02716,
        bearing_k_c=50.0,
        vibration_base_k=1.2,
        vibration_resonance_rpm=900.0,
        vibration_resonance_width=120.0,
        vibration_resonance_amp=4.5,
        voltage_sag_per_amp=0.35,
        measurement_noise_std=0.0,
        stage_durations_s={
            "IDLE": 2.0,
            "STARTUP": 3.0,
            "NOMINAL": 10.0,
            "OVERLOAD": 10.0,
            "COOLDOWN": 5.0,
        },
    )
    base.update(overrides)
    return StandConfig(**base)


def run_for(stand: MotorTestStand, seconds: float, dt: float = 1.0) -> None:
    steps = int(seconds / dt)
    for _ in range(steps):
        stand.update(dt)


def test_initial_state_is_idle() -> None:
    stand = MotorTestStand(make_config(), enable_noise=False)
    values = stand.get_values()
    assert stand.stage is Stage.IDLE
    assert values["TestStage"] == "IDLE"
    assert values["MotorRunning"] is False
    assert values["RPM"] == pytest.approx(0.0)
    assert values["Current_Phase"] == pytest.approx(0.0)


def test_stage_cycle_advances_in_correct_order() -> None:
    stand = MotorTestStand(make_config(), enable_noise=False)
    seen_order = [stand.stage]
    # Полный цикл IDLE->STARTUP->NOMINAL->OVERLOAD->COOLDOWN занимает 30 с,
    # прогоним чуть больше одного полного цикла.
    for _ in range(35):
        stand.update(1.0)
        if stand.stage != seen_order[-1]:
            seen_order.append(stand.stage)

    expected_prefix = [Stage.IDLE, Stage.STARTUP, Stage.NOMINAL, Stage.OVERLOAD, Stage.COOLDOWN]
    assert seen_order[: len(expected_prefix)] == expected_prefix


def test_motor_running_flag_matches_stage() -> None:
    stand = MotorTestStand(make_config(), enable_noise=False)
    run_for(stand, 2.0)  # к концу IDLE
    assert stand.get_values()["MotorRunning"] is False

    run_for(stand, 1.0)  # входим в STARTUP
    assert stand.stage is Stage.STARTUP
    assert stand.get_values()["MotorRunning"] is True


def test_rpm_reaches_nominal_during_nominal_stage() -> None:
    stand = MotorTestStand(make_config(), enable_noise=False)
    run_for(stand, 2.0 + 3.0 + 9.0)  # IDLE + STARTUP + почти вся NOMINAL
    assert stand.stage is Stage.NOMINAL
    values = stand.get_values()
    # Обороты должны заметно приблизиться к номиналу за время NOMINAL,
    # но из-за тепловой/механической инерции могут не достичь его точно.
    assert values["RPM"] == pytest.approx(1500.0, rel=0.1)


def test_current_and_temperature_rise_under_overload() -> None:
    cfg = make_config()
    stand = MotorTestStand(cfg, enable_noise=False)
    # Доходим до устоявшегося NOMINAL режима.
    run_for(stand, 2.0 + 3.0 + 9.0)
    nominal_values = stand.get_values()

    # Переходим в OVERLOAD и даём температуре прогреться.
    run_for(stand, 1.0 + 9.0)
    assert stand.stage is Stage.OVERLOAD
    overload_values = stand.get_values()

    assert overload_values["Current_Phase"] > nominal_values["Current_Phase"]
    assert overload_values["Temperature_Winding"] > nominal_values["Temperature_Winding"]
    # Ток при перегрузке должен быть близок к nominal_current * overload_factor.
    assert overload_values["Current_Phase"] == pytest.approx(
        cfg.nominal_current_a * cfg.overload_current_factor, rel=0.05
    )


def test_startup_inrush_current_exceeds_nominal() -> None:
    stand = MotorTestStand(make_config(), enable_noise=False)
    run_for(stand, 2.0)  # конец IDLE
    stand.update(0.5)  # первый шаг STARTUP -- пик броска тока
    values = stand.get_values()
    assert values["Current_Phase"] > 45.0 * 1.5  # заметно выше номинала


def test_vibration_resonance_peak_near_resonance_rpm() -> None:
    cfg = make_config(vibration_resonance_rpm=750.0, vibration_resonance_width=50.0)
    stand = MotorTestStand(cfg, enable_noise=False)
    stand._rpm = 750.0  # напрямую задаём обороты для проверки формы резонанса
    vib_at_resonance = stand._vibration_true()

    stand._rpm = 0.0
    vib_far_from_resonance = stand._vibration_true()

    assert vib_at_resonance > vib_far_from_resonance


def test_noise_disabled_is_deterministic() -> None:
    stand_a = MotorTestStand(make_config(), enable_noise=False)
    stand_b = MotorTestStand(make_config(), enable_noise=False)
    run_for(stand_a, 20.0)
    run_for(stand_b, 20.0)
    assert stand_a.get_values() == stand_b.get_values()


def test_noise_enabled_adds_variation() -> None:
    cfg = make_config(measurement_noise_std=0.05)
    rng = random.Random(42)
    stand = MotorTestStand(cfg, rng=rng, enable_noise=True)
    run_for(stand, 15.0)
    v1 = stand.get_values()["Temperature_Winding"]
    v2 = stand.get_values()["Temperature_Winding"]
    assert v1 != v2
