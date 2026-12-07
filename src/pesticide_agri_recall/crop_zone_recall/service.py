"""Public service facade for crop-zone agro-climate recall."""

from __future__ import annotations

from typing import Any, Iterable

from .contracts import CropZoneProfile, CropZoneQuery, CropZoneResult
from .zone_matcher import CropZoneMatcher


class CropZoneRecallService:
    """Service indexing crop registrations and running zone affinity recall."""

    def __init__(self) -> None:
        self._matcher = CropZoneMatcher()

    def load_catalog(self, catalog_rows: Iterable[dict[str, Any]]) -> int:
        profiles = [
            CropZoneProfile(
                sku_id=str(row["sku_id"]),
                registered_crops=tuple(str(c) for c in row.get("registered_crops", [])),
                climate_zones=tuple(str(z) for z in row.get("climate_zones", [])),
                provinces_allowed=tuple(str(p) for p in row.get("provinces_allowed", ["*"])),
                phi_days=int(row.get("phi_days", 0)),
                formulation=str(row.get("formulation", "")),
            )
            for row in catalog_rows
        ]
        return self._matcher.index_profiles(profiles)

    def load_profiles(self, profiles: list[CropZoneProfile]) -> int:
        return self._matcher.index_profiles(profiles)

    def recall(self, query: CropZoneQuery) -> CropZoneResult:
        hits = self._matcher.match(query)
        return CropZoneResult(
            query_id=query.query_id,
            hits=tuple(hits),
            evaluated_count=len(self._matcher._profiles),
        )
