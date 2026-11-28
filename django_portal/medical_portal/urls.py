from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

# Стандартная админка Django по умолчанию выключена (ТЗ, п. 9.2): всё нужное
# есть в самой панели. Если она понадобится, задайте в .env свой адрес, например
# DJANGO_ADMIN_PATH=secret-admin-7f3k — без слешей.
ADMIN_PATH = settings.DJANGO_ADMIN_PATH.strip("/")

urlpatterns = [
    *([path(f"{ADMIN_PATH}/", admin.site.urls)] if ADMIN_PATH else []),
    # Django использует этот адрес по умолчанию после входа. Оставляем
    # перенаправление как защиту для старых настроек или закладок браузера.
    path("accounts/profile/", RedirectView.as_view(pattern_name="dashboard", permanent=False)),
    path("", include("dashboard.urls")),
]
