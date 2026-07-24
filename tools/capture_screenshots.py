"""Скриншоты веб-дашборда (Этап 3) для отчёта по практике.

Снимает семь кадров дашборда в headless Chromium (Playwright) с реального
работающего стенда: мнемосхему в норме и в аварии, журнал аварий до и после
квитирования, два графика (пик перегрузки и полный цикл) и раздел
истории/экспорта. Сам дашборд и его API не меняются -- скрипт только читает
их состояние и управляет браузером.

Ничего не запускает сам: сервер (Этап 1), шлюз (Этап 2) и дашборд (Этап 3)
должны быть уже подняты. Перед первым запуском один раз поставить браузер:

    pip install -r requirements.txt
    playwright install chromium

Запуск:

    python -m tools.capture_screenshots

Ожидание состояний стенда идёт опросом REST API дашборда (/api/current,
/api/alarms), а не sleep() наугад -- см. StandMonitor.wait_until(). У каждого
такого ожидания свой независимый таймаут (по умолчанию 10 минут): долгое
ожидание одного условия (например, полного цикла для графика) не тратит
бюджет времени, уже использованный для более ранних, уже готовых кадров.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from asyncua import Client
from playwright.sync_api import ConsoleMessage, Page, sync_playwright

from dashboard.config import load_config as load_dashboard_config
from gateway.config import load_config as load_gateway_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "docs" / "screenshots"

NUMERIC_TAGS = [
    "Temperature_Winding",
    "Temperature_Bearing",
    "Current_Phase",
    "Voltage",
    "RPM",
    "Vibration",
]

DEFAULT_WAIT_TIMEOUT_S = 600.0  # 10 минут -- полный цикл стенда короче (~113с), это запас на сбой
POLL_INTERVAL_S = 1.0
PROGRESS_LOG_INTERVAL_S = 30.0

CHART_WINDOW_5MIN = "300"
CHART_WINDOW_1H = "3600"
# Явно переключаем журнал аварий на период "1 час" (вместо дефолтных 24ч на
# странице): том PostgreSQL переживает перезапуски docker compose, и за
# несколько часов демонстрационных прогонов в таблице накапливаются тысячи
# строк -- полностраничный скриншот "24 часа" получается в десятки тысяч
# пикселей высотой. "1 час" даёт представительную и компактную картинку
# из алармов именно этого прогона.
ALARMS_SCREENSHOT_PERIOD = "3600"
ALARMS_SCREENSHOT_PERIOD_S = float(ALARMS_SCREENSHOT_PERIOD)
# Половина окна графика "5 минут" -- ждём столько после перехода NOMINAL->OVERLOAD,
# прежде чем снимать: тогда сам переход окажется в середине окна (start=now-300,
# end=now), а не у самого края, где его легко не заметить на скриншоте.
OVERLOAD_CENTER_WAIT_S = int(CHART_WINDOW_5MIN) / 2


class PreflightError(RuntimeError):
    """Один из трёх компонентов (сервер/шлюз/дашборд) не отвечает."""


class WaitTimeoutError(RuntimeError):
    """Нужное состояние стенда не наступило за отведённый таймаут."""


class ConsoleErrorDetected(RuntimeError):
    """В консоли браузера появилась ошибка во время съёмки."""


# -- HTTP-хелперы (без сторонних зависимостей, кроме stdlib) -----------------


def http_get_json(url: str, timeout: float = 5.0) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_json(url: str, timeout: float = 5.0) -> Any:
    req = urllib.request.Request(url, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_alarms(
    base_url: str,
    only_unacknowledged: bool = False,
    limit: int = 500,
    start: datetime | None = None,
) -> list[dict]:
    params: dict[str, str] = {"limit": str(limit)}
    if only_unacknowledged:
        params["only_unacknowledged"] = "true"
    if start is not None:
        params["start"] = start.isoformat()
    url = f"{base_url}/api/alarms?{urllib.parse.urlencode(params)}"
    return http_get_json(url)


def ack_alarm(base_url: str, alarm_id: int) -> None:
    http_post_json(f"{base_url}/api/alarms/{alarm_id}/ack")


# -- предполётная проверка компонентов ---------------------------------------


async def _probe_opcua(endpoint: str, timeout_s: float) -> None:
    client = Client(url=endpoint, timeout=timeout_s)
    async with client:
        pass


def check_opcua_server(endpoint: str, timeout_s: float = 3.0) -> None:
    try:
        asyncio.run(asyncio.wait_for(_probe_opcua(endpoint, timeout_s), timeout=timeout_s + 2))
    except Exception as exc:
        raise PreflightError(
            f"OPC UA сервер не отвечает на {endpoint} ({exc!r}).\n"
            f"Запустите: python -m opcua_server.server"
        ) from exc
    logger.info("OPC UA сервер отвечает на %s", endpoint)


def check_dashboard(base_url: str, timeout_s: float = 5.0) -> None:
    try:
        tags = http_get_json(f"{base_url}/api/tags", timeout=timeout_s)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise PreflightError(
            f"Дашборд не отвечает на {base_url} ({exc!r}).\nЗапустите: python -m dashboard.app"
        ) from exc
    if not tags:
        raise PreflightError(
            f"Дашборд на {base_url} ответил, но реестр тегов пуст -- проверьте config/tags.yaml."
        )
    logger.info("Дашборд отвечает на %s, %d тегов в реестре", base_url, len(tags))


def check_gateway_freshness(base_url: str, timeout_s: float = 5.0) -> None:
    try:
        current = http_get_json(f"{base_url}/api/current", timeout=timeout_s)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise PreflightError(
            f"Дашборд не смог отдать /api/current на {base_url} ({exc!r}).\n"
            f"Проверьте PostgreSQL (docker compose up -d postgres) и логи дашборда."
        ) from exc
    if current.get("stale", True):
        raise PreflightError(
            "Данные в БД устарели (/api/current -> stale=true) -- шлюз не пишет измерения.\n"
            "Проверьте, что запущен: python -m gateway.main, и что он подключён к "
            "PostgreSQL и к OPC UA серверу."
        )
    logger.info("Шлюз пишет свежие данные (stale=false)")


def preflight(opcua_endpoint: str, dashboard_url: str) -> None:
    check_opcua_server(opcua_endpoint)
    check_dashboard(dashboard_url)
    check_gateway_freshness(dashboard_url)


# -- опрос состояния стенда ---------------------------------------------------


@dataclass
class Snapshot:
    """Один снимок /api/current: то, что реально было на стенде в этот момент."""

    stage: str | None
    tags: dict[str, Any]
    stale: bool
    server_time: str
    fetched_at: float  # time.time() локально -- для арифметики ожиданий

    def alarm_levels(self) -> dict[str, str]:
        return {name: self.tags[name]["alarm_level"] for name in NUMERIC_TAGS if name in self.tags}

    def summary_line(self) -> str:
        def v(name: str) -> float:
            t = self.tags.get(name) or {}
            value = t.get("value")
            return value if value is not None else float("nan")

        return (
            f"stage={self.stage or '?':<8} RPM={v('RPM'):6.1f} I={v('Current_Phase'):5.1f}A "
            f"U={v('Voltage'):5.1f}V Tw={v('Temperature_Winding'):5.1f}C "
            f"Tb={v('Temperature_Bearing'):5.1f}C Vib={v('Vibration'):4.2f}mm/s"
        )


@dataclass
class CaptureRecord:
    filename: str
    path: Path
    snapshot: Snapshot


class StandMonitor:
    """Опрашивает /api/current стенда и копит таймлайн переходов стадий.

    Мнемосхема снимается по условиям на *текущем* снимке (self.latest),
    графики и журнал аварий -- по условиям на *накопленной истории*
    (self.transitions). У каждого wait_until() свой собственный таймаут,
    отсчитываемый с момента его вызова -- ожидания не делят один общий бюджет
    времени на весь скрипт.
    """

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.latest: Snapshot | None = None
        self.transitions: list[tuple[float, str]] = []
        self.overload_transition_ts: float | None = None

    def poll_once(self) -> Snapshot:
        data = http_get_json(f"{self.base_url}/api/current")
        stage = (data["tags"].get("TestStage") or {}).get("value_text")
        snap = Snapshot(
            stage=stage,
            tags=data["tags"],
            stale=data["stale"],
            server_time=data["server_time"],
            fetched_at=time.time(),
        )
        self._record_transition(snap)
        self.latest = snap
        return snap

    def _record_transition(self, snap: Snapshot) -> None:
        if snap.stage is None:
            return
        prev_stage = self.transitions[-1][1] if self.transitions else None
        if snap.stage == prev_stage:
            return
        self.transitions.append((snap.fetched_at, snap.stage))
        if prev_stage == "NOMINAL" and snap.stage == "OVERLOAD" and self.overload_transition_ts is None:
            self.overload_transition_ts = snap.fetched_at

    def full_cycle_completed(self) -> bool:
        """Между двумя вхождениями IDLE встретились все промежуточные стадии."""
        needed = {"STARTUP", "NOMINAL", "OVERLOAD", "COOLDOWN"}
        idle_indices = [i for i, (_, stage) in enumerate(self.transitions) if stage == "IDLE"]
        for a, b in zip(idle_indices, idle_indices[1:]):
            between = {stage for _, stage in self.transitions[a + 1:b]}
            if needed.issubset(between):
                return True
        return False

    def wait_until(
        self,
        predicate: Callable[[], bool],
        description: str,
        timeout_s: float = DEFAULT_WAIT_TIMEOUT_S,
        poll_interval_s: float = POLL_INTERVAL_S,
    ) -> Snapshot:
        deadline = time.monotonic() + timeout_s
        started = time.monotonic()
        last_log = 0.0
        while True:
            snap = self.poll_once()
            if predicate():
                return snap
            now = time.monotonic()
            if now - last_log >= PROGRESS_LOG_INTERVAL_S:
                logger.info(
                    "[ожидание] %s -- ещё не готово (%.0fс из %.0fс, стадия=%s)",
                    description, now - started, timeout_s, snap.stage,
                )
                last_log = now
            if now >= deadline:
                raise WaitTimeoutError(
                    f"Не дождались состояния «{description}» за {timeout_s:.0f}с. "
                    f"Последнее известное состояние: {snap.summary_line()}"
                )
            time.sleep(poll_interval_s)


# -- контроль консоли браузера -------------------------------------------------


class ConsoleWatcher:
    """Копит ошибки консоли/необработанные исключения страницы с момента открытия."""

    def __init__(self, page: Page) -> None:
        self.errors: list[str] = []
        page.on("console", self._on_console)
        page.on("pageerror", self._on_pageerror)

    def _on_console(self, msg: ConsoleMessage) -> None:
        if msg.type == "error":
            self.errors.append(f"[console] {msg.text}")

    def _on_pageerror(self, exc: object) -> None:
        self.errors.append(f"[pageerror] {exc}")

    def assert_clean(self, step: str) -> None:
        if self.errors:
            joined = "\n".join(self.errors)
            raise ConsoleErrorDetected(
                f"В консоли браузера обнаружены ошибки (шаг «{step}»), это регрессия "
                f"фронтенда, а не проблема стенда:\n{joined}"
            )


# -- DOM-условия для точной синхронизации со скриншотом ------------------------

JS_ALL_TILES_NORMAL = """
() => {
  const tiles = document.querySelectorAll('#tiles-container .tile');
  return tiles.length > 0
      && document.getElementById('stage-value').textContent === 'NOMINAL'
      && Array.from(tiles).every((t) => t.classList.contains('tile--normal'));
}
"""

JS_ANY_TILE_ALARM_OVERLOAD = """
() => {
  const tiles = document.querySelectorAll('#tiles-container .tile');
  return document.getElementById('stage-value').textContent === 'OVERLOAD'
      && Array.from(tiles).some((t) => t.classList.contains('tile--alarm'));
}
"""

JS_ALARM_ROWS_PRESENT = "() => document.querySelectorAll('#alarms-tbody .badge').length > 0"

JS_ALARM_ACK_VISIBLE = (
    "() => document.getElementById('alarms-tbody').innerText.includes('квитировано')"
)


@dataclass
class Ctx:
    page: Page
    monitor: StandMonitor
    watcher: ConsoleWatcher
    base_url: str


def _screenshot(ctx: Ctx, filename: str, dom_ready: str, dom_timeout_ms: float = 15000) -> CaptureRecord:
    ctx.page.wait_for_function(dom_ready, timeout=dom_timeout_ms)
    snap = ctx.monitor.poll_once()
    path = OUTPUT_DIR / filename
    ctx.page.screenshot(path=str(path), full_page=True)
    ctx.watcher.assert_clean(filename)
    logger.info("Снято %s (%s)", filename, snap.summary_line())
    return CaptureRecord(filename=filename, path=path, snapshot=snap)


# -- отдельные кадры ------------------------------------------------------------


def capture_mnemonic_normal(ctx: Ctx) -> CaptureRecord:
    def ready() -> bool:
        snap = ctx.monitor.latest
        return bool(
            snap and snap.stage == "NOMINAL"
            and all(level == "NORMAL" for level in snap.alarm_levels().values())
        )

    ctx.monitor.wait_until(ready, "мнемосхема: NOMINAL без активных алармов (API)")
    ctx.page.click('[data-tab="mnemonic"]')
    return _screenshot(ctx, "mnemonic_normal.png", JS_ALL_TILES_NORMAL)


def capture_mnemonic_alarm(ctx: Ctx) -> CaptureRecord:
    def ready() -> bool:
        snap = ctx.monitor.latest
        return bool(
            snap and snap.stage == "OVERLOAD"
            and any(level == "ALARM" for level in snap.alarm_levels().values())
        )

    ctx.monitor.wait_until(ready, "мнемосхема: OVERLOAD с активным ALARM (API)")
    ctx.page.click('[data-tab="mnemonic"]')
    return _screenshot(ctx, "mnemonic_alarm.png", JS_ANY_TILE_ALARM_OVERLOAD)


def capture_alarm_log(ctx: Ctx) -> CaptureRecord:
    ctx.monitor.wait_until(
        lambda: len(fetch_alarms(ctx.base_url, limit=1)) >= 1,
        "журнал аварий: минимум 1 запись (API)",
    )
    ctx.page.click('[data-tab="alarms"]')
    # Переключаем период на "1 час" -- иначе полностраничный скриншот тянет за
    # собой все алармы, накопленные БД за долгий срок жизни docker-тома
    # PostgreSQL (см. комментарий у ALARMS_SCREENSHOT_PERIOD).
    ctx.page.select_option("#alarms-period", ALARMS_SCREENSHOT_PERIOD)
    ctx.page.click("#alarms-refresh")
    return _screenshot(ctx, "alarm_log.png", JS_ALARM_ROWS_PRESENT)


def capture_alarm_log_ack(ctx: Ctx) -> CaptureRecord:
    def earliest_unacked() -> dict | None:
        # Тот же часовой срез, что сейчас отображает вкладка (её выставил
        # capture_alarm_log) -- иначе можно квитировать запись за пределами
        # видимого окна, и после квитирования она не появится в таблице,
        # а проверка DOM зависнет в ожидании текста "квитировано".
        since = datetime.now(timezone.utc) - timedelta(seconds=ALARMS_SCREENSHOT_PERIOD_S)
        alarms = fetch_alarms(ctx.base_url, only_unacknowledged=True, start=since)
        return min(alarms, key=lambda a: a["ts"]) if alarms else None

    ctx.monitor.wait_until(
        lambda: earliest_unacked() is not None,
        "журнал аварий: хотя бы одна неподтверждённая авария за последний час (API)",
    )
    target = earliest_unacked()
    assert target is not None
    logger.info(
        "Квитируем аварию id=%s тег=%s ts=%s", target["id"], target["tag_name"], target["ts"]
    )
    ack_alarm(ctx.base_url, target["id"])

    target_id = target["id"]
    ctx.monitor.wait_until(
        lambda: all(a["id"] != target_id for a in fetch_alarms(ctx.base_url, only_unacknowledged=True)),
        f"авария id={target_id} квитирована (API)",
        timeout_s=60.0,
    )

    ctx.page.click("#alarms-refresh")
    return _screenshot(ctx, "alarm_log_ack.png", JS_ALARM_ACK_VISIBLE)


def capture_chart_overload_peak(ctx: Ctx) -> CaptureRecord:
    ctx.monitor.wait_until(
        lambda: ctx.monitor.overload_transition_ts is not None,
        "график: зафиксирован переход NOMINAL->OVERLOAD (timeline)",
    )
    transition_ts = ctx.monitor.overload_transition_ts
    assert transition_ts is not None
    center_target = transition_ts + OVERLOAD_CENTER_WAIT_S
    ctx.monitor.wait_until(
        lambda: time.time() >= center_target,
        "график: выдержка, чтобы пик OVERLOAD оказался в середине окна 5 минут (timeline)",
        timeout_s=OVERLOAD_CENTER_WAIT_S + 60.0,
    )

    ctx.page.click('[data-tab="charts"]')
    ctx.page.select_option("#charts-window", CHART_WINDOW_5MIN)
    ctx.page.wait_for_load_state("networkidle", timeout=15000)
    snap = ctx.monitor.poll_once()
    path = OUTPUT_DIR / "chart_overload_peak.png"
    ctx.page.screenshot(path=str(path), full_page=True)
    ctx.watcher.assert_clean("chart_overload_peak.png")
    logger.info("Снято chart_overload_peak.png (%s)", snap.summary_line())
    return CaptureRecord(filename="chart_overload_peak.png", path=path, snapshot=snap)


def capture_chart_full_cycle(ctx: Ctx) -> CaptureRecord:
    ctx.monitor.wait_until(
        lambda: ctx.monitor.full_cycle_completed(),
        "график: полный цикл IDLE->...->IDLE зафиксирован (timeline)",
    )

    ctx.page.click('[data-tab="charts"]')
    ctx.page.select_option("#charts-window", CHART_WINDOW_1H)
    ctx.page.wait_for_load_state("networkidle", timeout=15000)
    snap = ctx.monitor.poll_once()
    path = OUTPUT_DIR / "chart_full_cycle.png"
    ctx.page.screenshot(path=str(path), full_page=True)
    ctx.watcher.assert_clean("chart_full_cycle.png")
    logger.info("Снято chart_full_cycle.png (%s)", snap.summary_line())
    return CaptureRecord(filename="chart_full_cycle.png", path=path, snapshot=snap)


def capture_export_page(ctx: Ctx) -> CaptureRecord:
    ctx.page.click('[data-tab="history"]')
    ctx.page.wait_for_selector("#panel-history.is-active", timeout=5000)
    snap = ctx.monitor.poll_once()
    path = OUTPUT_DIR / "export_page.png"
    ctx.page.screenshot(path=str(path), full_page=True)
    ctx.watcher.assert_clean("export_page.png")
    logger.info("Снято export_page.png (%s)", snap.summary_line())
    return CaptureRecord(filename="export_page.png", path=path, snapshot=snap)


CAPTURE_STEPS: list[Callable[[Ctx], CaptureRecord]] = [
    capture_mnemonic_normal,
    capture_mnemonic_alarm,
    capture_alarm_log,
    capture_alarm_log_ack,
    capture_chart_overload_peak,
    capture_chart_full_cycle,
    capture_export_page,
]


def print_summary(records: list[CaptureRecord]) -> None:
    print("\nСводка по скриншотам:\n")
    for rec in records:
        size = rec.path.stat().st_size
        print(f"  {rec.filename:<26} {size / 1024:6.1f} КБ  {rec.snapshot.summary_line()}")
    print(f"\nВсего кадров: {len(records)}, папка: {OUTPUT_DIR}")


def run(headed: bool) -> int:
    gateway_cfg = load_gateway_config()
    dashboard_cfg = load_dashboard_config()
    dashboard_host = "127.0.0.1" if dashboard_cfg.server.host == "0.0.0.0" else dashboard_cfg.server.host
    dashboard_url = f"http://{dashboard_host}:{dashboard_cfg.server.port}"

    try:
        preflight(gateway_cfg.opcua.endpoint, dashboard_url)
    except PreflightError as exc:
        logger.error(str(exc))
        return 1

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    monitor = StandMonitor(dashboard_url)
    records: list[CaptureRecord] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=not headed)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        watcher = ConsoleWatcher(page)

        try:
            page.goto(dashboard_url)
            page.wait_for_selector("#tiles-container .tile", timeout=15000)
            watcher.assert_clean("загрузка страницы")

            ctx = Ctx(page=page, monitor=monitor, watcher=watcher, base_url=dashboard_url)
            for step in CAPTURE_STEPS:
                records.append(step(ctx))
        except (WaitTimeoutError, ConsoleErrorDetected) as exc:
            logger.error(str(exc))
            return 1
        finally:
            browser.close()

    print_summary(records)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Снимает скриншоты дашборда АСУ ТП для отчёта по практике"
    )
    parser.add_argument(
        "--headed", action="store_true",
        help="запустить браузер с окном (по умолчанию headless)",
    )
    args = parser.parse_args()

    exit_code = run(headed=args.headed)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
