"""Example: evaluate one application's event without reading another catalog.

Run from the repository root with the project virtualenv:

    python examples/namespace_evaluation.py
"""

from __future__ import annotations

from pathlib import Path

from compass_rules import evaluate_structured_event
from rules_core import SqliteRuleStore, configure_store


def main() -> None:
    store = SqliteRuleStore(Path("data") / "example-rules.db")
    configure_store(store)
    proposal = store.create_proposal(
        app_id="musicmentor",
        snapshot={
            "rule_id": "practice_slow",
            "name": "Slow the tempo",
            "description": "Example rule. It is not active until approved.",
            "domain": "music",
            "category": "recommendation",
            "priority": 10,
            "version": 1,
            "status": "proposed",
            "enabled": False,
            "event_types": ["practice.reminder"],
            "conditions": [],
            "effects": [{"effect_type": "allow", "parameters": {}}],
        },
        evidence={"cases": ["repeated tempo errors"], "counterexample": []},
    )
    event = {
        "event_id": "evt_example",
        "event_type": "practice.reminder",
        "source": "musicMentor",
        "user_id": "example-user",
        "app_id": "musicmentor",
        "occurred_at": "2026-12-06T08:00:00+00:00",
        "payload": {},
        "idempotency_key": "example-1",
        "metadata": {"dry_run": True},
    }
    before = evaluate_structured_event(event, dry_run=True)
    store.approve_proposal(proposal["proposal_id"], "owner", "example approval")
    after = evaluate_structured_event(event, dry_run=True)
    print("before", before.final_decision)
    print("after", after.final_decision, [rule.rule_id for rule in after.matched_rules])


if __name__ == "__main__":
    main()
