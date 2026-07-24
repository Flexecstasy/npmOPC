-- Схема БД для шлюза-коллектора АСУ ТП испытательного стенда (Этап 2).
-- Применяется автоматически при первом старте контейнера PostgreSQL
-- (docker-compose монтирует этот файл в /docker-entrypoint-initdb.d/).

-- История измерений. Числовые теги пишутся в value, строковые/булевы --
-- в value_text (MotorRunning дополнительно дублируется в value как 0/1
-- для удобства построения графиков).
CREATE TABLE IF NOT EXISTS measurements (
    id         BIGSERIAL PRIMARY KEY,
    ts         TIMESTAMPTZ NOT NULL,
    tag_name   TEXT NOT NULL,
    value      DOUBLE PRECISION,
    value_text TEXT,
    quality    TEXT NOT NULL DEFAULT 'Good'
);

CREATE INDEX IF NOT EXISTS idx_measurements_ts       ON measurements (ts);
CREATE INDEX IF NOT EXISTS idx_measurements_tag_ts   ON measurements (tag_name, ts);

-- Журнал аварий. Одна запись -- один переход уровня (NORMAL/WARNING/ALARM)
-- по конкретному тегу. Квитирование фиксируется отдельно (acknowledged, ack_ts).
CREATE TABLE IF NOT EXISTS alarms (
    id           BIGSERIAL PRIMARY KEY,
    ts           TIMESTAMPTZ NOT NULL,
    tag_name     TEXT NOT NULL,
    value        DOUBLE PRECISION NOT NULL,
    level        TEXT NOT NULL,
    message      TEXT NOT NULL,
    acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
    ack_ts       TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_alarms_ts       ON alarms (ts);
CREATE INDEX IF NOT EXISTS idx_alarms_tag_name ON alarms (tag_name);
CREATE INDEX IF NOT EXISTS idx_alarms_unacked  ON alarms (acknowledged) WHERE acknowledged = FALSE;

-- Конфигурация уставок алармов (справочно хранится и в БД, источник истины --
-- config/gateway_config.yaml; таблица нужна, чтобы дашборд мог отобразить
-- действующие границы без парсинга YAML).
CREATE TABLE IF NOT EXISTS setpoints (
    tag_name     TEXT PRIMARY KEY,
    warning_high DOUBLE PRECISION,
    alarm_high   DOUBLE PRECISION,
    warning_low  DOUBLE PRECISION,
    alarm_low    DOUBLE PRECISION,
    hysteresis   DOUBLE PRECISION NOT NULL DEFAULT 0
);
