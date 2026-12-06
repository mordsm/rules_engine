# Rules Engine architecture

The repository currently has two evaluators. They stay separate until a compatibility adapter can preserve both behaviors.

`compass_rules.evaluate_structured_event` is the deterministic evaluator Compass imports. It validates a structured event, applies active rules by priority, and returns an `EvaluationResult`. Categories `hard_policy` and `privacy_policy` still run after another rule sets `stop_processing`. A blocked action is removed from the allowed and approval lists. Catalog edits for those categories cannot disable the rule or drop a `block` or `require_approval` effect. Catalog versions are process memory only.

`rule_engine_agent.FamilyDecisionManager` evaluates the YAML family rules. A matched rule is the decision. Ollama is consulted only when no rule matched and `fallback_to_llm` is true. `record_decision` stores the evaluation it is given, one review id, and returns the existing record for a repeated `idempotency_key`. `POST /api/rules/simulate` does not write the review queue or history.

`decision_mode`, `weights`, and `thresholds` are stored and are not applied during evaluation. There is no vote input yet.

`rules_core.SqliteRuleStore` is the optional transactional catalog. Compass rules are stored there when a store is configured. Every other `app_id` has its own active rules. Proposals, imports, action approvals, idempotent structured decisions, repetition counts, and proactive cooldowns live in that database. `SkillRegistry` only reports a missing capability and a written acceptance spec.

`run_server` opens `RULES_ENGINE_DB` or `data/rules_engine.db`. Importing the library does not create a database, so existing callers keep the in-memory catalog until they configure a store.
