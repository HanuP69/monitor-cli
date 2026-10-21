# SERVICE MESH ARCHITECTURAL TOPOLOGY

## DIRECTED DEPENDENCY GRAPH
- order-service -> payment-service
- order-service -> inventory-service
- payment-service -> redis (session store, distributed locks, idempotency cache)
- payment-service -> mongodb (durable transaction audit records)
- inventory-service -> mongodb (catalog, inventory balances)

## CRITICAL CASCADE PATHWAYS
1. If redis degrades, payment-service will queue and delay responses to order-service.
2. If mongodb degrades, both payment-service and inventory-service experience thread pool starvation.
3. If payment-service crashes, order-service encounters immediate 502/504 errors.
