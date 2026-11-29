"""Справочники (ТЗ, 5.3 п. 11): регионы, территории, компании, причины отклонения, роддома."""

import re

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .. import audit
from ..access import location_key, permission_required
from ..db import bot_database, database_table_exists
from ..models import Company, Doctor, HospitalTerritory, Region, RejectReason, Territory
from ..text import doctor_search_key

KINDS = {
    "region": (Region, "регион", "#regions"),
    "company": (Company, "компания", "#companies"),
    "reason": (RejectReason, "причина отклонения", "#reasons"),
    "territory": (Territory, "территория", "#territories"),
    "doctor": (Doctor, "врач", "doctors/"),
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
    territories = list(Territory.objects.select_related("region"))
    assigned = {
        location_key(link.city, link.hospital): link.territory_id
        for link in HospitalTerritory.objects.all()
    }
    hospital_counts = {}
    for territory_id in assigned.values():
        hospital_counts[territory_id] = hospital_counts.get(territory_id, 0) + 1
    for territory in territories:
        territory.hospital_count = hospital_counts.get(territory.pk, 0)
    for item in hospitals:
        city_key = doctor_search_key(item["city"])
        item["territory_id"] = assigned.get(location_key(item["city"], item["hospital"]))
        item["territory_options"] = [
            territory for territory in territories
            if doctor_search_key(territory.region.name) == city_key
        ]
    return render(request, "dashboard/dictionaries.html", {
        "regions": regions,
        "missing_regions": missing,
        "companies": Company.objects.all(),
        "reasons": RejectReason.objects.all(),
        "territories": territories,
        "hospitals": hospitals,
        "doctor_count": Doctor.objects.count(),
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

    if kind == "doctor":
        full_name = clean_text(request.POST.get("full_name"))
        if not full_name:
            messages.error(request, "Укажите ФИО врача.")
            return _back(kind)
        region_id = request.POST.get("region", "")
        item = item or Doctor()
        item.full_name = full_name
        item.region = Region.objects.filter(pk=region_id).first() if region_id.isdigit() else None
        item.hospital = clean_text(request.POST.get("hospital"))
    elif kind == "territory":
        name = clean_text(request.POST.get("name"))
        region_id = request.POST.get("region", "")
        region = Region.objects.filter(pk=region_id).first() if region_id.isdigit() else None
        if not name or region is None:
            messages.error(request, "Укажите название территории и регион.")
            return _back(kind)
        item = item or Territory()
        item.name, item.region = name, region
    elif kind == "reason":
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
        messages.error(request, {
            "region": "Такой регион уже есть.", "doctor": "Такой врач уже есть в справочнике.",
        }.get(kind, f"Такая {label} уже есть в справочнике."))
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
    elif kind == "territory":
        text = f"«{item.name}» ({item.region.name})"
    elif kind == "doctor":
        place = ", ".join(part for part in (item.region.name if item.region_id else "", item.hospital) if part)
        text = f"«{item.full_name}»" + (f" ({place})" if place else "")
    elif kind == "region":
        text = f"«{item.name}»" + (f" (код {item.qr_prefix})" if item.qr_prefix else "")
        if item.company_id:
            text += f", {item.company.name}"
    else:
        text = f"«{item.name}»"
    return text + ("" if item.is_active else " — скрыто")


@permission_required("dictionaries.manage")
@require_POST
def hospital_territory(request):
    """Привязать роддом к территории или убрать привязку."""
    city = clean_text(request.POST.get("city"))
    hospital = clean_text(request.POST.get("hospital"))
    if not city or not hospital:
        messages.error(request, "Не указан роддом.")
        return redirect("/dictionaries/#hospitals")
    territory_id = request.POST.get("territory", "")
    territory = Territory.objects.select_related("region").filter(pk=territory_id).first() if territory_id.isdigit() else None
    if territory and doctor_search_key(territory.region.name) != doctor_search_key(city):
        messages.error(request, "Территория из другого региона.")
        return redirect("/dictionaries/#hospitals")
    link = HospitalTerritory.objects.filter(city=city, hospital=hospital).select_related("territory").first()
    before = link.territory.name if link else ""
    if territory is None:
        if link:
            link.delete()
    elif link:
        link.territory = territory
        link.save(update_fields=["territory"])
    else:
        HospitalTerritory.objects.create(city=city, hospital=hospital, territory=territory)
    after = territory.name if territory else ""
    if before != after:
        audit.record(
            request, "dictionary_edit",
            f"Роддом «{hospital}» ({city}): территория {before or '—'} → {after or '—'}",
            object_type="hospital_territory", object_id=f"{city}|{hospital}",
        )
        messages.success(request, f"Роддом «{hospital}»: {('территория «' + after + '»') if after else 'без территории'}.")
    return redirect("/dictionaries/#hospitals")
