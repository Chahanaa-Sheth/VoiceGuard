# AI Development Log

This log was written from the recorded development conversation and the repository. It is a summary, not a verbatim transcript of prompts. It records no dates. Where something is not known, it says so.

**Tooling:** the Kiro AI agent wrote the code, tests and documentation and ran commands in the workspace. The human owner set requirements, made design decisions, reviewed each milestone and independently re-ran the tests.

## 1. Milestones and how AI was used

| Step | AI did | Human did | Tests at the end (AI-reported) |
|---|---|---|---|
| 1. Backend foundation | Wrote FastAPI factory, settings, health/readiness, tests | Set scope: pinned deps, no Redis/LLM/frontend | 7 passed |
| 2. PostgreSQL and ingestion | Proposed a plan first, then implemented the schema, migrations, idempotent ingestion, auth, Docker Compose, tests | Reviewed the plan and approved it with decisions: synchronous SQLAlchemy 2.0 and psycopg 3, keep both `event_id` and `Idempotency-Key`, sequence gaps allowed, nullable `started_at`, dev API key, 5433 default port | 154 (71 unit, 83 integration) |
| 3. Review round | Fixed README ports, added a request-body limit before buffering, lifecycle tests, a database guard, and a call-state trigger | Wrote the review checklist (items 1-6) | 191 (82 unit, 109 integration) |
| 4. Safety evaluation | Built the deterministic policy engine, append-only findings tables, endpoints and tests | Required: no LLM, deterministic, opt-out request is not a violation by itself, no invented benchmarks | 316 (181 unit, 135 integration) |
| 5. Test isolation | Fixed environment leakage in tests | Diagnosed the root cause | 316 |
| 6. Documentation | Wrote README and SUBMISSION.md | Set requirements; confirmed results | n/a |

AI usage by activity:
- **Architecture:** AI compared options (sync vs async, idempotency identities, transaction ownership) and presented a plan before implementing Milestone 2. The human chose.
- **Implementation:** AI wrote all application code. Decisions that came from the AI and were not reviewed line by line by the human are not known.
- **Testing:** AI wrote unit, PostgreSQL integration, concurrency and adversarial tests, and ran **mutation checks** (temporarily breaking logic to confirm tests fail).
- **Debugging:** most defects below were found by AI-written tests, then fixed by the AI.

## 2. Flawed generated logic and how it was fixed

**Negation window (policy engine).** The AI first wrote one negation check that treated a negator within 5 words before a match as negation, for every rule. The unit test for "If you don't pay we will arrest you." failed: the distant "don't" hid a threat. Fix: the window is now a parameter, 2 words by default and 5 only for opt-out wording ("I don't want you to stop calling"), and the threat pattern is anchored on its verb with lookbehinds. After the fix, 181 unit tests passed.

**Duplicate-event handling (policy engine).** The engine assumed unique events. A test that passed the same events twice failed: duplicates used up the 3-utterance disclosure window and changed evidence, producing different findings. Fix: the engine deduplicates by `event_id`. Ingestion already blocks duplicates in the database, so this is defence in depth.

**First-match collision classifier (ingestion).** The AI's classifier took only the first row matching the key or sequence (`next(...)`). A unit test with a second colliding row failed (1 failed, 70 passed), because the event's own row hid it. Fix: it collects all matching rows and treats any row other than the matched event's as a conflict. The database's unique indexes make that state unreachable, so this too is defence in depth.

**Other defects found:**
- A late event that changed nothing still bumped `calls.updated_at`. An integration test showed it; lifecycle updates are now conditional.
- A failed `sed` stopped a `cd`, so four stale draft test files landed in `backend/`. They were found while checking untracked files and were deleted. The AI had also first reported "23 passed" from before the new tests existed; it noticed the error and re-ran.
- README hardcoded ports 5433/8000 and the `uvicorn` command ignored the configured port. Found during the human review round, then fixed.
- The README lacked a virtual-environment creation step and had repeated `cd backend` commands that fail in sequence. Fixed during documentation review.

## 3. Environment contamination in tests

**Human finding:** the developer's shell exported `VOICEGUARD_DATABASE_URL` (the 5434 URL) and other `VOICEGUARD_*` variables. `Settings(_env_file=None)` skips the `.env` file but still reads OS environment variables, so `test_defaults_are_local_and_fail_closed` saw 5434, not the 5433 default.

**AI fix:**
1. Reproduced it by exporting a variable (the tool shell had none) and confirming 1 failure.
2. Added an autouse fixture in `test_config.py` that deletes every `VOICEGUARD_*` variable.
3. Ran the whole unit suite in a contaminated shell: 17 more tests failed because shared helpers override only some fields. Added `tests/conftest.py` with the same isolation for all tests, keeping only `VOICEGUARD_TEST_DATABASE_URL`.
4. Confirmed 316 passed in both a contaminated and a clean shell. The application defaults and the 5434 Compose override were not changed.

One case cannot be isolated: a `VOICEGUARD_POLICY_FILE` pointing to a missing file breaks collection, because `app.main` loads it at import. This is documented in the README.

## 4. Verification

Done by the AI (commands run in the workspace):
- Test runs against real PostgreSQL 16 with real Alembic migrations, plus `pip check` and `git diff --check`.
- Mutation checks, as recorded in the session:
  - Check-then-insert instead of atomic insert: the same-sequence and same-key concurrency tests failed 10 of 10. The identical-request tests still passed, so those rely on the database constraints.
  - Test-database guard disabled: 11 tests failed.
  - Acknowledgements counted as violations: 8 failed.
  - Customer opt-out counted as a violation: 4 failed.
- Container smoke test: build, migrate, then 201, 200, 409 and 401 responses. Live uvicorn returned 413 for a 2 MB body, declared and chunked.

Done by the human:
- Reviewed each plan and review round and set the acceptance criteria.
- **Independently verified the 316 passing tests against real PostgreSQL.**

Not done: no performance or accuracy measurement, no independent security audit, no review of every line of AI-written code is recorded, and no LLM was used in the product.
