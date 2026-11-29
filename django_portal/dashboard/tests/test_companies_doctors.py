"""Компании и территории в фильтрах и отчётах, справочник врачей и объединение написаний."""
import gc
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import unquote

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from ..db import ensure_photo_checks_table
from ..models import (
    AuditEvent,
    Company,
    Doctor,
    HospitalTerritory,
    Region,
    StaffProfile,
    Territory,
)
from ..roles import ADMIN, PHOTO_OPERATOR, SUPERVISOR

PASSWORD = "Ochen-Slozhnyi-Parol-42"


@override_settings(CREATOR_DJANGO_USERNAME="")
class CompaniesDoctorsTests(TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(gc.collect)
        self.db_path = Path(self.temporary.name) / "bot.sqlite3"
        connection = sqlite3.connect(self.db_path)
        connection.executescript("""
            CREATE TABLE users (telegram_id INTEGER PRIMARY KEY, full_name TEXT, username TEXT,
                city TEXT, maternity_hospital TEXT, role TEXT, medic_code TEXT, is_active INTEGER);
            CREATE TABLE photos (id INTEGER PRIMARY KEY, sender_telegram_id INTEGER, doctor_name TEXT,
                sent_at TEXT, photo_date TEXT, mother_name TEXT, review_status TEXT, review_reason TEXT,
                code_status TEXT, image_digest TEXT, qr_data TEXT, original_photo_id INTEGER,
                maternity_hospital TEXT, image BLOB);
            CREATE TABLE employee_hospitals (telegram_id INTEGER, city TEXT, maternity_hospital TEXT);
            CREATE TABLE visits (id INTEGER PRIMARY KEY, sender_telegram_id INTEGER, city TEXT,
                maternity_hospital TEXT, doctor_name TEXT, started_at TEXT);
            INSERT INTO users VALUES (1, 'Медик 1', NULL, 'Ташкент', 'Роддом 1', 'Медик', '1', 1);
            INSERT INTO users VALUES (2, 'Медик 2', NULL, 'Ташкент', 'Роддом 2', 'Медик', '2', 1);
            INSERT INTO users VALUES (3, 'Медик 3', NULL, 'Нукус', 'Роддом 3', 'Медик', '3', 1);
            INSERT INTO employee_hospitals VALUES (1, 'Ташкент', 'Роддом 1'), (2, 'Ташкент', 'Роддом 2'),
                (3, 'Нукус', 'Роддом 3');
            INSERT INTO photos (id, sender_telegram_id, doctor_name, sent_at, maternity_hospital, review_status, image) VALUES
                (1, 1, 'Иванова Анна', '2026-11-20T06:00:00+00:00', 'Роддом 1', 'Нет явных признаков', X'00'),
                (2, 1, 'Иванова Анна', '2026-11-20T07:00:00+00:00', 'Роддом 1', 'Нет явных признаков', X'00'),
                (3, 2, 'иванова  анна', '2026-11-20T08:00:00+00:00', 'Роддом 2', 'Нет явных признаков', X'00'),
                (4, 2, 'Иваноа Анна', '2026-11-20T09:00:00+00:00', 'Роддом 2', 'Нет явных признаков', X'00'),
                (5, 3, 'Петров Олег', '2026-11-20T10:00:00+00:00', 'Роддом 3', 'Нет явных признаков', X'00'),
                (6, 3, 'Иванова Анна', '2026-11-20T11:00:00+00:00', 'Роддом 3', 'Нет явных признаков', X'00');
            INSERT INTO visits VALUES (1, 2, 'Ташкент', 'Роддом 2', 'иванова  анна', '2026-11-20T08:00:00+00:00');
        """)
        ensure_photo_checks_table(connection)
        connection.executescript("""
            INSERT INTO photo_checks (photo_id, manual_decision) VALUES
                (1, 'accepted'), (2, 'accepted'), (3, 'accepted'), (5, 'accepted'), (6, 'accepted');
        """)
        connection.commit()
        connection.close()
        database = override_settings(BOT_DB_PATH=self.db_path)
        database.enable()
        self.addCleanup(database.disable)

        self.tashkent = Region.objects.get(name="Ташкент")
        self.nukus = Region.objects.create(name="Нукус", qr_prefix="14")
        self.company = Company.objects.create(name="Atlanta")
        self.tashkent.company = self.company
        self.tashkent.save()
        self.admin = self.make_user("admin_user", ADMIN)
        self.operator = self.make_user("operator", PHOTO_OPERATOR)
        self.supervisor = self.make_user("boss", SUPERVISOR, "Нукус")

    def make_user(self, username, role, regions=""):
        user = get_user_model().objects.create_user(username, password=PASSWORD)
        StaffProfile.objects.create(user=user, role=role, regions=regions)
        return user

    def photo_ids(self, **params):
        response = self.client.get(reverse("dashboard"), params)
        self.assertEqual(response.status_code, 200)
        return sorted(photo["id"] for photo in response.context["photos"]), response

    # ---------- Компании ----------

    def test_company_filter_limits_photos_and_reports(self):
        self.client.force_login(self.admin)
        ids, response = self.photo_ids(company=self.company.pk)
        self.assertEqual(ids, [1, 2, 3, 4])
        self.assertContains(response, "Компания:")
        self.assertEqual(self.photo_ids()[0], [1, 2, 3, 4, 5, 6])

        report = self.client.get(reverse("reports"), {"company": self.company.pk})
        self.assertEqual(report.context["decision_counts"]["accepted"], 3)
        self.assertContains(report, "Только: компания «Atlanta»")

        export = self.client.get(reverse("export_full_ten_day_report"), {
            "company": self.company.pk, "date_from": "2026-11-20", "date_to": "2026-11-20",
        })
        self.assertEqual(export.status_code, 200)
        self.assertIn("Atlanta", unquote(export["Content-Disposition"]))
        event = AuditEvent.objects.filter(action="export").latest("id")
        self.assertIn("компания «Atlanta»", event.summary)

    def test_company_without_regions_shows_nothing(self):
        empty = Company.objects.create(name="Пустая")
        self.client.force_login(self.admin)
        self.assertEqual(self.photo_ids(company=empty.pk)[0], [])

    def test_supervisor_cannot_widen_scope_with_company(self):
        self.client.force_login(self.supervisor)
        ids, response = self.photo_ids(company=self.company.pk)
        self.assertEqual(ids, [5, 6])
        self.assertEqual(response.context["scope"].companies, [])

    def test_home_by_company(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("home"), {"company": self.company.pk})
        self.assertContains(response, "компания «Atlanta»")
        self.assertEqual([item["name"] for item in response.context["summary"]["regions"]], ["Ташкент"])
        self.assertContains(response, f"company={self.company.pk}&amp;")

    # ---------- Территории ----------

    def test_territory_assignment_and_filter(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("dictionary_add", args=["territory"]), {"name": "Юнусабад", "region": self.tashkent.pk})
        territory = Territory.objects.get(name="Юнусабад")
        self.client.post(reverse("dictionary_add", args=["territory"]), {"name": "Без региона"})
        self.assertFalse(Territory.objects.filter(name="Без региона").exists())

        self.client.post(reverse("hospital_territory"), {"city": "Ташкент", "hospital": "Роддом 1", "territory": territory.pk})
        # Территория другого региона не привязывается.
        self.client.post(reverse("hospital_territory"), {"city": "Нукус", "hospital": "Роддом 3", "territory": territory.pk})
        self.assertEqual(list(HospitalTerritory.objects.values_list("hospital", flat=True)), ["Роддом 1"])

        page = self.client.get(reverse("dictionaries"))
        self.assertEqual(page.context["territories"][0].hospital_count, 1)
        ids, response = self.photo_ids(territory=territory.pk)
        self.assertEqual(ids, [1, 2])
        self.assertContains(response, "Территория:")

        self.client.post(reverse("hospital_territory"), {"city": "Ташкент", "hospital": "Роддом 1", "territory": ""})
        self.assertFalse(HospitalTerritory.objects.exists())
        self.assertEqual(self.photo_ids(territory=territory.pk)[0], [])
        self.assertEqual(AuditEvent.objects.filter(object_type="hospital_territory").count(), 2)

    # ---------- Врачи ----------

    def test_doctor_page_finds_spelling_variants(self):
        Doctor.objects.create(full_name="Петров Олег", region=self.nukus)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("doctors"))
        self.assertEqual(response.status_code, 200)
        groups = response.context["groups"]
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["city"], "Ташкент")
        self.assertEqual({item["name"] for item in groups[0]["variants"]},
                         {"Иванова Анна", "иванова  анна", "Иваноа Анна"})
        self.assertEqual(groups[0]["suggested"], "Иванова Анна")
        # Петров уже в справочнике; Иванова из Нукуса — нет.
        self.assertEqual([(item["name"], item["city"]) for item in response.context["missing"]],
                         [("Иванова Анна", "Нукус")])

    def test_doctor_merge_updates_city_only_and_is_logged(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("doctor_merge"), {
            "city": "Ташкент", "target": "Иванова Анна",
            "variants": ["Иванова Анна", "иванова  анна", "Иваноа Анна"], "add_to_dictionary": "1",
        })
        self.assertRedirects(response, reverse("doctors"), fetch_redirect_response=False)
        connection = sqlite3.connect(self.db_path)
        names = dict(connection.execute("SELECT id, doctor_name FROM photos"))
        visit = connection.execute("SELECT doctor_name FROM visits").fetchone()[0]
        connection.close()
        self.assertEqual([names[i] for i in (1, 2, 3, 4)], ["Иванова Анна"] * 4)
        self.assertEqual(names[5], "Петров Олег")
        self.assertEqual(visit, "Иванова Анна")
        doctor = Doctor.objects.get(full_name="Иванова Анна")
        self.assertEqual(doctor.region, self.tashkent)
        event = AuditEvent.objects.get(action="doctor_merge")
        self.assertEqual((event.details["photos"], event.details["related"]), (2, 1))
        self.assertIn("Иваноа Анна", event.summary)
        self.assertEqual(self.client.get(reverse("doctors")).context["groups"], [])

    def test_doctor_merge_requires_permission(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(reverse("doctors")).status_code, 403)
        response = self.client.post(reverse("doctor_merge"), {
            "city": "Ташкент", "target": "X", "variants": ["Иванова Анна"],
        })
        self.assertEqual(response.status_code, 403)
        connection = sqlite3.connect(self.db_path)
        self.assertEqual(connection.execute("SELECT doctor_name FROM photos WHERE id = 1").fetchone()[0], "Иванова Анна")
        connection.close()

    def test_doctor_dictionary_crud(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("dictionary_add", args=["doctor"]),
                         {"full_name": " Сидорова  Мария ", "region": self.tashkent.pk, "hospital": "Роддом 1"})
        doctor = Doctor.objects.get(full_name="Сидорова Мария")
        self.assertEqual((doctor.region, doctor.hospital), (self.tashkent, "Роддом 1"))
        self.client.post(reverse("dictionary_add", args=["doctor"]),
                         {"full_name": "Сидорова Мария", "region": self.tashkent.pk})
        self.assertEqual(Doctor.objects.filter(full_name="Сидорова Мария").count(), 1)
        self.client.post(reverse("dictionary_edit", args=["doctor", doctor.pk]),
                         {"full_name": "Сидорова Мария Ивановна", "region": "", "is_active": "on"})
        doctor.refresh_from_db()
        self.assertEqual((doctor.full_name, doctor.region), ("Сидорова Мария Ивановна", None))
        self.client.post(reverse("dictionary_delete", args=["doctor", doctor.pk]))
        self.assertFalse(Doctor.objects.exists())
        actions = list(AuditEvent.objects.filter(object_type="doctor").order_by("id").values_list("action", flat=True))
        self.assertEqual(actions, ["dictionary_add", "dictionary_edit", "dictionary_delete"])
