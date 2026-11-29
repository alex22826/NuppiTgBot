"""Главная панель (ТЗ, 5.3): цифры за день и за месяц по правам и регионам пользователя."""

import logging
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from datetime import timezone as datetime_timezone
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone

from ..access import has_perm, location_condition, region_condition, staff_profile
from ..audit import DANGEROUS_ACTIONS, action_label
from ..bot_settings import bot_open_now, current_settings, hours_label
from ..db import bot_database, database_table_exists, photo_columns
from ..decision_rules import DECISION_ACCEPTED, DECISION_REJECTED, DECISION_REVIEW
from ..models import AuditEvent
from ..scope import request_scope
from ..text import format_sent_at, sent_at_local_date

logger = logging.getLogger(__name__)

CHART_DAYS = 14
TOP_LIMIT = 6
ATTENTION_LIMIT = 4
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря")
MONTHS_NOMINATIVE = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль",
                     "август", "сентябрь", "октябрь", "ноябрь", "декабрь")
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
DUPLICATE_MARKERS = ("коп", "обрез", "повтор")
EDITING_MARKERS = ("подделк", "ии-изображ", "монтаж")


def _utc_bound(day):
    """Начало местного календарного дня как строка UTC — в таком виде бот хранит sent_at."""
    local = timezone.make_aware(datetime.combine(day, time.min), timezone.get_default_timezone())
    return local.astimezone(datetime_timezone.utc).isoformat()


def _share(part, total):
    return round(part * 100 / total) if total else 0


def _money(value):
    return f"{value:,}".replace(",", " ")


def _age(sent_at, now):
    try:
        moment = datetime.fromisoformat(str(sent_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=datetime_timezone.utc)
    hours = max(0, int((now - moment).total_seconds() // 3600))
    if hours < 1:
        return "меньше часа"
    if hours < 48:
        return f"{hours} ч"
    return f"{hours // 24} дн"


def _flags(row):
    review = str(row["review_status"] or "").casefold()
    flags = []
    if row["original_photo_id"] or any(marker in review for marker in DUPLICATE_MARKERS):
        flags.append("Возможный повтор")
    if any(marker in review for marker in EDITING_MARKERS):
        flags.append("Признаки монтажа")
    return flags


def photo_summary(connection, regions, now, locations=None):
    """Все цифры главной одним проходом по фото за месяц и последние две недели."""
    local_now = timezone.localtime(now)
    today = local_now.date()
    month_start = today.replace(day=1)
    chart_start = today - timedelta(days=CHART_DAYS - 1)
    since = min(month_start, chart_start, today - timedelta(days=1))

    columns = photo_columns(connection)
    review_status = "p.review_status" if "review_status" in columns else "''"
    original = "p.original_photo_id" if "original_photo_id" in columns else "NULL"
    hospital = (
        "COALESCE(p.maternity_hospital, sender.maternity_hospital)"
        if "maternity_hospital" in columns else "sender.maternity_hospital"
    )
    if database_table_exists(connection, "photo_checks"):
        checks_join = "LEFT JOIN photo_checks AS checks ON checks.photo_id = p.id"
        decision = (
            "COALESCE(NULLIF(checks.manual_decision, ''), NULLIF(checks.decision, ''), "
            f"'{DECISION_REVIEW}')"
        )
    else:
        checks_join, decision = "", f"'{DECISION_REVIEW}'"
    scope_parts, region_params = [], []
    for sql, params in (region_condition(regions), location_condition(locations, hospital)):
        if sql:
            scope_parts.append(sql)
            region_params.extend(params)
    region_where = "".join(f" AND {part}" for part in scope_parts)
    base = f"""FROM photos AS p
               LEFT JOIN users AS sender ON sender.telegram_id = p.sender_telegram_id
               {checks_join}"""

    rows = connection.execute(
        f"""SELECT p.id, p.sent_at, p.sender_telegram_id, {decision} AS decision,
                   COALESCE(sender.full_name, '') AS sender_name, COALESCE(sender.city, '') AS city
            {base}
            WHERE p.sent_at >= ?{region_where}""",
        (_utc_bound(since), *region_params),
    ).fetchall()

    periods = {"today": Counter(), "yesterday": Counter(), "month": Counter()}
    days = {chart_start + timedelta(days=offset): Counter() for offset in range(CHART_DAYS)}
    medics = defaultdict(lambda: {"name": "", "city": "", "total": 0, DECISION_ACCEPTED: 0,
                                  DECISION_REJECTED: 0, DECISION_REVIEW: 0})
    cities = defaultdict(Counter)
    for row in rows:
        day = sent_at_local_date(row["sent_at"])
        if day is None:
            continue
        state = row["decision"] if row["decision"] in (DECISION_ACCEPTED, DECISION_REJECTED) else DECISION_REVIEW
        if day == today:
            periods["today"][state] += 1
        elif day == today - timedelta(days=1):
            periods["yesterday"][state] += 1
        if day in days:
            days[day][state] += 1
        if day >= month_start:
            periods["month"][state] += 1
            medic = medics[row["sender_telegram_id"]]
            medic["name"] = row["sender_name"] or "Сотрудник удалён"
            medic["city"] = row["city"]
            medic["total"] += 1
            medic[state] += 1
            cities[row["city"] or "Не указан"][state] += 1
    for counter in periods.values():
        counter["total"] = sum(counter[key] for key in (DECISION_ACCEPTED, DECISION_REJECTED, DECISION_REVIEW))

    waiting = connection.execute(
        f"""SELECT COUNT(*) AS total, MIN(p.sent_at) AS oldest
            {base} WHERE {decision} = ?{region_where}""",
        (DECISION_REVIEW, *region_params),
    ).fetchone()
    attention_rows = connection.execute(
        f"""SELECT p.id, p.sent_at, {review_status} AS review_status, {original} AS original_photo_id,
                   COALESCE(sender.full_name, '') AS sender_name, COALESCE(sender.city, '') AS city,
                   {hospital} AS hospital
            {base} WHERE {decision} = ?{region_where}
            ORDER BY p.sent_at ASC, p.id ASC LIMIT 400""",
        (DECISION_REVIEW, *region_params),
    ).fetchall()
    flagged, oldest = [], []
    flagged_total = 0
    for row in attention_rows:
        item = {
            "id": row["id"], "sender": row["sender_name"] or "Сотрудник удалён",
            "place": " · ".join(part for part in (row["city"], row["hospital"]) if part),
            "sent_at": format_sent_at(row["sent_at"]), "age": _age(row["sent_at"], now),
            "flags": _flags(row),
        }
        if item["flags"]:
            flagged_total += 1
            if len(flagged) < ATTENTION_LIMIT:
                flagged.append(item)
        elif len(oldest) < ATTENTION_LIMIT:
            oldest.append(item)

    peak = max((sum(counter.values()) for counter in days.values()), default=0) or 1
    chart = []
    for day, counter in days.items():
        total = sum(counter.values())
        chart.append({
            "date": day.isoformat(),
            "label": f"{day.day} {MONTHS[day.month - 1]}",
            "short": str(day.day),
            "weekday": WEEKDAYS[day.weekday()],
            "is_today": day == today,
            "total": total,
            "height": _share(total, peak),
            "parts": [
                {"state": state, "count": counter[state], "share": _share(counter[state], total)}
                for state in (DECISION_ACCEPTED, DECISION_REVIEW, DECISION_REJECTED) if counter[state]
            ],
        })

    top_medics = sorted(medics.values(), key=lambda item: (-item[DECISION_ACCEPTED], -item["total"], item["name"]))
    month = periods["month"]
    region_rows = [
        {"name": name, "total": sum(counter.values()), "accepted": counter[DECISION_ACCEPTED],
         "review": counter[DECISION_REVIEW], "rejected": counter[DECISION_REJECTED]}
        for name, counter in cities.items()
    ]
    region_rows.sort(key=lambda item: (-item["total"], item["name"]))
    region_peak = max((item["total"] for item in region_rows), default=0) or 1
    for item in region_rows:
        item["width"] = _share(item["total"], region_peak)
        item["accepted_share"] = _share(item["accepted"], item["total"])

    return {
        "today": periods["today"],
        "yesterday": periods["yesterday"],
        "month": month,
        "today_diff": periods["today"]["total"] - periods["yesterday"]["total"],
        "today_drop": max(0, periods["yesterday"]["total"] - periods["today"]["total"]),
        "month_accept_share": _share(month[DECISION_ACCEPTED], month[DECISION_ACCEPTED] + month[DECISION_REJECTED]),
        "waiting_total": waiting["total"],
        "waiting_oldest": _age(waiting["oldest"], now) if waiting["oldest"] else "",
        "flagged": flagged,
        "flagged_total": flagged_total,
        "oldest": oldest,
        "chart": chart,
        "chart_total": sum(item["total"] for item in chart),
        "medics": top_medics[:TOP_LIMIT],
        "medic_count": len(medics),
        "regions": region_rows[:TOP_LIMIT * 2],
        "today_iso": today.isoformat(),
        "month_start_iso": month_start.isoformat(),
    }


def active_medics(connection, regions):
    if not database_table_exists(connection, "users"):
        return 0
    region_sql, region_params = region_condition(regions, "u.city")
    where = ["u.role = 'Медик'"]
    if "is_active" in {row["name"] for row in connection.execute("PRAGMA table_info(users)")}:
        where.append("u.is_active = 1")
    if region_sql:
        where.append(region_sql)
    return connection.execute(
        f"SELECT COUNT(*) FROM users AS u WHERE {' AND '.join(where)}", region_params,
    ).fetchone()[0]


def greeting(now):
    hour = timezone.localtime(now).hour
    if 5 <= hour < 12:
        return "Доброе утро"
    if 12 <= hour < 18:
        return "Добрый день"
    if 18 <= hour < 23:
        return "Добрый вечер"
    return "Доброй ночи"


@login_required
def home(request):
    now = timezone.now()
    local_now = timezone.localtime(now)
    scope = request_scope(request)
    regions = scope.regions
    profile = staff_profile(request.user)
    scope_params = {
        name: item.pk for name, item in (("company", scope.company), ("territory", scope.territory)) if item
    }
    context = {
        "greeting": greeting(now),
        "display_name": (profile.full_name if profile and profile.full_name else request.user.get_username()),
        "today_label": f"{WEEKDAYS[local_now.weekday()]}, {local_now.day} {MONTHS[local_now.month - 1]} {local_now.year}",
        "month_label": MONTHS_NOMINATIVE[local_now.month - 1],
        "regions": regions or [],
        "scope": scope,
        "scope_prefix": urlencode(scope_params) + "&" if scope_params else "",
        "can_photos": has_perm(request.user, "photos.view"),
        "can_reports": has_perm(request.user, "reports.view"),
        "can_settings": has_perm(request.user, "settings.manage"),
        "can_audit": has_perm(request.user, "audit.view"),
    }
    connection = bot_database()
    if connection is None:
        context["database_error"] = "Не найдена база бота — цифры появятся, когда она будет подключена."
    else:
        try:
            if context["can_photos"] and database_table_exists(connection, "photos"):
                context["summary"] = photo_summary(connection, regions, now, scope.locations)
            context["medics_active"] = active_medics(connection, regions)
            bot = current_settings(connection)
        except sqlite3.Error:
            logger.exception("Главная: не удалось прочитать базу бота")
            context["database_error"] = "База бота сейчас недоступна. Попробуйте обновить страницу."
            bot = current_settings()
        finally:
            connection.close()
        hours = (bot["work_start_hour"], bot["work_end_hour"])
        context["bot"] = {
            "open": bot_open_now(now, hours),
            "hours": hours_label(*hours),
            "rate": _money(bot["photo_payment_rate_sum"]),
        }
        summary = context.get("summary")
        if summary and context["can_reports"]:
            context["month_amount"] = _money(summary["month"][DECISION_ACCEPTED] * bot["photo_payment_rate_sum"])
    if context["can_audit"]:
        context["events"] = [
            {"when": timezone.localtime(event.created_at).strftime("%d.%m %H:%M"),
             "who": event.username or "—", "action": action_label(event.action),
             "summary": event.summary, "danger": event.action in DANGEROUS_ACTIONS}
            for event in AuditEvent.objects.exclude(action__in=("login", "logout"))[:6]
        ]
    return render(request, "dashboard/home.html", context)
