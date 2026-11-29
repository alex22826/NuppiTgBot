"""Главная панель и настройки в программе."""
import gc
import os
import sqlite3
import tempfile
from datetime import datetime
from datetime import timezone as datetime_timezone
from pathlib import Path
from unittest.mock import patch

import bot
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from ..bot_settings import current_settings
from ..db import bot_database, ensure_photo_checks_table
from ..models import AuditEvent, StaffProfile
from ..reports import full_ten_day_report_data
from ..roles import ADMIN, PHOTO_OPERATOR, SUPERVISOR

PASSWORD = "Ochen-Slozhnyi-Parol-42"
# 20 ноября 2026, 10:00 по Ташкенту.
NOW = datetime(2026, 11, 20, 5, 0, tzinfo=datetime_timezone.utc)
ENV = {"BOT_WORK_START_HOUR": "7", "BOT_WORK_END_HOUR": "19", "PHOTO_PAYMENT_RATE_SUM": "100000"}


@override_settings(CREATOR_DJANGO_USERNAME="")
class HomeSettingsTests(TestCase):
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
                code_status TEXT, image_digest TEXT, qr_data TEXT, original_photo_id INTEGER, image BLOB);
            INSERT INTO users VALUES (1, 'Медик Ташкент', NULL, 'Ташкент', 'Роддом 1', 'Медик', '0001', 1);
            INSERT INTO users VALUES (2, 'Медик Нукус', NULL, 'Нукус', 'Роддом 2', 'Медик', '0002', 1);
            INSERT INTO users VALUES (3, 'Новичок', NULL, 'Ташкент', 'Роддом 1', 'Медик', '0003', 1);
            INSERT INTO photos (id, sender_telegram_id, sent_at, review_status, image) VALUES
                (1, 1, '2026-11-20T04:00:00+00:00', 'Возможная копия', X'00'),
                (2, 1, '2026-11-19T06:00:00+00:00', 'Нет явных признаков', X'00'),
                (3, 2, '2026-11-20T03:00:00+00:00', 'Нет явных признаков', X'00'),
                (4, 2, '2026-10-30T06:00:00+00:00', 'Нет явных признаков', X'00'),
                (5, 1, '2026-11-19T20:00:00+00:00', 'Нет явных признаков', X'00');
        """)
        ensure_photo_checks_table(connection)
        connection.executescript("""
            INSERT INTO photo_checks (photo_id, decision, manual_decision) VALUES
                (1, 'review', NULL), (2, 'review', 'accepted'), (3, 'review', 'rejected'),
                (4, 'review', NULL), (5, 'review', 'accepted');
        """)
        connection.commit()
        connection.close()
        database = override_settings(BOT_DB_PATH=self.db_path)
        database.enable()
        self.addCleanup(database.disable)
        for patcher in (patch.dict(os.environ, ENV), patch("django.utils.timezone.now", return_value=NOW)):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.admin = self.make_user("admin_user", ADMIN)
        self.operator = self.make_user("operator", PHOTO_OPERATOR)
        self.supervisor = self.make_user("boss", SUPERVISOR, "Ташкент")

    def make_user(self, username, role, regions=""):
        user = get_user_model().objects.create_user(username, password=PASSWORD)
        StaffProfile.objects.create(user=user, role=role, regions=regions)
        return user

    # ---------- Главная ----------

    def test_login_lands_on_home_and_photos_moved(self):
        response = self.client.post(reverse("login"), {"username": "operator", "password": PASSWORD})
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.assertEqual(reverse("home"), "/")
        self.assertEqual(reverse("dashboard"), "/photos/")
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)

    def test_home_counts_today_month_and_queue(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        summary = response.context["summary"]
        # Фото №5 отправлено в 01:00 по Ташкенту 20-го — это «сегодня», хотя в UTC ещё 19-е.
        self.assertEqual(summary["today"]["total"], 3)
        self.assertEqual(summary["yesterday"]["total"], 1)
        self.assertEqual((summary["month"]["accepted"], summary["month"]["rejected"], summary["month"]["review"]), (2, 1, 1))
        self.assertEqual(summary["waiting_total"], 2)
        self.assertEqual(summary["flagged_total"], 1)
        self.assertEqual(summary["flagged"][0]["id"], 1)
        self.assertEqual(summary["oldest"][0]["id"], 4)
        self.assertEqual(len(summary["chart"]), 14)
        self.assertEqual(summary["chart"][-1]["total"], 3)
        self.assertEqual(summary["medic_count"], 2)
        self.assertEqual(response.context["medics_active"], 3)
        self.assertEqual(response.context["month_amount"], "200 000")
        self.assertContains(response, "Бот принимает фото")
        self.assertContains(response, "Требует внимания")

    def test_supervisor_home_is_limited_to_region(self):
        self.client.force_login(self.supervisor)
        response = self.client.get(reverse("home"))
        summary = response.context["summary"]
        self.assertEqual(summary["today"]["total"], 2)
        self.assertEqual(summary["waiting_total"], 1)
        self.assertEqual([item["name"] for item in summary["regions"]], ["Ташкент"])
        self.assertNotContains(response, "Медик Нукус")
        self.assertNotIn("events", response.context)
        self.assertNotContains(response, reverse("settings"))

    def test_home_shows_recent_actions_to_admin(self):
        AuditEvent.objects.create(username="admin_user", action="photo_delete", summary="Удалено фото №9")
        self.client.force_login(self.admin)
        response = self.client.get(reverse("home"))
        self.assertContains(response, "Удалено фото №9")
        self.assertContains(response, "is-danger")

    def test_home_without_bot_database(self):
        self.client.force_login(self.admin)
        with override_settings(BOT_DB_PATH=Path(self.temporary.name) / "missing.sqlite3"):
            response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Не найдена база бота")

    # ---------- Настройки ----------

    def test_only_admins_open_settings(self):
        for user in (self.operator, self.supervisor):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("settings")).status_code, 403)
            self.client.post(reverse("settings"), {"work_start_hour": "1", "work_end_hour": "2",
                                                   "photo_payment_rate_sum": "1"})
        self.assertEqual(current_settings()["work_start_hour"], 7)

    def test_settings_default_to_env(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("settings"))
        self.assertEqual(response.status_code, 200)
        details = response.context["details"]
        self.assertEqual((details["work_start_hour"]["value"], details["work_end_hour"]["value"]), (7, 19))
        self.assertEqual(details["photo_payment_rate_sum"]["source"], "env")
        self.assertContains(response, "ключ")  # секреты не показываются, только «ключ задан / не задан»

    def test_settings_save_is_logged_and_used_by_reports_and_bot(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("settings"), {
            "work_start_hour": "8", "work_end_hour": "20", "photo_payment_rate_sum": "120000",
        })
        self.assertRedirects(response, reverse("settings"), fetch_redirect_response=False)
        self.assertEqual(current_settings(), {
            "work_start_hour": 8, "work_end_hour": 20, "photo_payment_rate_sum": 120000,
        })
        event = AuditEvent.objects.get(action="settings_change")
        self.assertIn("08:00", event.summary)
        self.assertIn("120 000 сум", event.summary)
        self.assertEqual(event.details["changes"]["work_end_hour"], [19, 20])

        details = self.client.get(reverse("settings")).context["details"]
        self.assertEqual((details["work_start_hour"]["source"], details["work_start_hour"]["updated_by"]),
                         ("site", "admin_user"))

        connection = bot_database()
        try:
            report = full_ten_day_report_data(connection, now=NOW)
        finally:
            connection.close()
        self.assertEqual(report["payment_rate"], 120000)

        # Бот читает ту же таблицу.
        with patch.object(bot, "DB_PATH", self.db_path):
            bot._bot_settings_cache.update(loaded_at=None, values={})
            self.addCleanup(bot._bot_settings_cache.update, loaded_at=None, values={})
            self.assertEqual(bot.bot_work_hours(), (8, 20))
            self.assertEqual(bot.photo_payment_rate(), 120000)
            self.assertTrue(bot.bot_is_open(datetime(2026, 11, 20, 14, 30, tzinfo=datetime_timezone.utc)))
            self.assertFalse(bot.bot_is_open(datetime(2026, 11, 20, 15, 0, tzinfo=datetime_timezone.utc)))

        # Повторное сохранение без изменений в журнал не пишется.
        self.client.post(reverse("settings"), {
            "work_start_hour": "8", "work_end_hour": "20", "photo_payment_rate_sum": "120000",
        })
        self.assertEqual(AuditEvent.objects.filter(action="settings_change").count(), 1)

    def test_invalid_settings_are_rejected(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("settings"), {
            "work_start_hour": "19", "work_end_hour": "9", "photo_payment_rate_sum": "abc",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn("photo_payment_rate_sum", response.context["errors"])
        response = self.client.post(reverse("settings"), {
            "work_start_hour": "19", "work_end_hour": "9", "photo_payment_rate_sum": "5000",
        })
        self.assertContains(response, "позже начала")
        self.assertEqual(current_settings()["work_start_hour"], 7)
        self.assertFalse(AuditEvent.objects.filter(action="settings_change").exists())

    def test_round_the_clock(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("settings"), {"round_the_clock": "1", "photo_payment_rate_sum": "100000"})
        values = current_settings()
        self.assertEqual((values["work_start_hour"], values["work_end_hour"]), (0, 24))
        self.assertContains(self.client.get(reverse("settings")), "круглосуточно")

    def test_broken_stored_value_falls_back_to_env(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute("CREATE TABLE bot_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT, updated_by TEXT)")
        connection.execute("INSERT INTO bot_settings VALUES ('photo_payment_rate_sum', '-5', '', '')")
        connection.execute("INSERT INTO bot_settings VALUES ('work_start_hour', '22', '', '')")
        connection.commit()
        connection.close()
        values = current_settings()
        self.assertEqual(values["photo_payment_rate_sum"], 100000)
        # 22:00–19:00 — бессмыслица, действуют часы из .env.
        self.assertEqual((values["work_start_hour"], values["work_end_hour"]), (7, 19))
