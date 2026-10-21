# POSTMORTEM: INC-002 MONGODB SLOW QUERY COLLAPSE

## INCIDENT METADATA
- Incident ID: INC-002
- Target Service: inventory-service
- Root Cause: mongodb_slow_query
- Confidence: 0.88
- Time to Resolution: 52 seconds

## SYMPTOMS OBSERVED
- db_latency spiked to 2600ms (z-score: 18.5)
- inventory_service latency exceeded 2800ms
- Order completion rate plummeted by 75 percent
- Redis latency remained completely nominal at 4ms

## ROOT CAUSE SUMMARY
An unindexed query on inventory sku checks caused collection-wide scans under load. The primary database saturated its query execution queue, blocking concurrent order validations.

## RESOLUTION
Created targeted compound index on SKU and quantity fields. Query latency returned to 6ms baseline.
