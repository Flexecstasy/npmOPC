"""Сравнительный замер C-клиента (open62541) и Python-шлюза (Этап 2) -- Этап 4.

Методика (полное описание и честный разбор результатов -- в
docs/client_comparison.md):

- оба клиента подписываются на все 8 тегов, период публикации 500 мс;
- одинаковая длительность наблюдения (по умолчанию 60 с);
- клиенты запускаются НЕ одновременно, а последовательно -- иначе они
  конкурируют за сервер и CPU, и замеры искажаются;
- Python-шлюз замеряется в режиме ``--no-db`` (без записи в PostgreSQL) --
  иначе сравнивались бы не клиентские библиотеки, а разный объём работы
  (запись в БД -- это стоимость шлюза как системы, а не клиента как такового);
- каждый замер прогоняется несколько раз (по умолчанию 3), в таблицу идёт
  медиана, а не среднее -- устойчивее к редким выбросам (например, первый
  прогон может быть медленнее из-за прогрева файлового кэша ОС).
"""

from __future__ import annotations

import argparse
import logging
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_METRIC_RE = re.compile(r"^\[METRIC\]\s*(\w+)=([\d.]+)\s*$")
_PAUSE_BETWEEN_RUNS_S = 2.0


@dataclass
class RunResult:
    """Метрики одного прогона одного клиента."""

    connect_time_ms: float | None = None
    ready_ms: float | None = None
    notifications: float | None = None
    duration_s: float | None = None
    peak_rss_mb: float | None = None
    avg_cpu_percent: float | None = None


def _parse_metrics(output: str) -> dict[str, float]:
    metrics: dict[str, float] = {}
    for line in output.splitlines():
        match = _METRIC_RE.match(line.strip())
        if match:
            metrics[match.group(1)] = float(match.group(2))
    return metrics


def _run_and_monitor(cmd: list[str], cwd: Path, poll_interval_s: float = 0.2) -> RunResult:
    """Запускает команду, снимает пиковый RSS и среднюю загрузку CPU, парсит [METRIC]-строки вывода.

    Вывод перенаправляется в временный файл, а не в subprocess.PIPE: оба
    клиента (особенно C -- собственный лог open62541 плюс строка на каждое
    уведомление) печатают достаточно, чтобы заполнить буфер пайпа и
    заблокировать дочерний процесс на записи, пока мы не прочитаем вывод --
    а мы читаем его только после выхода из цикла опроса. Файл снимает эту
    классическую дедлок-ловушку subprocess.
    """
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as out_file:
        proc = psutil.Popen(cmd, cwd=str(cwd), stdout=out_file, stderr=subprocess.STDOUT)

        peak_rss = 0
        cpu_samples: list[float] = []
        proc.cpu_percent()  # первый вызов psutil всегда возвращает 0.0 -- прогрев счётчика

        while proc.poll() is None:
            try:
                peak_rss = max(peak_rss, proc.memory_info().rss)
                cpu_samples.append(proc.cpu_percent())
            except psutil.NoSuchProcess:
                break
            time.sleep(poll_interval_s)

        proc.wait()
        out_file.seek(0)
        stdout = out_file.read()

    metrics = _parse_metrics(stdout or "")

    if "notifications" not in metrics:
        logger.warning(
            "Не удалось найти метрики [METRIC] в выводе команды (код возврата %s): %s",
            proc.returncode, " ".join(cmd),
        )
        logger.warning("Вывод команды:\n%s", stdout)

    return RunResult(
        connect_time_ms=metrics.get("connect_time_ms"),
        ready_ms=metrics.get("ready_ms"),
        notifications=metrics.get("notifications"),
        duration_s=metrics.get("duration_s"),
        peak_rss_mb=(peak_rss / (1024 * 1024)) if peak_rss else None,
        avg_cpu_percent=statistics.mean(cpu_samples) if cpu_samples else None,
    )


def _median(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return statistics.median(clean) if clean else None


def run_benchmark(
    c_client_path: Path, endpoint: str, duration_s: float, repeats: int, python_exe: str
) -> dict[str, list[RunResult]]:
    """Прогоняет оба клиента по очереди (не одновременно) repeats раз каждый."""
    results: dict[str, list[RunResult]] = {"C (open62541)": [], "Python (asyncua)": []}

    for i in range(repeats):
        logger.info("C-клиент: прогон %d/%d", i + 1, repeats)
        results["C (open62541)"].append(
            _run_and_monitor(
                [
                    str(c_client_path), "--subscribe",
                    "--duration", str(duration_s),
                    "--endpoint", endpoint,
                ],
                cwd=c_client_path.parent,
            )
        )
        time.sleep(_PAUSE_BETWEEN_RUNS_S)

    for i in range(repeats):
        logger.info("Python-шлюз (--no-db): прогон %d/%d", i + 1, repeats)
        results["Python (asyncua)"].append(
            _run_and_monitor(
                [python_exe, "-m", "gateway.main", "--no-db", "--duration", str(duration_s)],
                cwd=PROJECT_ROOT,
            )
        )
        time.sleep(_PAUSE_BETWEEN_RUNS_S)

    return results


def format_table(results: dict[str, list[RunResult]], c_client_path: Path) -> str:
    """Формирует Markdown-таблицу медианных значений по метрикам."""
    rows = [
        ("Готовность подписки, мс", "ready_ms", 2),
        ("Уведомлений за интервал", "notifications", 0),
        ("Пиковый RSS, МБ", "peak_rss_mb", 1),
        ("Средняя загрузка CPU, %", "avg_cpu_percent", 1),
    ]

    lines = ["| Метрика | C (open62541) | Python (asyncua) |", "|---|---|---|"]
    for label, key, digits in rows:
        cells = [label]
        for client_name in ("C (open62541)", "Python (asyncua)"):
            values = [getattr(r, key) for r in results[client_name]]
            median = _median(values)
            cells.append(f"{median:.{digits}f}" if median is not None else "н/д")
        lines.append("| " + " | ".join(cells) + " |")

    if c_client_path.exists():
        size_kb = c_client_path.stat().st_size / 1024
        lines.append(f"| Размер бинарника, КБ | {size_kb:.0f} | -- (интерпретируемый) |")

    return "\n".join(lines)


def _default_c_client_path() -> Path:
    root = PROJECT_ROOT / "c_client" / "build"
    if platform.system() == "Windows":
        return root / "Release" / "teststand_client.exe"
    return root / "teststand_client"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Сравнительный замер C-клиента и Python-шлюза (Этап 4)"
    )
    parser.add_argument(
        "--c-client", type=Path, default=_default_c_client_path(),
        help="Путь к исполняемому файлу C-клиента (по умолчанию c_client/build/.../teststand_client[.exe])",
    )
    parser.add_argument("--endpoint", default="opc.tcp://127.0.0.1:4840", help="Адрес OPC UA сервера")
    parser.add_argument("--duration", type=float, default=60.0, help="Длительность каждого замера, с")
    parser.add_argument("--repeats", type=int, default=3, help="Число повторов на клиента")
    parser.add_argument("--output", type=Path, default=None, help="Сохранить таблицу в файл (Markdown)")
    args = parser.parse_args()

    if not args.c_client.exists():
        logger.error("C-клиент не найден: %s. Соберите его (см. README, Этап 4).", args.c_client)
        raise SystemExit(1)

    results = run_benchmark(args.c_client, args.endpoint, args.duration, args.repeats, sys.executable)
    table = format_table(results, args.c_client)

    print(table)
    if args.output is not None:
        args.output.write_text(table + "\n", encoding="utf-8")
        logger.info("Таблица сохранена в %s", args.output)


if __name__ == "__main__":
    main()
