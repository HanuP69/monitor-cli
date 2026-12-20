# Investigation workflow

The [LangGraph workflow](../nexus/workflow.py) has one ranking engine and
one terminal explanation step. This supersedes the experimental judge,
critic and score fusion proposal.

| Condition | Next step |
| --- | --- |
| Ranking fails or evidence is insufficient | Record the reason and escalate. |
| The engine abstains with a narrow margin | Fetch a wider telemetry window once for operator review. |
| No matching runbook exists | Record the knowledge gap and escalate. |
| A cause is supported | Look up a typed proposal, then optionally append an explanation. |

The checkpoint stores the selected outcome and the evidence. Resuming an
existing thread continues from the last completed node. Approval and execution
stay outside the graph. The worker commits the investigation under a fencing
token before acknowledging the stream event.

The explanation step receives only the final cause, confidence and margin.
It can append text to the notes. A timeout or missing provider leaves the
worker’s deterministic explanation in place.

[Workflow tests](../tests/test_workflow.py) cover these branches, interruption,
replay and model text that attempts to alter an action.
