# ADR 0009 — The fault catalogue is data, with machine-checkable ground truth

**Status:** Superseded. The original decision is retained below as history.
The supported recovery scenarios live in [chaos.py](../../nexus/chaos.py).
Use `nexus chaos list` and `nexus chaos test --suite reliability`.

**Milestone:** Phase 6 — Fault catalogue & evaluation

## Context

The requirement is that fault injection covers every layer — edge/NGINX,
application services, database, Redis/queue, infrastructure/network, and
NEXUS itself — and that NEXUS must be able to say which request caused the
failure and how it propagated.

The naive implementation is a Python function per fault with a `if scenario
== "..."` branch. That does not scale, and more importantly it does not
produce ground truth. Without ground truth, injection is merely breaking
things, and the benchmark measures nothing.

The baseline has **no fault injection at all**. `nexus inject` is documented
at `README.md:115` but is not registered in `cli/bin/nexus.js`, and no
service exposes a chaos endpoint.

## Decision

**Every fault is a declarative YAML document in `chaos/catalog/`, containing
its injection procedure, its revert procedure, and its ground truth — including
machine-checkable assertions.**

```yaml
id: db-slow-query
layer: database
description: A single request triggers an unbounded query and starves the pool.

inject:
  kind: http_request            # http_request | docker | sql | netns | redis | process
  target: order-service
  request:
    method: POST
    path: /orders
    body: { items: [sku_unindexed_9] }
  repeat: 1
  expect_trace: true            # capture the trace_id for attribution checking
  settle_seconds: 5             # let propagation develop before sampling

revert:
  kind: reset_target

ground_truth:
  root_cause: mongodb_slow_query
  affected_component: mongodb
  trigger_request:
    match: { path: /orders, body_contains: sku_unindexed_9 }
  expected_symptoms:
    - { metric: db_query_latency_ms, direction: up }
    - { metric: order_pool_wait_ms, direction: up }
    - { metric: nginx_504_rate, direction: up }
  expected_propagation_path: [mongodb, order-service, nginx]
  not_root_cause: [nginx]       # the symptom is not the cause

assertions:
  - diagnosis.top1: mongodb_slow_query
  - diagnosis.top3_contains: mongodb_slow_query
  - attribution.trigger_matched: true
  - propagation.path_contains: [mongodb, order-service]
  - diagnosis.excludes: [nginx]
```

### Properties this buys

1. **`nexus chaos inject <id>` is a lookup**, not a special case per fault.
2. **The benchmark harness is generated from the same documents** that perform
   the injection, so the test and the fault cannot drift apart. A scenario
   that cannot be asserted is not a scenario.
3. **Reversibility is explicit.** Every scenario declares how to revert, and
   the harness asserts the system returned to baseline before the next
   scenario runs. Without this, scenario *N* runs against the wreckage of
   scenario *N-1*, and the benchmark measures compounding damage.
4. **`not_root_cause` encodes the central thesis** of this project: NGINX
   returning 502 is a *symptom*. The assertion is machine-checked, not
   asserted in prose.

### Layer coverage

| Layer | Representative scenarios |
| --- | --- |
| Edge / NGINX | `nginx-upstream-timeout`, `nginx-bad-upstream`, `nginx-connection-limit` |
| Application | `payment-service-crash`, `order-service-slow-endpoint`, `memory-leak` |
| Database | `db-slow-query`, `db-connection-exhaustion`, `db-lock-contention` |
| Redis / queue | `redis-outage`, `redis-latency`, `queue-backlog` |
| Infrastructure / network | `container-oom-kill`, `network-delay`, `dns-failure`, `bad-deployment` |
| NEXUS itself | `worker-crash-after-read`, `redis-outage-during-investigation`, `postgres-outage`, `duplicate-event-delivery` |

Compound scenarios reference multiple ids and add an assertion that the
engine does **not** attribute every symptom to a single cause.

### Ground truth must be independent of the engine's inputs

The evaluator must not pass the `ground_truth` block to the diagnosis path.
Ground truth is used **only** to score the result. This mirrors the
requirement that the evaluation harness separates ground truth from agent
inputs, and it is the specific control whose absence made the baseline's
100 % accuracy possible.

## Consequences

**Positive**
- Adding a fault is a data change, reviewable in a diff.
- The benchmark report and the injection suite cannot disagree.
- The same documents drive `nexus chaos test`, `nexus evaluate`, and the
  CI reliability suite.
- Ground truth is explicit about *which request* triggered the fault, which
  is what makes attribution accuracy measurable at all.

**Negative**
- YAML is less expressive than code. A scenario needing conditional logic
  will need a code-based injector — so the format allows a `kind: script`
  escape hatch, but that must be reviewed carefully.
- Reversibility is hard for some faults (a poisoned database state, an
  evicted cache). Scenarios that cannot be reverted must declare
  `revert: manual` and be excluded from sequential runs.

**Rejected alternatives**
- *One Python function per fault.* Does not scale and, more importantly,
  decouples injection from ground truth, which is the coupling that makes
  the benchmark meaningful.
- *Shell scripts per fault.* Untestable, unportable to Windows, and no
  machine-readable ground truth.
- *No ground truth, just "does the system notice".* Measures detection, not
  diagnosis. Detection is the easy half.
