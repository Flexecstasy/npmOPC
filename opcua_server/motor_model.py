"""Физическая модель испытательного стенда электрических машин.

Модуль не зависит от OPC UA и может тестироваться изолированно (см. tests/test_motor_model.py).

Стенд прогоняет двигатель по циклу испытаний:
    IDLE -> STARTUP -> NOMINAL -> OVERLOAD -> COOLDOWN -> IDLE -> ...

Физические зависимости, заложенные в модель:
    - ток растёт с нагрузкой; при пуске присутствует бросок пускового тока,
      затухающий по мере разгона;
    - нагрев обмотки статора -- функция от квадрата тока (закон Джоуля-Ленца)
      с тепловой инерцией (экспоненциальный выход на установившееся значение);
    - нагрев подшипника растёт от оборотов вала, с большей тепловой инерцией;
    - вибрация растёт с оборотами и имеет резонансный пик в определённом
      диапазоне оборотов (проходится при разгоне/останове);
    - напряжение питания примерно постоянно, с просадкой при броске тока;
    - поверх всех величин накладывается измерительный шум.
"""

from __future__ import annotations

import math
import random
from enum import Enum

from opcua_server.config import StandConfig


class Stage(str, Enum):
    """Стадии цикла испытания."""

    IDLE = "IDLE"
    STARTUP = "STARTUP"
    NOMINAL = "NOMINAL"
    OVERLOAD = "OVERLOAD"
    COOLDOWN = "COOLDOWN"


# Порядок смены стадий по кругу.
_STAGE_ORDER: tuple[Stage, ...] = (
    Stage.IDLE,
    Stage.STARTUP,
    Stage.NOMINAL,
    Stage.OVERLOAD,
    Stage.COOLDOWN,
)

# Механическая/электрическая постоянная времени разгона-торможения, с.
_RPM_TAU_S = 4.0
# Электрическая постоянная времени установления тока (без учёта броска), с.
_CURRENT_TAU_S = 3.0

# Масштабы измерительного шума для разных величин (используются вместе
# с относительным коэффициентом measurement_noise_std из конфигурации).
_NOISE_SCALE_TEMP_C = 50.0
_NOISE_SCALE_VIBRATION_MM_S = 8.0
_NOISE_SCALE_RPM_FACTOR = 0.3
_NOISE_SCALE_VOLTAGE_FACTOR = 0.15


def _lag_step(value: float, target: float, tau_s: float, dt: float) -> float:
    """Один шаг экспоненциального приближения value к target с постоянной tau_s."""
    if tau_s <= 0.0:
        return target
    alpha = 1.0 - math.exp(-dt / tau_s)
    return value + (target - value) * alpha


class MotorTestStand:
    """Модель испытательного стенда электромашины.

    Хранит "истинное" (безшумное) физическое состояние и на его основе
    формирует значения тегов с наложенным измерительным шумом -- как это
    делают реальные датчики.
    """

    def __init__(
        self,
        config: StandConfig,
        rng: random.Random | None = None,
        enable_noise: bool = True,
    ) -> None:
        self._cfg = config
        self._rng = rng if rng is not None else random.Random()
        self._enable_noise = enable_noise

        self.stage: Stage = Stage.IDLE
        self.stage_elapsed: float = 0.0

        # Истинное физическое состояние (без шума).
        self._rpm: float = 0.0
        # Базовая (сглаженная) составляющая тока -- без учёта пускового броска.
        self._current_base: float = 0.0
        # Полный ток (база + пусковой бросок), используется для отчётов и нагрева.
        self._current_total: float = 0.0
        self._temp_winding: float = config.ambient_temp_c
        self._temp_bearing: float = config.ambient_temp_c

    # -- публичный API -----------------------------------------------------

    def update(self, dt: float) -> None:
        """Продвигает симуляцию на dt секунд вперёд."""
        if dt <= 0.0:
            return

        self._maybe_advance_stage()

        rpm_target, current_target, inrush_extra = self._stage_targets()

        self._rpm = _lag_step(self._rpm, rpm_target, _RPM_TAU_S, dt)
        # Бросок пускового тока -- чисто переходная добавка, зависящая от времени
        # в текущей стадии; она не должна "запоминаться" в сглаженном состоянии,
        # иначе накопится и не будет затухать (баг обратной связи).
        self._current_base = _lag_step(self._current_base, current_target, _CURRENT_TAU_S, dt)
        self._current_total = self._current_base + inrush_extra

        cfg = self._cfg
        winding_target = cfg.ambient_temp_c + cfg.winding_k_c_per_a2 * self._current_total ** 2
        self._temp_winding = _lag_step(self._temp_winding, winding_target, cfg.winding_thermal_tau_s, dt)

        rpm_fraction = self._rpm / cfg.nominal_rpm if cfg.nominal_rpm > 0 else 0.0
        bearing_target = cfg.ambient_temp_c + cfg.bearing_k_c * rpm_fraction ** 2
        self._temp_bearing = _lag_step(self._temp_bearing, bearing_target, cfg.bearing_thermal_tau_s, dt)

        self.stage_elapsed += dt

    def get_values(self) -> dict[str, float | str | bool]:
        """Возвращает текущие значения всех тегов (с измерительным шумом)."""
        cfg = self._cfg

        voltage_sag = cfg.voltage_sag_per_amp * max(0.0, self._current_total - cfg.nominal_current_a)
        voltage_true = cfg.nominal_voltage_v - voltage_sag

        vibration_true = self._vibration_true()

        noise_std = cfg.measurement_noise_std
        current_noise = cfg.nominal_current_a * noise_std
        voltage_noise = cfg.nominal_voltage_v * _NOISE_SCALE_VOLTAGE_FACTOR * noise_std
        rpm_noise = cfg.nominal_rpm * _NOISE_SCALE_RPM_FACTOR * noise_std
        vibration_noise = _NOISE_SCALE_VIBRATION_MM_S * noise_std

        return {
            "Temperature_Winding": self._with_noise(self._temp_winding, _NOISE_SCALE_TEMP_C * noise_std),
            "Temperature_Bearing": self._with_noise(self._temp_bearing, _NOISE_SCALE_TEMP_C * noise_std),
            "Current_Phase": max(0.0, self._with_noise(self._current_total, current_noise)),
            "Voltage": self._with_noise(voltage_true, voltage_noise),
            "RPM": max(0.0, self._with_noise(self._rpm, rpm_noise)),
            "Vibration": max(0.0, self._with_noise(vibration_true, vibration_noise)),
            "TestStage": self.stage.value,
            "MotorRunning": self.stage in (Stage.STARTUP, Stage.NOMINAL, Stage.OVERLOAD),
        }

    # -- внутренняя механика -------------------------------------------------

    def _maybe_advance_stage(self) -> None:
        duration = self._cfg.stage_durations_s.get(self.stage.value, 0.0)
        if self.stage_elapsed >= duration:
            self._advance_stage()

    def _advance_stage(self) -> None:
        idx = _STAGE_ORDER.index(self.stage)
        self.stage = _STAGE_ORDER[(idx + 1) % len(_STAGE_ORDER)]
        self.stage_elapsed = 0.0

    def _stage_targets(self) -> tuple[float, float, float]:
        """Возвращает (target_rpm, target_current, inrush_extra_current) для текущей стадии."""
        cfg = self._cfg
        stage = self.stage

        if stage is Stage.IDLE:
            return 0.0, 0.0, 0.0

        if stage is Stage.STARTUP:
            duration = cfg.stage_durations_s.get(Stage.STARTUP.value, 8.0)
            inrush_tau = max(duration / 3.0, 0.5)
            inrush_peak = cfg.nominal_current_a * (cfg.startup_inrush_factor - 1.0)
            inrush_extra = inrush_peak * math.exp(-self.stage_elapsed / inrush_tau)
            return cfg.nominal_rpm, cfg.nominal_current_a, inrush_extra

        if stage is Stage.NOMINAL:
            return cfg.nominal_rpm, cfg.nominal_current_a, 0.0

        if stage is Stage.OVERLOAD:
            rpm_target = cfg.nominal_rpm * (1.0 - cfg.startup_slip_factor)
            current_target = cfg.nominal_current_a * cfg.overload_current_factor
            return rpm_target, current_target, 0.0

        if stage is Stage.COOLDOWN:
            return 0.0, 0.0, 0.0

        raise ValueError(f"Неизвестная стадия: {stage}")

    def _vibration_true(self) -> float:
        cfg = self._cfg
        base = cfg.vibration_base_k * (self._rpm / 1000.0)
        width = cfg.vibration_resonance_width if cfg.vibration_resonance_width > 0 else 1.0
        resonance = cfg.vibration_resonance_amp * math.exp(
            -((self._rpm - cfg.vibration_resonance_rpm) / width) ** 2
        )
        return base + resonance

    def _with_noise(self, value: float, noise_std: float) -> float:
        if not self._enable_noise or noise_std <= 0.0:
            return value
        return value + self._rng.gauss(0.0, noise_std)
