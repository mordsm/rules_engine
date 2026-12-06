"""Transactional rule catalog, proposals, and approvals.

The deterministic evaluators stay in ``compass_rules`` and ``rule_engine_agent``.
This module stores versioned rule namespaces and refuses cross-application access.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4


class CatalogConflict(RuntimeError):
    """Raised when a writer does not hold the current rule version."""


class ApprovalError(ValueError):
    """Raised when an action approval cannot be consumed."""


_STORE: "SqliteRuleStore | None" = None


def configure_store(store: "SqliteRuleStore | None") -> None:
    global _STORE
    _STORE = store


def current_store() -> "SqliteRuleStore | None":
    return _STORE


def content_hash(snapshot: dict[str, Any]) -> str:
    body = {key: value for key, value in snapshot.items() if key not in {"version", "updated_at", "actions"}}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class SqliteRuleStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS rule_versions (
                    app_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by TEXT NOT NULL,
                    change_note TEXT NOT NULL,
                    PRIMARY KEY (app_id, rule_id, version)
                );
                CREATE TABLE IF NOT EXISTS rule_heads (
                    app_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    PRIMARY KEY (app_id, rule_id)
                );
                CREATE TABLE IF NOT EXISTS proposals (
                    proposal_id TEXT PRIMARY KEY,
                    app_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    approved_by TEXT,
                    approval_reason TEXT
                );
                CREATE TABLE IF NOT EXISTS action_approvals (
                    approval_id TEXT PRIMARY KEY,
                    app_id TEXT NOT NULL,
                    decision_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    expires_at TEXT,
                    consumed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS decisions (
                    app_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    PRIMARY KEY (app_id, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS outcomes (
                    outcome_id TEXT PRIMARY KEY,
                    app_id TEXT NOT NULL,
                    decision_id TEXT NOT NULL,
                    action_id TEXT NOT NULL,
                    success TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observations (
                    app_id TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    choice TEXT NOT NULL,
                    example_json TEXT NOT NULL,
                    seen_count INTEGER NOT NULL,
                    PRIMARY KEY (app_id, signature, choice)
                );
                CREATE TABLE IF NOT EXISTS evaluation_stats (
                    stat_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app_id TEXT NOT NULL,
                    matched INTEGER NOT NULL,
                    used_llm INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS proactive_claims (
                    app_id TEXT NOT NULL,
                    dedupe_key TEXT NOT NULL,
                    claimed_at TEXT NOT NULL,
                    PRIMARY KEY (app_id, dedupe_key)
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=DELETE")
        return conn

    @contextmanager
    def _session(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def clear(self) -> None:
        with self._lock, self._session() as conn:
            for table in (
                "rule_versions",
                "rule_heads",
                "proposals",
                "action_approvals",
                "decisions",
                "outcomes",
                "observations",
                "proactive_claims",
                "evaluation_stats",
            ):
                conn.execute(f"DELETE FROM {table}")

    def backup_to(self, dest: str | Path) -> None:
        Path(dest).write_bytes(self.path.read_bytes())

    def restore_from(self, src: str | Path) -> None:
        self.path.write_bytes(Path(src).read_bytes())

    def head_version(self, app_id: str, rule_id: str) -> int | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT version FROM rule_heads WHERE app_id = ? AND rule_id = ?",
                (app_id, rule_id),
            ).fetchone()
        return None if row is None else int(row["version"])

    def active_snapshots(self, app_id: str) -> dict[str, dict[str, Any]]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT v.rule_id, v.snapshot_json
                FROM rule_heads AS h
                JOIN rule_versions AS v
                  ON v.app_id = h.app_id AND v.rule_id = h.rule_id AND v.version = h.version
                WHERE h.app_id = ?
                """,
                (app_id,),
            ).fetchall()
        return {row["rule_id"]: json.loads(row["snapshot_json"]) for row in rows}

    def version_history(self, app_id: str, rule_id: str) -> list[dict[str, Any]]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT version, updated_at, updated_by, change_note, snapshot_json
                FROM rule_versions
                WHERE app_id = ? AND rule_id = ?
                ORDER BY version
                """,
                (app_id, rule_id),
            ).fetchall()
        history = []
        for row in rows:
            history.append(
                {
                    "rule_id": rule_id,
                    "version": int(row["version"]),
                    "updated_at": row["updated_at"],
                    "updated_by": row["updated_by"],
                    "change_note": row["change_note"],
                    "snapshot": json.loads(row["snapshot_json"]),
                }
            )
        return history

    def save_version(
        self,
        app_id: str,
        snapshot: dict[str, Any],
        *,
        actor: str,
        change_note: str,
        expected_current: int,
    ) -> None:
        rule_id = str(snapshot["rule_id"])
        version = int(snapshot["version"])
        with self._lock, self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT version FROM rule_heads WHERE app_id = ? AND rule_id = ?",
                (app_id, rule_id),
            ).fetchone()
            head = None if row is None else int(row["version"])
            if head is not None and head != expected_current:
                raise CatalogConflict(f"{app_id}:{rule_id} is at version {head}, not {expected_current}")
            if head is None and expected_current not in {0, 1}:
                raise CatalogConflict(f"{app_id}:{rule_id} has no stored head for version {expected_current}")
            try:
                conn.execute(
                    """
                    INSERT INTO rule_versions
                    (app_id, rule_id, version, snapshot_json, updated_at, updated_by, change_note)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        app_id,
                        rule_id,
                        version,
                        json.dumps(snapshot, ensure_ascii=False),
                        snapshot.get("updated_at"),
                        actor,
                        change_note,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise CatalogConflict(f"{app_id}:{rule_id} version {version} already exists") from exc
            conn.execute(
                """
                INSERT INTO rule_heads (app_id, rule_id, version)
                VALUES (?, ?, ?)
                ON CONFLICT(app_id, rule_id) DO UPDATE SET version = excluded.version
                """,
                (app_id, rule_id, version),
            )

    def create_proposal(
        self,
        *,
        app_id: str,
        snapshot: dict[str, Any],
        evidence: dict[str, Any],
        signature: str | None = None,
    ) -> dict[str, Any]:
        proposal_id = str(uuid4())
        record = {
            "proposal_id": proposal_id,
            "app_id": app_id,
            "rule_id": str(snapshot["rule_id"]),
            "status": "awaiting_approval",
            "content_hash": content_hash(snapshot),
            "snapshot": snapshot,
            "evidence": evidence,
            "signature": signature,
            "approved_by": None,
            "approval_reason": None,
        }
        with self._lock, self._session() as conn:
            if signature:
                existing = conn.execute(
                    "SELECT * FROM proposals WHERE app_id = ? AND evidence_json LIKE ?",
                    (app_id, f'%"{signature}"%'),
                ).fetchone()
                if existing is not None and existing["status"] == "awaiting_approval":
                    return _proposal_from_row(existing)
            conn.execute(
                """
                INSERT INTO proposals
                (proposal_id, app_id, rule_id, status, content_hash, snapshot_json, evidence_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal_id,
                    app_id,
                    record["rule_id"],
                    record["status"],
                    record["content_hash"],
                    json.dumps(snapshot, ensure_ascii=False),
                    json.dumps({**evidence, "signature": signature}, ensure_ascii=False),
                ),
            )
        return record

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE proposal_id = ?", (proposal_id,)).fetchone()
        return None if row is None else _proposal_from_row(row)

    def revise_proposal(self, proposal_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM proposals WHERE proposal_id = ?", (proposal_id,)).fetchone()
            if row is None:
                raise KeyError(proposal_id)
            evidence = json.loads(row["evidence_json"])
            conn.execute(
                """
                UPDATE proposals
                SET snapshot_json = ?, content_hash = ?, status = 'awaiting_approval',
                    approved_by = NULL, approval_reason = NULL, rule_id = ?
                WHERE proposal_id = ?
                """,
                (
                    json.dumps(snapshot, ensure_ascii=False),
                    content_hash(snapshot),
                    str(snapshot["rule_id"]),
                    proposal_id,
                ),
            )
            conn.commit()
        revised = self.get_proposal(proposal_id)
        if revised is None:
            raise KeyError(proposal_id)
        revised["evidence"] = evidence
        return revised

    def approve_proposal(self, proposal_id: str, approver: str, reason: str) -> dict[str, Any]:
        proposal = self.get_proposal(proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        if proposal["content_hash"] != content_hash(proposal["snapshot"]):
            raise ApprovalError("proposal content no longer matches its approval hash")
        snapshot = dict(proposal["snapshot"])
        snapshot["status"] = "active"
        snapshot["enabled"] = True
        current = self.head_version(proposal["app_id"], proposal["rule_id"])
        snapshot["version"] = 1 if current is None else current + 1
        snapshot["updated_at"] = _now()
        self.save_version(
            proposal["app_id"],
            snapshot,
            actor=approver,
            change_note=reason,
            expected_current=0 if current is None else current,
        )
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE proposals
                SET status = 'approved', approved_by = ?, approval_reason = ?, snapshot_json = ?, content_hash = ?
                WHERE proposal_id = ?
                """,
                (
                    approver,
                    reason,
                    json.dumps(snapshot, ensure_ascii=False),
                    content_hash(snapshot),
                    proposal_id,
                ),
            )
        approved = self.get_proposal(proposal_id)
        if approved is None:
            raise KeyError(proposal_id)
        return approved

    def import_rule_as_proposal(
        self,
        *,
        source_app: str,
        target_app: str,
        rule_id: str,
    ) -> dict[str, Any]:
        snapshots = self.active_snapshots(source_app)
        if rule_id not in snapshots:
            raise KeyError(f"{source_app}:{rule_id}")
        snapshot = dict(snapshots[rule_id])
        snapshot["status"] = "proposed"
        snapshot["enabled"] = False
        return self.create_proposal(
            app_id=target_app,
            snapshot=snapshot,
            evidence={"source_app": source_app, "source_rule_id": rule_id, "import": True},
        )

    def save_decision(self, app_id: str, idempotency_key: str, result: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT result_json FROM decisions WHERE app_id = ? AND idempotency_key = ?",
                (app_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return json.loads(existing["result_json"])
            conn.execute(
                "INSERT INTO decisions (app_id, idempotency_key, result_json) VALUES (?, ?, ?)",
                (app_id, idempotency_key, json.dumps(result, ensure_ascii=False)),
            )
        return result

    def get_decision(self, app_id: str, idempotency_key: str) -> dict[str, Any] | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT result_json FROM decisions WHERE app_id = ? AND idempotency_key = ?",
                (app_id, idempotency_key),
            ).fetchone()
        return None if row is None else json.loads(row["result_json"])

    def issue_action_approval(
        self,
        *,
        app_id: str,
        decision_id: str,
        action_id: str,
        expires_at: str | None = None,
    ) -> str:
        approval_id = str(uuid4())
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO action_approvals (approval_id, app_id, decision_id, action_id, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (approval_id, app_id, decision_id, action_id, expires_at),
            )
        return approval_id

    def consume_action_approval(self, approval_id: str, action_id: str, *, now: str | None = None) -> None:
        current = now or _now()
        with self._lock, self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT action_id, expires_at, consumed_at FROM action_approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
            if row is None:
                raise ApprovalError("approval not found")
            if row["action_id"] != action_id:
                raise ApprovalError("approval is bound to a different action")
            if row["consumed_at"]:
                raise ApprovalError("approval was already used")
            if row["expires_at"] and row["expires_at"] < current:
                raise ApprovalError("approval has expired")
            conn.execute(
                "UPDATE action_approvals SET consumed_at = ? WHERE approval_id = ?",
                (current, approval_id),
            )

    def record_evaluation(self, app_id: str, *, matched: bool, used_llm: bool = False) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                "INSERT INTO evaluation_stats (app_id, matched, used_llm) VALUES (?, ?, ?)",
                (app_id, 1 if matched else 0, 1 if used_llm else 0),
            )

    def metrics(self, app_id: str) -> dict[str, Any]:
        with self._lock, self._session() as conn:
            stats = conn.execute(
                "SELECT matched, used_llm FROM evaluation_stats WHERE app_id = ?",
                (app_id,),
            ).fetchall()
            outcomes = conn.execute(
                "SELECT success FROM outcomes WHERE app_id = ?",
                (app_id,),
            ).fetchall()
        events = len(stats)
        matched = sum(int(row["matched"]) for row in stats)
        llm_events = sum(int(row["used_llm"]) for row in stats)
        known = [row["success"] for row in outcomes if row["success"] in {"success", "failure"}]
        unknown = len(outcomes) - len(known)
        successes = sum(1 for item in known if item == "success")
        return {
            "app_id": app_id,
            "events": events,
            "matched_events": matched,
            "coverage": (matched / events) if events else None,
            "coverage_definition": "matched events / valid events",
            "known_outcomes": len(known),
            "unknown_outcomes": unknown,
            "unknown_outcome_rate": (unknown / len(outcomes)) if outcomes else None,
            "success_rate": (successes / len(known)) if known else None,
            "success_rate_definition": "successful known outcomes / known outcomes",
            "llm_fallback_events": llm_events,
            "llm_fallback_rate": (llm_events / events) if events else None,
        }

    def record_outcome(self, *, app_id: str, decision_id: str, action_id: str, success: str) -> str:
        outcome_id = str(uuid4())
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO outcomes (outcome_id, app_id, decision_id, action_id, success, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (outcome_id, app_id, decision_id, action_id, success, _now()),
            )
        return outcome_id

    def record_choice(self, *, app_id: str, signature: str, choice: str, example: dict[str, Any]) -> int:
        with self._lock, self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT seen_count FROM observations
                WHERE app_id = ? AND signature = ? AND choice = ?
                """,
                (app_id, signature, choice),
            ).fetchone()
            count = 1 if row is None else int(row["seen_count"]) + 1
            conn.execute(
                """
                INSERT INTO observations (app_id, signature, choice, example_json, seen_count)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(app_id, signature, choice) DO UPDATE SET
                    seen_count = excluded.seen_count,
                    example_json = excluded.example_json
                """,
                (app_id, signature, choice, json.dumps(example, ensure_ascii=False), count),
            )
        return count

    def claim_proactive_slot(self, *, app_id: str, dedupe_key: str, cooldown_seconds: int, now: datetime) -> bool:
        claimed_at = now.astimezone(timezone.utc).isoformat()
        with self._lock, self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT claimed_at FROM proactive_claims WHERE app_id = ? AND dedupe_key = ?",
                (app_id, dedupe_key),
            ).fetchone()
            if row is not None:
                previous = datetime.fromisoformat(row["claimed_at"])
                if now.astimezone(timezone.utc) < previous + timedelta(seconds=cooldown_seconds):
                    return False
            conn.execute(
                """
                INSERT INTO proactive_claims (app_id, dedupe_key, claimed_at)
                VALUES (?, ?, ?)
                ON CONFLICT(app_id, dedupe_key) DO UPDATE SET claimed_at = excluded.claimed_at
                """,
                (app_id, dedupe_key, claimed_at),
            )
        return True


class SkillRegistry:
    """Names skills an application can actually perform. It does not invoke them."""

    def __init__(self) -> None:
        self._skills: dict[str, dict[str, Any]] = {}

    def register(self, *, skill_id: str, app_id: str, capabilities: list[str], description: str) -> None:
        self._skills[skill_id] = {
            "skill_id": skill_id,
            "app_id": app_id,
            "capabilities": list(capabilities),
            "description": description,
        }

    def gaps_for(self, app_id: str, capabilities: list[str]) -> list[dict[str, str]]:
        registered = [skill for skill in self._skills.values() if skill["app_id"] == app_id]
        if not registered:
            return []
        known = {capability for skill in registered for capability in skill["capabilities"]}
        gaps = []
        for capability in capabilities:
            if capability not in known:
                gaps.append(
                    {
                        "gap_type": "missing_skill",
                        "capability": capability,
                        "spec": (
                            f"Add a {app_id} skill for '{capability}'. "
                            "Acceptance: valid input produces the documented output, "
                            "and a failed execution returns an error without claiming success."
                        ),
                    }
                )
        return gaps


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _proposal_from_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "proposal_id": row["proposal_id"],
        "app_id": row["app_id"],
        "rule_id": row["rule_id"],
        "status": row["status"],
        "content_hash": row["content_hash"],
        "snapshot": json.loads(row["snapshot_json"]),
        "evidence": json.loads(row["evidence_json"]),
        "approved_by": row["approved_by"],
        "approval_reason": row["approval_reason"],
    }
