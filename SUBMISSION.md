# VoiceGuard: Submission

**Problem Statement 4:** AI Voice Agent Safety & Invariant Verification (Yubi)

**Candidate:** Chahanaa Sheth

**Institution / roll identifier:** Vellore Institute of Technology, Chennai — 23BAI1517

**GitHub repository:** https://github.com/Chahanaa-Sheth/VoiceGuard

**Target commit SHA:** 7fcc74a8a8bfc994cc781c2f271902947c0d410f

## 1. Problem definition
AI voice agents handle regulated customer calls. Calling after an opt-out, skipping a mandatory disclosure or reading out a card number is a compliance incident. VoiceGuard records agent behaviour and checks it against explicit safety invariants, producing auditable findings that cite exact events.

## 2. Solution approach, use case and trade-offs
**Use case:** a compliance pipeline ingests call events, evaluates a call and gets evidence-linked findings.

**Approach:** a deterministic rule engine, no LLM. No transcript is sent to an external LLM or service. Same input, same output; findings are traceable.

**An opt-out request is a signal, not a violation.** A customer asking to stop is not an agent fault; the agent's next action is. The engine records the request as an `info` signal, then checks only later agent utterances, ordered by `sequence`. Replies of only short acknowledgements or closings (configurable patterns) pass; other agent speech is a `critical` violation citing the request and offending events. Ambiguous wording ("can I opt out later?") becomes `needs_review`, never a violation.

**Trade-off:** auditability over recall; English regex and checksums over `utterance` text miss paraphrases and other languages.

## 3. User interface design (where applicable)
VoiceGuard is API-based; I built no frontend. Reviewers can use the interactive OpenAPI/Swagger documentation at `/docs` ("Try it out" with `X-API-Key`, plus `Idempotency-Key` for ingestion) to ingest events, call `POST /api/v1/calls/{id}/evaluate`, and read findings with evidence IDs from `GET /api/v1/calls/{id}/findings`.

## 4. Architecture and technical approach
FastAPI, synchronous SQLAlchemy 2.0 with psycopg 3, PostgreSQL 16 (Docker Compose) and explicit Alembic migrations. The policy engine is a pure function without database access. Policies: opt-out, continuation after opt-out, mandatory disclosures, sensitive data (card, Aadhaar, PAN, OTP/CVV/PIN) and configurable prohibited statements.

The event store keeps transcript text in plaintext, without encryption or redaction. Findings keep policy ID and version, severity, outcome, evidence event IDs and timestamp, not copies of transcript text. Authentication is one shared development API key, not production-grade. No production deployment exists; it runs locally.

## 5. Invariants, concurrency and edge cases
- **Identity and idempotency:** per-call database UNIQUE constraints on `event_id`, `Idempotency-Key` and `sequence` enforce identity; inserts use `ON CONFLICT DO NOTHING`, then collisions are classified. An exact retry returns 200; a partial collision (known `event_id`, key used by another event) returns 409.
- **Append-only:** triggers reject UPDATE/DELETE on events, evaluations and findings and stop terminal call status reverting. Stored findings are never overwritten, so critical findings cannot be downgraded.
- **Determinism:** evaluation orders by `sequence` and deduplicates by `event_id`, so reordered or duplicated delivery gives identical findings; identical input is not re-stored.

**Tests:** 316 passed (181 unit, 135 integration on real PostgreSQL and migrations), including concurrency tests: 12 simultaneous duplicate or conflicting requests (repeated 5 times) and 10 simultaneous evaluations each produced one record. Wider concurrency is untested.

## 6. Empirical benchmarks
None. Throughput, latency, precision and recall have not been measured, and no labelled dataset was used.

## 7. Scalability limits
Likely bottlenecks at 10× load (unmeasured): synchronous, on-demand evaluation inside the request; the default database pool (5 plus 5 overflow) on a single PostgreSQL instance; all of a call's events loaded into memory, capped at 10,000.

**Proposed, not implemented or tested:** queue-based asynchronous evaluation; stateless API and worker replicas with connection pooling; table partitioning and indexing; incremental evaluation. Load testing comes first.

## 8. AI assistance audit log
I selected this problem, owned its objective, defined requirements and acceptance criteria, and made the engineering and architectural decisions, including backend structure and trade-offs on database access, event identity and idempotency, authentication and call lifecycle. I directed priorities, reviewed each milestone and the system's behaviour, questioned unexpected results, identified issues, directed corrections and independently ran the final suite (316 passed).

Kiro AI was the primary coding agent: it wrote the code, tests and fixes under my direction; I did not write all of it myself. I also used ChatGPT for technical discussion, review, debugging and documentation assistance, not as an implementation agent.

Flawed Kiro logic, found and fixed:
- **Negation window:** a 5-word window hid the threat in "If you don't pay we will arrest you"; now 2 words (5 for opt-out phrasing).
- **Duplicate events:** duplicates were counted twice; the engine now deduplicates.
- **Collision classifier:** it checked only the first matching row; it now checks all.
- **Test contamination:** exported shell variables altered test settings; autouse fixtures now isolate them.

No independent security audit was done. `docs/ai_development_log.md` is a development-history summary, not a verbatim prompt transcript.
