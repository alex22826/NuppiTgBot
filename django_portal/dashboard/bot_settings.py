"""Рабочие настройки бота и сайта, которые администратор меняет в программе.

Значения лежат в базе бота (таблица ``bot_settings``): бот читает их сам и
подхватывает изменения без перезапуска. Если значение ещё не задавали на
сайте, действует то, что указано в ``.env`` (или значение по умолчанию).
"""

import os
import sqlite3
from datetime import datetime
from datetime import timezone as datetime_timezone

from django.utils import timezone

from .db import bot_database, database_table_exists

# Ключ → описание. Один и тот же список читает бот (bot.py, BOT_SETTING_*).
SETTINGS = {
    "work_start_hour": {
        "label": "Бот принимает сообщения с",
        "env": "BOT_WORK_START_HOUR",
        "default": 7,
        "min": 0,
        "max": 23,
    },
    "work_end_hour": {
        "label": "Бот принимает сообщения до",
        "env": "BOT_WORK_END_HOUR",
        "default": 19,
        "min": 1,
        "max": 24,
    },
    "photo_payment_rate_sum": {
        "label": "Оплата за принятое фото, сум",
        "env": "PHOTO_PAYMENT_RATE_SUM",
        "default": 100000,
        "min": 0,
        "max": 100_000_000,
    },
}


def ensure_settings_table(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS bot_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            updated_by TEXT NOT NULL DEFAULT ''
        )
    """)


def _in_range(key, value):
    spec = SETTINGS[key]
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if spec["min"] <= number <= spec["max"] else None


def env_value(key):
    spec = SETTINGS[key]
    value = _in_range(key, os.getenv(spec["env"], spec["default"]))
    return spec["default"] if value is None else value


def _stored_rows(connection=None):
    own = connection is None
    connection = connection or bot_database()
    if not connection:
        return {}
    try:
        if not database_table_exists(connection, "bot_settings"):
            return {}
        return {
            row["key"]: dict(row)
            for row in connection.execute("SELECT key, value, updated_at, updated_by FROM bot_settings")
        }
    except sqlite3.Error:
        return {}
    finally:
        if own:
            connection.close()


def _valid_hours(values):
    return values["work_start_hour"] < values["work_end_hour"]


def current_settings(connection=None):
    """Действующие значения: {ключ: число}. Неверные значения из базы пропускаются."""
    rows = _stored_rows(connection)
    values = {}
    for key in SETTINGS:
        stored = _in_range(key, rows[key]["value"]) if key in rows else None
        values[key] = env_value(key) if stored is None else stored
    if not _valid_hours(values):
        values["work_start_hour"] = env_value("work_start_hour")
        values["work_end_hour"] = env_value("work_end_hour")
    return values


def settings_details():
    """Для страницы настроек: значение, откуда оно и кто менял последним."""
    rows = _stored_rows()
    values = current_settings()
    details = {}
    for key, spec in SETTINGS.items():
        row = rows.get(key)
        from_db = row is not None and _in_range(key, row["value"]) == values[key]
        details[key] = {
            **spec,
            "key": key,
            "value": values[key],
            "env_value": env_value(key),
            "source": "site" if from_db else "env",
            "updated_by": row["updated_by"] if from_db else "",
            "updated_at": _format_time(row["updated_at"]) if from_db else "",
        }
    return details


def _format_time(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return ""
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=datetime_timezone.utc)
    return timezone.localtime(moment).strftime("%d.%m.%Y %H:%M")


def validate(data):
    """Проверяет форму; возвращает (значения, ошибки)."""
    values, errors = {}, {}
    for key, spec in SETTINGS.items():
        value = _in_range(key, data.get(key, ""))
        if value is None:
            errors[key] = f"Целое число от {spec['min']} до {spec['max']}."
        else:
            values[key] = value
    if not errors and not _valid_hours(values):
        errors["work_end_hour"] = "Время окончания должно быть позже начала."
    return values, errors


def save_settings(values, username):
    """Сохраняет изменённые значения; возвращает список (ключ, было, стало)."""
    connection = bot_database(read_only=False)
    if not connection:
        raise RuntimeError("База бота не найдена.")
    try:
        before = current_settings(connection)
        changes = [(key, before[key], values[key]) for key in SETTINGS if before[key] != values[key]]
        if not changes:
            return []
        ensure_settings_table(connection)
        now = datetime.now(datetime_timezone.utc).isoformat()
        connection.executemany(
            """INSERT INTO bot_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                   updated_at = excluded.updated_at, updated_by = excluded.updated_by""",
            [(key, str(new), now, username) for key, _, new in changes],
        )
        connection.commit()
        return changes
    finally:
        connection.close()


def payment_rate():
    return current_settings()["photo_payment_rate_sum"]


def work_hours(connection=None):
    values = current_settings(connection)
    return values["work_start_hour"], values["work_end_hour"]


def bot_open_now(now=None, hours=None):
    start, end = hours or work_hours()
    local = timezone.localtime(now or timezone.now())
    return start <= local.hour < end


def hours_label(start, end):
    if start == 0 and end == 24:
        return "круглосуточно"
    return f"с {start:02d}:00 до {end:02d}:00"
