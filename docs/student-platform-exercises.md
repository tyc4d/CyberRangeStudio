# Student platform — Phase 5: exercise catalog, assignment, scoring

Branch `agent/sp-exercise` (off `agent/student-platform`). Does not touch the provisioning engine, lab panel or access layer.

## Data (`apps/api/app/store_auth.py`, auth.db)
- New table `exercises(scenario_id PK, title, flag, difficulty easy|medium|hard, description, flag_source value|marker, proof_id, created_at, updated_at)`.
- `get_flag()` returns the exercise flag when one exists, else the Phase-1 `flags` value. The legacy `POST /api/auth/flag` also updates the exercise row, so there is one source of truth.
- Scoring reuses `assignments` and `flag_submissions` (new index on student_id, scenario_id, ts).
- `submit_flag()`: strips the value, rejects empty or longer than 512 characters, and compares with `hmac.compare_digest`. Check, rate-limit count and insert run under one lock. After a student solves an exercise, later submissions are checked but not recorded, so `attempts` is the number of tries to solve it.
- Rate limit: `CR_FLAG_RATE_MAX` (default 10) attempts per `CR_FLAG_RATE_WINDOW` (default 60 s), per student and exercise. The limit counts persisted submissions, so it survives a restart. A refused attempt is not recorded. API answer: 429 with `Retry-After`.

## Flag seeded from the real exploit marker
`exploit_markers(scenario_id)` in `routers/exercises.py` maps the scenario's services to runner-owned, SHA-pinned proofs with `poc.service._proof_for_service` (the same mapping the PoC runner uses) and takes `KNOWN_POC_PROOFS[proof]["expected_marker"]`. Today only the Struts S2-045 proof exists (`VULHUB_HEADER=54289`). `validated` = a stored PoC run with status PASS or the latest chain with `objective_reached`. Seeding is allowed before validation. The UI then shows a warning that recommends running validation first. A scenario without a vetted proof gets 422 `no_marker`.

## API (flag values are never returned)
Instructor (`require_user("instructor")`):
- `GET /api/instructor/exercises`
- `PUT /api/instructor/exercises/{scenario_id}` `{title?, difficulty?, description?, flag? | seed_from_marker?, proof_id?}`. Create needs a title and a flag. On update, omitted fields keep their value.
- `GET /api/instructor/exercises/{scenario_id}/marker` → `{markers:[{proof_id, validated, objective_reached}]}` (no marker value)
- `POST /api/instructor/exercises/{scenario_id}/assign` `{student_ids?, usernames?}` (reuses `store_auth.assign`)
- `DELETE /api/instructor/exercises/{scenario_id}`: deletes the exercise, its assignments and its flag submissions. The scenario stays. Idempotent; does nothing when the scenario is not an exercise.
- `POST /api/instructor/exercises/{scenario_id}/unassign` `{student_id | all: true}`: revokes the assignment and keeps the submissions. Does not stop a running lab.
- `POST /api/instructor/exercises/{scenario_id}/reset` `{student_id | all: true}`: deletes the submissions and keeps the assignment.
- `GET /api/instructor/students`, `GET /api/instructor/progress` (per student × assigned exercise: solved, attempts, solved_at, last_attempt_at)

Student (`require_user("student")`):
- `GET /api/student/exercise` → the most recent assigned exercise (same rule as the lab) + own score, or `{exercise: null}`
- `POST /api/student/flag` `{value, scenario_id?}` → `{scenario_id, correct, solved, attempts, solved_at}`. Errors: 404 `no_exercise` (also for another student's exercise), 422 `bad_value`, 429 `rate_limited`.

## Frontend
- `StudentPage.tsx`: `FlagBox` fills the Phase-4 slot. It shows the exercise, the difficulty, a solved badge, the attempt count, a gentle "wrong flag" notice and a rate-limit notice. The lab panel is not changed.
- New instructor stage `/exercises` (`ExercisesPage.tsx`): (1) set up an exercise (scenario, name, difficulty, description, typed flag or real exploit marker with validation status), (2) assign to students, (3) progress table (stacks on mobile).
- i18n: 66 keys each in zh-TW and en.

## Verification
- `tests/unit/test_exercises.py`: 13 tests (store rules, correct/incorrect, solved state, attempts, constant-time compare, rate limit store+API, role gates 401/403, no flag echo, marker seeding + validated flag, assign rules, cross-student isolation, progress).
- Full suite: 747 pass, 2 fail (the known docker integration tests in `test_local_compose_integration.py`). auth + student_labs (24) + training access (incl. the 16 review proofs) + exercises: 159 pass.
- `npm run i18n:check` clean, `npx tsc --noEmit` clean.
- Playwright with mocked API: student (wrong / solved / rate-limited) and instructor page, zh-TW + en, at 360, 430 and 1280 px. No page errors and no horizontal overflow.
