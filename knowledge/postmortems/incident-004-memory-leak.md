# POSTMORTEM: INC-004 PAYMENT MEMORY LEAK HEAP EXHAUSTION

## INCIDENT METADATA
- Incident ID: INC-004
- Target Service: payment-service
- Root Cause: memory_leak
- Confidence: 0.91
- Time to Resolution: 48 seconds

## SYMPTOMS OBSERVED
- payment-service memory_mb scaled monotonically from 140MB to 780MB
- Garbage collection frequency tripled over a 3-minute window
- Latency degraded from 120ms to 950ms as heap approached container limits
- No immediate error spike until near OOM threshold

## ROOT CAUSE SUMMARY
An unbounded array buffer retained legacy transaction verification receipts in payment module memory without an eviction or TTL policy.

## RESOLUTION
Dispatched container rolling restart to release memory. Implemented bounded ring buffer with LRU eviction.
