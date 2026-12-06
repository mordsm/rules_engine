from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from compass_rules import (
    _RUNTIME_RULE_OVERRIDES,
    _RUNTIME_RULE_VERSIONS,
    compare_simulation,
    evaluate_structured_event,
    get_effective_rules,
    reset_rule_catalog_for_tests,
    update_rule_in_catalog,
)
from rules_core import ApprovalError, CatalogConflict, SkillRegistry, SqliteRuleStore, configure_store
from tests.test_compass_rules import finance_event


def practice_event(**overrides):
    event = {
        "event_id": "evt_practice",
        "event_type": "practice.reminder",
        "event_version": "1.0",
        "source": "musicMentor",
        "user_id": "moshe",
        "app_id": "musicmentor",
        "occurred_at": datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc).isoformat(),
        "payload": {},
        "metadata": {"dry_run": True},
        "idempotency_key": "practice-1",
    }
    event.update(overrides)
    return event


def practice_rule(name: str = "Slow the tempo") -> dict:
    return {
        "rule_id": "practice_slow",
        "name": name,
        "description": name,
        "domain": "music",
        "category": "recommendation",
        "priority": 10,
        "version": 1,
        "status": "proposed",
        "enabled": False,
        "event_types": ["practice.reminder"],
        "conditions": [],
        "effects": [
            {"effect_type": "allow", "parameters": {}},
            {"effect_type": "add_reason", "parameters": {"reason_code": "SLOW_PRACTICE"}},
        ],
        "stop_processing": False,
    }


class RulesCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SqliteRuleStore(Path(self.tmp.name) / "rules.db")
        configure_store(self.store)

    def tearDown(self) -> None:
        reset_rule_catalog_for_tests()
        configure_store(None)
        self.tmp.cleanup()

    def test_app_namespace_does_not_inherit_compass_rules(self):
        event = finance_event(document_ref=None)
        event["app_id"] = "drawmentor"
        result = evaluate_structured_event(event, dry_run=True)
        self.assertEqual(result.final_decision, "recommendation_only")
        self.assertEqual(result.matched_rules, [])

    def test_catalog_edit_survives_memory_reset_and_backup(self):
        update_rule_in_catalog("finance_paid_receipt_allows_filing", {"name": "File paid receipts internally"})
        _RUNTIME_RULE_OVERRIDES.clear()
        _RUNTIME_RULE_VERSIONS.clear()
        names = {rule.rule_id: rule.name for rule in get_effective_rules()}
        self.assertEqual(names["finance_paid_receipt_allows_filing"], "File paid receipts internally")

        backup = Path(self.tmp.name) / "backup.db"
        self.store.backup_to(backup)
        update_rule_in_catalog("finance_paid_receipt_allows_filing", {"name": "Changed after backup"})
        self.store.restore_from(backup)
        _RUNTIME_RULE_OVERRIDES.clear()
        _RUNTIME_RULE_VERSIONS.clear()
        names = {rule.rule_id: rule.name for rule in get_effective_rules()}
        self.assertEqual(names["finance_paid_receipt_allows_filing"], "File paid receipts internally")

    def test_stale_version_does_not_overwrite(self):
        update_rule_in_catalog("finance_paid_receipt_allows_filing", {"priority": 91}, expected_version=1)
        with self.assertRaises(CatalogConflict):
            update_rule_in_catalog("finance_paid_receipt_allows_filing", {"priority": 92}, expected_version=1)

    def test_proposal_is_inactive_until_approval_and_edit_requires_new_approval(self):
        proposal = self.store.create_proposal(app_id="musicmentor", snapshot=practice_rule(), evidence={"cases": 3})
        before = evaluate_structured_event(practice_event(), dry_run=True)
        self.assertEqual(before.final_decision, "recommendation_only")
        self.assertEqual(proposal["status"], "awaiting_approval")

        approved = self.store.approve_proposal(proposal["proposal_id"], "moshe", "observed repeated tempo errors")
        self.assertEqual(approved["status"], "approved")
        after = evaluate_structured_event(practice_event(), dry_run=True)
        self.assertEqual(after.final_decision, "allow")
        self.assertIn("SLOW_PRACTICE", after.reason_codes)

        revised = self.store.revise_proposal(proposal["proposal_id"], practice_rule("Use a different exercise"))
        self.assertEqual(revised["status"], "awaiting_approval")
        self.assertIsNone(revised["approved_by"])
        still = evaluate_structured_event(practice_event(), dry_run=True)
        self.assertEqual(still.matched_rules[0].name, "Slow the tempo")

    def test_import_does_not_activate_the_target_app(self):
        proposal = self.store.create_proposal(app_id="musicmentor", snapshot=practice_rule(), evidence={"cases": 1})
        self.store.approve_proposal(proposal["proposal_id"], "moshe", "approve source")
        imported = self.store.import_rule_as_proposal(source_app="musicmentor", target_app="drawmentor", rule_id="practice_slow")
        self.assertEqual(imported["status"], "awaiting_approval")
        self.assertNotIn("practice_slow", self.store.active_snapshots("drawmentor"))

    def test_action_approval_is_single_use_and_action_specific(self):
        approval_id = self.store.issue_action_approval(app_id="compass", decision_id="dec-1", action_id="send-mail")
        self.store.consume_action_approval(approval_id, "send-mail")
        with self.assertRaises(ApprovalError):
            self.store.consume_action_approval(approval_id, "send-mail")
        other = self.store.issue_action_approval(app_id="compass", decision_id="dec-1", action_id="send-mail")
        with self.assertRaises(ApprovalError):
            self.store.consume_action_approval(other, "delete-file")

    def test_structured_idempotency_returns_the_same_decision(self):
        event = finance_event()
        event["metadata"] = {"dry_run": False}
        first = evaluate_structured_event(event, dry_run=False)
        second = evaluate_structured_event(event, dry_run=False)
        self.assertEqual(first.evaluation_id, second.evaluation_id)
        self.assertEqual(first.final_decision, second.final_decision)

    def test_simulation_has_no_stored_decision(self):
        event = finance_event()
        compared = compare_simulation(event, {"finance_paid_receipt_allows_filing": {"priority": 1}})
        self.assertFalse(compared["measured_effect"])
        self.assertIsNone(self.store.get_decision("compass", event["idempotency_key"]))

    def test_repeated_choice_creates_a_proposal_not_an_active_rule(self):
        for index in range(3):
            count = self.store.record_choice(
                app_id="compass",
                signature="task-postponed-twice",
                choice="split-task",
                example={"index": index},
            )
        self.assertEqual(count, 3)
        proposal = self.store.create_proposal(
            app_id="compass",
            snapshot={
                "rule_id": "split_postponed_task",
                "name": "Offer to split a postponed task",
                "description": "Suggested from three repeated choices",
                "domain": "planning",
                "category": "recommendation",
                "priority": 5,
                "version": 1,
                "status": "proposed",
                "enabled": False,
                "event_types": ["task.postponed"],
                "conditions": [],
                "effects": [{"effect_type": "recommendation_only", "parameters": {}}],
            },
            evidence={"signature": "task-postponed-twice", "cases": count, "counterexample": "one urgent task stayed whole"},
            signature="task-postponed-twice",
        )
        self.assertEqual(proposal["status"], "awaiting_approval")
        self.assertNotIn("split_postponed_task", self.store.active_snapshots("compass"))
        duplicate = self.store.create_proposal(
            app_id="compass",
            snapshot=proposal["snapshot"],
            evidence={"signature": "task-postponed-twice"},
            signature="task-postponed-twice",
        )
        self.assertEqual(duplicate["proposal_id"], proposal["proposal_id"])

    def test_missing_skill_returns_a_spec_and_does_not_claim_execution(self):
        registry = SkillRegistry()
        self.assertEqual(registry.gaps_for("musicmentor", ["tempo_demo"]), [])
        registry.register(skill_id="tempo", app_id="musicmentor", capabilities=["tempo_demo"], description="Play a slower example")
        gaps = registry.gaps_for("musicmentor", ["tempo_demo", "microphone_capture"])
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["gap_type"], "missing_skill")
        self.assertIn("Acceptance", gaps[0]["spec"])
        self.assertNotIn("executed", gaps[0])

    def test_proactive_claim_suppresses_a_repeat_inside_the_cooldown(self):
        now = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)
        self.assertTrue(self.store.claim_proactive_slot(app_id="compass", dedupe_key="task-1", cooldown_seconds=3600, now=now))
        self.assertFalse(
            self.store.claim_proactive_slot(
                app_id="compass",
                dedupe_key="task-1",
                cooldown_seconds=3600,
                now=now + timedelta(minutes=10),
            )
        )
        self.assertTrue(
            self.store.claim_proactive_slot(
                app_id="compass",
                dedupe_key="task-1",
                cooldown_seconds=3600,
                now=now + timedelta(hours=2),
            )
        )


if __name__ == "__main__":
    unittest.main()
