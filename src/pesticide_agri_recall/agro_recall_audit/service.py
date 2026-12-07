"""Public service facade for compliance audit persistence and atomic JSON export."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pesticide_agri_recall.core import AgroSqliteGateway
from pesticide_agri_recall.core.agro_sqlite import atomic_write_json
from pesticide_agri_recall.phi_ban_compliance.contracts import ComplianceEvaluation
from pesticide_agri_recall.spray_exposure_ips.contracts import IpsDebiasResponse

from .audit_reporter import assemble_audit_receipt
from .contracts import AuditReceipt


class AgroRecallAuditService:
    """Persists audit receipts and veto slips into SQLite WAL and atomic JSON snapshots."""

    def __init__(self, gateway: AgroSqliteGateway) -> None:
        self._gateway = gateway
        self._seen_hash: str = ""
        self._receipt_cache: dict[str, AuditReceipt] = {}

    def invalidate_cache_if_stale(self, config_hash: str) -> bool:
        if self._seen_hash and self._seen_hash != config_hash:
            self._receipt_cache.clear()
            self._seen_hash = config_hash
            return True
        self._seen_hash = config_hash
        return False

    def record_execution(
        self,
        compliance: ComplianceEvaluation,
        ips_result: IpsDebiasResponse,
        channel_hits: dict[str, list[str]],
    ) -> AuditReceipt:
        """Build and persist an AuditReceipt + veto events atomically in SQLite WAL."""
        self.invalidate_cache_if_stale(compliance.config_hash)
        receipt = assemble_audit_receipt(
            compliance=compliance,
            ips_result=ips_result,
            channel_hits=channel_hits,
        )
        self._receipt_cache[receipt.receipt_id] = receipt
        self._gateway.record_audit_and_vetoes(
            receipt_id=receipt.receipt_id,
            query_id=receipt.query_id,
            version_id=receipt.version_id,
            config_hash=receipt.config_hash,
            status_code=receipt.status_code,
            payload=receipt.to_dict(),
            veto_items=[dict(v) for v in receipt.vetoed_slips],
        )
        return receipt

    def recent_receipts(self, limit: int = 20) -> list[dict[str, Any]]:
        return self._gateway.fetch_recent_receipts(limit=limit)

    def veto_event_count(self, version_id: int | None = None) -> int:
        return self._gateway.count_veto_events(version_id=version_id)

    def export_receipt_snapshot(self, receipt: AuditReceipt, output_path: Path) -> Path:
        return atomic_write_json(output_path, receipt.to_dict())
