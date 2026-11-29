"""Настройки в программе (ТЗ, 5.3): часы работы бота и оплата за фото."""

import os

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render

from .. import audit, login_guard
from ..access import permission_required
from ..bot_settings import (
    SETTINGS,
    bot_open_now,
    hours_label,
    save_settings,
    settings_details,
    validate,
)


def _money(value):
    return f"{value:,}".replace(",", " ")


def _describe(key, value):
    if key == "photo_payment_rate_sum":
        return f"{_money(value)} сум"
    return f"{value:02d}:00"


def server_settings():
    """То, что задаётся только в .env на сервере. Секреты не показываются — только «задан»."""
    def flag(name, default="0"):
        return os.getenv(name, default).strip() == "1"

    return [
        ("Проверка фото ИИ (Claude)", "ключ задан" if os.getenv("ANTHROPIC_API_KEY") else "ключ не задан",
         bool(os.getenv("ANTHROPIC_API_KEY"))),
        ("Проверка на монтаж (Sightengine)",
         "включена" if flag("SIGHTENGINE_ENABLED", "1") and os.getenv("SIGHTENGINE_API_USER") else "выключена",
         flag("SIGHTENGINE_ENABLED", "1") and bool(os.getenv("SIGHTENGINE_API_USER"))),
        ("Часовой пояс", settings.TIME_ZONE, True),
        ("Защита входа",
         f"{login_guard.MAX_ATTEMPTS} попыток, затем пауза {login_guard.LOCKOUT_MINUTES} мин", True),
        ("Встроенная админка Django", "включена" if settings.DJANGO_ADMIN_PATH else "выключена",
         not settings.DJANGO_ADMIN_PATH),
        ("Быстрый вход по ролям", "включён — только для демо" if settings.DEMO_QUICK_LOGIN else "выключен",
         not settings.DEMO_QUICK_LOGIN),
    ]


@permission_required("settings.manage")
def settings_page(request):
    errors, form_values = {}, None
    if request.method == "POST":
        values, errors = validate(request.POST)
        if request.POST.get("round_the_clock"):
            values.update(work_start_hour=0, work_end_hour=24)
            errors.pop("work_start_hour", None)
            errors.pop("work_end_hour", None)
        if not errors:
            try:
                changes = save_settings(values, request.user.get_username())
            except RuntimeError as error:
                messages.error(request, f"Не удалось сохранить: {error}")
                return redirect("settings")
            if changes:
                summary = "; ".join(
                    f"{SETTINGS[key]['label']}: {_describe(key, old)} → {_describe(key, new)}"
                    for key, old, new in changes
                )
                audit.record(
                    request, "settings_change", summary, object_type="settings",
                    changes={key: [old, new] for key, old, new in changes},
                )
                messages.success(request, "Настройки сохранены. Бот применит их в течение минуты.")
            else:
                messages.info(request, "Ничего не изменилось.")
            return redirect("settings")
        form_values = request.POST

    details = settings_details()
    if form_values is not None:
        # После ошибки форма показывает то, что ввели, а не сохранённое.
        for key in details:
            raw = form_values.get(key, "").strip()
            details[key]["value"] = int(raw) if raw.isdigit() else raw
    start = details["work_start_hour"]["value"]
    end = details["work_end_hour"]["value"]
    hours_valid = not errors
    return render(request, "dashboard/settings.html", {
        "details": details,
        "errors": errors,
        "hours": [{"value": hour, "label": f"{hour:02d}:00"} for hour in range(25)],
        "round_the_clock": hours_valid and start == 0 and end == 24,
        "hours_label": hours_label(start, end) if hours_valid else "",
        "bot_open": bot_open_now(hours=(start, end)) if hours_valid else None,
        "rate_display": _money(details["photo_payment_rate_sum"]["value"]) if hours_valid else "",
        "server_settings": server_settings(),
    })
