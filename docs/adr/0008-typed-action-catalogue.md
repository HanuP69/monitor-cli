# ADR 0008 — Typed action catalogue; no arbitrary command execution

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 5 — Guarded remediation

## Context

The baseline decision policy emits command strings:

```python
# agent-engine/math_engine.py:144-163
action = f"docker restart {container_name}"
...
approval_mode = "AUTOMATIC" if confidence >= 0.80 else "MANUAL APPROVAL REQUIRED"
```

Nothing executes these strings today, which is the only reason this is not a
remote-code-execution vulnerability. But the intent is explicit in the
README (`README.md:1`, "Autonomous Incident Intelligence"), and the
`AUTOMATIC` branch is one threshold away from being wired to an executor.

Two independent defects stack here:

1. **Unbounded action space.** A string built by interpolation can contain
   anything. Even if only `container_name` from the config file is
   interpolated today, the pattern invites injection when the source widens.
2. **Uncalibrated authorisation gate.** The threshold is applied to a softmax
   output, not a posterior probability. A softmax over hand-weighted scores
   is systematically overconfident, so the "AUTOMATIC" branch fires far more
   often than a genuine 80 % confidence would
   (see [ADR 0006](0006-pure-math-engine.md)).

## Decision

**The diagnosis engine may only propose an action from a finite, typed
catalogue. A policy engine maps a proposal to a validated handler. Nothing
executes a string.**

```python
ALLOWED_ACTIONS = {
    "restart_sandbox_service",
    "rollback_sandbox_deployment",
    "collect_additional_evidence",
}
```

Each catalogue entry declares:

| Field | Meaning |
| --- | --- |
| `name` | The action identifier |
| `params_schema` | Typed parameters with ranges and enums — validated before execution |
| `scope` | Which targets it may act on (`sandbox` only; never production) |
| `reversibility` | `reversible` / `irreversible` / `compensatable` |
| `requires_approval` | Whether a human must approve (default: **yes**) |
| `effect` | The bounded set of side effects it may have |
| `verify` | The health predicate that must hold afterwards for the incident to be marked recovered |

Pipeline:

```
diagnosis → proposed_action (typed, from catalogue)
          → policy engine (permissions, scope, approval requirement)
          → approval record (human, for consequential actions)
          → executor (looks up the handler by name; validates params again)
          → action_id recorded BEFORE the effect
          → independent verification worker checks the health predicate
          → incident marked recovered / rolled back
```

The action id is `sha256(incident_id | action_name | attempt)` with a unique
constraint. The executor inserts the id **before** performing the effect, so
a duplicate execution is rejected by the database rather than by application
logic.

Consequential actions require human approval **by default**. Automatic
execution is permitted only for `collect_additional_evidence` and only when
the calibrated posterior exceeds the calibrated threshold — and that
threshold is set from measurement, not from a round number.

## Consequences

**Positive**
- The arbitrary-command-execution surface is closed by construction. There is
  no code path from diagnosis output to a shell.
- Every action is auditable: who proposed it, who approved it, when it ran,
  with what parameters, and what the verifier observed.
- Idempotency is a database constraint rather than an application hope.
- Separation of concerns is visible: diagnosis proposes, policy decides,
  executor acts, verifier confirms. No single component can both decide to
  remediate and remediate.

**Negative**
- The catalogue is intentionally small. Real remediation needs more entries,
  and each one is a security decision that must be made deliberately.
- Approval introduces human latency into the loop. The workflow must suspend
  cleanly and resume later (see [ADR 0004](0004-postgres-checkpointer.md)).
- Verification needs independent health signals. If the verifier reads the
  same source that the diagnosis read, verification is not independent and
  can be fooled by the same faulty signal.

**Rejected alternatives**
- *Sanitise the command string.* Sanitisation is a blocklist, and blocklists
  fail. A typed catalogue is an allowlist.
- *Keep string actions but gate them behind approval.* Approval does not
  make an unbounded action safe — a human approving a malformed command is
  still a bad outcome.
- *Auto-execute everything at high confidence.* Directly relies on the
  uncalibrated statistic this ADR exists to remove.

**Guardrail:** the executor runs against the **sandbox** environment only.
There is no code path to a production target, and no configuration flag that
creates one.

---

## What was built (Phase 4)

`nexus/actions.py` holds the catalogue, the parameter validation and the
proposal logic. The executor, the approval gate and the independent
verification are Phase 6.

```python
ALLOWED_ACTIONS = {
    "restart_sandbox_service",
    "rollback_sandbox_deployment",
    "collect_additional_evidence",
}
```

Each entry declares its parameters (with their types), its reversibility,
whether it requires approval, and the bounded set of side effects it may
have. `validate()` checks the parameters against the specification before
anything is proposed, and a proposal that does not validate is discarded
rather than reported.

**Only `collect_additional_evidence` skips approval.** It is read-only —
it gathers telemetry and stores it. The other two restart a container or
roll back a deployment, so they require a human.

When the workflow proposes a consequential action, the incident moves to
`AWAITING_APPROVAL` and the proposal is recorded in the `actions` table
with a deterministic `action_id`
(`sha256(incident_id | action_name | attempt)`), so the same action can
never be recorded twice and Phase 6's executor can refuse to run it twice.

**The catalogue is a boundary, not a suggestion.** There is no code path
from a diagnosis to a shell: `evaluate_decision_policy` in the legacy
engine is the only thing that ever produced a command string, and it is
gone.

---

## What was built (Phase 6)

| Component | File | Job |
| --- | --- | --- |
| The catalogue | `nexus/actions.py` | three actions, typed parameters, validated in one place |
| The policy engine | `nexus/policy.py` | decides whether an action may be performed, and by whom |
| The executor | `nexus/executor.py` | performs it, at most once |
| The verification | `nexus/verify.py` | reads the component directly and decides whether it recovered |

### The policy engine's checks

In order of severity, and the first failure is the reported reason:

1. the action is in the catalogue;
2. the environment is a sandbox;
3. the target container is in scope;
4. the parameters validate;
5. the operator's role may approve this action.

`NEXUS_ENVIRONMENT=production` does not enable more actions. It **removes**
them: there is no production execution path in this codebase, and there is
not going to be one added by accident.

### At most once

The claim is atomic and happens before the effect:

```sql
UPDATE actions SET status = 'EXECUTING', executed_at = now()
 WHERE action_id = %s AND status IN ('APPROVED', 'PROPOSED')
```

A second attempt affects zero rows and is refused. If the executor dies
after the effect but before recording the outcome, the action stays
`EXECUTING` and a retry is refused — the effect happened once.

**At most once** rather than at least once, deliberately: a missed retry is
recoverable by a human, a duplicated side effect is not.

### The executor needs no host privileges

The first implementation called `docker restart`, which means the API
container needs the Docker socket — and the Docker socket is effectively
root on the host. Handing it to the API would mean a compromise of the API
is a compromise of the machine.

The fixtures now expose `POST /admin/restart`: the service answers, then
exits, and the runtime's restart policy brings it back. The executor's
privilege is an ordinary HTTP call, and the privilege boundary survives.

### The verification is a second opinion

The verifier reads the affected component's health and metrics endpoints
directly. It does not consult the diagnosis, the evidence table, or the
symptom records the investigation used. A component with no metrics
endpoint cannot be observed, and that is reported as *excluded* rather
than counted as a failure — conflating the two would resolve incidents
whose component is merely unreachable.

The incident moves to `RESOLVED` only on a `recovered` verification.
`not_recovered` and `indeterminate` both leave it open, and they are
different answers.
