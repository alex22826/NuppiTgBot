"""Справочники (ТЗ, 5.3 п. 11): регионы, компании, причины отклонения, роддома."""

import re

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .. import audit
from ..access import permission_required
from ..db import bot_database, database_table_exists
from ..models import Company, Region, RejectReason
from ..text import doctor_search_key

KINDS = {
    "region": (Region, "регион", "#regions"),
    "company": (Company, "компания", "#companies"),
    "reason": (RejectReason, "причина отклонения", "#reasons"),
}


def clean_text(value, limit=200):
    return " ".join(str(value or "").split())[:limit]


def bot_region_stats():
    """Сотрудники, фото и роддома по городам из базы бота."""
    connection = bot_database()
    if not connection:
        return {}, []
    try:
        users = {
            row["city"]: row["employees"]
            for row in connection.execute(
                """SELECT TRIM(city) AS city, COUNT(*) AS employees FROM users
                   WHERE TRIM(COALESCE(city, '')) != '' GROUP BY TRIM(city)"""
            )
        }
        photos = {
            row["city"]: row["photos"]
            for row in connection.execute(
                """SELECT TRIM(sender.city) AS city, COUNT(*) AS photos FROM photos AS p
                   JOIN users AS sender ON sender.telegram_id = p.sender_telegram_id
                   WHERE TRIM(COALESCE(sender.city, '')) != '' GROUP BY TRIM(sender.city)"""
            )
        }
        hospitals = []
        if database_table_exists(connection, "employee_hospitals"):
            hospitals = [dict(row) for row in connection.execute(
                """SELECT TRIM(eh.city) AS city, TRIM(eh.maternity_hospital) AS hospital,
                          COUNT(DISTINCT eh.telegram_id) AS employees
                   FROM employee_hospitals AS eh
                   WHERE TRIM(COALESCE(eh.maternity_hospital, '')) != ''
                   GROUP BY TRIM(eh.city), TRIM(eh.maternity_hospital)
                   ORDER BY city, hospital"""
            )]
    except Exception:  # noqa: BLE001 — справочник открывается и без базы бота
        return {}, []
    finally:
        connection.close()
    stats = {}
    for city in set(users) | set(photos):
        stats[doctor_search_key(city)] = {
            "name": city, "employees": users.get(city, 0), "photos": photos.get(city, 0),
        }
    return stats, hospitals


@permission_required("dictionaries.manage")
def dictionaries(request):
    stats, hospitals = bot_region_stats()
    regions = list(Region.objects.select_related("company"))
    known = set()
    for region in regions:
        key = doctor_search_key(region.name)
        known.add(key)
        found = stats.get(key, {})
        region.employees = found.get("employees", 0)
        region.photos = found.get("photos", 0)
    missing = sorted(
        (item for key, item in stats.items() if key not in known), key=lambda item: item["name"],
    )
    return render(request, "dashboard/dictionaries.html", {
        "regions": regions,
        "missing_regions": missing,
        "companies": Company.objects.all(),
        "reasons": RejectReason.objects.all(),
        "hospitals": hospitals,
    })


def _back(kind):
    return redirect(f"/dictionaries/{KINDS[kind][2]}")


@permission_required("dictionaries.manage")
@require_POST
def dictionary_save(request, kind, item_id=None):
    """Добавить или изменить запись справочника."""
    if kind not in KINDS:
        raise Http404
    model, label, _ = KINDS[kind]
    item = None
    if item_id is not None:
        item = model.objects.filter(pk=item_id).first()
        if item is None:
            raise Http404
    before = _describe(kind, item) if item else ""

    if kind == "reason":
        text = clean_text(request.POST.get("text"))
        if not text:
            messages.error(request, "Напишите текст причины.")
            return _back(kind)
        item = item or RejectReason(order=(RejectReason.objects.aggregate(top=Max("order"))["top"] or 0) + 1)
        item.text = text
    else:
        name = clean_text(request.POST.get("name"))
        if not name:
            messages.error(request, "Укажите название.")
            return _back(kind)
        item = item or model()
        item.name = name
        if kind == "region":
            prefix = request.POST.get("qr_prefix", "").strip()
            if prefix and not re.fullmatch(r"\d{2}", prefix):
                messages.error(request, "Код региона в QR — две цифры, например 01.")
                return _back(kind)
            if prefix and Region.objects.filter(qr_prefix=prefix).exclude(pk=item.pk).exists():
                messages.error(request, f"Код {prefix} уже занят другим регионом.")
                return _back(kind)
            item.qr_prefix = prefix
            company_id = request.POST.get("company", "")
            item.company = Company.objects.filter(pk=company_id).first() if company_id.isdigit() else None
    if item_id is not None:
        # В форме изменения флажок «показывать» есть всегда; новая запись видна сразу.
        item.is_active = bool(request.POST.get("is_active"))
    try:
        with transaction.atomic():
            item.save()
    except IntegrityError:
        messages.error(request, f"Такая {label} уже есть в справочнике." if kind != "region" else "Такой регион уже есть.")
        return _back(kind)

    after = _describe(kind, item)
    if item_id is None:
        audit.record(request, "dictionary_add", f"Справочник «{label}»: добавлено {after}",
                     object_type=kind, object_id=item.pk)
        messages.success(request, f"Добавлено: {after}.")
    elif before != after:
        audit.record(request, "dictionary_edit", f"Справочник «{label}»: {before} → {after}",
                     object_type=kind, object_id=item.pk)
        messages.success(request, "Изменения сохранены.")
    return _back(kind)


@permission_required("dictionaries.manage")
@require_POST
def dictionary_delete(request, kind, item_id):
    if kind not in KINDS:
        raise Http404
    model, label, _ = KINDS[kind]
    item = model.objects.filter(pk=item_id).first()
    if item is None:
        raise Http404
    description = _describe(kind, item)
    item.delete()
    audit.record(request, "dictionary_delete", f"Справочник «{label}»: удалено {description}",
                 object_type=kind, object_id=item_id)
    messages.success(request, f"Удалено: {description}.")
    return _back(kind)


def _describe(kind, item):
    if kind == "reason":
        text = f"«{item.text}»"
    elif kind == "region":
        text = f"«{item.name}»" + (f" (код {item.qr_prefix})" if item.qr_prefix else "")
        if item.company_id:
            text += f", {item.company.name}"
    else:
        text = f"«{item.name}»"
    return text + ("" if item.is_active else " — скрыто")
