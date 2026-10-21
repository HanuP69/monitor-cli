# RUNBOOK: MONGODB UNINDEXED QUERY AND HIGH LATENCY

## SYMPTOMS
- Inventory service latency exceeds 2000ms
- Database query execution time spikes on collection scans
- Elevated CPU utilization on primary database instance
- Order fulfillment times degrade across all dependent workflows

## ROOT CAUSE
Unindexed query execution or missing compound indexes on frequently accessed inventory tables causes full collection scans, exhausting database thread pools and spiking I/O wait times.

## MITIGATION PROCEDURE
1. Identify slow operations using currentOp and profiler logs
2. Create compound index covering query predicate
3. Flush query plan cache to force index adoption
4. Temporarily throttle non-critical write operations
