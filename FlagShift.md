# FlagShift
## Formally verified feature flag transitions

**Project concept · Technical product specification · Hackathon implementation guide**

> Don't just validate your destination. Verify the path.

FlagShift is an open-source developer tool proposed for the Flagsmith Toggle Wars hackathon. It models feature flag configurations as states, validates safety policies, finds safe transition sequences, and executes approved changes through a self-hosted Flagsmith instance. It uses deterministic algorithms rather than LLMs.

## 1. Start with the basics

A feature flag is a runtime configuration switch that controls which already-deployed code executes. For example:

```python
def checkout():
    if flags.is_enabled("new_checkout"):
        return new_checkout()
    return old_checkout()
```

Instead of redeploying the application to switch checkout implementations, an engineer changes the flag. Flagsmith provides a central platform for storing, evaluating and managing these flags. Applications use its SDK or client API, while administrative tools use its Management API.

Feature flags support gradual rollouts, kill switches, experiments, internal testing and infrastructure migrations. But when multiple flags interact, changing them independently can introduce unsafe intermediate configurations.

## 2. The problem: safe endpoints, unsafe transitions

Imagine an e-commerce backend migrating from an old database to a new database. Four flags govern its read and write paths:

| Flag | Meaning | Current | Target |
|---|---|---|---|
| `read_old_db` | Read from legacy database | ON | OFF |
| `write_old_db` | Write to legacy database | ON | OFF |
| `read_new_db` | Read from replacement database | OFF | ON |
| `write_new_db` | Write to replacement database | OFF | ON |

Both endpoint configurations are valid under our illustrative availability policies. However, disabling old reads before enabling new reads temporarily leaves the application without a read path. Disabling old writes too early similarly interrupts writes.

```mermaid
flowchart LR
    A[Current: old DB active] --> B[Disable old reads first]
    B --> C[No active read path]
    C --> D[Enable new DB]
    D --> E[Target: new DB active]
    classDef bad fill:#fee2e2,stroke:#dc2626,color:#111
    class C bad
```

The destination is correct, but the journey is wrong. FlagShift is designed to prevent this class of configuration failure before execution.

## 3. Proposed solution

FlagShift sits above Flagsmith, not in place of it. An engineer supplies a target configuration and safety policies; FlagShift retrieves the actual current state, calculates a safe path, presents it for approval, and applies changes sequentially.

```mermaid
flowchart TD
    D[Developer] --> P[FlagShift: plan and verify]
    P --> F[Self-hosted Flagsmith: manage flags]
    F --> A[Application: evaluate flags]
```

| Flagsmith | FlagShift |
|---|---|
| Stores and evaluates flags | Plans transitions between configurations |
| Changes feature values | Determines a safe change order |
| Manages environments and targeting | Validates declared safety policies |
| Provides SDKs and APIs | Orchestrates approved changes and records results |

FlagShift is like Google Maps for feature flag configurations: supply a starting point, a destination and forbidden routes, and the planner finds a permitted path.

## 4. Safety invariants and policy as code

An invariant is a condition that must remain true throughout an operation. The engineer defines application-specific invariants; FlagShift cannot infer all business requirements automatically.

For the database example:

1. At least one database must accept reads.
2. At least one database must accept writes.
3. New database reads require new database writes.
4. Old database reads require old database writes.

A proposed `flagshift.yaml` format:

```yaml
version: '1.0'
environment: production
flags:
  - read_old_db
  - write_old_db
  - read_new_db
  - write_new_db
invariants:
  - name: read_availability
    expression: 'read_old_db or read_new_db'
  - name: write_availability
    expression: 'write_old_db or write_new_db'
  - name: new_database_dependency
    expression: 'read_new_db implies write_new_db'
  - name: old_database_dependency
    expression: 'read_old_db implies write_old_db'
target:
  read_old_db: false
  write_old_db: false
  read_new_db: true
  write_new_db: true
transition_guards:
  - flag: read_new_db
    when: enabling
    check: database_sync_complete
execution:
  dry_run: true
  verify_after_each_step: true
  stop_on_drift: true
  approval_required: true
```

The policy parser must use a restricted grammar supporting Boolean identifiers, `and`, `or`, `not`, `implies` and parentheses. Reject unknown flags and malformed expressions. Never use Python `eval` to execute policy strings. Guards reference registered checks, not arbitrary executable code.

## 5. State-space representation

Each Boolean feature flag becomes a bit. With the ordering `[read_old_db, write_old_db, read_new_db, write_new_db]`, the current state is `1100` and the target is `0011`.

For n Boolean flags, there are 2^n possible configurations.

| Flags | Possible states |
|---:|---:|
| 4 | 16 |
| 5 | 32 |
| 10 | 1,024 |
| 20 | 1,048,576 |
| 30 | 1,073,741,824 |

Every configuration is a graph node. Two nodes are adjacent if exactly one flag differs. Invalid nodes are excluded from the search. The graph is generated lazily rather than materialized in full.

## 6. Formal validation using Z3

Z3 is an open-source SMT solver developed by Microsoft Research. It determines whether logical constraints can be satisfied.

```python
from z3 import Bool, Or, Solver

read_old = Bool("read_old")
read_new = Bool("read_new")
solver = Solver()
solver.add(Or(read_old, read_new))
solver.add(read_old == False, read_new == False)
print(solver.check())  # unsat
```

The candidate is invalid because it disables both read paths. FlagShift compiles policies into Boolean constraints and checks candidate states. Named constraints or per-rule evaluations provide actionable explanations for rejected states. Z3 validates declared invariants; it does not prove that arbitrary application code is correct.

## 7. Transition planner: Breadth-First Search

BFS finds a shortest path when each single-flag change has equal cost. It starts from the current state, generates neighbours, rejects invalid states, and continues until it reaches the target. It may temporarily change flags that have the same value in both endpoints if doing so is necessary.

```mermaid
flowchart TD
    A[1100: current] --> B[1101]
    B --> C[1111]
    C --> D[0111]
    D --> E[0011: target]
    A -.-> F[1000: invalid]
    B -.-> G[1001: invalid]
    D -.-> H[0101: invalid]
    classDef safe fill:#dcfce7,stroke:#16a34a,color:#111
    classDef bad fill:#fee2e2,stroke:#dc2626,color:#111
    class A,B,C,D,E safe
    class F,G,H bad
```

Illustrative Python implementation of the search core (the `is_safe` callback is supplied by the policy engine):

```python
from collections import deque


def plan(start, target, is_safe, max_states=10000):
    if not is_safe(start) or not is_safe(target):
        return "INVALID_ENDPOINT", None
    queue = deque([start])
    parent = {start: None}
    while queue:
        state = queue.popleft()
        if state == target:
            path = []
            while state is not None:
                path.append(state)
                state = parent[state]
            return "FOUND", path[::-1]
        for i in range(len(state)):
            nxt = state[:i] + (not state[i],) + state[i + 1 :]
            if nxt in parent or not is_safe(nxt):
                continue
            if len(parent) >= max_states:
                return "SEARCH_LIMIT", None
            parent[nxt] = state
            queue.append(nxt)
    return "NO_PATH", None
```

Inputs are tuples of Booleans with consistent ordering. The production implementation must also handle solver errors, deadlines and transition-specific constraints. A search limit is inconclusive, not proof of impossibility. Runtime readiness guards are checked during execution; if they are not modelled during planning, the returned path is conditional on them passing.

Future algorithms include A* for efficient search, Dijkstra for weighted risk, and bounded SMT planning for symbolic exploration. BFS is sufficient for the hackathon MVP.

## 8. Example safe migration plan

| Step | Change | State | Policy result |
|---:|---|---|---|
| 0 | Initial configuration | `1100` | Valid |
| 1 | Enable new DB writes | `1101` | Valid |
| 2 | Enable new DB reads after readiness check | `1111` | Valid |
| 3 | Disable old DB reads | `0111` | Valid |
| 4 | Disable old DB writes | `0011` | Valid |

Before step 2, the application must verify that backfill and synchronisation are complete. During dual writes, failures and consistency must be handled by the application. The four Boolean policies alone are not a database migration protocol.

## 9. Detecting impossible transitions

Suppose the organisation also forbids dual writes:

```yaml
- name: no_dual_writes
  expression: 'not (write_old_db and write_new_db)'
```

Now both endpoints remain valid, but there is no valid sequence of single-flag changes between them. Turning off old writes first violates availability. Turning on new writes first violates the no-dual-writes policy.

FlagShift returns `NO_PATH` after exhaustive search and blocks execution. The team must revise its architecture, introduce a bridging mechanism, or explicitly change its policies. FlagShift must never silently weaken policies to find a path.

## 10. System architecture

```mermaid
flowchart TD
    UI[React dashboard] --> API[FastAPI]
    CLI[Typer CLI] --> CORE
    API --> CORE
    subgraph CORE[FlagShift core]
      PARSER[Policy parser] --> Z3[Z3 validator]
      Z3 --> BFS[BFS planner]
      BFS --> EXEC[Guarded executor]
      EXEC --> REC[Recovery planner]
    end
    EXEC --> CON[Flagsmith connector]
    CON --> FS[Self-hosted Flagsmith Management API]
    EXEC --> LOG[(SQLite execution journal)]
    FS --> PG[(Flagsmith PostgreSQL)]
    APP[Demo application using Flagsmith SDK] --> FS
    EXEC --> APP
    APP --> OLD[(Old database)]
    APP --> NEW[(New database)]
```

The executor-to-application connection is used for readiness and propagation checks. The CLI and API share the same core library to prevent inconsistent behaviour.

## 11. Product modules and requirements

| Module | Responsibilities | Priority |
|---|---|---|
| Flagsmith connector | Authenticate, fetch environment flags, update Boolean state, verify response | P0 |
| Policy engine | Parse YAML, validate schemas, compile restricted expressions | P0 |
| Constraint validator | Check states and explain rule violations | P0 |
| Transition planner | Find shortest valid path; distinguish invalid, impossible and bounded searches | P0 |
| Dry run | Display exact proposed changes without writing flags | P0 |
| Guarded executor | Require approval, apply one change at a time, verify and stop on failure | P0 |
| Drift detection | Compare live state against expected state before and after each update | P0 |
| Demo application | Exercise actual Flagsmith-controlled read/write paths and readiness checks | P0 |
| CLI | Provide reproducible developer workflow | P0 |
| Dashboard | Display flags, policies, plan and execution progress | P1 |
| Graph visualiser | Display selected path and rejected states for small configurations | P1 |
| Audit journal | Persist plan, steps, timestamps, outcomes and observed states | P1 |
| Recovery | Replan from observed state after interruption; require fresh approval | P1 |

### Execution lifecycle

1. Fetch the live state from Flagsmith.
2. Validate the current and desired configurations.
3. Calculate the transition plan and bind it to a snapshot of the policies and current state.
4. Present a dry run and request explicit approval.
5. Re-fetch state to detect drift before execution and before each change.
6. Check prerequisites, then apply exactly one flag update.
7. Read back the configuration and verify the expected state.
8. Wait for configured application acknowledgement or health checks where needed.
9. Record the outcome and repeat until complete.
10. On failure or ambiguous timeout, stop, reconcile the actual state and offer a newly verified recovery plan.

```mermaid
flowchart TD
    A[Approved plan] --> B[Check drift and prerequisites]
    B --> C{Checks pass?}
    C -- No --> H[Halt and reconcile]
    C -- Yes --> D[Apply one flag change]
    D --> E[Verify state and readiness]
    E --> F{Verified?}
    F -- No --> H
    F -- Yes --> G{More steps?}
    G -- Yes --> B
    G -- No --> I[Complete and journal]
    H --> J[Generate recovery plan for approval]
```

Drift detection is best-effort unless the provider exposes atomic conditional updates or an enforceable exclusive-writer mechanism. A local execution lock prevents concurrent FlagShift runs, not changes made directly in Flagsmith.

## 12. Flagsmith integration

Run Flagsmith using its official self-hosting Docker Compose setup. Create a project and test environment with the four example flags. Use a least-privilege management credential for FlagShift and a separate environment key for the demo application's SDK.

- Management API: administrative read and update operations.
- Client API/SDK: application flag evaluation.
- Verify endpoint paths and authentication against the chosen Flagsmith version before implementing the connector.
- Never commit tokens. Use environment variables or a secret store, redact logs, and keep management credentials server-side.
- Preserve unrelated flag values and metadata when applying updates.

References: [Flagsmith documentation](https://docs.flagsmith.com/), [Flagsmith source](https://github.com/Flagsmith/flagsmith), [Z3 source](https://github.com/Z3Prover/z3).

## 13. CLI and dashboard experience

Proposed CLI commands (not yet implemented):

```bash
flagshift init
flagshift validate
flagshift plan --env production
flagshift apply --plan-id FS-001
flagshift status
flagshift recover
```

Illustrative terminal output:

```text
$ flagshift plan --env production
Connected to self-hosted Flagsmith
Current state: 1100
Target state:  0011
Loaded 4 invariants

Safe transition plan:
  1. write_new_db: OFF -> ON
  2. read_new_db:  OFF -> ON (sync guard required)
  3. read_old_db:  ON  -> OFF
  4. write_old_db: ON  -> OFF

4 transitions, 0 configuration violations.
Dry run: no changes applied.
```

Dashboard screens:

- Connection and environment selection: server URL, project, environment and connection status.
- Planner: current and target flags, policy editor, dry-run results and interactive graph.
- Execution: approval, current step, readiness status and failure explanations.
- History: previous plans, observed states and recovery options.

The graph is the main visual differentiator. Show valid path nodes in green or purple, rejected nodes in red, and clearly label current and target states. Do not imply the dashboard is already built.

## 14. Technology stack

| Component | Technology |
|---|---|
| Core logic | Python |
| REST backend | FastAPI |
| Constraint checking | Z3 (`z3-solver`) |
| Search | BFS with deque and parent map |
| Configuration | PyYAML and restricted expression parser |
| Frontend | React, TypeScript, Tailwind CSS |
| Graph | React Flow |
| CLI | Typer, Rich |
| HTTP integration | HTTPX |
| Journal | SQLite |
| Demo | FastAPI and two SQLite databases |
| Testing | Pytest |
| Deployment | Docker Compose |
| CI | GitHub Actions |

No LLMs, vector databases or additional infrastructure are necessary for the MVP.

## 15. Proposed repository layout

```text
flagshift/
├── backend/
│   ├── api/
│   │   ├── routes.py
│   │   └── schemas.py
│   ├── core/
│   │   ├── state.py
│   │   ├── policy_parser.py
│   │   ├── constraints.py
│   │   ├── planner.py
│   │   ├── executor.py
│   │   └── recovery.py
│   ├── integrations/flagsmith.py
│   ├── storage/journal.py
│   ├── cli/main.py
│   └── main.py
├── frontend/src/
├── demo/
│   ├── app.py
│   ├── migration.py
│   └── flagshift.yaml
├── tests/
├── docker-compose.yml
├── pyproject.toml
├── .env.example
├── README.md
└── LICENSE
```

## 16. Implementation roadmap

### Phase 1 — Core engineering

- [ ] Self-host Flagsmith and create test flags.
- [ ] Build and test the management API connector.
- [ ] Implement Boolean state representation and policy parsing.
- [ ] Integrate Z3 and implement BFS with bounded search.
- [ ] Validate successful, invalid and impossible transitions.
- [ ] Implement dry run, approval, guarded execution and drift detection.
- [ ] Expose core functionality through the CLI and FastAPI.

**Exit criterion:** a working CLI generates and executes a verified plan against real self-hosted Flagsmith flags.

### Phase 2 — Product and demonstration

- [ ] Build the demo application and database synchronisation/readiness checks.
- [ ] Generate continuous read/write requests and collect actual outcomes.
- [ ] Build the React planner and graph visualisation.
- [ ] Add execution progress, audit journal and basic recovery if time permits.
- [ ] Package with Docker Compose and document setup.
- [ ] Record a reproducible demo and submit to the hackathon.

**Exit criterion:** demonstrate manual failure, verified migration, and impossible-transition rejection using real Flagsmith integration.

If time is limited, prioritise the working engine, integration, tests and demo over dashboard polish or advanced recovery.

## 17. Test plan and acceptance criteria

| Test | Expected outcome |
|---|---|
| Valid endpoints and reachable target | Return shortest safe single-flag path |
| Invalid current or target state | Reject before execution |
| Contradictory policies | Report invalid or unsatisfiable policy set |
| Valid endpoints but disconnected safe graph | Return NO_PATH after exhaustive search |
| Search budget exceeded | Return SEARCH_LIMIT, no execution |
| Temporary bridging flag required | Find path including temporary flag changes |
| Dry run | Zero administrative writes |
| External configuration drift | Halt and require replanning |
| Failed or timed-out API write | Reconcile live state and halt |
| Guard not satisfied | Do not apply guarded change |
| Interrupted execution | Recover observed state and propose fresh plan |
| Real integration | Applied flag changes visible in Flagsmith and demo SDK |

## 18. Hackathon demonstration

Build a small application connected to two databases. Run continuous read/write traffic and record request successes, failures and data consistency checks.

| Time | Scene |
|---|---|
| 0:00–0:20 | Explain the problem of unsafe intermediate states |
| 0:20–0:45 | Manually disable old flags too early; show failed requests |
| 0:45–1:10 | Reset demo and introduce FlagShift |
| 1:10–1:35 | Define policies and generate the verified path |
| 1:35–2:10 | Execute the plan while traffic continues |
| 2:10–2:40 | Add no-dual-writes policy and show execution blocked |
| 2:40–3:00 | Show source repository, tests and installation |

Compare actual failure counts, availability and consistency results under equivalent test conditions. Zero failed requests is a demo target, not a measured result or unconditional guarantee. Never fabricate benchmark data.

## 19. Real-world applications

| Use case | Example risk addressed |
|---|---|
| Database migration | Disable legacy storage before replacement is ready |
| Authentication migration | Disable all authentication providers |
| Payment gateway migration | Leave no enabled payment provider |
| API version migration | Disable an API required by another feature |
| Queue migration | Remove old consumers before replacements are ready |
| Microservices | Introduce incompatible configuration dependencies |
| Security configuration | Violate declared security invariants during rollout |

## 20. Scope, limitations and future work

The MVP supports Boolean environment-level flags in a bounded group. It does not model every user segment, multivariate flag, SDK cache or arbitrary application side effect. Configuration safety is conditional on correct and complete policies. Flagsmith accepting an update does not mean every SDK has observed it; propagation barriers and application readiness checks are necessary for stronger operational guarantees. Rollback may require a new forward recovery plan because persistent side effects are not automatically reversible.

Future work: symbolic planning, weighted risk, OpenFeature providers, additional flag platforms, GitOps integration, distributed acknowledgements, cross-environment coordination, and richer targeting semantics.

The project's novelty claim is the proposed combination of formal policy validation, transition planning and guarded Flagsmith execution. It is not established to be the first tool of its kind globally.

## 21. Final project pitch

Modern feature flag platforms make it easy to change application behaviour without redeploying software. However, even when current and desired configurations are individually valid, intermediate configurations can violate critical application invariants and cause production failures.

FlagShift is an open-source transition planning and execution engine built on top of self-hosted Flagsmith. It models configurations as a state-space graph, uses formal constraint verification to identify unsafe states, and computes safe transition sequences before applying changes. With policy as code, dry-run planning, interactive visualisation and guarded execution, FlagShift transforms independent toggle operations into verifiable infrastructure transitions.

**Flagsmith controls the switches. FlagShift determines how to operate them safely.**
