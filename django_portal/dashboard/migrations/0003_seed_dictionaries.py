"""Начальные справочники: регионы с кодами QR и частые причины отклонения.

Значения записаны прямо здесь, а не взяты из кода приложения: миграция должна
давать один и тот же результат, даже если код потом поменяется.
"""

from django.db import migrations

REGIONS = [
    ("01", "Ташкент"), ("02", "Самарканд"), ("03", "Карши"), ("04", "Бухара"),
    ("05", "Фергана"), ("06", "Андижан"), ("07", "Ургенч"), ("08", "Наманган"),
    ("09", "Денау"), ("10", "Термез"), ("11", "Коканд"), ("12", "Джиззах"),
    ("13", "Навои"),
]

REASONS = [
    "Не видно код на упаковке",
    "Не читаются ФИО или дата",
    "Повторное фото уже принятой упаковки",
    "Не та продукция или не NUPPI 1",
    "Фото размыто или слишком тёмное",
    "Признаки монтажа или правки",
    "Фото с экрана, а не с упаковки",
]


def seed(apps, schema_editor):
    region_model = apps.get_model("dashboard", "Region")
    reason_model = apps.get_model("dashboard", "RejectReason")
    for prefix, name in REGIONS:
        region_model.objects.get_or_create(name=name, defaults={"qr_prefix": prefix})
    for order, text in enumerate(REASONS, start=1):
        reason_model.objects.get_or_create(text=text, defaults={"order": order})


def unseed(apps, schema_editor):
    apps.get_model("dashboard", "Region").objects.filter(name__in=[name for _, name in REGIONS]).delete()
    apps.get_model("dashboard", "RejectReason").objects.filter(text__in=REASONS).delete()


class Migration(migrations.Migration):
    dependencies = [("dashboard", "0002_dictionaries")]
    operations = [migrations.RunPython(seed, unseed)]
