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

שינויי קטלוג וגרסאות ב־`compass_rules.py` נשמרים בזיכרון התהליך (`_RUNTIME_RULE_OVERRIDES`, `_RUNTIME_RULE_VERSIONS`) והולכים לאיבוד בהפעלה מחדש. זו מגבלה פתוחה, לא תיקון של סבב זה.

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

## חסר / לא נבדק

- אחסון טרנזקציוני, שרידות גרסאות אחרי אתחול, ואישורי פעולה חד־פעמיים.
- איחוד שני המנועים מאחורי מתאם תאימות.
- אכיפת מצבי הצבעה, משקלים וספים. הם עדיין שדות הגדרה בלבד.
- Idempotency למסלול האירוע המובנה. המסלול הזה אינו שומר החלטות.
- הרצת Compass חיה, ושרת ה־HTTP המקומי כל עוד `OPENSSL_Uplink` מפיל את תהליך הבדיקה.
- Skills, למידה, הצעות, לוח בקרה ומדדים. לא התחילו בסבב הזה.

## החלטות

- תיקון בטוח בוצע בלי להמתין להחלטות הפתוחות בסעיף 15 של הוראות הפיתוח.
- לא בוצע push.
- מאגרי היישומים האחרים לא שונו.
