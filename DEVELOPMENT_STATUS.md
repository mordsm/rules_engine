# Rules Engine — מצב פיתוח

עודכן: 2026-12-06  
ענף בסיס: `master` ב־`d7f2ac7`  
מאגר: `c:\workspace\rules_engine`

## ביקורת לפני השינוי

שני מסלולי הערכה קיימים ואינם מאוחדים:

- `FamilyDecisionManager.decide` ב־`rule_engine_agent.py`: כללי YAML משפחתיים, תור `review_queue.json`, וגיבוי Ollama אופציונלי.
- `evaluate_structured_event` ב־`compass_rules.py`: אירועים מובנים ש־Compass קורא מתוך `app/services/rules_engine.py`.

Compass לא שונה בסבב הזה. האימות הוא קריאת הקוד והמסמכים ב־`c:\workspace\compass`, לא הרצת Compass מול נתונים חיים.

בסיס בדיקות לפני התיקון, עם `.venv` של המאגר:

- 21 בדיקות לא־רשתיות עברו.
- `tests.test_cli_review` נכשל: תת־התהליך הפעיל את `python` הכללי (`C:\Python314\python.exe`) ולא את מפרש הבדיקה, והפלט הסטנדרטי היה ריק.
- `tests.test_api_layer` שהפעיל שרת HTTP נעצר עם `OPENSSL_Uplink` ולא הושלם.

אחרי התיקון רצו 30 בדיקות ועברו, כולל בדיקות WSGI בתוך התהליך. הרצת שרת ה־HTTP עדיין נופלת באותה שגיאת OpenSSL, ולכן `test_http_service_can_evaluate_and_update_rules` ו־`test_review_paths` לא הושלמו.

`decision_mode`, `weights` ו־`thresholds` נשמרים בהגדרה ואינם משתתפים ב־`decide`. אין קלט הצבעה מוגדר, ולכן לא נוספה סמנטיקת הצבעה חדשה.

כשמוגדר `SqliteRuleStore`, שינויי הקטלוג של Compass נשמרים במסד ונקראים שוב אחרי ניקוי הזיכרון. בלי מסד, ברירת המחדל של הספרייה נשארת בזיכרון כדי שהבדיקות הקיימות לא ייגעו בקובץ משותף. `run_server` פותח `RULES_ENGINE_DB` או `data/rules_engine.db`.

## מה תוקן ונבדק

| יכולת | מצב | ראיה | בדיקה |
|---|---|---|---|
| כלל מותאם גובר על מודל | מומש ונבדק | `FamilyDecisionManager.decide` קורא למודל רק כשאין התאמה ו־`fallback_to_llm` אמת | `test_matched_rule_is_not_replaced_by_llm` |
| מיזוג הגדרה חלקי | מומש ונבדק | `update_config` ממזג `weights`, `thresholds` ו־`llm` לפני החלפה | `test_partial_weight_update_keeps_existing_keys` |
| ביקורת בלי הערכה כפולה | מומש ונבדק | `record_decision` מקבל את תוצאת ההערכה ושומר `review_id` אחד | `test_record_decision_reuses_result_and_idempotency_key` |
| Idempotency במסלול המשפחתי | מומש ונבדק | אותו `idempotency_key` מחזיר את הרשומה הקיימת | אותה בדיקה |
| סימולציה בלי תופעות לוואי | מומש ונבדק | `POST /api/rules/simulate` לא כותב תור או היסטוריה, וכופה `dry_run` על אירוע מובנה | `test_simulate_does_not_record_a_review` |
| `stop_processing` לא מדלג על בטיחות | מומש ונבדק | אחרי עצירה עדיין רצים כללי `hard_policy` ו־`privacy_policy` | `test_stop_processing_cannot_skip_a_safety_rule` |
| פעולה לא מותרת וחסומה יחד | מומש ונבדק | פעולה חסומה מוסרת מרשימת המותרות | אותה בדיקה |
| אי אפשר להשבית כלל בטיחות | מומש ונבדק | `update_rule_in_catalog` דוחה השבתה או הסרת `block` / `require_approval` | `test_protected_safety_rule_cannot_be_disabled` |
| הפרדת יישומים | מומש ונבדק | `app_id` שאינו `compass` רואה רק כללים שהופעלו עבורו | `test_app_namespace_does_not_inherit_compass_rules` |
| אחסון וגיבוי | מומש ונבדק | SQLite שומר גרסה; שחזור קובץ מחזיר את השם הקודם | `test_catalog_edit_survives_memory_reset_and_backup` |
| עדכון מקבילי | מומש ונבדק | `expected_version` לא עדכני מעלה `CatalogConflict` | `test_stale_version_does_not_overwrite` |
| אישור כלל | מומש ונבדק | הצעה לא פעילה עד אישור; עריכה מוחקת את האישור | `test_proposal_is_inactive_until_approval_and_edit_requires_new_approval` |
| ייבוא מבוקר | מומש ונבדק | ייבוא יוצר הצעה ביישום היעד ואינו מפעיל אותה | `test_import_does_not_activate_the_target_app` |
| אישור פעולה | מומש ונבדק | אישור נצרך פעם אחת ורק עבור אותה פעולה | `test_action_approval_is_single_use_and_action_specific` |
| Idempotency מובנה | מומש ונבדק | אותו מפתח מחזיר את אותה תוצאת הערכה | `test_structured_idempotency_returns_the_same_decision` |
| סימולציה מול baseline | מומש ונבדק | `compare_simulation` לא שומר החלטה ומסמן שאין השפעה שנמדדה | `test_simulation_has_no_stored_decision` |
| למידה להצעה | חלקי ונבדק | חזרה נספרת ויוצרת הצעה כפולה אחת, בלי הפעלה | `test_repeated_choice_creates_a_proposal_not_an_active_rule` |
| פער Skill | חלקי ונבדק | רישום חלקי מחזיר מפרט קבלה ולא ביצוע | `test_missing_skill_returns_a_spec_and_does_not_claim_execution` |
| מניעת הצפה | חלקי ונבדק | אותו מפתח בתוך חלון הצינון נדחה | `test_proactive_claim_suppresses_a_repeat_inside_the_cooldown` |

אחרי סבב זה רצו 44 בדיקות ועברו. שרת ה־HTTP עדיין נופל ב־`OPENSSL_Uplink`, ולכן בדיקות הרשת לא הושלמו.

## חסר / לא נבדק

- איחוד מלא של שני המנועים למימוש אחד. `api.evaluate` מנתב ביניהם, והמסלול המובנה הוא זה שמכבד מרחב יישום.
- מיפוי Skills קיימים בכל היישומים ולוח בקרה גרפי. `GET /api/rules/metrics` מחשב כיסוי ושיעור הצלחה כשתוצאה ידועה.
- הרצת Compass חיה.
- שרת ה־HTTP המקומי כל עוד `OPENSSL_Uplink` מפיל את תהליך הבדיקה.

## החלטות

- תיקון בטוח בוצע בלי להמתין להחלטות הפתוחות בסעיף 15 של הוראות הפיתוח.
- לא בוצע push.
- מאגרי היישומים האחרים לא שונו.
