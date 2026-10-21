# RUNBOOK: REDIS CONNECTION POOL AND HIGH LATENCY MITIGATION

## SYMPTOMS
- Payment service reports elevated p99 latency above 1500ms
- Redis response latency breaches nominal 5ms baseline, reaching 800ms-2000ms
- Upstream order service experiences cascading 504 gateway timeouts
- Redis connection count approaches maxclients threshold

## ROOT CAUSE
Connection pool exhaustion occurs when client worker threads saturate max allowable connection slots, forcing incoming requests to queue in socket backlog. This generates cascading delays across payment processing pipelines.

## MITIGATION PROCEDURE
1. Verify active connection count on Redis cluster
2. Inspect payment-service pool configuration in environment settings
3. Execute automated pool expansion command: increase_connection_pool
4. Scale maximum Redis connections from 20 to 100
5. If latency persists, recycle Redis worker pods under rolling update policy
