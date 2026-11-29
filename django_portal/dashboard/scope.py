"""Срез данных для списков и отчётов: компания и территория (ТЗ, 5.3).

Компания сужает регионы: видны только её регионы (и только те, что доступны
пользователю). Территория — это набор роддомов внутри региона.
"""

from dataclasses import dataclass, field

from .access import region_allowed, user_regions
from .models import Company, HospitalTerritory, Territory


@dataclass
class Scope:
    regions: list | None
    locations: list | None = None
    company: Company | None = None
    territory: Territory | None = None
    companies: list = field(default_factory=list)
    territories: list = field(default_factory=list)

    @property
    def label(self):
        parts = []
        if self.company:
            parts.append(f"компания «{self.company.name}»")
        if self.territory:
            parts.append(f"территория «{self.territory.name}»")
        return ", ".join(parts)

    @property
    def file_suffix(self):
        names = [item.name for item in (self.company, self.territory) if item]
        return "_".join(names)


def _selected(model, value, **filters):
    value = str(value or "").strip()
    if not value.isdigit():
        return None
    return model.objects.filter(pk=int(value), **filters).first()


def request_scope(request, params=None):
    """Регионы и роддома для выборки с учётом прав пользователя и выбранных фильтров."""
    params = request.GET if params is None else params
    allowed = user_regions(request.user)
    companies = [
        company for company in Company.objects.filter(is_active=True).prefetch_related("regions")
        if allowed is None or any(region_allowed(allowed, region.name) for region in company.regions.all())
    ]
    company = _selected(Company, params.get("company"), is_active=True)
    if company and company not in companies:
        company = None
    regions = allowed
    if company:
        names = [region.name for region in company.regions.all()]
        regions = [name for name in names if region_allowed(allowed, name)]

    territories = [
        territory for territory in Territory.objects.filter(is_active=True).select_related("region")
        if region_allowed(regions, territory.region.name)
    ]
    territory = _selected(Territory, params.get("territory"), is_active=True)
    if territory and territory not in territories:
        territory = None
    locations = None
    if territory:
        locations = list(HospitalTerritory.objects.filter(territory=territory).values_list("city", "hospital"))
    return Scope(regions, locations, company, territory, companies, territories)
