from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from rule_engine_agent import FamilyDecisionManager


def evaluate(
    request: Dict[str, Any],
    config_path: Optional[str | Path] = None,
    actor: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
    dry_run: Optional[bool] = None,
    rule_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Dispatch one request to the structured evaluator or the family evaluator."""
    event = request.get("event") if isinstance(request, dict) else None
    context = request.get("context") if isinstance(request, dict) and "context" in request else request
    if event is None and isinstance(context, dict) and {"event_id", "event_type", "source", "user_id", "payload", "idempotency_key"}.issubset(context):
        event = context
    if isinstance(event, dict):
        from compass_rules import evaluate_structured_event

        result = evaluate_structured_event(event, dry_run=dry_run, rule_overrides=rule_overrides)
        return {"engine": "structured", "result": result.model_dump(mode="json")}
    family = evaluate_family_decision(
        context if isinstance(context, dict) else {},
        config_path=config_path,
        actor=actor or (request.get("actor") if isinstance(request, dict) else None),
        config=config,
    )
    return {"engine": "family", "result": family}


def evaluate_family_decision(
    context: Dict[str, Any],
    config_path: Optional[str | Path] = None,
    actor: Optional[str] = None,
    config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Reusable entrypoint for other agents to evaluate a family decision."""
    manager = FamilyDecisionManager(config_path=config_path, config=config)
    return manager.decide(context=context, actor=actor)
