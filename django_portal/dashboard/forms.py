"""Форма входа с защитой от подбора пароля."""

from django import forms
from django.contrib.auth.forms import AuthenticationForm

from . import audit
from .login_guard import lock_state


class GuardedAuthenticationForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Неверный логин или пароль.",
        "inactive": "Вход для этого пользователя закрыт. Обратитесь к администратору.",
    }

    def clean(self):
        username = (self.cleaned_data.get("username") or "").strip()
        ip = audit.client_ip(self.request)
        locked, minutes, _ = lock_state(username, ip)
        if locked:
            audit.record(self.request, "login_blocked",
                         f"Вход для «{username}» временно закрыт после неверных попыток",
                         username=username[:150])
            raise forms.ValidationError(
                f"Слишком много неверных попыток. Вход временно закрыт — попробуйте через {minutes} мин.",
                code="locked",
            )
        try:
            return super().clean()
        except forms.ValidationError as error:
            if getattr(error, "code", "") == "invalid_login":
                # Неудачная попытка уже записана сигналом; показываем, сколько осталось.
                _, _, left = lock_state(username, ip)
                if left == 0:
                    raise forms.ValidationError(
                        "Неверный логин или пароль. Вход временно закрыт из-за неверных попыток.",
                        code="locked",
                    ) from error
                if left <= 3:
                    raise forms.ValidationError(
                        f"Неверный логин или пароль. Осталось попыток: {left}.", code="invalid_login",
                    ) from error
            raise
