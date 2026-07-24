"use strict";

/* АСУ ТП испытательного стенда -- фронтенд дашборда.
 * Без сборщиков и фреймворков: обычный ES2020+ в браузере.
 */

const ALARM_LEVEL_CLASS = {
  NORMAL: "normal",
  WARNING: "warning",
  ALARM: "alarm",
};

const ALARM_LEVEL_COLOR = {
  NORMAL: "#34d399",
  WARNING: "#f5b942",
  ALARM: "#ef4444",
};

// -- вкладки ------------------------------------------------------------

function initTabs() {
  const tabs = document.querySelectorAll(".tab");
  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      tabs.forEach((t) => t.classList.remove("is-active"));
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("is-active"));
      tab.classList.add("is-active");
      document.getElementById(`panel-${tab.dataset.tab}`).classList.add("is-active");
      onTabActivated(tab.dataset.tab);
    });
  });
}

function onTabActivated(tabName) {
  if (tabName === "charts" && !chartsInitialized) {
    initCharts();
  }
  if (tabName === "alarms") {
    loadAlarms();
  }
}

// -- мнемосхема (Этап 2.1) ------------------------------------------------

function formatValue(tag) {
  if (tag.value_text !== null && tag.type !== "Boolean" && tag.type !== "Double") {
    return tag.value_text;
  }
  if (tag.type === "Boolean") {
    return tag.value_text === "True" ? "да" : "нет";
  }
  if (tag.value === null || tag.value === undefined) {
    return "--";
  }
  return tag.value.toFixed(2);
}

function renderTiles(tagsPayload) {
  const container = document.getElementById("tiles-container");
  const existing = new Map(
    Array.from(container.children).map((el) => [el.dataset.tag, el])
  );

  for (const [name, tag] of Object.entries(tagsPayload)) {
    const levelClass = ALARM_LEVEL_CLASS[tag.alarm_level] || "normal";
    let tile = existing.get(name);
    if (!tile) {
      tile = document.createElement("div");
      tile.dataset.tag = name;
      tile.innerHTML = `
        <div class="tile__label"></div>
        <div class="tile__value-row">
          <span class="tile__value"></span>
          <span class="tile__unit"></span>
        </div>
        <div class="tile__state"></div>
      `;
      container.appendChild(tile);
      existing.set(name, tile);
    }
    tile.className = `tile tile--${levelClass}`;
    tile.querySelector(".tile__label").textContent = tag.description || name;
    tile.querySelector(".tile__value").textContent = formatValue(tag);
    tile.querySelector(".tile__unit").textContent = tag.unit || "";
    tile.querySelector(".tile__state").textContent =
      tag.alarm_level === "NORMAL" ? "норма" : tag.alarm_level;

    const sensorDot = document.querySelector(`#sensor-${CSS.escape(name)} .sensor-dot`);
    if (sensorDot) {
      sensorDot.setAttribute("fill", ALARM_LEVEL_COLOR[tag.alarm_level] || ALARM_LEVEL_COLOR.NORMAL);
    }
  }
}

function renderConnection(stale, serverTime) {
  const el = document.getElementById("conn-indicator");
  const text = document.getElementById("conn-text");
  if (stale) {
    el.classList.add("conn--stale");
    text.textContent = "нет связи с шлюзом / данные устарели";
  } else {
    el.classList.remove("conn--stale");
    const t = new Date(serverTime);
    text.textContent = `в сети · ${t.toLocaleTimeString("ru-RU")}`;
  }
}

async function pollCurrent() {
  try {
    const resp = await fetch("/api/current");
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    renderConnection(data.stale, data.server_time);
    renderTiles(data.tags);
    if (data.tags.TestStage) {
      document.getElementById("stage-value").textContent = data.tags.TestStage.value_text || "--";
    }
  } catch (err) {
    renderConnection(true, null);
    console.error("Не удалось получить текущие значения:", err);
  }
}

// -- журнал аварий (Этап 2.2) ------------------------------------------------

function alarmRowHtml(alarm) {
  const levelClass = ALARM_LEVEL_CLASS[alarm.level] || "normal";
  const time = new Date(alarm.ts).toLocaleString("ru-RU");
  const ackCell = alarm.acknowledged
    ? `<span class="muted">квитировано ${new Date(alarm.ack_ts).toLocaleString("ru-RU")}</span>`
    : `<button class="btn ack-btn" data-id="${alarm.id}">Квитировать</button>`;
  return `
    <tr class="${alarm.acknowledged ? "" : "row--unacked"}">
      <td>${time}</td>
      <td>${alarm.tag_name}</td>
      <td>${alarm.value.toFixed(2)}</td>
      <td><span class="badge badge--${levelClass}">${alarm.level}</span></td>
      <td>${alarm.message}</td>
      <td>${ackCell}</td>
    </tr>
  `;
}

async function loadAlarms() {
  const level = document.getElementById("alarms-level").value;
  const periodS = document.getElementById("alarms-period").value;
  const unackedOnly = document.getElementById("alarms-unacked-only").checked;

  const params = new URLSearchParams();
  if (level) params.set("level", level);
  if (periodS && periodS !== "0") {
    const end = new Date();
    const start = new Date(end.getTime() - Number(periodS) * 1000);
    params.set("start", start.toISOString());
    params.set("end", end.toISOString());
  }
  if (unackedOnly) params.set("only_unacknowledged", "true");

  const tbody = document.getElementById("alarms-tbody");
  tbody.innerHTML = `<tr><td colspan="6" class="muted">Загрузка...</td></tr>`;
  try {
    const resp = await fetch(`/api/alarms?${params.toString()}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const alarms = await resp.json();
    if (alarms.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted">Событий не найдено.</td></tr>`;
      return;
    }
    tbody.innerHTML = alarms.map(alarmRowHtml).join("");
    tbody.querySelectorAll(".ack-btn").forEach((btn) => {
      btn.addEventListener("click", () => acknowledgeAlarm(btn.dataset.id));
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted">Ошибка загрузки: ${err}</td></tr>`;
  }
}

async function acknowledgeAlarm(alarmId) {
  try {
    const resp = await fetch(`/api/alarms/${alarmId}/ack`, { method: "POST" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    await loadAlarms();
  } catch (err) {
    console.error("Не удалось квитировать аварию:", err);
    alert(`Не удалось квитировать аварию: ${err}`);
  }
}

// -- графики (Этап 2.3) ------------------------------------------------

let chartsInitialized = false;
const CHART_GROUPS = [
  { title: "Температуры, °C", tags: ["Temperature_Winding", "Temperature_Bearing"] },
  { title: "Ток и напряжение", tags: ["Current_Phase", "Voltage"] },
  { title: "Обороты, об/мин", tags: ["RPM"] },
  { title: "Вибрация, мм/с", tags: ["Vibration"] },
];
const chartInstances = {};

function initCharts() {
  chartsInitialized = true;
  const grid = document.getElementById("charts-grid");
  CHART_GROUPS.forEach((group, idx) => {
    const card = document.createElement("div");
    card.className = "card chart-card";
    card.innerHTML = `<div class="tile__label">${group.title}</div><canvas id="chart-${idx}"></canvas>`;
    grid.appendChild(card);
  });

  document.getElementById("charts-window").addEventListener("change", loadCharts);
  loadCharts();
}

function colorForIndex(i) {
  const palette = ["#4fb0ff", "#f5b942", "#34d399", "#ef4444", "#c084fc"];
  return palette[i % palette.length];
}

async function loadCharts() {
  const windowS = Number(document.getElementById("charts-window").value);
  const end = new Date();
  const start = new Date(end.getTime() - windowS * 1000);

  for (let idx = 0; idx < CHART_GROUPS.length; idx++) {
    const group = CHART_GROUPS[idx];
    const params = new URLSearchParams({
      tags: group.tags.join(","),
      start: start.toISOString(),
      end: end.toISOString(),
    });
    let points = [];
    try {
      const resp = await fetch(`/api/history?${params.toString()}`);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      points = await resp.json();
    } catch (err) {
      console.error("Не удалось загрузить историю:", err);
      continue;
    }
    renderChart(idx, group, points);
  }

  document.getElementById("charts-info").textContent =
    `окно: ${windowS < 3600 ? windowS / 60 + " мин" : windowS < 86400 ? windowS / 3600 + " ч" : windowS / 86400 + " сут"}`;
}

function renderChart(idx, group, points) {
  const byTag = {};
  for (const p of points) {
    (byTag[p.tag_name] = byTag[p.tag_name] || []).push(p);
  }

  const datasets = [];
  group.tags.forEach((tagName, i) => {
    const rows = (byTag[tagName] || []).sort((a, b) => new Date(a.ts) - new Date(b.ts));
    const color = colorForIndex(idx * 2 + i);
    datasets.push({
      label: tagName,
      data: rows.map((r) => ({ x: r.ts, y: r.avg })),
      borderColor: color,
      backgroundColor: color,
      pointRadius: 0,
      borderWidth: 2,
      tension: 0.15,
    });
    // Полоса min-max вокруг средней -- чтобы аварийные пики были видны,
    // а не сглажены усреднением.
    datasets.push({
      label: `${tagName} max`,
      data: rows.map((r) => ({ x: r.ts, y: r.max })),
      borderColor: "transparent",
      backgroundColor: color + "22",
      pointRadius: 0,
      fill: "+1",
      borderWidth: 0,
    });
    datasets.push({
      label: `${tagName} min`,
      data: rows.map((r) => ({ x: r.ts, y: r.min })),
      borderColor: "transparent",
      backgroundColor: color + "22",
      pointRadius: 0,
      fill: false,
      borderWidth: 0,
    });
  });

  const canvasId = `chart-${idx}`;
  if (chartInstances[canvasId]) {
    chartInstances[canvasId].destroy();
  }
  const ctx = document.getElementById(canvasId).getContext("2d");
  chartInstances[canvasId] = new Chart(ctx, {
    type: "line",
    data: { datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      scales: {
        x: { type: "time", ticks: { color: "#8695a7" }, grid: { color: "#22303c" } },
        y: { ticks: { color: "#8695a7" }, grid: { color: "#22303c" } },
      },
      plugins: {
        legend: {
          labels: {
            color: "#8695a7",
            filter: (item) => !item.text.endsWith(" max") && !item.text.endsWith(" min"),
          },
        },
      },
    },
  });
}

// -- история и экспорт (Этап 2.4) ------------------------------------------------

function historyRowHtml(p) {
  return `
    <tr>
      <td>${new Date(p.ts).toLocaleString("ru-RU")}</td>
      <td>${p.tag_name}</td>
      <td>${p.avg.toFixed(2)}</td>
      <td>${p.min.toFixed(2)}</td>
      <td>${p.max.toFixed(2)}</td>
      <td>${p.count}</td>
    </tr>
  `;
}

function historyRange() {
  const startEl = document.getElementById("history-start");
  const endEl = document.getElementById("history-end");
  const end = endEl.value ? new Date(endEl.value) : new Date();
  const start = startEl.value ? new Date(startEl.value) : new Date(end.getTime() - 3600 * 1000);
  return { start, end };
}

async function loadHistoryTable() {
  const { start, end } = historyRange();
  const tbody = document.getElementById("history-tbody");
  tbody.innerHTML = `<tr><td colspan="6" class="muted">Загрузка...</td></tr>`;
  const allTags = [
    "Temperature_Winding",
    "Temperature_Bearing",
    "Current_Phase",
    "Voltage",
    "RPM",
    "Vibration",
  ];
  const params = new URLSearchParams({
    tags: allTags.join(","),
    start: start.toISOString(),
    end: end.toISOString(),
  });
  try {
    const resp = await fetch(`/api/history?${params.toString()}`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const points = await resp.json();
    if (points.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" class="muted">Нет данных за период.</td></tr>`;
      return;
    }
    tbody.innerHTML = points.map(historyRowHtml).join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted">Ошибка загрузки: ${err}</td></tr>`;
  }
}

function exportHistoryCsv() {
  const { start, end } = historyRange();
  const allTags = [
    "Temperature_Winding",
    "Temperature_Bearing",
    "Current_Phase",
    "Voltage",
    "RPM",
    "Vibration",
    "TestStage",
    "MotorRunning",
  ];
  const params = new URLSearchParams({
    tags: allTags.join(","),
    start: start.toISOString(),
    end: end.toISOString(),
  });
  window.location.href = `/api/export/csv?${params.toString()}`;
}

// -- инициализация ------------------------------------------------

function init() {
  initTabs();
  pollCurrent();
  setInterval(pollCurrent, 1000);

  document.getElementById("alarms-refresh").addEventListener("click", loadAlarms);
  document.getElementById("history-load").addEventListener("click", loadHistoryTable);
  document.getElementById("history-export").addEventListener("click", exportHistoryCsv);
}

document.addEventListener("DOMContentLoaded", init);
