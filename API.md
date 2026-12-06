# Rules Engine API

`api.evaluate` sends a structured event to `evaluate_structured_event` and any other context to `FamilyDecisionManager`. Existing Compass calls stay the same: `evaluate_structured_event(event, dry_run=..., rule_overrides=...)` and `POST /api/rules/evaluate`. An event without `app_id` belongs to `compass` and uses the built-in Compass catalog.

`GET /health` reports the process. `GET /api/rules/catalog?app_id=` lists that application's active rules. `GET /api/rules/metrics?app_id=` reports coverage as matched events divided by valid events, and a success rate only over outcomes recorded as `success` or `failure`.

When a family context includes `votes` and no rule matches, `decision_mode`, `weights`, and `thresholds` decide `approve`, `reject`, or `defer`. A matched rule stays the decision, and the model is not called after a vote.

`POST /api/rules/simulate` is a dry run. It does not write the family review queue, decision history, or the rule database.

## Namespaces and storage

`rules_core.configure_store(SqliteRuleStore(path))` selects the database. `service.run_server` uses `RULES_ENGINE_DB` or `data/rules_engine.db`. Tests leave the store unset unless they configure a temporary file.

- Compass catalog edits made through `update_rule_in_catalog` are stored when a store is configured. A caller that passes `expected_version` gets `CatalogConflict` if that version is no longer current.
- Any other `app_id` sees only rules activated for that application. It does not receive the Compass catalog.
- `create_proposal` does not change evaluation. `approve_proposal` activates that exact content. `revise_proposal` clears the approval.
- `import_rule_as_proposal` copies an active rule into another application as a proposal.
- `backup_to` / `restore_from` copy the database file.
- A non-dry-run structured evaluation is stored under `(app_id, idempotency_key)`. The same key returns the stored result.
- `issue_action_approval` is consumed once, and only for its `action_id`.
- `compare_simulation` reports a decision diff and sets `measured_effect` to false.
- `SkillRegistry.gaps_for` returns a written spec for a missing capability. It does not run a skill.
- `claim_proactive_slot` returns false inside the cooldown for the same key.

`decision_mode`, `weights`, and `thresholds` are still stored on the family config and are not used to calculate a decision.
