"""Данные самого сайта: профили пользователей и журнал действий.

Фото, сотрудники бота и переписка по-прежнему хранятся в базе бота.
"""

from django.conf import settings
from django.db import models

from .roles import DEFAULT_ROLE, ROLE_CHOICES
from .text import doctor_search_key


class StaffProfile(models.Model):
    """Роль и регионы пользователя сайта."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_profile",
    )
    full_name = models.CharField("ФИО", max_length=200, blank=True)
    role = models.CharField("Роль", max_length=32, choices=ROLE_CHOICES, default=DEFAULT_ROLE)
    regions = models.TextField(
        "Регионы", blank=True,
        help_text="Города через запятую. Пусто — все регионы.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "профиль пользователя"
        verbose_name_plural = "профили пользователей"

    def __str__(self):
        return self.full_name or self.user.get_username()

    def region_list(self):
        seen, result = set(), []
        for item in self.regions.split(","):
            name = " ".join(item.split())
            key = doctor_search_key(name)
            if key and key not in seen:
                seen.add(key)
                result.append(name)
        return result


class AuditEvent(models.Model):
    """Одна запись журнала: кто, когда и что сделал."""

    created_at = models.DateTimeField("Когда", auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="audit_events",
    )
    # Логин и роль сохраняются текстом: запись остаётся понятной, даже если
    # пользователя потом переименуют или удалят.
    username = models.CharField("Логин", max_length=150, blank=True)
    role = models.CharField("Роль", max_length=32, blank=True)
    action = models.CharField("Действие", max_length=40, db_index=True)
    object_type = models.CharField("Объект", max_length=40, blank=True)
    object_id = models.CharField("Номер объекта", max_length=64, blank=True)
    summary = models.TextField("Описание", blank=True)
    details = models.JSONField("Подробности", default=dict, blank=True)
    ip = models.GenericIPAddressField("IP", null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "событие журнала"
        verbose_name_plural = "журнал действий"
        indexes = [models.Index(fields=["object_type", "object_id"])]

    def __str__(self):
        return f"{self.created_at:%d.%m.%Y %H:%M} {self.username}: {self.summary}"


class Company(models.Model):
    """Компания заказчика. Пригодится для отчётов по нескольким компаниям (ТЗ, 5.3)."""

    name = models.CharField("Название", max_length=200, unique=True)
    is_active = models.BooleanField("Активна", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "компания"
        verbose_name_plural = "компании"

    def __str__(self):
        return self.name


class Region(models.Model):
    """Регион (город) — как его пишут сотрудники в боте, и код региона для QR."""

    name = models.CharField("Название", max_length=200, unique=True)
    qr_prefix = models.CharField(
        "Код в QR", max_length=2, blank=True,
        help_text="Две цифры в начале кода на упаковке, например 01 для Ташкента.",
    )
    company = models.ForeignKey(
        Company, null=True, blank=True, on_delete=models.SET_NULL, related_name="regions",
    )
    is_active = models.BooleanField("Активен", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["qr_prefix", "name"]
        verbose_name = "регион"
        verbose_name_plural = "регионы"

    def __str__(self):
        return self.name


class RejectReason(models.Model):
    """Готовая причина отклонения фото — кнопка в форме решения оператора."""

    text = models.CharField("Текст", max_length=200, unique=True)
    is_active = models.BooleanField("Показывать", default=True)
    order = models.PositiveIntegerField("Порядок", default=0)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "причина отклонения"
        verbose_name_plural = "причины отклонения"

    def __str__(self):
        return self.text


class Territory(models.Model):
    """Территория внутри региона (ТЗ, 5.3): группа роддомов одного представителя или района."""

    name = models.CharField("Название", max_length=200)
    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="territories")
    is_active = models.BooleanField("Активна", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["region__name", "name"]
        verbose_name = "территория"
        verbose_name_plural = "территории"
        constraints = [
            models.UniqueConstraint(fields=["region", "name"], name="unique_territory_in_region"),
        ]

    def __str__(self):
        return f"{self.region.name} · {self.name}"


class HospitalTerritory(models.Model):
    """К какой территории относится роддом. Роддома живут в базе бота, поэтому связь — по названию."""

    city = models.CharField("Город", max_length=200)
    hospital = models.CharField("Роддом", max_length=200)
    territory = models.ForeignKey(Territory, on_delete=models.CASCADE, related_name="hospitals")

    class Meta:
        ordering = ["city", "hospital"]
        verbose_name = "роддом территории"
        verbose_name_plural = "роддома территорий"
        constraints = [
            models.UniqueConstraint(fields=["city", "hospital"], name="unique_hospital_territory"),
        ]

    def __str__(self):
        return f"{self.city} · {self.hospital} → {self.territory.name}"


class Doctor(models.Model):
    """Врач из справочника: правильное написание ФИО, регион и роддом."""

    full_name = models.CharField("ФИО", max_length=200)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.SET_NULL, related_name="doctors")
    hospital = models.CharField("Роддом", max_length=200, blank=True)
    is_active = models.BooleanField("Активен", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["full_name"]
        verbose_name = "врач"
        verbose_name_plural = "врачи"
        constraints = [
            models.UniqueConstraint(fields=["full_name", "region"], name="unique_doctor_in_region"),
        ]

    def __str__(self):
        return self.full_name
