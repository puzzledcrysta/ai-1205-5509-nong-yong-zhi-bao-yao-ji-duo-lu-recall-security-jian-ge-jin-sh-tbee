"""Top-level facade and end-to-end orchestrator for pesticide_agri_recall."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pesticide_agri_recall.active_chem_recall import ActiveChemRecallService, ChemRecallQuery
from pesticide_agri_recall.agro_rank_calibrator import AgroRankCalibratorService, ChannelScoreTable
from pesticide_agri_recall.agro_recall_audit import AgroRecallAuditService, AuditReceipt
from pesticide_agri_recall.core import AgroConfig, AgroSqliteGateway
from pesticide_agri_recall.crop_zone_recall import CropZoneQuery, CropZoneRecallService
from pesticide_agri_recall.pest_symptom_recall import PestRecallQuery, PestSymptomRecallService
from pesticide_agri_recall.phi_ban_compliance import ComplianceContext, PhiBanComplianceService
from pesticide_agri_recall.spray_exposure_ips import ExposureRecord, SprayExposureIpsService


class AgroRecallOrchestrator:
    """Coordinates 3 recall channels, PHI/ban veto gate, fusion calibration, IPS, and audit."""

    def __init__(
        self,
        db_path: Path | str,
        catalog_rows: list[dict[str, Any]],
        config: AgroConfig | None = None,
    ) -> None:
        self.config = config or AgroConfig()
        self.gateway = AgroSqliteGateway(db_path)
        self.catalog_rows = list(catalog_rows)
        self._catalog_by_id = {str(r["sku_id"]): r for r in self.catalog_rows}

        self.pest_service = PestSymptomRecallService(
            k1=self.config.bm25_k1,
            b=self.config.bm25_b,
        )
        self.chem_service = ActiveChemRecallService()
        self.zone_service = CropZoneRecallService()
        self.compliance_service = PhiBanComplianceService(
            gateway=self.gateway,
            chem_service=self.chem_service,
            default_rules=self.config.default_ban_rules,
        )
        self.calibrator_service = AgroRankCalibratorService(
            channel_weights=self.config.channel_weights,
            rrf_k=self.config.rrf_k,
            variance_eps=self.config.variance_eps,
            temperature=self.config.temperature,
        )
        self.ips_service = SprayExposureIpsService(
            decay_alpha=self.config.position_decay_alpha,
            clip_min=self.config.propensity_clip_min,
            boost_weight=self.config.boost_weight,
        )
        self.audit_service = AgroRecallAuditService(gateway=self.gateway)

        self.pest_service.load_catalog(self.catalog_rows)
        self.chem_service.load_catalog(self.catalog_rows)
        self.zone_service.load_catalog(self.catalog_rows)
        self._exposure_map = {
            str(r["sku_id"]): ExposureRecord(
                sku_id=str(r["sku_id"]),
                historical_slot=int(r.get("historical_slot", 1)),
                historical_ctr=float(r.get("historical_ctr", 0.2)),
                relevance_grade=int(r.get("relevance_grade", 0)),
            )
            for r in self.catalog_rows
        }

    def execute_query(self, query_spec: dict[str, Any]) -> AuditReceipt:
        """Run full 7-module recall, compliance veto, calibration, IPS, and audit pipeline."""
        query_id = str(query_spec.get("query_id", "Q-ANON"))
        query_text = str(query_spec.get("query_text", ""))
        crop = str(query_spec.get("crop", ""))
        province = str(query_spec.get("province", "*"))
        climate_zone = str(query_spec.get("climate_zone", "temperate_field"))
        days_to_harvest = int(query_spec.get("days_to_harvest", 30))
        target_chem = str(query_spec.get("target_chem", ""))
        top_k = int(query_spec.get("top_k", 5))
        pest_scale = float(query_spec.get("pest_scale_multiplier", 1.0))

        pool_limit = max(top_k * 4, len(self.catalog_rows))
        pest_res = self.pest_service.recall(
            PestRecallQuery(
                query_id=query_id,
                raw_text=query_text,
                top_k=pool_limit,
                scale_multiplier=pest_scale,
            )
        )
        chem_res = self.chem_service.recall(
            ChemRecallQuery(
                query_id=query_id,
                target_chem=target_chem,
                query_text=query_text,
                top_k=pool_limit,
            )
        )
        zone_res = self.zone_service.recall(
            CropZoneQuery(
                query_id=query_id,
                crop=crop,
                province=province,
                climate_zone=climate_zone,
                days_to_harvest=days_to_harvest,
                top_k=pool_limit,
            )
        )

        pest_scores = {h.sku_id: h.raw_score for h in pest_res.hits}
        chem_scores = {h.sku_id: h.cosine_score for h in chem_res.hits}
        zone_scores = {h.sku_id: h.affinity_score for h in zone_res.hits}

        union_ids = sorted(set(pest_scores) | set(chem_scores) | set(zone_scores))
        candidate_rows = [self._catalog_by_id[sid] for sid in union_ids if sid in self._catalog_by_id]

        comp_eval = self.compliance_service.screen_candidates(
            context=ComplianceContext(
                query_id=query_id,
                crop=crop,
                province=province,
                days_to_harvest=days_to_harvest,
            ),
            candidates=candidate_rows,
        )

        fusion = self.calibrator_service.calibrate_and_fuse(
            ChannelScoreTable(
                query_id=query_id,
                pest_scores=pest_scores,
                chem_scores=chem_scores,
                zone_scores=zone_scores,
                allowed_sku_ids=comp_eval.allowed_sku_ids,
                version_id=comp_eval.version_id,
                config_hash=comp_eval.config_hash,
            )
        )

        ips_res = self.ips_service.debias_and_evaluate(
            fusion=fusion,
            exposure_map=self._exposure_map,
            top_k=top_k,
        )

        channel_hits = {
            "pest_symptom": [h.sku_id for h in pest_res.hits],
            "active_chem": [h.sku_id for h in chem_res.hits],
            "crop_zone": [h.sku_id for h in zone_res.hits],
        }
        return self.audit_service.record_execution(
            compliance=comp_eval,
            ips_result=ips_res,
            channel_hits=channel_hits,
        )


def build_default_orchestrator(
    db_path: Path | str,
    root_dir: Path | None = None,
) -> AgroRecallOrchestrator:
    """Construct orchestrator from bundled config and sample catalog."""
    base = root_dir or Path(__file__).resolve().parents[2]
    cfg_path = base / "configs" / "agro_recall_defaults.json"
    cat_path = base / "sample_data" / "coop_pesticide_catalog.json"
    cfg = AgroConfig.from_json(cfg_path) if cfg_path.is_file() else AgroConfig()
    catalog = json.loads(cat_path.read_text(encoding="utf-8")) if cat_path.is_file() else []
    return AgroRecallOrchestrator(db_path=db_path, catalog_rows=catalog, config=cfg)


__all__ = ["AgroRecallOrchestrator", "build_default_orchestrator"]
