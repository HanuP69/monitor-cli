# RUNBOOK: MEMORY LEAK AND HEAP SATURATION MITIGATION

## SYMPTOMS
- Monotonic increase in memory_mb metric over rolling time window
- Garbage collection pauses inducing intermittent latency spikes
- Eventual container OOM termination by host operating system
- Latency degrades as heap approaches memory ceiling

## ROOT CAUSE
Unbounded retention of object references in global memory buffer or unclosed streaming connections preventing memory reclamation during garbage collection cycles.

## MITIGATION PROCEDURE
1. Capture heap profile snapshot for postmortem analysis
2. Trigger graceful container rolling restart before host OOM kill
3. Increase container memory limit headroom as temporary stopgap
4. Inspect buffer append operations in payment and session modules
