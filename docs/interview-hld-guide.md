# NEXUS High Level Design (HLD) Interview Guide (Gaurav Sen Style)

This guide provides a comprehensive, end-to-end **High Level Design (HLD)** walkthrough for NEXUS, structured following the standard FAANG system design interview format (popularized by **Gaurav Sen**, **Alex Xu / ByteByteGo**).

---

## 1. System Requirements & Scope

### Functional Requirements (FR)
1. **Telemetry Ingestion:** Real-time ingestion of distributed traces, metrics (CPU, memory, latency, RPS), and logs across arbitrary microservice topologies.
2. **Autonomous RCA (Root Cause Analysis):** Automatic detection of anomalous components and root cause identification using Bayesian probability and multi-agent reasoning.
3. **Incident Lifecycle Management:** Track incidents through states (`TRIGGERED` $\to$ `INVESTIGATING` $\to$ `ACTION_REQUIRED` $\to$ `RESOLVED`).
4. **Automated & Guarded Remediation:** Propose and execute remediation actions (pod restart, traffic draining, replica scaling) with 1-click rollback.
5. **Real-Time Alerting:** Notify engineering teams across channels (Slack, PagerDuty, Webhooks).

### Non-Functional Requirements (NFR)
1. **High Availability:** 99.99% uptime for telemetry ingestion; system must never lose telemetry data during traffic spikes.
2. **Low Latency:** Ingestion endpoints return $< 50\text{ms}$. Heavy Bayesian / Multi-Agent RCA finishes within $< 3\text{s}$.
3. **Strong Consistency for Incidents & Actions:** Incident states and remediation leases require strong consistency (ACID, Strict 2PL) to prevent race conditions or duplicate rollback executions.
4. **Eventual Consistency for Telemetry Analytics:** Metric dashboards can reflect updates with slight eventual consistency ($\approx 1\text{s}$).
5. **Horizontal Scalability:** App servers and background workers must be stateless and horizontally scalable.

---

## 2. Capacity Estimation & Back-of-the-Envelope Math

- **Active Microservices:** 100 distinct services.
- **Metric Emission Frequency:** Every service reports 10 key metrics every 10 seconds.
- **Metric Ingestion Rate:**
  $$\text{Metrics / Sec} = \frac{100 \times 10}{10} = 100\text{ metrics/sec}$$
- **Log Events Rate:** Assuming peak traffic generates $\approx 5,000\text{ log lines/sec}$.
- **Storage per Log/Metric:** $\approx 500\text{ bytes}$.
- **Daily Storage Requirement:**
  $$\text{Daily Storage} \approx 5,000 \times 500\text{ bytes} \times 86,400\text{ s} \approx 216\text{ GB/day}$$
- **Retention Strategy:**
  - Raw high-frequency telemetry stored in Redis Streams / Timescale partition for 7 days ($\approx 1.5\text{ TB}$).
  - Incidents and diagnoses stored durably in PostgreSQL ($\approx 100\text{ MB/year}$).

---

## 3. High-Level Architecture Diagram

```mermaid
flowchart TD
    subgraph Client_Layer["1. Client Layer"]
        CLI["Typer CLI (nexus)"]
        WebDashboard["Web Operations Dashboard"]
        MonitoringAgent["Monitoring Agents (OTel / Datadog)"]
    end

    subgraph Edge_Gateway["2. API Gateway & Reverse Proxy"]
        Nginx["Nginx / Cloudflare CDN"]
        RateLimiter["Token Bucket Rate Limiter"]
        AuthMiddleware["Session Token Authenticator"]
    end

    subgraph App_Cluster["3. Stateless Application Tier"]
        LB["Load Balancer (Round Robin)"]
        FastAPI_1["FastAPI Pod 1"]
        FastAPI_2["FastAPI Pod 2"]
        FastAPI_N["FastAPI Pod N"]
    end

    subgraph Caching_Tier["4. Distributed Caching Tier"]
        RedisCluster[("Redis Cluster<br>• Cache-Aside for Hot Incidents<br>• 24h Sliding Operator Sessions<br>• LRU Baseline Caches")]
    end

    subgraph Message_Broker["5. Message Broker (Producer-Consumer)"]
        StreamsQueue[("Redis Streams / Kafka<br>• Stream: incident-events<br>• Stream: telemetry-ingest")]
        DLQ[("Dead Letter Queue (DLQ)")]
    end

    subgraph Worker_Pool["6. Background Worker Pool (Consumer Group)"]
        Worker1["Investigation Worker 1"]
        Worker2["Investigation Worker 2"]
        WorkerN["Investigation Worker N"]
        AIEngine["Bayesian + LangGraph Multi-Agent Engine"]
    end

    subgraph Database_Tier["7. Relational Database Tier (Master-Slave)"]
        PGMaster[("PostgreSQL Master (Writes)<br>• ACID Transactions<br>• Strict 2PL Row Locks<br>• Write-Ahead Logging (WAL)")]
        PGReplica[("PostgreSQL Read Replica<br>• Analytical Dashboards<br>• Historical RCA Queries")]
    end

    Client_Layer --> Edge_Gateway
    Edge_Gateway --> RateLimiter --> AuthMiddleware --> LB
    LB --> FastAPI_1 & FastAPI_2 & FastAPI_N

    FastAPI_1 & FastAPI_2 & FastAPI_N <-->|"1. Cache-Aside Check"| RedisCluster
    FastAPI_1 & FastAPI_2 & FastAPI_N <-->|"2. Read/Write Miss"| PGMaster
    FastAPI_1 & FastAPI_2 & FastAPI_N -->|"3. Produce Incident Job"| StreamsQueue

    StreamsQueue -->|"Consumer Group Fetch"| Worker1 & Worker2 & WorkerN
    Worker1 & Worker2 & WorkerN --> AIEngine
    Worker1 & Worker2 & WorkerN -.->|"Max Retries Exceeded"| DLQ
    Worker1 & Worker2 & WorkerN -->|"4. Persist Diagnosis (ACID)"| PGMaster
    Worker1 & Worker2 & WorkerN -->|"5. Invalidate Incident Cache"| RedisCluster
    PGMaster -.->|"Async WAL Streaming"| PGReplica
```

---

## 4. Deep Dive into Architectural Components

### 1. API Gateway & Edge Layer
- **Reverse Proxy & SSL Termination:** Nginx terminates TLS connections.
- **Rate Limiting:** Protects ingestion endpoints using a **Token Bucket** algorithm (e.g. 5,000 requests/sec per client IP).
- **Authentication:** Validates 32-byte opaque session tokens stored in Redis with 24-hour sliding TTL.

### 2. Stateless Application Tier
- Horizontally scalable FastAPI pods.
- Zero local state: If a container crashes, the load balancer reroutes traffic to healthy pods with zero data loss.
- **Fast Response Time:** When an alert or incident webhook arrives (`POST /api/incidents`), it:
  1. Writes the incident and pending event to PostgreSQL in **one atomic ACID transaction**.
  2. Publishes the job to Redis Streams.
  3. Returns HTTP `201 Created` in $< 30\text{ms}$.

### 3. Decoupled Asynchronous Processing (Producer-Consumer)
- Diagnosing root causes using Bayesian Dirichlet-Multinomial likelihoods and multi-agent LLM reasoning takes $1\text{ to }3\text{ seconds}$.
- Running this synchronously on the web request path would cause connection timeouts and thread pool exhaustion.
- **Solution:** Asynchronous job stream using Redis Streams / Message Broker. Background workers pull jobs using **Consumer Groups**, distributing workload evenly across all worker instances.

### 4. Distributed Caching (Cache-Aside Pattern)
- Live incidents are read frequently by operators and monitoring dashboards.
- Implements the **Cache-Aside (Lazy Loading)** pattern:
  - Cache Hit: $O(1)$ response from Redis.
  - Cache Miss: Read from PostgreSQL B+ Tree index, write to Redis with a 300s TTL.
  - On Incident Mutation: Application invalidates the Redis cache key inside the update transaction.

### 5. Primary-Replica PostgreSQL Database
- **Primary (Master):** Handles all write mutations (`INSERT`, `UPDATE`, `DELETE`) with strict **Two-Phase Locking (Strict 2PL)** row locks (`SELECT ... FOR UPDATE`), guaranteeing that two automated remediation agents never run conflicting actions on the same incident.
- **Read Replicas:** Serve read-heavy reporting queries, historical trend analytics, and audit log inspections.

---

## 5. CAP Theorem & PACELC Trade-offs

| Subsystem | CAP Classification | Justification |
|---|---|---|
| **Incident Lifecycle & Remediation** | **CP (Consistency & Partition Tolerance)** | We cannot tolerate split-brain remediation or conflicting pod rollbacks. Transactions enforce strict ACID and row locks. If the database master is partitioned, updates fail safely rather than executing corrupted actions. |
| **Telemetry Ingestion Stream** | **AP (Availability & Partition Tolerance)** | Monitoring data must never drop incoming spans/metrics. Telemetry buffers locally in memory or Redis and eventually reconciles with the database. |

---

## 6. Failure Modes & Mitigations

1. **Worker Crash during RCA:**
   - If a worker crashes mid-diagnosis, its job acknowledgement is never sent to Redis Streams.
   - The consumer group automatically redelivers the message to a surviving worker after the claim lease expires (**At-Least-Once Delivery**).
   - The worker records an `idempotency_key` in `processed_events`, ensuring diagnosis is never duplicated.
2. **Database Master Failure:**
   - PostgreSQL streaming replication ensures the Read Replica has an up-to-date WAL log.
   - Automatic failover promotes the replica to the new primary within seconds.
3. **Poison Pill Message:**
   - If a corrupted telemetry payload causes a worker exception, it is retried up to 5 times with exponential backoff before being safely routed to the **Dead Letter Queue (DLQ)**, preventing worker crashes.
