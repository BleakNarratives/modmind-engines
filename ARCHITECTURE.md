# ModMind Architecture

## 1. Scope

This repository holds the ModMind runtime package plus the staged source
artifacts that came from the Moto4_A9 pillar.

The `modmind/` package is the single runtime copy of the Python governance,
adapter, registry, event spine, leaderboard, policy, belief, gate,
headless, telemetry, catalog, key pool, and revolver layers. It replaces
the three staged Python files:

* `staging/ModMind-Adapter/modmind_adapter.py` (version 1)
* `staging/ModMind-Adapter/modmind_adapter_v_2.py` (version 2)
* `staging/modmind_governance.py`

The staged files stay in place as a frozen record. Nothing under `staging/`
is imported at runtime. `modmind_staging_20261209.zip` is a sealed archive
and is never changed or deleted. For the current handoff and open work, see
`STATUS.md`.

## 2. Repository layout

| Path | Role | Write policy |
| --- | --- | --- |
| `modmind/` | Runtime package, standard library only | Source is edited by hand |
| `tests/` | `unittest` suite for the package | Source is edited by hand |
| `ARCHITECTURE.md` | This document | Source is edited by hand |
| `STATUS.md` | Current state and open work | Source is edited by hand |
| `staging/` | Reference copies of the original artifacts | Frozen, read only |
| `modmind_staging_20261209.zip` | Sealed archive of `staging/` | Frozen, byte for byte |

## 3. Dependency rule

Target runtime: Python 3.14. The package uses the Python standard library
only. There are no third-party imports, no vendored modules, and no network
calls at import time. The code uses long-stable standard library APIs, so
the test suite also runs on older interpreters that are available on a
build machine (for example Python 3.12).

Import direction is downward. A lower layer never imports a higher layer.

```
modmind/__init__.py
  |
  +-- governance ------> adapter ------> loom ------> atomic
  |        |
  |        +----------> ledger --------> atomic
  |
  +-- registry ------------------------> atomic
  |
  +-- spine ---------------------------> atomic
  |
  +-- leaderboard ---------------------> atomic
  |
  +-- policy --------> catalog
  |        |
  |        +----------> leaderboard
  |        +----------> spine
  |
  +-- belief --------> spine --------> atomic
  |
  +-- gate ---------------------------> atomic (crisis lock)
  |
  +-- headless ------> gate
  |        +----------> spine
  |
  +-- revolver ------> catalog --------> atomic
  |        |
  |        +----------> keypool
  |        +----------> telemetry
  |
  +-- adapter, ledger, loom, registry, spine, leaderboard, policy, belief,
      gate, headless, telemetry, catalog, keypool, revolver, atomic,
      governance (re-exports)
```

`governance` owns the orchestration. `adapter` owns persistence. `ledger`
owns the audit trail. `loom` owns the hash chain. `atomic` owns file
replacement. No module imports the shell or the dashboard.

## 4. Module map

| Module | Owns | Main API | Side effects |
| --- | --- | --- | --- |
| `modmind.atomic` | Safe file replacement | `atomic_write_text`, `atomic_write_json`, `atomic_write_bytes`, `read_json` | Creates parent directories, writes a file |
| `modmind.loom` | Fiber chain and hash | `DataFiber`, `Loom`, `Loom.load`, `Loom.save` | None until `save` |
| `modmind.adapter` | Event persistence | `ModMindAdapter.log_anomaly`, `recent_anomalies`, `export_jsonl` | Opens SQLite per call, appends a fiber |
| `modmind.ledger` | Governance history | `GovernanceLedger.entries`, `append` | Reads and replaces one JSON file |
| `modmind.governance` | Propose, audit, apply | `ModMindGovernance.propose_evolution`, `validate_evolution`, `apply_evolution`, `run` | Starts external commands, writes the ledger and the adapter log |
| `modmind.registry` | Workflow and transformation index | `ModMindRegistry.register`, `get`, `list`, `search`, `count`, `delete`, `export_json`, `import_json` | Opens SQLite per call, writes an export file |
| `modmind.spine` | Event log and token budget | `Spine`, `SpineEvent`, `TokenBudget`, `TokenUsage`, `estimate_tokens` | Appends to one JSONL file, compacts atomically |
| `modmind.leaderboard` | Curated model scores | `Leaderboard`, `LeaderboardEntry`, `refresh` | Atomic JSON snapshot, no network |
| `modmind.policy` | Role-based model selection | `ModelPolicy`, `RoleProfile`, `Selection` | Reads catalog and leaderboard, records to spine |
| `modmind.belief` | Claims, evidence, four-state verdicts | `BeliefBook`, `Claim`, `Evidence` | Optional spine events, atomic JSON snapshot |
| `modmind.gate` | Read-only path policy and crisis lock | `WriteGate`, `CrisisLock` | Resolves paths, writes only `CRISIS.lock` |
| `modmind.headless` | In-process session | `HeadlessSession`, `embed` | Appends session events to the spine |
| `modmind.telemetry` | Model call telemetry | `Attempt`, `ModelSummary`, `Telemetry` | Atomic JSON snapshot, no prompts or keys |
| `modmind.catalog` | Model and provider map | `ModelSpec`, `ProviderCatalog` | Reads and writes one JSON file |
| `modmind.keypool` | Key rotation and rate limits | `Key`, `KeyPool` | None, secrets stay in memory |
| `modmind.revolver` | Model selection and fan-out | `Revolver.ask`, `fan_out`, `ask_and_judge` | Calls the transport |

The adapter keeps the old public shape. `modmind.adapter.modmind` is a
module level `ModMindAdapter`. `DataLoom` is an alias of `Loom`. A
`DataFiber` takes `(data, source)`, as before.

## 5. Atomic write policy

Every text, byte, and JSON state write follows the same steps:

1. Create the parent directory when it is missing.
2. Create a temporary file in the same directory as the target. The name
   starts with the target name and ends with `.tmp`.
3. Write the data, flush the stream, and call `os.fsync` on the file.
4. Set the file mode. An explicit mode wins. Otherwise an existing target
   keeps its mode, and a new target gets `0o644`.
5. Call `os.replace(temp, target)`.
6. Sync the directory entry where the platform supports it.

If any step fails, the temporary file is removed and the target keeps its
old content. A reader never sees a half written file.

State files that use this policy:

* the governance ledger (`data/logs/governance_ledger.json`)
* loom snapshots (`Loom.save`)
* JSON Lines exports (`ModMindAdapter.export_jsonl`)
* registry exports (`ModMindRegistry.export_json`)
* catalog files (`ProviderCatalog.save`)
* spine events (`Spine.append` appends one line; `Spine.compact` uses the atomic policy)
* leaderboard snapshots (`Leaderboard.save` uses the atomic policy)
* crisis lock (`CrisisLock.engage` writes `CRISIS.lock` with the atomic policy)
* telemetry reports (`Telemetry.save` uses the atomic policy)
* belief snapshots (`BeliefBook.save` uses the atomic policy; verdicts are not saved)

SQLite is the one exception. The adapter relies on SQLite transactions for
the `anomaly_log` table. The database file is not replaced with
`os.replace`, because SQLite owns its journal and locking. Each adapter
call opens one connection, commits on success, and closes the connection.

## 6. Shell and dashboard boundary

### 6.1 Parties

| Party | Technology | Runs in | Owns |
| --- | --- | --- | --- |
| `modmind-shell` | Next.js static export, TypeScript, React | Browser | Display, relay subscriptions, crisis mode UI, the crypto injection point |
| `modmind_dashboard` | PaaS manifest (`MANIFEST.json`) | Hosting control plane | Deployment type and environment key placement |
| `modmind` | Python 3.14 standard library | Server or operator host | Event storage, hashing, governance, audit trail |

### 6.2 Rules

1. No code import crosses the boundary. Python does not import TypeScript
   and the shell does not import Python.
2. Only JSON data crosses the boundary. The shared shapes are the event
   record (section 6.4) and the event type strings.
3. The shell is a read only log consumer. It never opens the SQLite
   database and never writes governance state.
4. The Python package never holds Nostr private keys and never signs
   events. Signing stays in the shell's `AgentAuthority` crypto module.
5. The shell never decides an audit result. Proposal, audit, apply, and
   rejection happen only in the Python governance layer.
6. The dashboard holds deployment configuration only. It holds no runtime
   logic for the log stream.

### 6.3 Data flow

```
agents and operator tools
        |
        v
ModMindAdapter.log_anomaly()          (Python)
        |
        +--> SQLite anomaly_log
        |
        +--> Loom fiber chain
        |
        v
ModMindAdapter.export_jsonl()         (Python, atomic write)
        |
        v
publisher (operator or agent)          signs and publishes Nostr events
        |
        v
Nostr relays
        |
        v
modmind-shell                          reads events in the browser
  useNostrSubscription -> NostrLogViewer
  useRelayHealth       -> RelayHealthSidebar
  useCrisisMode        -> CommandCenterLayout
```

The governance pipeline runs beside this flow, not inside the browser. Its
only output to the shell is the same event shape, written through the
adapter and exported as JSON Lines.

The registry is a separate lookup store. It does not feed the log stream.
The shell can read a registry export, but it never opens the registry
database.

The revolver is the outbound model path. It reads the catalog and the key
pool, calls a transport, and returns answers. It does not write the event
log.

### 6.4 Event record contract

The adapter stores and exports these fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | integer | SQLite row id, increasing |
| `timestamp` | string | ISO 8601 time in UTC, for example `2026-12-09T00:00:00+00:00` |
| `event_type` | string | `EVOLUTION_APPLIED`, `EVOLUTION_REJECTED`, or an agent event name |
| `description` | string | Human readable summary |
| `metadata` | string | Free text, or a JSON object encoded as text |

Example JSON Lines record:

```json
{"description": "Applying change to zeroclaw_core", "event_type": "EVOLUTION_APPLIED", "id": 1, "metadata": "{\"digest\": \"...\", \"engine\": \"molt_v3\", \"target\": \"zeroclaw_core\"}", "timestamp": "2026-12-09T00:00:00+00:00"}
```

The export holds no `loom_hash` column. The hash is in the governance
ledger record and in the `log_anomaly` return value. A publisher that needs
the hash reads it from the ledger, or adds it to the event text.

The shell reads Nostr log kinds `20000`, `20001`, and `20002`. Crisis mode
also reads `20003`. These numbers are the shell contract and are not
produced by this package. The package produces event records only.

### 6.5 Failure behavior at the boundary

| Situation | Python behavior | Shell behavior |
| --- | --- | --- |
| Database write fails | `log_anomaly` returns `{"status": "error", "message": ...}` and does not append a fiber | No new event arrives. The shell shows the stream as disconnected when relays fail |
| Export write fails | The old export file remains, and `OSError` propagates | The shell keeps the last published data |
| Audit command fails | `AuditResult.approved` is `False` with a reason | No applied event is published |
| Ledger is corrupt | `LedgerError` is raised and the file is not overwritten | No new governance event is published |
| Relay is down | Not visible to Python | `useRelayHealth` marks the relay disconnected |

## 7. Governance pipeline

`ModMindGovernance.run(target)` performs these steps:

1. `propose_evolution(target)` runs
   `[python_executable, molt_path, "--target", target]`. The default Molt
   path is `./molt_v3_engine/molt_v3.py`. A non-zero exit raises
   `GovernanceError` with stderr in the message.
2. `validate_evolution(proposal)` runs
   `[gemini_cmd, "run", "--prompt", <audit prompt>]`. The default command is
   `gemini`. The audit passes when the output contains `PASS`, in any case.
   A non-zero exit is a rejection, not an exception, so the rejection is
   recorded.
3. On a pass, `apply_evolution` writes one `EVOLUTION_APPLIED` event to the
   adapter and one record to the ledger. The record holds the event, target,
   engine, content digest, timestamp, and the first 16 characters of the
   loom hash.
4. On a rejection, `run` writes one `EVOLUTION_REJECTED` ledger record with
   the audit reason. No anomaly event is written.

Both the proposal command and the audit command go through one injectable
`runner` callable. Tests pass a scripted runner. This keeps the suite
offline and deterministic. A missing executable raises `GovernanceError`.

When a `Spine` is set, each proposal, applied change, and rejection is also
written to the spine. That gives the MOLT loop an external record.

The audit prompt keeps the staged wording:

```
Analyze the following code change for stability and compatibility with a multi-agent swarm ecosystem:

<proposal>
```

## 8. Registry

`modmind.registry` is the local index for reusable workflows,
transformations, prompts, katas, and pipelines. It is a SQLite store. It
does not run a workflow. It stores the text and the tags so the operator
and the shell can find them fast.

### 8.1 Schema

Two tables:

| Table | Columns | Purpose |
| --- | --- | --- |
| `registry_entries` | `id`, `kind`, `name`, `description`, `body`, `checksum`, `version`, `created_at`, `updated_at` | One row per entry |
| `registry_tags` | `entry_id`, `tag` | Exact tag lookup, removed with the entry |

`UNIQUE (kind, name)` keeps one name per kind. Names compare without case.
`kind` is one of `workflow`, `transformation`, `prompt`, `kata`, `pipeline`.
Tags are lower case, sorted, and cannot contain commas.

### 8.2 API

| Method | Purpose |
| --- | --- |
| `register(name, kind, body, description="", tags=(), replace=False)` | Insert one entry, or update it when `replace=True` |
| `get(name, kind=None)` | Read one entry. A name shared by two kinds needs a kind |
| `list(kind=None, tag=None, limit=100, offset=0)` | Read entries in name order |
| `search(query, kind=None, tag=None, limit=50)` | Case-insensitive substring search on name, description, and body |
| `count(kind=None, tag=None)` | Count entries |
| `delete(name, kind)` | Remove one entry and its tags |
| `export_json(path)` | Write all entries to one JSON file with an atomic replace |
| `import_json(path, replace=False)` | Read a JSON export in one SQLite transaction |

`register` computes a SHA-256 checksum of the body. `replace=True` keeps the
first `created_at`, increments `version`, and sets a new `updated_at`.

### 8.3 Writes and recovery

SQLite transactions cover each write. A failed insert or update rolls back.
`export_json` uses the atomic write policy in section 5. `import_json` reads
the whole file, validates every entry, then writes all entries in one
transaction. A duplicate or a bad entry leaves the database unchanged.

`import_json` keeps `created_at`, `updated_at`, and `version` from the file
for new entries. When it replaces an existing entry, it keeps the existing
`created_at`, sets `updated_at` to the current time, and uses the higher
version number.

### 8.4 Limits

The registry opens one connection per call. Use a file path. The `:memory:`
path does not persist between calls. Search is a substring scan, not a
full-text index, so it stays within the standard library and works on
SQLite builds without FTS5.

## 9. Model catalog, key pool, and revolver

The API map has three parts:

| Module | Role |
| --- | --- |
| `modmind.catalog` | Model list: provider, model, tier, limits, key variable |
| `modmind.keypool` | In-memory keys, rotation, rate-limit windows, cooldowns |
| `modmind.revolver` | Model and key selection, fan-out, judge |

### 9.1 Catalog

`ModelSpec` holds `provider`, `model`, `tier` (`free` or `paid`), `endpoint`,
`key_env`, `requests_per_minute`, `requests_per_day`, `context_window`,
`capabilities`, `notes`, and `enabled`. `ProviderCatalog` keeps the map in
memory and saves it as JSON with the atomic write policy. A scout is any
callable that returns `ModelSpec` objects. `ProviderCatalog.refresh(scout)`
merges the result. This is the seam for a GitHub, Hugging Face, or provider
feed. The package does not crawl the web.

### 9.2 Key pool

`KeyPool` keeps keys in memory. A key has an id, a provider, a secret, and
optional per-minute and per-day limits. `add_from_env` reads a secret from an
environment variable or from the Vault concierge valet layer. The secret is
hidden from `repr` and from `snapshot()`. The pool never writes a secret to
disk.

`acquire` returns the least recently used key that is enabled, not cooling,
and under its limits. `record_rate_limit` cools a key after a 429.
`record_failure` cools a key after another error. `record_success` clears the
failure count. Minute and day windows reset on the clock.

### 9.3 Revolver

`Revolver` picks a model and a key, calls a transport, and retries other
models and keys on failure. The transport is a callable
`(prompt, ModelSpec, secret) -> str`. The package does not include provider
clients. A provider client is a transport adapter.

`fan_out(prompt, count=3)` asks different models the same question.
`ask_and_judge` fans out and then calls a judge. The default judge is
`majority_vote`. `combine` joins unique answers. A custom judge can call
another model or apply a rule.

The revolver takes an optional `TokenBudget`. It checks the prompt before
the call and records `Answer.tokens` after the call. The policy chooses a
model; the revolver calls it. The revolver also takes an optional
`Telemetry` and records each attempt; see section 14.

### 9.4 Failure behavior

| Situation | Behavior |
| --- | --- |
| 429 from a provider | The key cools for `retry_after` seconds and the revolver tries the next model |
| Other transport error | The key cools for 5 seconds and the revolver tries the next model |
| No key for a provider | The model is skipped |
| All attempts fail | `AllAttemptsFailed` is raised |
| No model matches | `NoCandidateError` is raised |

The revolver does not store secrets in `Answer`. It stores the key id only.

## 10. Event spine and token budget

`modmind.spine` is the append-only truth layer. Each event is one JSON line.
The spine records prompts, answers, decisions, writes, and token use. It is
the shared record that the shell and the governance loop read.

### 10.1 Event shape

| Field | Type | Meaning |
| --- | --- | --- |
| `event_id` | string | Unique id from the id factory |
| `timestamp` | string | ISO 8601 time with a timezone |
| `kind` | string | Event name, for example `prompt` or `applied` |
| `actor` | string | Who caused the event |
| `subject` | string | Target module, model, or file |
| `payload` | object | JSON-safe detail |
| `tokens` | object or null | Prompt, completion, total, limit |
| `parent_id` | string | Optional earlier event id |
| `schema_version` | integer | Frozen at 1 |

### 10.2 Append, replay, compact

`append` writes one line with `O_APPEND` and `fsync`. Concurrent appends do
not interleave a line. A crash can leave a partial last line. `replay`
ignores that partial line. `compact` removes it and rewrites the file with
the atomic write policy. A corrupt line in the middle raises `SpineError`.
`verify` checks that event ids are unique.

### 10.3 Token budget

`estimate_tokens` is a length-based estimate. It is not a model tokenizer.
`TokenUsage` records prompt, completion, total, and limit. `TokenBudget`
holds a ceiling and a used count. `can_spend` is checked before a call.
`spend` adds the actual estimate after the call. A completion can push the
budget over the limit, because the completion length is unknown before the
call. The next call is then blocked.

### 10.4 Revolver integration

`Revolver` takes an optional `TokenBudget` and an optional estimator. It
checks the prompt against the budget before a call. It records usage in
`Answer.tokens`. `fan_out` stops when the budget is exhausted and returns
the answers it has. If no answer fits, it raises `TokenBudgetExceeded`.
The revolver also skips a model when the estimated prompt is larger than
that model's known `context_window`. This is an estimate, not a tokenizer.

### 10.5 Governance events

`ModMindGovernance` takes an optional `Spine`. It records `proposal`,
`applied`, and `rejected` events. The proposal event holds the engine and
digest. The applied event holds the digest and loom hash. The rejected
event holds the reason. This is the observable loop for the MOLT engine.
The package does not import Project Gruesome. The `molt_path` command is the
bridge.

## 11. Leaderboard and role policy

`modmind.leaderboard` stores a local snapshot of model scores. Each entry
has a model key, metric, score, source, and measurement time. The snapshot
has a fetch time. The package does not call the network. A scout callable
supplies fresh entries, so a curated feed or a local file can drive it.

`modmind.policy` maps a role to a weighted metric profile. A candidate must
have a score for every metric in the profile. A selection records the raw
scores, sources, weights, and alternatives. It is deterministic: score
first, then model id. The default roles are `cro` (chief risk officer),
`devils_advocate`, `builder`, and `auditor`.

The caller composes the layers:

```python
selection = policy.select("cro", revolver.candidates())
answer = revolver.ask(prompt, model=selection.chosen.model)
```

`ModelPolicy` can append a `selection` event to the spine. This makes the
choice and its evidence observable. The policy does not rank models from
its own opinion. It ranks the evidence in the leaderboard snapshot.

A leaderboard is only as good as its feed. Use a dated source, check the
fetch age, and keep the raw entry. Do not treat a single benchmark as a
complete model ranking.

## 12. Threat model and boundaries

### 12.1 Assets

* Provider keys.
* Prompts and answers.
* The spine and ledger.
* Source code, catalog, and leaderboard snapshots.
* Any future personal signals.
* Aggregated model call telemetry.
* Claims and evidence.

### 12.2 Trust boundaries

* User input to the shell.
* The package to a provider transport.
* Governance to the MOLT command.
* The policy to a leaderboard scout.
* Any future Repugnant integration to ModMind.
* A headless session to a scout.
* The gate to the filesystem.

### 12.3 Threats and current controls

| Threat | Current control | Gap |
| --- | --- | --- |
| Prompt injection through input or retrieved text | The package does not execute model output. A human applies changes. | No content classifier. |
| Secret leakage | Keys stay in memory. Key snapshots hide secrets. | Spine payloads are caller controlled. |
| Poisoned or stale leaderboard | Source and measurement time on each entry. Fetch age is checked by the caller. | No signed feeds. |
| Self-modification runaway | Audit gate, ledger, and human apply step. | No multi-party approval. |
| Sycophancy or false consensus | Fan-out and judge. The policy can exclude the primary model. | No calibration score. |
| Runaway cost | Token budget and context window checks. | No provider-side hard cap. |
| Identity spoofing | None. | No authentication layer yet. |
| Behavioral surveillance | None. Repugnant is not connected. | No consent or retention contract. |
| Telemetry re-identification | No prompt, answer, key, or user id. | Timing data can still link sessions. |
| Poisoned evidence | Source, time, and weight on each item. Verdicts stay live. | No signature or trust score. |

### 12.4 Psychology boundary

ModMind can run an adversarial review role. It must not infer a person's
mental state, diagnose, or manipulate. Any personal signal needs consent,
a stated purpose, data minimization, a retention limit, and a delete path.
The package has no psychological profiler. Repugnant stays a separate
system until that contract exists.

The useful pattern is a review, not a verdict. The CRO and devil's advocate
roles test a proposal from different directions. They do not label a person.

## 13. Field kit: write gate and headless session

`modmind.gate` is the path policy. A `WriteGate` has read roots and write
roots. An empty write root set denies all writes. An empty read root set
allows reads anywhere. Paths are resolved, so `..` does not escape a root.
`CRISIS.lock` makes writes read-only while reads and exports still work.
`CrisisLock.engage()` creates the flag. `release()` removes it.

`modmind.headless` is the in-process session. `HeadlessSession` attaches
to the spine, writes `session_start`, and writes `session_end` on exit. It
starts no TUI, no HTTP server, and no prompt. The default gate allows writes
only under the spine directory. Pass a `WriteGate` to inherit stricter
roots. In crisis mode the session is read-only and writes no session event.

```python
from modmind import embed

with embed({"actor": "chrono-scout"}) as session:
    session.append("scout_note", "target", {"finding": "..."})
```

`embed(scout_ctx)` accepts a mapping or keyword arguments. It returns a
`HeadlessSession`. A scout can use it in-process on a phone, a laptop, or
Windows. The package needs only the standard library.

`ProviderCatalog.validate()` reports `BOUND`, `UNBOUND`, or
`NOT_REQUIRED` for each model. It reads environment names only. It never
reads or prints a secret value. `unbound()` returns the model ids that need
a key.

### 13.4 Deferred expansion

The rest of the field backlog stays open:

* AST repo introspection.
* Vertical AI boardroom bridge.
* Spine crumb export for MOLT.
* Hash-chained replay.
* Loopback dashboard feed.

These need separate tests. The bridge and the feed also need a security
review before they ship.

## 14. Model telemetry and data rights

`modmind.telemetry` records model call outcomes. A record holds the time,
provider, model, outcome, latency, retry hint, and error type. It holds no
prompt, answer, key, or user id.

The revolver takes an optional `Telemetry`. It records success, failure,
rate limit, and no-key attempts. A report gives per-model success rate,
average and p95 latency, peak UTC hour, and last seen time. `hourly()` and
`peak_hours()` show when our traffic is heaviest.

This is our traffic, not provider-wide load. It can show when our calls
fail or slow down. It cannot show a global outage or another user's load.
Do not present it as a full provider status feed.

The data can support a scheduled report. Before you sell or publish it,
check the provider terms and local law. The package does not give legal or
financial advice. It has no price data and no billing logic. A real cost
model needs current prices and an owner.

### 14.1 Live data rule

The package stores no model answer, no canned report, and no demo output.
Reports are computed from current records. Default roles and default paths
are starting points, not evidence. A selection must name the leaderboard
evidence behind it. A belief verdict is computed from current evidence and
is never saved. Schemas, invariants, and safety rules stay fixed so a run
can be audited and repeated.

## 15. Belief and four-state evidence

`modmind.belief` keeps claims and evidence. A claim is a principle.
Evidence is an attribute. The verdict is computed from current evidence,
not stored as truth.

A verdict has four states: `yes`, `no`, `both`, and `unknown`. `both` means
supporting and opposing evidence exist. `unknown` means there is no evidence
or all weights are zero. `Claim.confidence` is the distance between the two
sides, from 0 to 1. This is software logic, not quantum physics.

`BeliefBook` stores claims in memory and can append `belief_claim` and
`belief_evidence` events to the spine. `save` writes claims and evidence
only. `load` rejects a saved `verdict` or `confidence` field and computes
the verdict again. `report` adds live verdicts for a reader.

The code does not turn a claim into a fact. A source can lie. A weight can
be wrong. The book shows the evidence and the disagreement. A human still
decides.

## 16. Consolidation notes

* Version 1 of the adapter opened a raw connection and caught `Exception`.
  Version 2 used a transaction context and caught `sqlite3.Error`. The
  package keeps the version 2 error handling and adds an explicit
  connection close with `contextlib.closing`.
* Version 1 assumed that the `anomaly_log` table already existed. The
  package creates the table with `CREATE TABLE IF NOT EXISTS` on each call.
* The staged adapter imported `loom_core.DataLoom` and
  `syntax_ai.fiber.fiber_core.DataFiber`, which are not part of this
  repository. The package replaces them with `modmind.loom`. The local hash
  chain is deterministic and verifiable, but its digest values are not
  compatible with the external DataLoom.
* The staged governance file called
  `modmind.log_anomaly("data/logs/anomaly.log", "EVOLUTION_APPLIED", ...)`.
  The first argument is a file path, but `log_anomaly` expects an event
  type. The package fixes this call to use `EVOLUTION_APPLIED` as the event
  type and the target in the description.
* `recent_anomalies` and `export_jsonl` are added for read access. The
  staged README suggested read and clear helpers. Clear is not added,
  because the event log is append only.
* No command line entry point is added. The package is an importable layer.

## 17. Tests

Run the whole suite from the repository root:

```bash
python3 -m unittest discover -s tests -t . -v
```

Test files and their focus:

| File | Focus |
| --- | --- |
| `tests/test_atomic.py` | Temporary file use, replace, failure cleanup, modes, JSON |
| `tests/test_loom.py` | Digests, chain order, snapshots, tamper detection |
| `tests/test_adapter.py` | Schema creation, timestamps, metadata, errors, reads, export |
| `tests/test_ledger.py` | Append order, corrupt file safety, write failures |
| `tests/test_governance.py` | Commands, pass rule, rejection, apply, ledger, failures |
| `tests/test_registry.py` | Entry validation, CRUD, lookup, search, export, import, rollback |
| `tests/test_catalog.py` | Model validation, catalog CRUD, merge, save, load |
| `tests/test_keypool.py` | Key validation, rotation, limits, cooldowns, secret hiding |
| `tests/test_revolver.py` | Selection, retries, fan-out, judge, validation |
| `tests/test_spine.py` | Event validation, append, replay, compact, token budget |
| `tests/test_leaderboard.py` | Entry validation, refresh, stale data, atomic save, load |
| `tests/test_policy.py` | Role weights, evidence, exclusions, selection, spine |
| `tests/test_gate.py` | Write roots, read roots, traversal, crisis, dry run |
| `tests/test_headless.py` | Session start and end, read-only mode, errors, embed |
| `tests/test_telemetry.py` | Attempts, summaries, peak hours, reports, save and load |
| `tests/test_belief.py` | Claims, evidence, four-state verdicts, spine, save and load |
| `tests/test_package.py` | Public API, standard library only, zero em dashes, preserved staging |

`tests/test_package.py` scans the package, the tests, and this document for
the em dash character (U+2014). The count must stay at zero.

## 18. Invariants

1. `modmind/` imports the standard library only.
2. Every non-SQLite state write uses a `.tmp` file and `os.replace`.
3. A failed write leaves the previous file in place.
4. A failed audit never writes an applied event.
5. A corrupt ledger is never overwritten.
6. The shell reads JSON only, and never writes Python state.
7. The staging tree and the sealed archive are never changed or deleted.
8. No em dash appears in the package, the tests, or this document.
9. Registry names are unique per kind and compare without case.
10. Registry writes use SQLite transactions, and registry exports use the
    atomic write policy.
11. Secrets stay in memory and never appear in a snapshot or a file.
12. A 429 cools the key and the revolver moves to another model or key.
13. Spine appends are single JSON lines, and replay tolerates a partial
    last line.
14. A token budget is checked before a model call, and usage is recorded
    after it.
15. The revolver skips a model when the estimated prompt exceeds its
    known context window.
16. A leaderboard entry carries its source and measurement time.
17. A model selection names the metric evidence and weights behind it.
18. The package does not infer or store a person's mental state.
19. A write gate denies writes outside its write roots and in crisis mode.
20. A headless session starts no UI, server, or prompt, and records its
    start and end on the spine.
21. Telemetry records no prompt, answer, key, or user id.
22. A telemetry report describes our calls only, not provider-wide load.
23. The package stores no model answer, no canned report, and no demo
    output.
24. Defaults are starting points, not evidence. A selection names its
    current evidence.
25. A belief verdict is computed from current evidence and is never saved.
26. Supporting and opposing evidence both count. The book does not hide a
    conflict.
