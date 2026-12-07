"""Standard-library ThreadingHTTPServer exposing agro recall & compliance JSON APIs."""

from __future__ import annotations

import json
import os
import tempfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from pesticide_agri_recall import AgroRecallOrchestrator, build_default_orchestrator
from pesticide_agri_recall.core import AgroStorageError, StaleCatalogVersionError
from pesticide_agri_recall.phi_ban_compliance import ComplianceContext

ROUTE_SPECS = [
    ("GET", "/healthz", "Service liveness and active compliance version"),
    ("GET", "/routes", "Enumerate supported JSON HTTP routes"),
    ("POST", "/api/v1/recall/query", "Run 3-channel recall, PHI/ban veto, fusion, IPS, and audit"),
    ("GET", "/api/v1/bans/current", "Fetch active SQLite WAL compliance ban-list edition"),
    ("POST", "/api/v1/bans/publish", "Publish new ban-list edition with optimistic locking"),
    ("POST", "/api/v1/bans/rollback", "Rollback active ban-list edition to prior version"),
    ("POST", "/api/v1/compliance/screen", "Screen explicit candidate SKUs against active rules"),
    ("GET", "/api/v1/audit/receipts", "Fetch recent compliance audit receipts"),
]


class AgroHttpHandler(BaseHTTPRequestHandler):
    """HTTP request handler dispatching JSON API routes via explicit route table."""

    orchestrator: AgroRecallOrchestrator

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        payload = self.rfile.read(length).decode("utf-8")
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise ValueError("JSON request body must be an object")
        return data

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        handlers: dict[str, Callable[[], tuple[int, dict[str, Any]]]] = {
            "/healthz": self._handle_healthz,
            "/routes": self._handle_routes,
            "/api/v1/bans/current": self._handle_bans_current,
            "/api/v1/audit/receipts": self._handle_audit_receipts,
        }
        fn = handlers.get(path)
        if fn is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown GET route: {path}"})
            return
        status, body = fn()
        self._send_json(status, body)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        handlers: dict[str, Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]] = {
            "/api/v1/recall/query": self._handle_recall_query,
            "/api/v1/bans/publish": self._handle_bans_publish,
            "/api/v1/bans/rollback": self._handle_bans_rollback,
            "/api/v1/compliance/screen": self._handle_compliance_screen,
        }
        fn = handlers.get(path)
        if fn is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown POST route: {path}"})
            return
        try:
            payload = self._read_json_body()
            status, body = fn(payload)
            self._send_json(status, body)
        except StaleCatalogVersionError as err:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": str(err),
                    "expected_version": err.expected_version,
                    "actual_version": err.actual_version,
                },
            )
        except (AgroStorageError, ValueError, KeyError, json.JSONDecodeError) as err:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

    def _handle_healthz(self) -> tuple[int, dict[str, Any]]:
        edition = self.orchestrator.compliance_service.current_edition()
        return HTTPStatus.OK, {
            "status": "ok",
            "service": "pesticide_agri_recall",
            "active_version": edition.version_id,
            "config_hash": edition.config_hash,
        }

    def _handle_routes(self) -> tuple[int, dict[str, Any]]:
        return HTTPStatus.OK, {
            "routes": [
                {"method": method, "path": path, "summary": summary}
                for method, path, summary in ROUTE_SPECS
            ]
        }

    def _handle_bans_current(self) -> tuple[int, dict[str, Any]]:
        edition = self.orchestrator.compliance_service.current_edition()
        return HTTPStatus.OK, {
            "version_id": edition.version_id,
            "config_hash": edition.config_hash,
            "author": edition.author,
            "note": edition.note,
            "rules": list(edition.rules),
        }

    def _handle_audit_receipts(self) -> tuple[int, dict[str, Any]]:
        receipts = self.orchestrator.audit_service.recent_receipts(limit=25)
        return HTTPStatus.OK, {"count": len(receipts), "receipts": receipts}

    def _handle_recall_query(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        receipt = self.orchestrator.execute_query(body)
        return HTTPStatus.OK, receipt.to_dict()

    def _handle_bans_publish(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        rules = list(body["rules"])
        expected_version = int(body["expected_version"])
        author = str(body.get("author", "api_operator"))
        note = str(body.get("note", "api publish"))
        edition = self.orchestrator.compliance_service.publish_edition(
            rules=rules,
            expected_version=expected_version,
            author=author,
            note=note,
        )
        return HTTPStatus.OK, {
            "version_id": edition.version_id,
            "config_hash": edition.config_hash,
            "rules_count": len(edition.rules),
        }

    def _handle_bans_rollback(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        target_version = int(body["target_version"])
        expected_version = int(body["expected_version"])
        edition = self.orchestrator.compliance_service.rollback_edition(
            target_version=target_version,
            expected_version=expected_version,
        )
        return HTTPStatus.OK, {
            "version_id": edition.version_id,
            "config_hash": edition.config_hash,
            "rules_count": len(edition.rules),
        }

    def _handle_compliance_screen(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        ctx = ComplianceContext(
            query_id=str(body.get("query_id", "Q-SCREEN")),
            crop=str(body["crop"]),
            province=str(body.get("province", "*")),
            days_to_harvest=int(body.get("days_to_harvest", 14)),
        )
        candidates = list(body.get("candidates", self.orchestrator.catalog_rows))
        res = self.orchestrator.compliance_service.screen_candidates(ctx, candidates)
        return HTTPStatus.OK, {
            "query_id": res.query_id,
            "version_id": res.version_id,
            "config_hash": res.config_hash,
            "status_code": res.status_code,
            "allowed_sku_ids": list(res.allowed_sku_ids),
            "vetoed": [
                {
                    "sku_id": v.sku_id,
                    "winning_rule_id": v.winning_rule_id,
                    "winning_scope": v.winning_scope,
                    "reason": v.reason,
                }
                for v in res.vetoed
            ],
        }


def create_http_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    orchestrator: AgroRecallOrchestrator | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound to a dedicated handler subclass."""
    if orchestrator is None:
        db_env = os.environ.get("AGRO_DB_PATH")
        if db_env:
            orchestrator = build_default_orchestrator(db_path=db_env)
        else:
            tmp_dir = tempfile.mkdtemp(prefix="agro_srv_")
            orchestrator = build_default_orchestrator(db_path=Path(tmp_dir) / "agro.db")

    class BoundAgroHandler(AgroHttpHandler):
        pass

    BoundAgroHandler.orchestrator = orchestrator
    return ThreadingHTTPServer((host, port), BoundAgroHandler)


def main() -> None:
    port = int(os.environ.get("AGRO_PORT", "8000"))
    server = create_http_server(host="0.0.0.0", port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
