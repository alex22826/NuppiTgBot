"""Представления сайта. Реализация разделена по разделам в модулях пакета."""

from .account import NuppiLoginView, account, demo_login  # noqa: F401
from .chats import (  # noqa: F401
    chat_history,
)
from .common import (  # noqa: F401
    csrf_failure,
    logout_view,
    return_to_photo_list,
)
from .dictionaries import (  # noqa: F401
    dictionaries,
    dictionary_delete,
    dictionary_save,
    hospital_territory,
)
from .doctors import doctor_merge, doctors  # noqa: F401
from .home import home  # noqa: F401
from .journal import journal  # noqa: F401
from .photos import (  # noqa: F401
    dashboard,
    delete_filtered_photos,
    delete_photo,
    edit_photo_metadata,
    photo_compare,
    photo_detail,
    photo_image,
    photo_lookup,
    photo_original,
    set_photo_decision,
)
from .reports import (  # noqa: F401
    export_full_ten_day_report,
    export_photos,
    export_rejected_photo_report,
    reports_page,
)
from .settings_page import settings_page  # noqa: F401
from .staff import (  # noqa: F401
    add_employee,
    add_visit_assignment,
    delete_employee,
    delete_employee_photos,
    delete_visit_assignment,
    disable_user,
    edit_employee,
    management,
    rename_hospital,
)
from .users import user_add, user_edit, users_list  # noqa: F401

__all__ = [
    "csrf_failure",
    "return_to_photo_list",
    "logout_view",
    "home",
    "dashboard",
    "settings_page",
    "photo_lookup",
    "photo_compare",
    "photo_detail",
    "photo_original",
    "photo_image",
    "edit_photo_metadata",
    "set_photo_decision",
    "delete_photo",
    "delete_filtered_photos",
    "chat_history",
    "management",
    "add_visit_assignment",
    "delete_visit_assignment",
    "disable_user",
    "delete_employee_photos",
    "delete_employee",
    "rename_hospital",
    "add_employee",
    "edit_employee",
    "export_full_ten_day_report",
    "export_rejected_photo_report",
    "reports_page",
    "export_photos",
    "journal",
    "user_add",
    "user_edit",
    "users_list",
    "account",
    "dictionaries",
    "dictionary_delete",
    "dictionary_save",
    "hospital_territory",
    "doctors",
    "doctor_merge",
    "NuppiLoginView",
    "demo_login",
]
