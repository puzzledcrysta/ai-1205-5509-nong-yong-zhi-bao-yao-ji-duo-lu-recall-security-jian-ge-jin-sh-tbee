"""SQLite WAL catalog persistence and atomic JSON snapshot storage."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator


class AgroStorageError(RuntimeError):
    """Base error for agricultural catalog storage failures."""


class StaleCatalogVersionError(AgroStorageError):
    """Raised when optimistic locking detects a stale ban-list version."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"Stale ban-list version: expected {expected_version}, current {actual_version}"
        )


@dataclass(frozen=True)
class BanEditionRecord:
    """Persisted edition of PHI and banned-crop compliance rules."""

    version_id: int
    config_hash: str
    rules: tuple[dict[str, Any], ...]
    author: str
    note: str
    created_at: float
    is_active: bool


@dataclass
class AgroConfig:
    """Runtime settings loaded from configs/agro_recall_defaults.json."""

    bm25_k1: float = 1.45
    bm25_b: float = 0.72
    rrf_k: int = 60
    channel_weights: dict[str, float] = field(
        default_factory=lambda: {"pest_symptom": 0.42, "active_chem": 0.36, "crop_zone": 0.22}
    )
    variance_eps: float = 1e-12
    temperature: float = 1.15
    propensity_clip_min: float = 0.08
    position_decay_alpha: float = 0.65
    boost_weight: float = 0.35
    default_ban_rules: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_json(cls, path: Path) -> AgroConfig:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        bm25 = raw.get("bm25", {})
        cal = raw.get("calibration", {})
        ips = raw.get("ips", {})
        return cls(
            bm25_k1=float(bm25.get("k1", 1.45)),
            bm25_b=float(bm25.get("b", 0.72)),
            rrf_k=int(raw.get("rrf_k", 60)),
            channel_weights=dict(
                raw.get(
                    "channel_weights",
                    {"pest_symptom": 0.42, "active_chem": 0.36, "crop_zone": 0.22},
                )
            ),
            variance_eps=float(cal.get("variance_eps", 1e-12)),
            temperature=float(cal.get("temperature", 1.15)),
            propensity_clip_min=float(ips.get("propensity_clip_min", 0.08)),
            position_decay_alpha=float(ips.get("position_decay_alpha", 0.65)),
            boost_weight=float(ips.get("boost_weight", 0.35)),
            default_ban_rules=list(raw.get("default_ban_rules", [])),
        )


def compute_ban_digest(rules: list[dict[str, Any]] | tuple[dict[str, Any], ...]) -> str:
    """Compute deterministic SHA-256 config hash over normalized ban rules."""
    normalized = sorted(
        (
            {
                "rule_id": str(r.get("rule_id", "")),
                "scope": str(r.get("scope", "phi_window")),
                "active_ingredient": str(r.get("active_ingredient", "")).strip().lower(),
                "banned_crops": sorted(str(c).strip().lower() for c in r.get("banned_crops", [])),
                "provinces": sorted(str(p).strip() for p in r.get("provinces", [])),
                "min_phi_days": int(r.get("min_phi_days", 0)),
                "reason": str(r.get("reason", "")),
            }
            for r in rules
        ),
        key=lambda item: (item["scope"], item["rule_id"], item["active_ingredient"]),
    )
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def atomic_write_json(target_path: Path, data: Any) -> Path:
    """Persist JSON atomically via temp file + fsync + os.replace."""
    target = Path(target_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_agro_", suffix=".json", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return target


class AgroSqliteGateway:
    """SQLite WAL ledger managing ban-list editions and recall audit receipts."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _open_conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS chem_ban_editions (
                        version_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        config_hash TEXT NOT NULL,
                        rules_json TEXT NOT NULL,
                        author TEXT NOT NULL,
                        note TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        is_active INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS agro_veto_events (
                        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        query_id TEXT NOT NULL,
                        sku_id TEXT NOT NULL,
                        version_id INTEGER NOT NULL,
                        config_hash TEXT NOT NULL,
                        winning_rule_id TEXT NOT NULL,
                        reason TEXT NOT NULL,
                        created_at REAL NOT NULL
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS recall_audit_receipts (
                        receipt_id TEXT PRIMARY KEY,
                        query_id TEXT NOT NULL,
                        version_id INTEGER NOT NULL,
                        config_hash TEXT NOT NULL,
                        status_code TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at REAL NOT NULL
                    );
                    """
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def ensure_seeded(self, default_rules: list[dict[str, Any]]) -> BanEditionRecord:
        current = self.get_active_edition()
        if current is not None:
            return current
        return self.publish_ban_edition(
            rules=default_rules,
            expected_version=0,
            author="system_seed",
            note="initial compliance edition",
        )

    def get_active_edition(self) -> BanEditionRecord | None:
        with self._open_conn() as conn:
            row = conn.execute(
                "SELECT * FROM chem_ban_editions WHERE is_active = 1 ORDER BY version_id DESC LIMIT 1;"
            ).fetchone()
            if row is None:
                return None
            return self._row_to_edition(row)

    def get_edition_by_version(self, version_id: int) -> BanEditionRecord | None:
        with self._open_conn() as conn:
            row = conn.execute(
                "SELECT * FROM chem_ban_editions WHERE version_id = ?;",
                (version_id,),
            ).fetchone()
            return self._row_to_edition(row) if row is not None else None

    def list_editions(self) -> list[BanEditionRecord]:
        with self._open_conn() as conn:
            rows = conn.execute("SELECT * FROM chem_ban_editions ORDER BY version_id ASC;").fetchall()
            return [self._row_to_edition(r) for r in rows]

    def publish_ban_edition(
        self,
        rules: list[dict[str, Any]],
        expected_version: int,
        author: str = "agronomist",
        note: str = "policy update",
    ) -> BanEditionRecord:
        digest = compute_ban_digest(rules)
        rules_json = json.dumps(rules, ensure_ascii=False, sort_keys=True)
        now = time.time()
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                active = conn.execute(
                    "SELECT version_id FROM chem_ban_editions WHERE is_active = 1 ORDER BY version_id DESC LIMIT 1;"
                ).fetchone()
                actual_ver = int(active["version_id"]) if active is not None else 0
                if actual_ver != expected_version:
                    raise StaleCatalogVersionError(expected_version, actual_ver)
                conn.execute("UPDATE chem_ban_editions SET is_active = 0 WHERE is_active = 1;")
                cur = conn.execute(
                    """
                    INSERT INTO chem_ban_editions (config_hash, rules_json, author, note, created_at, is_active)
                    VALUES (?, ?, ?, ?, ?, 1);
                    """,
                    (digest, rules_json, author, note, now),
                )
                new_ver = int(cur.lastrowid)
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
        record = self.get_edition_by_version(new_ver)
        assert record is not None
        return record

    def rollback_to_version(self, target_version: int, expected_version: int) -> BanEditionRecord:
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                active = conn.execute(
                    "SELECT version_id FROM chem_ban_editions WHERE is_active = 1 ORDER BY version_id DESC LIMIT 1;"
                ).fetchone()
                actual_ver = int(active["version_id"]) if active is not None else 0
                if actual_ver != expected_version:
                    raise StaleCatalogVersionError(expected_version, actual_ver)
                target = conn.execute(
                    "SELECT version_id FROM chem_ban_editions WHERE version_id = ?;",
                    (target_version,),
                ).fetchone()
                if target is None:
                    raise AgroStorageError(f"Target ban edition {target_version} does not exist")
                conn.execute("UPDATE chem_ban_editions SET is_active = 0 WHERE is_active = 1;")
                conn.execute(
                    "UPDATE chem_ban_editions SET is_active = 1 WHERE version_id = ?;",
                    (target_version,),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
        record = self.get_edition_by_version(target_version)
        assert record is not None
        return record

    def record_audit_and_vetoes(
        self,
        receipt_id: str,
        query_id: str,
        version_id: int,
        config_hash: str,
        status_code: str,
        payload: dict[str, Any],
        veto_items: list[dict[str, Any]],
    ) -> None:
        now = time.time()
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._open_conn() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO recall_audit_receipts
                    (receipt_id, query_id, version_id, config_hash, status_code, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?);
                    """,
                    (receipt_id, query_id, version_id, config_hash, status_code, encoded, now),
                )
                for item in veto_items:
                    conn.execute(
                        """
                        INSERT INTO agro_veto_events
                        (query_id, sku_id, version_id, config_hash, winning_rule_id, reason, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            query_id,
                            str(item.get("sku_id", "")),
                            version_id,
                            config_hash,
                            str(item.get("winning_rule_id", "")),
                            str(item.get("reason", "")),
                            now,
                        ),
                    )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def fetch_recent_receipts(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._open_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM recall_audit_receipts ORDER BY created_at DESC LIMIT ?;",
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                out.append(
                    {
                        "receipt_id": r["receipt_id"],
                        "query_id": r["query_id"],
                        "version_id": int(r["version_id"]),
                        "config_hash": r["config_hash"],
                        "status_code": r["status_code"],
                        "payload": json.loads(r["payload_json"]),
                        "created_at": float(r["created_at"]),
                    }
                )
            return out

    def count_veto_events(self, version_id: int | None = None) -> int:
        with self._open_conn() as conn:
            if version_id is None:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM agro_veto_events;").fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM agro_veto_events WHERE version_id = ?;",
                    (version_id,),
                ).fetchone()
            return int(row["cnt"]) if row is not None else 0

    @staticmethod
    def _row_to_edition(row: sqlite3.Row) -> BanEditionRecord:
        return BanEditionRecord(
            version_id=int(row["version_id"]),
            config_hash=str(row["config_hash"]),
            rules=tuple(json.loads(row["rules_json"])),
            author=str(row["author"]),
            note=str(row["note"]),
            created_at=float(row["created_at"]),
            is_active=bool(row["is_active"]),
        )
