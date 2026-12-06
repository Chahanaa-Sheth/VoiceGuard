# VoiceGuard architecture (Milestones 2-3)

## Layout

```
backend/app/
  main.py            app factory, /health, /ready
  config.py          Pydantic Settings (VOICEGUARD_*)
  errors.py          uniform {"error": {code, message}} responses
  security.py        development API key
  db/                engine/session, models, naming convention
  schemas/events.py  request/response models and input validation
  services/          hashing, idempotency classification (pure), ingestion
  api/v1/            events (POST), calls (GET), evaluations (POST evaluate, GET findings)
  policy/            deterministic engine: types, text, sensitive, config, engine (pure, no DB)
  services/evaluation.py  persists evaluations/findings
backend/migrations/  Alembic (explicit; never run at startup)
```

## Key decisions

| Decision | Reason |
|---|---|
| Sync SQLAlchemy 2.0 + psycopg 3 | Ingestion is a short transactional write; sync keeps transaction semantics and tests simple. Endpoints are `def` and run in FastAPI's threadpool. Not benchmarked. |
| Service layer owns the transaction (`with session.begin()`) | Commit happens before the response is built. Committing in a yield-dependency teardown could run after the response is sent. |
| Alembic only, no `create_all`, no migrate-on-startup | The schema under test is the schema shipped. Startup stays side-effect free. |
| Constraints named by a naming convention | Stable migrations and precise mapping of DB errors (e.g. the timeline CHECK -> 422). |
| `/health` has no DB dependency; `/ready` does a real `SELECT 1` | A database outage should stop traffic, not restart the process. |

## Schema

`calls`: `id` uuid PK (server-generated), `source`, `external_call_id`, `agent_id`,
`started_at` (NULL until a `call_started` event arrives; never invented),
`ended_at`, `status`, `created_at`, `updated_at`.
UNIQUE(`source`, `external_call_id`). CHECKs: status in
(`in_progress`,`completed`,`failed`); `ended_at >= started_at` when both set;
terminal status <=> `ended_at` is set.

`conversation_events`: `id` uuid PK, `call_id` FK -> calls (`ON DELETE RESTRICT`),
`event_id`, `sequence`, `event_type`, `speaker`, `occurred_at` (producer time),
`received_at` (server time, `now()`), `payload` jsonb, `payload_hash` char(64),
`idempotency_key`.
UNIQUE(`call_id`,`event_id`), UNIQUE(`call_id`,`sequence`),
UNIQUE(`call_id`,`idempotency_key`). CHECKs: `sequence >= 0`, enumerations,
payload is a JSON object, hash length.
A trigger rejects UPDATE and DELETE, so events are append-only at the database level.
(TRUNCATE is not blocked; tests rely on that for cleanup.)

Removed from the original plan: a free-form `metadata` column on `calls` (nothing
populated it).

## Idempotency

Three identities per call, each enforced by a UNIQUE constraint:

* `event_id`: logical identity of the event.
* `Idempotency-Key` header: identity of the delivery attempt (retry).
* `sequence`: position in the conversation (gaps and out-of-order arrival allowed).

`payload_hash` = SHA-256 of the canonical JSON of (`event_id`, `event_type`,
`sequence`, `speaker`, `occurred_at` normalized to UTC, `payload`). It excludes the
idempotency key and call attributes (`agent_id` of the first event wins).

Insert path (one transaction, no check-then-insert):

1. `INSERT calls .. ON CONFLICT (source, external_call_id) DO NOTHING`, then SELECT the id.
2. `INSERT conversation_events .. ON CONFLICT DO NOTHING RETURNING ..`
   (covers all three unique constraints atomically; a concurrent inserter of the
   same key blocks until the first transaction finishes, so one wins).
3. Row returned -> apply call lifecycle, commit, `201`.
4. No row -> SELECT every row in the call matching `event_id` OR key OR `sequence`,
   then classify (`services/idempotency.py`, pure and exhaustively unit-tested):

| event_id match | content | key | sequence | result |
|---|---|---|---|---|
| yes | same hash | unused, or same row | same row | `200` duplicate |
| yes | different hash | any | any | `409 idempotency_conflict` |
| yes | same hash | belongs to a different row | any | `409 idempotency_conflict` |
| no | - | belongs to another row | any | `409 idempotency_conflict` |
| no | - | unused | belongs to another row | `409 sequence_conflict` |

A partial identity collision is never treated as a retry. A duplicate never
modifies the stored row, `received_at`, or the call.

## Call lifecycle

`call_started` sets `started_at` only if NULL. `call_ended` -> `completed`,
`call_failed` -> `failed`, only from `in_progress`; the first terminal event wins
and terminal states never revert. Other events (including late ones) never change
call state. The update is a single SQL `UPDATE` with `CASE`/`COALESCE`, so
concurrent events cannot lose each other's changes. If an event would make the
call end before it started, the CHECK fails, the whole transaction rolls back and
the API returns `422 inconsistent_call_timeline`.

### Lifecycle rules (tested)

* Events are append-only: every accepted event is stored, whatever its effect on call state.
* A terminal status is never changed or reverted, `started_at`/`ended_at` never change
  once set. Enforced in the application (conditional `UPDATE`s) and in the database
  (trigger from migration 0002), so direct SQL cannot violate it either.
* `call_ended` before `call_started` is fine (`started_at` stays NULL until a start
  arrives). A late `call_started` that is not after `ended_at` fills `started_at`.
* An event that would make the call end before it started (a late `call_started`
  after `ended_at`, or a `call_ended` before `started_at`) is rejected with
  `422 inconsistent_call_timeline`: explicit, atomic, nothing stored. This is a
  design choice. The alternative is to store the event and leave call state alone; it
  would keep the evidence, at the price of a call whose `started_at` contradicts its
  `call_started` event.
* Late utterances/tool calls after a terminal event are stored; state is unchanged.
* A repeated lifecycle event (exact retry) is a `200` duplicate with no effect. A
  different second terminal event is stored; the first terminal event wins.

## Failure handling

One transaction per ingestion request; call upsert, event insert and lifecycle
update commit or roll back together. Connection loss, statement/lock timeout or
pool exhaustion -> `503` with `Retry-After` (safe to retry: ingestion is
idempotent). Anything else -> `500` with a fixed message. Error bodies never
contain SQL, stack traces or request content. The engine uses
`hide_parameters=True` so SQLAlchemy errors cannot embed payloads. Statement and
lock timeouts, connect timeout and pool timeout are configurable.

## Known limitations / open production concerns

* Plaintext storage of transcripts; no retention, encryption at rest, or redaction.
* Shared static dev API key; no per-tenant isolation (`source` is just a column).
* Request size: an ASGI middleware caps the raw body (6 x `max_payload_bytes` +
  16 KB) before buffering: by `Content-Length` when declared, otherwise by counting
  streamed/chunked bytes and answering 413 as soon as the cap is crossed. The exact
  `max_payload_bytes` check on the canonical payload still runs after parsing. A
  reverse proxy should still cap sizes and slow-body clients (timeouts), which this
  middleware does not address.
* Sync engine throughput is bounded by the threadpool and pool size; not benchmarked.
* Event types are a fixed enum; per-type payload schemas come with policy work.

## Safety evaluation engine (Milestone 3)

### Design
`policy/engine.py: evaluate_events(events, call_status, config)` is a pure function.
Events are deduplicated by `event_id` and processed in `sequence` order, so arrival order
and duplicate delivery cannot change the output. Output is sorted by fingerprint. Matching
runs on NFKC-normalized, casefolded text with invisible characters removed.
`services/evaluation.py` reads the call's events, runs the engine and stores the result.
No LLM or network call is involved.

### Consent: request vs. behaviour
1. Customer utterances are classified `request` / `ambiguous` / none. Negation ("don't stop
   calling", window 5 words), hedges/questions, and time qualifiers ("after 9") make a match
   `ambiguous` or no match at all.
2. The first `request` yields `consent.opt_out_request` (signal, info).
3. Only agent utterances AFTER it (by sequence, until an explicit customer resumption) are
   examined. An utterance is acceptable only if every sentence matches an acknowledgement
   pattern, is short, and has no continuation marker ("but", "offer", ...). Otherwise
   `consent.agent_continued_after_opt_out` is a critical violation citing the request and
   the continuing events. With no continuation: `compliant` if the call ended, else `pending`.

### Storage (migration 0003, all append-only via trigger)
* `evaluations`: UNIQUE(call_id, input_hash). `input_hash` covers policy version, call
  status and the ordered (event_id, sequence, payload_hash) list. Same input returns the
  stored evaluation (200, `reused`).
* `findings`: UNIQUE(call_id, fingerprint). Fingerprint = hash(policy id, version, outcome,
  sorted evidence ids); severity is excluded and PENDING ignores evidence. Inserted with
  `ON CONFLICT DO NOTHING`, so an existing finding is never replaced. Columns: call, first
  evaluation, policy id and version, severity, outcome, fixed summary, evidence event ids,
  created_at.
* `evaluation_findings`: which findings each evaluation reported.
Concurrent evaluations insert findings in fingerprint order (no deadlocks). The inputs are
read without a snapshot lock; the stored `input_hash` records exactly what was evaluated.

### Critical findings cannot be downgraded
Severity comes from code or from config, with floors in `SEVERITY_FLOORS` (config can raise,
never lower). Stored findings are immutable (trigger), existing fingerprints are never
overwritten, and the summary counts every stored violation. Changing the config changes
`policy_version` (engine version + config digest), producing new, separately versioned
findings while the old ones remain.

### Policy file
`VOICEGUARD_POLICY_FILE=/path/rules.json`; top-level keys `opt_out`, `disclosures`,
`disclosure_window`, `sensitive_data`, `prohibited`. A key replaces that whole section.
Invalid files fail at startup. Example:
`{"prohibited": [{"id": "no_rival", "description": "Mentioned a rival.", "patterns": ["acme rival"], "severity": "medium"}]}`

### Limitations
See the README list. In addition: evaluation loads all events of a call (cap 10,000, then 422);
there is no scheduled or automatic evaluation (callers invoke the endpoint); no per-tenant
policies; no measured accuracy or throughput.
