"""Мой аккаунт: роль, регионы и смена своего пароля."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.views import LoginView
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .. import audit, login_guard
from ..access import staff_profile, user_regions, user_role
from ..forms import GuardedAuthenticationForm
from ..models import StaffProfile
from ..roles import ADMIN, PERMISSIONS, PHOTO_OPERATOR, ROLES, SUPERVISOR, role_label
from .home import greeting


@login_required
def account(request):
    if request.method == "POST":
        form = PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            user = form.save()
            # Пароль сменён — текущий вход сохраняется, остальные сессии закрываются.
            update_session_auth_hash(request, user)
            audit.record(request, "user_password", f"{user.username} сменил свой пароль",
                         object_type="user", object_id=user.pk)
            messages.success(request, "Пароль изменён.")
            return redirect("account")
    else:
        form = PasswordChangeForm(request.user)
    role = user_role(request.user)
    profile = staff_profile(request.user)
    return render(request, "dashboard/account.html", {
        "form": form,
        "role_label": role_label(role),
        "role_description": ROLES[role]["description"],
        "full_name": profile.full_name if profile else "",
        "regions": user_regions(request.user) or [],
        "permissions": [PERMISSIONS[code] for code in PERMISSIONS if code in ROLES[role]["permissions"]],
    })


# ---------- Вход ----------

DEMO_ACCOUNTS = [
    {"code": "admin", "username": "demo-admin", "full_name": "Демо Администратор",
     "label": "Администратор", "hint": "всё: пользователи, справочники, журнал",
     "icon": "shield", "role": ADMIN, "regions": ""},
    {"code": "supervisor", "username": "demo-supervisor", "full_name": "Демо Руководитель",
     "label": "Руководитель", "hint": "фото и отчёты только Ташкента",
     "icon": "pin", "role": SUPERVISOR, "regions": "Ташкент"},
    {"code": "operator", "username": "demo-operator", "full_name": "Демо Сотрудник",
     "label": "Сотрудник-оператор", "hint": "проверка фото, без удаления и управления",
     "icon": "user", "role": PHOTO_OPERATOR, "regions": ""},
]


def demo_accounts():
    """Кнопки быстрого входа — только когда показ включён в настройках."""
    return DEMO_ACCOUNTS if settings.DEMO_QUICK_LOGIN else []


class NuppiLoginView(LoginView):
    template_name = "dashboard/login.html"
    authentication_form = GuardedAuthenticationForm
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(
            demo_accounts=demo_accounts(),
            greeting=greeting(timezone.now()),
            # После ошибки галочка остаётся такой, как её оставили.
            remember=self.request.method != "POST" or bool(self.request.POST.get("remember")),
            remember_days=max(1, settings.SESSION_COOKIE_AGE // 86400),
            max_attempts=login_guard.MAX_ATTEMPTS,
            lockout_minutes=login_guard.LOCKOUT_MINUTES,
        )
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        if not self.request.POST.get("remember"):
            # Чужой или общий компьютер: вход живёт до закрытия браузера.
            self.request.session.set_expiry(0)
        return response


@require_POST
def demo_login(request, code):
    """Быстрый вход под демо-учёткой роли. Без DEMO_QUICK_LOGIN адреса как будто нет."""
    account = next((item for item in demo_accounts() if item["code"] == code), None)
    if account is None:
        raise Http404
    user_model = get_user_model()
    user, created = user_model.objects.get_or_create(username=account["username"])
    if created:
        # Пароля у демо-учётки нет: войти под ней можно только этой кнопкой.
        user.set_unusable_password()
        user.save()
    StaffProfile.objects.update_or_create(user=user, defaults={
        "full_name": account["full_name"], "role": account["role"], "regions": account["regions"],
    })
    if not user.is_active:
        raise Http404
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    audit.record(request, "login", f"Быстрый вход для показа: {account['label']}", user=user, demo=True)
    return redirect("home")
