"""Справочник врачей и объединение разных написаний одного врача в фото."""

import sqlite3
from collections import defaultdict
from difflib import SequenceMatcher
from itertools import combinations

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .. import audit
from ..access import permission_required
from ..db import bot_database, database_table_exists
from ..models import Doctor, Region
from ..text import doctor_search_key
from .dictionaries import clean_text

SIMILARITY = 0.88
GROUP_LIMIT = 60
MISSING_LIMIT = 40
BLOCK_LIMIT = 300
NO_CITY = "Без региона"


def doctor_name_stats(connection):
    """Сколько фото у каждого написания врача в каждом городе."""
    if not database_table_exists(connection, "photos"):
        return []
    rows = connection.execute(
        """SELECT TRIM(COALESCE(sender.city, '')) AS city, TRIM(p.doctor_name) AS name,
                  COUNT(*) AS photos, MAX(p.sent_at) AS last_sent
           FROM photos AS p
           LEFT JOIN users AS sender ON sender.telegram_id = p.sender_telegram_id
           WHERE TRIM(COALESCE(p.doctor_name, '')) != ''
           GROUP BY TRIM(COALESCE(sender.city, '')), TRIM(p.doctor_name)"""
    ).fetchall()
    return [dict(row) for row in rows]


def spelling_groups(stats, dictionary):
    """Группы похожих написаний в одном городе: одинаковые без учёта регистра и знаков или почти одинаковые."""
    by_city = defaultdict(list)
    for item in stats:
        by_city[item["city"]].append(item)
    groups = []
    for city, items in by_city.items():
        keys = [doctor_search_key(item["name"]) for item in items]
        parent = list(range(len(items)))

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(left, right):
            parent[find(left)] = find(right)

        first = {}
        for index, key in enumerate(keys):
            if key in first:
                union(index, first[key])
            else:
                first[key] = index
        blocks = defaultdict(list)
        for key, index in first.items():
            blocks[key[:3]].append(index)
        for indexes in blocks.values():
            if len(indexes) > BLOCK_LIMIT:
                continue
            for left, right in combinations(indexes, 2):
                if SequenceMatcher(None, keys[left], keys[right]).ratio() >= SIMILARITY:
                    union(left, right)

        clusters = defaultdict(list)
        for index in range(len(items)):
            clusters[find(index)].append(items[index])
        known = dictionary[doctor_search_key(city)]
        for members in clusters.values():
            if len(members) < 2:
                continue
            members.sort(key=lambda item: (-item["photos"], item["name"]))
            canonical = next(
                (known[doctor_search_key(item["name"])] for item in members
                 if doctor_search_key(item["name"]) in known),
                members[0]["name"],
            )
            groups.append({
                "city": city,
                "city_label": city or NO_CITY,
                "variants": members,
                "total": sum(item["photos"] for item in members),
                "suggested": canonical,
                "in_dictionary": any(doctor_search_key(item["name"]) in known for item in members),
            })
    groups.sort(key=lambda group: (-group["total"], group["city_label"], group["suggested"]))
    return groups


def dictionary_index(doctors):
    """{ключ города: {ключ ФИО: ФИО}} — врачи без региона подходят к любому городу."""
    index = defaultdict(dict)
    common = {}
    for doctor in doctors:
        key = doctor_search_key(doctor.full_name)
        if doctor.region_id:
            index[doctor_search_key(doctor.region.name)][key] = doctor.full_name
        else:
            common[key] = doctor.full_name
    result = defaultdict(lambda: dict(common))
    for city_key, names in index.items():
        result[city_key] = {**common, **names}
    return result


@permission_required("dictionaries.manage")
def doctors(request):
    doctor_list = list(Doctor.objects.select_related("region"))
    dictionary = dictionary_index(doctor_list)
    stats = []
    connection = bot_database()
    database_error = ""
    if connection is None:
        database_error = "База бота не найдена: показан только справочник."
    else:
        try:
            stats = doctor_name_stats(connection)
        except sqlite3.Error:
            database_error = "База бота сейчас недоступна."
        finally:
            connection.close()

    counts = defaultdict(int)
    for item in stats:
        counts[(doctor_search_key(item["city"]), doctor_search_key(item["name"]))] += item["photos"]
    for doctor in doctor_list:
        key = doctor_search_key(doctor.full_name)
        if doctor.region_id:
            doctor.photos = counts.get((doctor_search_key(doctor.region.name), key), 0)
        else:
            doctor.photos = sum(value for (_, name_key), value in counts.items() if name_key == key)

    groups = spelling_groups(stats, dictionary)
    grouped = {(group["city"], item["name"]) for group in groups for item in group["variants"]}
    region_by_key = {doctor_search_key(region.name): region for region in Region.objects.all()}
    missing = [
        {**item, "city_label": item["city"] or NO_CITY,
         "region": region_by_key.get(doctor_search_key(item["city"]))}
        for item in sorted(stats, key=lambda item: (-item["photos"], item["name"]))
        if doctor_search_key(item["name"]) not in dictionary[doctor_search_key(item["city"])]
        and (item["city"], item["name"]) not in grouped
    ]
    return render(request, "dashboard/doctors.html", {
        "doctors": doctor_list,
        "groups": groups[:GROUP_LIMIT],
        "group_count": len(groups),
        "missing": missing[:MISSING_LIMIT],
        "missing_count": len(missing),
        "regions": Region.objects.all(),
        "database_error": database_error,
        "name_count": len({doctor_search_key(item["name"]) for item in stats}),
    })


@permission_required("dictionaries.manage")
@require_POST
def doctor_merge(request):
    """Заменить выбранные написания врача одним во всех фото, визитах и заданиях города."""
    city = clean_text(request.POST.get("city"))
    target = clean_text(request.POST.get("target"))
    variants = [clean_text(value) for value in request.POST.getlist("variants") if clean_text(value)]
    keys = sorted({doctor_search_key(value) for value in variants} - {""})
    if not doctor_search_key(target) or not keys:
        messages.error(request, "Выберите написания и укажите правильное ФИО.")
        return redirect("doctors")
    connection = bot_database(read_only=False)
    if not connection:
        raise Http404
    placeholders = ", ".join("?" for _ in keys)
    city_key = doctor_search_key(city)
    city_sql = (
        "DOCTOR_SEARCH_KEY(COALESCE(sender.city, '')) = ?" if city_key
        else "TRIM(COALESCE(sender.city, '')) = ''"
    )
    city_params = [city_key] if city_key else []
    try:
        with connection:
            photos = connection.execute(
                f"""UPDATE photos SET doctor_name = ? WHERE id IN (
                        SELECT p.id FROM photos AS p
                        LEFT JOIN users AS sender ON sender.telegram_id = p.sender_telegram_id
                        WHERE DOCTOR_SEARCH_KEY(COALESCE(p.doctor_name, '')) IN ({placeholders})
                          AND {city_sql}
                          AND COALESCE(p.doctor_name, '') != ?)""",
                (target, *keys, *city_params, target),
            ).rowcount
            related = 0
            for table in ("visits", "visit_assignments"):
                if city_key and database_table_exists(connection, table):
                    related += connection.execute(
                        f"""UPDATE {table} SET doctor_name = ?
                            WHERE DOCTOR_SEARCH_KEY(COALESCE(doctor_name, '')) IN ({placeholders})
                              AND DOCTOR_SEARCH_KEY(COALESCE(city, '')) = ?
                              AND COALESCE(doctor_name, '') != ?""",
                        (target, *keys, city_key, target),
                    ).rowcount
    finally:
        connection.close()

    added = False
    if request.POST.get("add_to_dictionary"):
        region = next(
            (region for region in Region.objects.all() if doctor_search_key(region.name) == city_key), None,
        )
        _, added = Doctor.objects.get_or_create(full_name=target, region=region)
    city_label = city or NO_CITY
    audit.record(
        request, "doctor_merge",
        f"Врач «{target}» ({city_label}): объединены написания {', '.join('«' + v + '»' for v in variants)}; "
        f"фото изменено: {photos}, визитов и заданий: {related}",
        object_type="doctor", object_id=target, city=city, variants=variants,
        photos=photos, related=related, added_to_dictionary=added,
    )
    messages.success(
        request,
        f"Написания объединены в «{target}»: изменено фото — {photos}"
        + (f", визитов и заданий — {related}" if related else "")
        + (". Врач добавлен в справочник." if added else "."),
    )
    return redirect("doctors")
