# ADR 0010 — One language: FastAPI + Postgres replaces the Node gateway, Typer replaces the Node CLI

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 1 — Reduce & port

## Context

The baseline is polyglot: a Node/Express gateway with Mongoose models, a
Node/Commander CLI, three Node microservices, and a Python/FastAPI agent
engine. Four consequences follow, in order of severity:

1. **The ledger is unreachable from the engine.** The engine
   (`agent-engine/main.py`) knows nothing about MongoDB and has no database
   driver. `backend/gateway/routes/incidents.js:137` provides a diagnosis
   write endpoint that nothing calls. The CLI has no incident-creation call
   at all (`cli/src/api.js:61-66` is `GET`-only). Live monitoring, the
   diagnosis engine, and the incident ledger are three separate systems.
2. **The engine cannot start without Qdrant.** `main.py:13` constructs
   `KnowledgeRAG()` at import; `rag.py:15-16` opens a Qdrant client and
   loads a SentenceTransformer in `__init__`. This contradicts the stated
   principle at `README.md:10` ("if the LLM or vector database experiences an
   outage, the system still detects, still diagnoses").
3. **Every cross-component contract is an HTTP string.** The CLI reaches the
   engine over `fetch('http://localhost:8000/triage')`
   (`cli/src/commands/monitor.js:284`) and hand-builds the JSON body. There
   is no shared schema; a field rename breaks one side silently.
4. **Two test runners, two type systems, two dependency trees.** With zero
   tests today, this is a tax paid twice.

The microservices are a different matter. They are *fixtures* — a reproducible
failure environment — not part of the NEXUS product. Rewriting them buys
nothing except a single-language dependency tree, at the cost of ~330 lines
of working code and the introduction of a web-server layer into the fault
surface.

## Decision

**NEXUS itself becomes single-language Python. The microservices stay Node
and become test fixtures.**

| Concern | Before | After |
| --- | --- | --- |
| API server | Node/Express + Mongoose | **FastAPI + SQLAlchemy/psycopg** |
| Durable store | MongoDB | **PostgreSQL** |
| CLI | Node/Commander | **Typer** |
| Session store | Redis | **Redis** (unchanged) |
| Vector store | Qdrant | **pgvector** (see ADR 0001) — after an equivalence check |
| Workflow | LangGraph (Python) | **LangGraph** (unchanged) |
| Engine | `agent-engine/math_engine.py` | **`nexus_core`** (pure package, ADR 0006) |
| Workload fixtures | Node services | **Node services** (unchanged, instrumented with OTel JS — ADR 0007) |

The port is **behaviour-preserving**, and this is enforced rather than
hoped for: characterisation tests capture the current observable behaviour of
the CLI commands and the engine before the port, and the port must keep them
passing. New behaviour is added as new tests.

## Consequences

**Positive**
- The engine, the API, the CLI and the database share one language and one
  schema. The incident ledger and the diagnosis live in the same database and
  the same transaction — which is the whole point of the outbox design.
- `nexus_core` becomes importable by the CLI without starting a server,
  so `nexus diagnosis explain` can re-derive a diagnosis locally and show
  the reasoning.
- One test runner (pytest), one type system, one dependency file for the
  product.
- The engine no longer hard-depends on Qdrant: `rag.py`'s import-time
  client becomes a lazily-initialised, failure-tolerant retriever, and
  `README.md:10` becomes true.

**Negative**
- ~1,600 lines of Node must be ported. This is the largest single line item
  in Phase 1 and it must not be allowed to expand into a rewrite. Mitigation:
  characterisation tests first, port mechanically, no new features during
  the port.
- Auth must be ported faithfully. The existing scheme is scrypt with a
  per-user salt (`backend/gateway/models.js:19-27`) and a Redis-backed
  session with a 24 h sliding TTL (`backend/gateway/redis.js:7,19`). Both
  are simple and port directly. **Do not** change the hashing scheme during
  the port — it would invalidate existing credentials for no benefit.
- The microservices remain Node, so the repo stays polyglot. Accepted
  deliberately: they are fixtures, they are excluded from the product's
  quality bar, and the only Node code left in the product's critical path
  is the workload itself.

**Rejected alternatives**
- *Keep the Node gateway, add PostgreSQL beside it.* Two databases and no
  cross-store transaction. The core reliability guarantee of this project
  becomes unimplementable.
- *Rewrite the microservices in Python too.* Buys a tidy dependency tree at
  the cost of rewriting the thing we deliberately want to keep as a stable,
  reproducible fault surface. The OTel JS SDK already solves the one problem
  (trace propagation) that a rewrite would have solved.
- *Port the CLI first, gateway last.* The CLI needs the API contract to
  exist; porting it first means writing against a contract that has not been
  exercised yet.
