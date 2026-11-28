"""Защита входа от подбора пароля (ТЗ, п. 9.2).

Неудачные попытки берутся из журнала действий, поэтому каждая блокировка
видна там же. После LOGIN_MAX_ATTEMPTS неверных паролей подряд для одного
логина вход по нему закрывается на LOGIN_LOCKOUT_MINUTES минут. С одного
IP-адреса допускается больше попыток (LOGIN_MAX_ATTEMPTS_PER_IP) — на случай,
если подбирают сразу много логинов.
"""

import os
from datetime import timedelta

from django.utils import timezone

MAX_ATTEMPTS = max(1, int(os.getenv("LOGIN_MAX_ATTEMPTS", "5")))
MAX_ATTEMPTS_PER_IP = max(MAX_ATTEMPTS, int(os.getenv("LOGIN_MAX_ATTEMPTS_PER_IP", "20")))
LOCKOUT_MINUTES = max(1, int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15")))


def _window_start():
    return timezone.now() - timedelta(minutes=LOCKOUT_MINUTES)


def failed_attempts(username, ip=None):
    """Неудачные попытки за окно блокировки (после последнего успешного входа)."""
    from .models import AuditEvent

    since = _window_start()
    last_success = (
        AuditEvent.objects.filter(action="login", username__iexact=username, created_at__gte=since)
        .order_by("-created_at").values_list("created_at", flat=True).first()
    )
    if last_success:
        since = last_success
    by_user = AuditEvent.objects.filter(
        action="login_failed", username__iexact=username, created_at__gt=since,
    ).count() if username else 0
    by_ip = AuditEvent.objects.filter(
        action="login_failed", ip=ip, created_at__gt=_window_start(),
    ).count() if ip else 0
    return by_user, by_ip


def lock_state(username, ip=None):
    """(заблокирован ли вход, сколько минут ждать, сколько попыток осталось)."""
    try:
        by_user, by_ip = failed_attempts(username, ip)
    except Exception:  # noqa: BLE001 — без журнала вход не блокируем
        return False, 0, MAX_ATTEMPTS
    locked = by_user >= MAX_ATTEMPTS or by_ip >= MAX_ATTEMPTS_PER_IP
    return locked, LOCKOUT_MINUTES, max(0, MAX_ATTEMPTS - by_user)
