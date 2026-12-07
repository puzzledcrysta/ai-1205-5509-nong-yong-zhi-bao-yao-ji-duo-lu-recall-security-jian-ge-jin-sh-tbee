"""Data contracts for crop and agro-climate zone recall."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CropZoneProfile:
    """Registered crop, climate zone, and province suitability metadata."""

    sku_id: str
    registered_crops: tuple[str, ...]
    climate_zones: tuple[str, ...]
    provinces_allowed: tuple[str, ...]
    phi_days: int
    formulation: str


@dataclass(frozen=True)
class CropZoneQuery:
    """Query carrying target crop, province, climate zone, and harvest countdown."""

    query_id: str
    crop: str
    province: str
    climate_zone: str
    days_to_harvest: int
    top_k: int = 20


@dataclass(frozen=True)
class CropZoneHit:
    """Single scored hit emitted by the crop-zone channel."""

    sku_id: str
    channel: str
    affinity_score: float
    crop_matched: bool
    zone_matched: bool
    province_matched: bool
    phi_margin_days: int
    rank: int


@dataclass(frozen=True)
class CropZoneResult:
    """Output bundle for crop-zone channel recall."""

    query_id: str
    hits: tuple[CropZoneHit, ...]
    evaluated_count: int = 0
