# ADR 0006 — The diagnosis engine is a pure Python package

**Status:** Accepted · 2026-10-22
**Milestone:** Phase 4 — Diagnosis engine v2

## Context

The engine is the differentiator of this project, so it must be the part that
is hardest to fake. Two requirements follow:

1. **It must be testable without infrastructure.** A calibration study needs
   to run the engine over thousands of labelled scenarios. If evaluating the
   engine requires Docker, Redis, PostgreSQL and a live Qdrant, the
   evaluation loop is unusable and the results are unreproducible.
2. **Its output must be inspectable.** An operator running
   `nexus diagnosis explain INC-1042` must see *why* a cause was ranked
   first: which evidence contributed, how much, and with what likelihood.

The baseline engine (`agent-engine/math_engine.py`) already satisfies
requirement 1 — it imports only numpy. But it fails requirement 2 badly, and
its output is not a probability:

```python
# math_engine.py:130-137
max_val = max(scores.values())
temperature = 1.2
exp_scores = {c: float(np.exp((scores[c] - max_val) / temperature)) for c in candidates}
posteriors = {c: round(exp_scores[c] / total_exp, 4) for c in candidates}
```

A softmax over hand-tuned scores produces a normalised score. It has no
defined hypothesis space, no priors, no likelihood model, and no meaning as a
probability. Yet it is labelled `posteriors` in the code, printed as
"BAYESIAN POSTERIOR" in the CLI (`cli/src/commands/incidents.js:99`), and
**used as the authorisation gate** for automatic remediation
(`math_engine.py:162`).

There is also a real bug in the surrounding evidence layer
(`agent-engine/agents.py:39-40`): the z-score is reported as `8.5` when the
true value is below `0.1`, and the baseline is reported as `10.0` when it is
unknown. The engine is fed fabricated observations.

## Decision

**Extract the diagnosis engine into `nexus_core`, a pure Python package with
zero imports from Redis, PostgreSQL, LangGraph, HTTP clients, or LLMs. It
must be installable and testable with only numpy and scipy.**

Within `nexus_core`:

- **Explicit hypothesis space.** The candidate set is derived from the
  topology graph and the evidence, and is *reported* alongside the result, so
  the posterior is over a stated set rather than an implicit one.
- **Explicit priors.** A per-component prior derived from the topology —
  leaves (databases, caches) have higher prior fault probability than
  edge proxies, because that is a real operational asymmetry, not a tuned
  constant.
- **Explicit likelihoods.** Each evidence item yields a likelihood ratio
  computed by a named, documented model function. No magic weights.
- **Correlated evidence is handled.** Symptoms of one fault are *not*
  independent. A slow query causes pool saturation causes 504s; treating
  those three as independent evidence triples the apparent confidence.
  Likelihoods are combined over a **fault → symptom chain** using a noisy-OR,
  not a product of independent terms.
- **Evidence provenance.** Every evidence item records source, timestamp,
  observed value, the model that consumed it, and the log-likelihood it
  contributed. The score is reconstructible from the evidence list.
- **Abstention.** The engine returns `abstain` when the top-two hypotheses
  are not separated by a sufficient posterior margin or when the total
  evidence weight is below a floor. "I cannot tell" is a valid output.
- **Calibration is a test, not a hope.** The engine exposes per-hypothesis
  probabilities, and `tests/test_calibration.py` asserts Brier score and
  calibration error against the synthetic generator.

The orchestration layer (LangGraph, workers, CLI) calls `nexus_core` and
formats its output. It never re-scores.

## Consequences

**Positive**
- The engine can be evaluated in CI in seconds, with no Docker.
- The Bayesian claim becomes true or demonstrably false — and we will know
  which, because we can compute Brier score.
- The authorisation gate becomes defensible: it is driven by a calibrated
  posterior, not a softmax.
- The engine is portable and testable in isolation, which is exactly what an
  interviewer will try to do.

**Negative**
- A genuine model is more code and more assumptions than a softmax. Every
  assumption must be written down, and some will be wrong. **That is the
  point** — a documented wrong assumption is a research finding; a hidden
  one is a liability.
- Calibration requires labels. This makes the synthetic generator mandatory
  in Phase 4 rather than optional in Phase 6.
- We must keep the heuristic path around for comparison. The rule-based
  baseline is a required deliverable, not an optional extra.

**Rejected alternatives**
- *Keep the softmax and describe it honestly as a scoring model.* Acceptable
  fallback, but the automatic-remediation gate then has no defensible
  threshold, and we lose the calibration story entirely. If the probabilistic
  model fails to beat the baseline on held-out data, we fall back to this and
  say so — with the measurements to justify it.
- *Use an LLM for ranking.* Directly contradicts the project's stated
  principle (`README.md:6`: "LLM != Decision Maker") and destroys
  reproducibility and calibration.
- *Let LangGraph do the reasoning.* The graph coordinates; it must not be
  where probability is invented.
