"""Справочники, защита входа, свой пароль и быстрый вход для показа."""
import gc
import sqlite3
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from ..models import AuditEvent, Company, Region, RejectReason, StaffProfile
from ..roles import ADMIN, PHOTO_OPERATOR, SUPERVISOR

PASSWORD = "Ochen-Slozhnyi-Parol-42"


@override_settings(CREATOR_DJANGO_USERNAME="")
class DictionaryLoginTests(TestCase):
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
            CREATE TABLE employee_hospitals (telegram_id INTEGER, city TEXT, maternity_hospital TEXT);
            INSERT INTO users VALUES (1, 'Medic A', NULL, 'Ташкент', 'Роддом 1', 'Медик', '0001', 1);
            INSERT INTO users VALUES (2, 'Medic B', NULL, 'Нукус', 'Роддом 2', 'Медик', '0002', 1);
            INSERT INTO employee_hospitals VALUES (1, 'Ташкент', 'Роддом 1');
            INSERT INTO photos (id, sender_telegram_id, doctor_name, sent_at, review_status, review_reason, image)
                VALUES (1, 1, 'Doctor A', '2026-09-01T10:00:00+00:00', 'Нет явных признаков', '', X'00');
        """)
        connection.commit()
        connection.close()
        override = override_settings(BOT_DB_PATH=self.db_path)
        override.enable()
        self.addCleanup(override.disable)

        self.admin = self.make_user("admin_user", ADMIN)
        self.operator = self.make_user("operator", PHOTO_OPERATOR)

    def make_user(self, username, role, regions=""):
        user = get_user_model().objects.create_user(username, password=PASSWORD)
        StaffProfile.objects.create(user=user, role=role, regions=regions)
        return user

    # ---------- Справочники ----------

    def test_seeded_dictionaries_and_bot_statistics(self):
        self.assertEqual(Region.objects.get(qr_prefix="01").name, "Ташкент")
        self.assertEqual(RejectReason.objects.count(), 7)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("dictionaries"))
        self.assertEqual(response.status_code, 200)
        tashkent = next(region for region in response.context["regions"] if region.name == "Ташкент")
        self.assertEqual((tashkent.employees, tashkent.photos), (1, 1))
        # Город из бота, которого нет в справочнике, предлагается добавить.
        self.assertEqual([item["name"] for item in response.context["missing_regions"]], ["Нукус"])
        self.assertEqual(response.context["hospitals"][0]["hospital"], "Роддом 1")

    def test_operator_cannot_manage_dictionaries(self):
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(reverse("dictionaries")).status_code, 403)
        response = self.client.post(reverse("dictionary_add", args=["company"]), {"name": "Atlanta"})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Company.objects.exists())

    def test_region_add_edit_delete_are_logged(self):
        self.client.force_login(self.admin)
        company = Company.objects.create(name="Atlanta")
        self.client.post(reverse("dictionary_add", args=["region"]),
                         {"name": "  Нукус ", "qr_prefix": "14", "company": str(company.pk)})
        region = Region.objects.get(name="Нукус")
        self.assertEqual((region.qr_prefix, region.company, region.is_active), ("14", company, True))

        self.client.post(reverse("dictionary_edit", args=["region", region.pk]), {"name": "Нукус", "qr_prefix": "14"})
        region.refresh_from_db()
        self.assertFalse(region.is_active)  # флажок не отмечен — регион скрыт
        self.assertIsNone(region.company)

        self.client.post(reverse("dictionary_delete", args=["region", region.pk]))
        self.assertFalse(Region.objects.filter(pk=region.pk).exists())
        actions = list(AuditEvent.objects.filter(object_type="region").order_by("id").values_list("action", flat=True))
        self.assertEqual(actions, ["dictionary_add", "dictionary_edit", "dictionary_delete"])

    def test_region_prefix_is_validated(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("dictionary_add", args=["region"]), {"name": "Нукус", "qr_prefix": "1a"})
        self.client.post(reverse("dictionary_add", args=["region"]), {"name": "Нукус", "qr_prefix": "01"})
        self.assertFalse(Region.objects.filter(name="Нукус").exists())
        self.client.post(reverse("dictionary_add", args=["region"]), {"name": "Ташкент"})
        self.assertEqual(Region.objects.filter(name="Ташкент").count(), 1)

    def test_reject_reasons_come_from_dictionary(self):
        RejectReason.objects.all().delete()
        self.client.force_login(self.admin)
        self.client.post(reverse("dictionary_add", args=["reason"]), {"text": "Не та упаковка"})
        hidden = RejectReason.objects.create(text="Скрытая причина", is_active=False, order=5)
        response = self.client.get(reverse("photo_detail", args=[1]))
        self.assertContains(response, "Не та упаковка")
        self.assertNotContains(response, hidden.text)

    # ---------- Регионы пользователя галочками ----------

    def test_user_regions_from_checkboxes(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("user_add"), {
            "username": "boss", "full_name": "Boss", "role": SUPERVISOR,
            "password": PASSWORD, "region_choice": ["Ташкент", "Самарканд"], "regions": "Нукус",
        })
        profile = StaffProfile.objects.get(user__username="boss")
        self.assertEqual(profile.region_list(), ["Ташкент", "Самарканд", "Нукус"])

    # ---------- Вход ----------

    def test_login_is_locked_after_too_many_failures(self):
        url = reverse("login")
        for _ in range(4):
            self.client.post(url, {"username": "operator", "password": "wrong"})
        response = self.client.post(url, {"username": "operator", "password": "wrong"})
        self.assertContains(response, "Вход временно закрыт")
        # Даже верный пароль не пускает, пока идёт блокировка.
        response = self.client.post(url, {"username": "operator", "password": PASSWORD})
        self.assertContains(response, "Слишком много неверных попыток")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(AuditEvent.objects.filter(action="login_blocked", username="operator").exists())
        # Другой логин блокировка не задевает.
        self.client.post(url, {"username": "admin_user", "password": PASSWORD})
        self.assertIn("_auth_user_id", self.client.session)

    def test_remaining_attempts_are_shown(self):
        url = reverse("login")
        self.client.post(url, {"username": "operator", "password": "wrong"})
        response = self.client.post(url, {"username": "operator", "password": "wrong"})
        self.assertContains(response, "3")
        self.assertContains(response, "попыт")

    def test_login_page_hints(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, "Забыли пароль?")
        self.assertContains(response, "Включён Caps Lock")
        self.assertContains(response, 'name="remember" value="1" checked')
        self.assertContains(response, "Запомнить меня на 14 дней")
        self.assertContains(response, "После 5 неверных паролей")

    def test_error_keeps_login_and_focuses_password(self):
        response = self.client.post(reverse("login"), {"username": "operator", "password": "wrong"})
        self.assertContains(response, "auth-card has-error")
        self.assertContains(response, 'value="operator"')
        self.assertContains(response, 'aria-invalid="true"')
        self.assertRegex(response.content.decode(), r'id="login-password"[^>]*autofocus')
        # Галочку сняли — после ошибки она так и остаётся снятой.
        self.assertNotContains(response, 'name="remember" value="1" checked')

    def test_remember_me_controls_session_length(self):
        url = reverse("login")
        self.client.post(url, {"username": "operator", "password": PASSWORD, "remember": "1"})
        self.assertIn("_auth_user_id", self.client.session)
        self.assertFalse(self.client.session.get_expire_at_browser_close())
        self.client.logout()

        self.client.post(url, {"username": "operator", "password": PASSWORD})
        self.assertIn("_auth_user_id", self.client.session)
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_admin_site_is_off_by_default(self):
        self.assertEqual(self.client.get("/admin/").status_code, 404)

    def test_login_page_has_no_quick_buttons_by_default(self):
        response = self.client.get(reverse("login"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-quick-role")
        self.assertEqual(self.client.post(reverse("demo_login", args=["admin"])).status_code, 404)
        self.assertFalse(get_user_model().objects.filter(username__startswith="demo-").exists())

    @override_settings(DEMO_QUICK_LOGIN=True)
    def test_quick_login_for_show_opens_role(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, 'data-quick-role="supervisor"')
        self.assertEqual(self.client.get(reverse("demo_login", args=["admin"])).status_code, 405)
        self.assertEqual(self.client.post(reverse("demo_login", args=["nobody"])).status_code, 404)

        response = self.client.post(reverse("demo_login", args=["supervisor"]))
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        user = get_user_model().objects.get(username="demo-supervisor")
        self.assertFalse(user.has_usable_password())
        self.assertEqual((user.staff_profile.role, user.staff_profile.regions), (SUPERVISOR, "Ташкент"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        # Под ролью руководителя управление закрыто.
        self.assertEqual(self.client.get(reverse("users")).status_code, 403)

    # ---------- Мой аккаунт ----------

    def test_account_password_change(self):
        self.client.force_login(self.operator)
        response = self.client.get(reverse("account"))
        self.assertContains(response, "Сменить пароль")
        new_password = "Drugoi-Slozhnyi-Parol-77"
        response = self.client.post(reverse("account"), {
            "old_password": "wrong", "new_password1": new_password, "new_password2": new_password,
        })
        self.operator.refresh_from_db()
        self.assertTrue(self.operator.check_password(PASSWORD))
        self.client.post(reverse("account"), {
            "old_password": PASSWORD, "new_password1": new_password, "new_password2": new_password,
        })
        self.operator.refresh_from_db()
        self.assertTrue(self.operator.check_password(new_password))
        # Сессия не сбрасывается после смены пароля.
        self.assertEqual(self.client.get(reverse("account")).status_code, 200)
        self.assertTrue(AuditEvent.objects.filter(action="user_password", username="operator").exists())
