# POSTMORTEM: INC-001 REDIS CONNECTION POOL SATURATION

## INCIDENT METADATA
- Incident ID: INC-001
- Target Service: payment-service
- Root Cause: redis_pool_exhaustion
- Confidence: 0.92
- Time to Resolution: 34 seconds

## SYMPTOMS OBSERVED
- redis_latency reached 1450ms (z-score: 16.2)
- payment_latency escalated to 2300ms
- Error rate peaked at 24 percent
- Downstream order timeouts occurred within 2 seconds of redis breach

## ROOT CAUSE SUMMARY
Payment service connection pool was capped at 20 concurrent connections. A sudden surge in checkout volume caused thread saturation on the Redis socket pool. Requests queued up, inducing cascading timeouts across upstream order fulfillment.

## RESOLUTION
Automated mitigation policy executed connection pool resize from 20 to 100 connections. Service metrics normalized within 15 seconds of pool expansion.
