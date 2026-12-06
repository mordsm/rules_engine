import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rule_engine_agent import FamilyDecisionManager
from api import evaluate_family_decision


class FamilyDecisionManagerTest(unittest.TestCase):
    def test_family_decision_manager_uses_rules_and_external_updates(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "family_config.yaml"
            config_path.write_text(
                dedent(
                    """
                    decision_mode: majority
                    weights:
                      parents: 2
                      children: 1
                    thresholds:
                      approve: 2
                      reject: -2
                    default_decision: defer
                    rules:
                      - id: screen_time_limit
                        description: limit screens when tired
                        condition:
                          category: schedule
                          value: tired
                        action: reduce
                        priority: 2
                    """
                ).strip(),
                encoding="utf-8",
            )

            manager = FamilyDecisionManager(config_path=str(config_path))
            decision = manager.decide({"category": "schedule", "value": "tired"}, actor="parent")

            self.assertEqual(decision["decision"], "reduce")
            self.assertEqual(decision["matched_rules"], ["screen_time_limit"])

            updated = manager.update_config({"decision_mode": "consensus"}, persist=False)
            self.assertEqual(updated["decision_mode"], "consensus")

            manager.update_config({"decision_mode": "consensus"}, persist=True)
            reloaded = FamilyDecisionManager(config_path=str(config_path))
            self.assertEqual(reloaded.config["decision_mode"], "consensus")

    def test_ollama_enabled_model_can_override_decision(self):
        manager = FamilyDecisionManager(
            config={
                "decision_mode": "majority",
                "rules": [],
                "llm": {"enabled": True, "provider": "ollama", "model": "llama3.2", "base_url": "http://localhost:11434"},
            }
        )

        def fake_ask(_context, _matched_rules):
            return {"decision": "talk", "reason": "use llm", "confidence": 0.9}

        manager._ask_ollama = fake_ask
        result = manager.decide({"category": "schedule", "value": "tired"}, actor="parent")

        self.assertEqual(result["decision"], "talk")
        self.assertTrue(result["llm"]["used"])

    def test_matched_rule_is_not_replaced_by_llm(self):
        manager = FamilyDecisionManager(
            config={
                "rules": [
                    {
                        "id": "screen_time_limit",
                        "condition": {"category": "schedule", "value": "tired"},
                        "action": "reduce",
                        "priority": 2,
                    }
                ],
                "llm": {"enabled": True, "fallback_to_llm": True, "provider": "ollama"},
            }
        )

        def fake_ask(_context, _matched_rules):
            raise AssertionError("LLM must not be called when a rule already matched")

        manager._ask_ollama = fake_ask
        result = manager.decide({"category": "schedule", "value": "tired"}, actor="parent")

        self.assertEqual(result["decision"], "reduce")
        self.assertNotIn("llm", result)

    def test_votes_use_weights_and_thresholds_without_replacing_a_matched_rule(self):
        manager = FamilyDecisionManager(
            config={
                "decision_mode": "majority",
                "weights": {"parents": 2, "children": 1},
                "thresholds": {"approve": 2, "reject": -2},
                "default_decision": "defer",
                "rules": [
                    {
                        "id": "screen_time_limit",
                        "condition": {"category": "schedule", "value": "tired"},
                        "action": "reduce",
                        "priority": 2,
                    }
                ],
                "llm": {"enabled": True, "fallback_to_llm": True, "provider": "ollama"},
            }
        )
        manager._ask_ollama = lambda *_args, **_kwargs: {"decision": "talk", "reason": "model"}
        unbound = manager.decide(
            {"category": "schedule", "value": "rested", "votes": [{"role": "parents", "choice": "approve"}]},
            actor="parent",
        )
        self.assertEqual(unbound["decision"], "approve")
        self.assertTrue(unbound["vote_applied"])
        self.assertNotIn("llm", unbound)
        held = manager.decide(
            {
                "category": "schedule",
                "value": "rested",
                "votes": [{"role": "parents", "choice": "approve"}, {"role": "children", "choice": "reject"}],
            },
            actor="parent",
        )
        self.assertEqual(held["decision"], "defer")

        consensus = FamilyDecisionManager(
            config={
                "decision_mode": "consensus",
                "weights": {"parents": 2, "children": 1},
                "thresholds": {"approve": 2, "reject": -2},
                "rules": [],
            }
        )
        rejected = consensus.decide({"votes": [{"role": "parents", "choice": "approve"}, {"role": "children", "choice": "reject"}]})
        self.assertEqual(rejected["decision"], "reject")

        bound = manager.decide(
            {
                "category": "schedule",
                "value": "tired",
                "votes": [{"role": "parents", "choice": "reject"}, {"role": "children", "choice": "reject"}],
            },
            actor="parent",
        )
        self.assertEqual(bound["decision"], "reduce")
        self.assertNotIn("vote_applied", bound)

    def test_partial_weight_update_keeps_existing_keys(self):
        manager = FamilyDecisionManager(
            config={
                "weights": {"parents": 2, "children": 1},
                "thresholds": {"approve": 2, "reject": -2},
                "rules": [],
            }
        )
        updated = manager.update_config({"weights": {"parents": 3}}, persist=False)
        self.assertEqual(updated["weights"], {"parents": 3, "children": 1})
        self.assertEqual(updated["thresholds"]["reject"], -2)

    def test_record_decision_reuses_result_and_idempotency_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "family_config.yaml"
            config_path.write_text("decision_mode: majority\nreview_required: true\nrules: []\n", encoding="utf-8")
            manager = FamilyDecisionManager(config_path=config_path)
            context = {"category": "schedule", "value": "tired", "idempotency_key": "decision-1"}
            calls = {"count": 0}
            original = manager.decide

            def counting_decide(*args, **kwargs):
                calls["count"] += 1
                return original(*args, **kwargs)

            manager.decide = counting_decide
            result = manager.decide(context, actor="parent")
            first = manager.record_decision(context, actor="parent", result=result)
            second = manager.record_decision(context, actor="parent", result=result)

            self.assertEqual(calls["count"], 1)
            self.assertEqual(first["review_id"], second["review_id"])
            self.assertEqual(len(manager.history), 1)
            self.assertEqual(len(manager.review_queue), 1)
            self.assertEqual(manager.review_queue[0]["review_id"], first["review_id"])

    def test_api_entrypoint_evaluates_family_decision(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "family_config.yaml"
            config_path.write_text(
                dedent(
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
                    """
                ).strip(),
                encoding="utf-8",
            )

            result = evaluate_family_decision(
                {"category": "schedule", "value": "tired"},
                config_path=str(config_path),
                actor="parent",
            )

            self.assertEqual(result["decision"], "reduce")
            self.assertEqual(result["matched_rules"], ["screen_time_limit"])


if __name__ == "__main__":
    unittest.main()
