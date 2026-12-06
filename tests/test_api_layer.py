import io
import json
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from wsgiref.simple_server import make_server

from api import evaluate, evaluate_family_decision
from rule_engine_agent import FamilyDecisionManager
from service import app


class RulesEngineApiTests(unittest.TestCase):
    def test_evaluate_family_decision_entrypoint(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "family_config.yaml"
            config_path.write_text(
                """
decision_mode: majority
default_decision: defer
rules:
  - id: screen_time_limit
    description: limit screens when tired
    condition:
      category: schedule
      value: tired
    action: reduce
    priority: 2
""".strip(),
                encoding="utf-8",
            )

            result = evaluate_family_decision(
                {"category": "schedule", "value": "tired"},
                config_path=str(config_path),
                actor="parent",
            )
            self.assertEqual(result["decision"], "reduce")

    def test_http_service_can_evaluate_and_update_rules(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "family_config.yaml"
            config_path.write_text(
                """
decision_mode: majority
default_decision: defer
rules: []
""".strip(),
                encoding="utf-8",
            )

            server = make_server("127.0.0.1", 0, app(config_path=str(config_path)))
            port = server.server_port
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()

            try:
                import urllib.request

                payload = json.dumps({"context": {"category": "schedule", "value": "tired"}, "actor": "parent"}).encode("utf-8")
                req = urllib.request.Request(f"http://127.0.0.1:{port}/evaluate", data=payload, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as response:
                    body = json.loads(response.read().decode("utf-8"))
                    self.assertEqual(body["decision"], "defer")

                update_payload = json.dumps({"partial_config": {"decision_mode": "consensus"}}).encode("utf-8")
                update_req = urllib.request.Request(f"http://127.0.0.1:{port}/config", data=update_payload, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(update_req, timeout=5) as update_response:
                    update_body = json.loads(update_response.read().decode("utf-8"))
                    self.assertEqual(update_body["decision_mode"], "consensus")

                add_rule_payload = json.dumps({"rules": [{"id": "new_rule", "description": "new test rule", "condition": {"category": "schedule", "value": "tired"}, "action": "pause", "priority": 1}]}).encode("utf-8")
                add_rule_req = urllib.request.Request(f"http://127.0.0.1:{port}/config", data=add_rule_payload, headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(add_rule_req, timeout=5) as add_rule_response:
                    add_rule_body = json.loads(add_rule_response.read().decode("utf-8"))
                    self.assertEqual(add_rule_body["rules"][0]["id"], "new_rule")

                reloaded = FamilyDecisionManager(config_path=str(config_path))
                self.assertEqual(reloaded.config["rules"][0]["id"], "new_rule")
            finally:
                server.shutdown()
                server.server_close()

    def test_simulate_does_not_record_a_review(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "family_config.yaml"
            config_path.write_text("decision_mode: majority\nreview_required: true\nrules: []\n", encoding="utf-8")
            handler = app(config_path=config_path)
            body = json.dumps({"context": {"category": "schedule", "value": "tired"}, "actor": "parent"}).encode("utf-8")
            status: dict[str, str] = {}

            def start_response(code: str, _headers: list[tuple[str, str]]) -> None:
                status["code"] = code

            raw = handler(
                {
                    "REQUEST_METHOD": "POST",
                    "PATH_INFO": "/api/rules/simulate",
                    "CONTENT_LENGTH": str(len(body)),
                    "wsgi.input": io.BytesIO(body),
                },
                start_response,
            )
            payload = json.loads(b"".join(raw))
            self.assertTrue(status["code"].startswith("200"))
            self.assertTrue(payload["dry_run"])
            self.assertTrue(payload["requires_review"])
            manager = FamilyDecisionManager(config_path=config_path)
            self.assertEqual(manager.review_queue, [])
            self.assertEqual(manager.history, [])

    def test_wsgi_config_update_keeps_partial_weights_and_rules(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "family_config.yaml"
            config_path.write_text(
                "decision_mode: majority\nweights:\n  parents: 2\n  children: 1\nrules: []\n",
                encoding="utf-8",
            )
            handler = app(config_path=config_path)

            def post(payload: dict) -> dict:
                body = json.dumps(payload).encode("utf-8")

                def start_response(_code: str, _headers: list[tuple[str, str]]) -> None:
                    return None

                raw = handler(
                    {
                        "REQUEST_METHOD": "POST",
                        "PATH_INFO": "/config",
                        "CONTENT_LENGTH": str(len(body)),
                        "wsgi.input": io.BytesIO(body),
                    },
                    start_response,
                )
                return json.loads(b"".join(raw))

            updated = post({"partial_config": {"weights": {"parents": 4}}})
            self.assertEqual(updated["weights"]["parents"], 4)
            self.assertEqual(updated["weights"]["children"], 1)
            with_rule = post(
                {
                    "rules": [
                        {
                            "id": "new_rule",
                            "description": "new test rule",
                            "condition": {"category": "schedule", "value": "tired"},
                            "action": "pause",
                            "priority": 1,
                        }
                    ]
                }
            )
            self.assertEqual(with_rule["rules"][0]["id"], "new_rule")
            self.assertEqual(with_rule["weights"]["children"], 1)

    def test_facade_routes_family_and_structured_requests(self):
        family = evaluate({"context": {"category": "schedule", "value": "tired"}, "actor": "parent"}, config={"rules": [], "default_decision": "defer"})
        self.assertEqual(family["engine"], "family")
        self.assertEqual(family["result"]["decision"], "defer")

        structured = evaluate(
            {
                "event": {
                    "event_id": "evt_facade",
                    "event_type": "practice.reminder",
                    "source": "musicMentor",
                    "user_id": "moshe",
                    "app_id": "musicmentor",
                    "occurred_at": "2026-12-06T08:00:00+00:00",
                    "payload": {},
                    "idempotency_key": "facade-1",
                    "metadata": {"dry_run": True},
                }
            },
            dry_run=True,
        )
        self.assertEqual(structured["engine"], "structured")
        self.assertEqual(structured["result"]["final_decision"], "recommendation_only")

    def test_health_catalog_and_metrics_wsgi(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            from rules_core import SqliteRuleStore, configure_store

            store = SqliteRuleStore(Path(tmpdir) / "rules.db")
            configure_store(store)
            try:
                handler = app(config_path=Path(tmpdir) / "family_config.yaml")

                def get(path: str) -> dict:
                    captured: dict[str, str] = {}

                    def start_response(code: str, _headers: list[tuple[str, str]]) -> None:
                        captured["code"] = code

                    raw = handler(
                        {"REQUEST_METHOD": "GET", "PATH_INFO": path, "QUERY_STRING": "app_id=compass", "CONTENT_LENGTH": "0", "wsgi.input": io.BytesIO(b"")},
                        start_response,
                    )
                    self.assertTrue(captured["code"].startswith("200"))
                    return json.loads(b"".join(raw))

                self.assertEqual(get("/health")["status"], "ok")
                catalog = get("/api/rules/catalog")
                self.assertTrue(any(rule["rule_id"] == "finance_missing_document_ref_blocks" for rule in catalog))
                store.record_evaluation("compass", matched=True)
                store.record_evaluation("compass", matched=False)
                store.record_outcome(app_id="compass", decision_id="dec", action_id="act", success="success")
                store.record_outcome(app_id="compass", decision_id="dec2", action_id="act2", success="unknown")
                metrics = get("/api/rules/metrics")
                self.assertEqual(metrics["events"], 2)
                self.assertEqual(metrics["coverage"], 0.5)
                self.assertEqual(metrics["success_rate"], 1.0)
                self.assertEqual(metrics["unknown_outcomes"], 1)
            finally:
                configure_store(None)


if __name__ == "__main__":
    unittest.main()
