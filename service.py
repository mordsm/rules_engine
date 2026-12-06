from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from wsgiref.simple_server import make_server

from api import evaluate_family_decision
from compass_rules import (
    RuleEvaluationError,
    evaluate_structured_event,
    get_rule_version_history,
    get_rules_catalog,
    rollback_rule_version,
    update_rule_in_catalog,
)
from rule_engine_agent import FamilyDecisionManager


def app(config_path: Optional[str | Path] = None) -> Callable[[Dict[str, Any], Any], Any]:
    config_path = Path(config_path) if config_path else None

    def handler(environ: Dict[str, Any], start_response: Callable[[str, list[tuple[str, str]]], None]) -> list[bytes]:
        if environ.get("REQUEST_METHOD") == "POST" and environ.get("PATH_INFO") in {"/evaluate", "/api/rules/evaluate", "/api/rules/simulate"}:
            try:
                length = int(environ.get("CONTENT_LENGTH", "0"))
                body = environ["wsgi.input"].read(length).decode("utf-8")
                payload = json.loads(body or "{}")
            except Exception:
                start_response("400 Bad Request", [("Content-Type", "application/json")])
                return [json.dumps({"error": "invalid-json"}).encode("utf-8")]

            context = payload.get("context", {})
            event = payload.get("event")
            if event is None and isinstance(context, dict) and {"event_id", "event_type", "source", "user_id", "payload"}.issubset(context):
                event = context
            simulate = environ.get("PATH_INFO") == "/api/rules/simulate"
            if isinstance(event, dict):
                try:
                    requested_dry_run = bool(payload.get("dry_run", event.get("metadata", {}).get("dry_run", False)))
                    result_model = evaluate_structured_event(
                        event,
                        dry_run=True if simulate else requested_dry_run,
                        rule_overrides=payload.get("rule_overrides"),
                    )
                except RuleEvaluationError as exc:
                    start_response("422 Unprocessable Entity", [("Content-Type", "application/json")])
                    return [json.dumps({"error": "validation-error", "warnings": exc.warnings}).encode("utf-8")]
                start_response("200 OK", [("Content-Type", "application/json")])
                return [result_model.model_dump_json().encode("utf-8")]

            manager = FamilyDecisionManager(config_path=config_path)
            result = manager.decide(context, actor=payload.get("actor"))
            if simulate:
                result["dry_run"] = True
            elif result.get("requires_review"):
                recorded = manager.record_decision(context, actor=payload.get("actor"), result=result)
                result["review_id"] = recorded.get("review_id")
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps(result).encode("utf-8")]

        if environ.get("REQUEST_METHOD") == "POST" and environ.get("PATH_INFO") == "/review/approve":
            try:
                length = int(environ.get("CONTENT_LENGTH", "0"))
                body = environ["wsgi.input"].read(length).decode("utf-8")
                payload = json.loads(body or "{}")
            except Exception:
                start_response("400 Bad Request", [("Content-Type", "application/json")])
                return [json.dumps({"error": "invalid-json"}).encode("utf-8")]

            manager = FamilyDecisionManager(config_path=config_path)
            review = manager.approve_review(
                payload.get("review_id", ""),
                reviewer=payload.get("reviewer"),
                notes=payload.get("notes"),
            )
            if review is None:
                start_response("404 Not Found", [("Content-Type", "application/json")])
                return [json.dumps({"error": "review-not-found"}).encode("utf-8")]
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps(review).encode("utf-8")]

        if environ.get("REQUEST_METHOD") == "POST" and environ.get("PATH_INFO") == "/review/reject":
            try:
                length = int(environ.get("CONTENT_LENGTH", "0"))
                body = environ["wsgi.input"].read(length).decode("utf-8")
                payload = json.loads(body or "{}")
            except Exception:
                start_response("400 Bad Request", [("Content-Type", "application/json")])
                return [json.dumps({"error": "invalid-json"}).encode("utf-8")]

            manager = FamilyDecisionManager(config_path=config_path)
            review = manager.reject_review(
                payload.get("review_id", ""),
                reviewer=payload.get("reviewer"),
                notes=payload.get("notes"),
            )
            if review is None:
                start_response("404 Not Found", [("Content-Type", "application/json")])
                return [json.dumps({"error": "review-not-found"}).encode("utf-8")]
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps(review).encode("utf-8")]

        if environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/health":
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps({"status": "ok"}).encode("utf-8")]

        if environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/api/rules/catalog":
            query = environ.get("QUERY_STRING", "")
            app_id = "compass"
            for part in query.split("&"):
                if part.startswith("app_id="):
                    app_id = part.split("=", 1)[1] or "compass"
            if app_id == "compass":
                catalog = get_rules_catalog()
            else:
                from compass_rules import get_effective_rules

                catalog = [rule.model_dump(mode="json") for rule in get_effective_rules(app_id=app_id)]
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps(catalog).encode("utf-8")]

        if environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/api/rules/metrics":
            from rules_core import current_store

            query = environ.get("QUERY_STRING", "")
            app_id = "compass"
            for part in query.split("&"):
                if part.startswith("app_id="):
                    app_id = part.split("=", 1)[1] or "compass"
            store = current_store()
            if store is None:
                start_response("200 OK", [("Content-Type", "application/json")])
                return [json.dumps({"app_id": app_id, "events": 0, "coverage": None}).encode("utf-8")]
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps(store.metrics(app_id)).encode("utf-8")]

        if environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/review/pending":
            manager = FamilyDecisionManager(config_path=config_path)
            pending = [item for item in manager.review_queue if item.get("status") == "pending"]
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps(pending).encode("utf-8")]

        if environ.get("REQUEST_METHOD") == "POST" and environ.get("PATH_INFO") == "/config":
            try:
                length = int(environ.get("CONTENT_LENGTH", "0"))
                body = environ["wsgi.input"].read(length).decode("utf-8")
                payload = json.loads(body or "{}")
            except Exception:
                start_response("400 Bad Request", [("Content-Type", "application/json")])
                return [json.dumps({"error": "invalid-json"}).encode("utf-8")]

            manager = FamilyDecisionManager(config_path=config_path)
            partial_config = dict(payload.get("partial_config") or {})
            if "rules" in payload:
                partial_config["rules"] = payload["rules"]
            if "rules" in payload or "partial_config" in payload:
                updated = manager.update_config(partial_config, persist=True)
            else:
                updated = manager.config
            start_response("200 OK", [("Content-Type", "application/json")])
            return [json.dumps(updated).encode("utf-8")]

        start_response("404 Not Found", [("Content-Type", "application/json")])
        return [json.dumps({"error": "not-found"}).encode("utf-8")]

    return handler


def run_server(host: str = "127.0.0.1", port: int = 8000, config_path: Optional[str | Path] = None) -> None:
    from rules_core import SqliteRuleStore, configure_store

    db_path = Path(os.environ.get("RULES_ENGINE_DB", "data/rules_engine.db"))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    configure_store(SqliteRuleStore(db_path))
    server = make_server(host, port, app(config_path=config_path))
    print(f"Serving rules engine on http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    run_server()
