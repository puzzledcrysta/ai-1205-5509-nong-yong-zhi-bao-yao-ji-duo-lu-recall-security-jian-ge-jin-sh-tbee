"""Crop registration, agro-climate affinity, and PHI margin scoring logic."""

from __future__ import annotations

import math

from .contracts import CropZoneHit, CropZoneProfile, CropZoneQuery

_CROP_TAXONOMY_GROUPS: dict[str, str] = {
    "tomato": "solanaceae",
    "eggplant": "solanaceae",
    "pepper": "solanaceae",
    "cucumber": "cucurbit",
    "strawberry": "berry",
    "apple": "pome_fruit",
    "pear": "pome_fruit",
    "citrus": "evergreen_fruit",
    "grape": "vine_fruit",
    "rice": "cereal_paddy",
    "wheat": "cereal_dry",
    "corn": "cereal_dry",
    "soybean": "legume",
    "leafy_greens": "leafy_veg",
    "cabbage": "brassica",
    "leek": "allium",
    "scallion": "allium",
    "celery": "umbellifer",
    "tea": "beverage_leaf",
    "cotton": "fiber_crop",
}

_CLIMATE_NEIGHBORS: dict[str, set[str]] = {
    "greenhouse": {"humid_plain", "temperate_orchard"},
    "humid_plain": {"greenhouse", "subtropical_paddy", "temperate_field"},
    "subtropical_paddy": {"humid_plain", "tea_hill"},
    "temperate_orchard": {"warm_dry", "temperate_field", "greenhouse"},
    "temperate_field": {"warm_dry", "humid_plain", "temperate_orchard"},
    "warm_dry": {"temperate_orchard", "temperate_field"},
    "tea_hill": {"subtropical_paddy"},
}


def _crop_affinity(target_crop: str, registered: tuple[str, ...]) -> tuple[float, bool]:
    norm_target = target_crop.strip().lower()
    norm_reg = {c.strip().lower() for c in registered}
    if norm_target in norm_reg:
        return 1.0, True
    target_family = _CROP_TAXONOMY_GROUPS.get(norm_target)
    if target_family:
        for item in norm_reg:
            if _CROP_TAXONOMY_GROUPS.get(item) == target_family:
                return 0.48, False
    return 0.05, False


def _zone_affinity(target_zone: str, sku_zones: tuple[str, ...]) -> tuple[float, bool]:
    norm_zone = target_zone.strip().lower()
    norm_skus = {z.strip().lower() for z in sku_zones}
    if norm_zone in norm_skus:
        return 1.0, True
    neighbors = _CLIMATE_NEIGHBORS.get(norm_zone, set())
    if norm_skus & neighbors:
        return 0.55, False
    return 0.10, False


def _formulation_zone_bonus(formulation: str, zone: str) -> float:
    form = formulation.strip().upper()
    z = zone.strip().lower()
    if z == "greenhouse" and form in {"ME", "SC", "SP"}:
        return 0.08
    if z == "subtropical_paddy" and form in {"SC", "WP"}:
        return 0.06
    return 0.02


class CropZoneMatcher:
    """Evaluates registered crop, climate zone, province, and harvest safety margin."""

    def __init__(self) -> None:
        self._profiles: dict[str, CropZoneProfile] = {}

    def index_profiles(self, profiles: list[CropZoneProfile]) -> int:
        self._profiles = {p.sku_id: p for p in profiles}
        return len(self._profiles)

    def match(self, query: CropZoneQuery) -> list[CropZoneHit]:
        if not self._profiles:
            return []
        hits_raw: list[tuple[float, str, bool, bool, bool, int]] = []
        norm_prov = query.province.strip().lower()
        for sku_id, prof in self._profiles.items():
            crop_sc, crop_exact = _crop_affinity(query.crop, prof.registered_crops)
            zone_sc, zone_exact = _zone_affinity(query.climate_zone, prof.climate_zones)
            allowed_provs = {p.strip().lower() for p in prof.provinces_allowed}
            prov_exact = ("*" in allowed_provs) or (norm_prov in allowed_provs)
            prov_sc = 1.0 if prov_exact else 0.20

            margin = query.days_to_harvest - prof.phi_days
            # Smooth sigmoid-like PHI slack affinity without hard-filtering here (M4 enforces hard veto)
            phi_factor = 1.0 / (1.0 + math.exp(-0.35 * margin))
            bonus = _formulation_zone_bonus(prof.formulation, query.climate_zone)
            total = 0.45 * crop_sc + 0.25 * zone_sc + 0.15 * prov_sc + 0.15 * phi_factor + bonus
            hits_raw.append((total, sku_id, crop_exact, zone_exact, prov_exact, margin))

        hits_raw.sort(key=lambda item: (-item[0], item[1]))
        return [
            CropZoneHit(
                sku_id=sku_id,
                channel="crop_zone",
                affinity_score=round(score, 8),
                crop_matched=c_ok,
                zone_matched=z_ok,
                province_matched=p_ok,
                phi_margin_days=margin,
                rank=idx,
            )
            for idx, (score, sku_id, c_ok, z_ok, p_ok, margin) in enumerate(
                hits_raw[: max(0, query.top_k)], start=1
            )
        ]
