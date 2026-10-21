# RUNBOOK: PAYMENT SERVICE PROCESS CRASH AND 500 SPIKES

## SYMPTOMS
- Payment service health probe reports DOWN or 503
- Error rate climbs above 20 percent on payment endpoints
- Upstream order service returns 502 Bad Gateway
- Sudden drop in active connections on payment gateway

## ROOT CAUSE
Uncaught exception in payment processing logic or process termination due to segmentation fault or unhandled assertion failure.

## MITIGATION PROCEDURE
1. Inspect crash stack traces in system log events
2. Execute automated restart of payment service container
3. If failure loops, initiate rollback to previous stable release tag
4. Temporarily redirect payment traffic to secondary fallback gateway
