# POSTMORTEM: INC-003 PAYMENT SERVICE LOGIC CRASH

## INCIDENT METADATA
- Incident ID: INC-003
- Target Service: payment-service
- Root Cause: payment_process_crash
- Confidence: 0.95
- Time to Resolution: 22 seconds

## SYMPTOMS OBSERVED
- Error rate jumped to 80 percent
- Payment service health probe returned 503
- Order service experienced 502 Bad Gateway responses
- Latencies did not degrade gradually; errors surged instantly

## ROOT CAUSE SUMMARY
An unhandled exception in card tokenization validation triggered unhandled error propagation, causing the worker process to terminate and reject incoming TCP connections.

## RESOLUTION
Automated recovery agent executed immediate container restart. Process returned to HEALTHY state within 10 seconds.
