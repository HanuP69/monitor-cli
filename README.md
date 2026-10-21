# NEXUS: Autonomous Incident Intelligence & SRE Triage CLI

NEXUS is an autonomous Site Reliability Engineering (SRE) incident intelligence and root-cause analysis platform. It ingests high-frequency telemetry across distributed microservices via Redpanda (Kafka), correlates statistical anomalies using multi-agent state machines (LangGraph), grounds diagnostics in historical runbooks using vector retrieval (Qdrant), and calculates root-cause probabilities via Bayesian evidence fusion.

## Core Architectural Principle
LLM != Decision Maker. 
Math + Evidence + Topology = Decision. 
LLM = Natural Language Explanation Interface.

If the LLM or vector database experiences an outage, the system still detects, still diagnoses, and still dispatches mitigation. Only human-readable prose summaries degrade.

---

## Polyglot System Topology

```
+--------------------------------------------------------------------------+
|                           OPERATOR CLIENTS                               |
|                                                                          |
|   nexus auth login / register       nexus status                         |
|   nexus incidents                   nexus triage <id>                    |
|   nexus inject <scenario>           nexus evaluate --count 100           |
+------------------------------------+-------------------------------------+
                                     |
                                     | HTTP + Session Token
                                     v
+--------------------------------------------------------------------------+
|                    NODE.JS GATEWAY & SESSION DAEMON                      |
|                                                                          |
|   - Authentication: Salt + Scrypt hashing (MongoDB)                      |
|   - Stateful Sessions: Redis (Sliding 24h TTL, instant revocation)       |
|   - Service Registry & Incident State Machine                            |
+-------------------+----------------------------------+-------------------+
                    |                                  |
                    v                                  v
             +--------------+                   +--------------+
             |   MongoDB    |                   |    Redis     |
             |   Durable    |                   | Session Store|
             |   Storage    |                   | Locks/Dedupe |
             +--------------+                   +--------------+
                    ^                                  ^
                    |                                  |
        +===========+==================================+===========+
        |                    REDPANDA (KAFKA)                      |
        |        Topics: metric-events / system-events             |
        +===========================+==============================+
                                    |
                                    | Telemetry Stream
                                    v
+--------------------------------------------------------------------------+
|                 PYTHON AGENT ENGINE (FastAPI + LangGraph)                |
|                                                                          |
|   - Observation Layer: Z-Score (variance-floor), EWMA, Isolation Forest  |
|   - Multi-Agent Graph: Metric, Log, Dependency, and RAG Agents           |
|   - Vector Knowledge Base: Qdrant (Runbooks & Postmortems)               |
|   - Inference Engine: Grouped Bayesian Posterior Probability Updates     |
|   - Decision Policy: Confidence > 0.80 -> Automated Mitigation           |
+--------------------------------------------------------------------------+
```

---

## Quickstart

### 1. Start Infrastructure
```bash
docker compose up -d
```
Spins up:
- MongoDB (:27017)
- Redis (:6379)
- Redpanda Kafka (:9092)
- Qdrant Vector DB (:6333)

### 2. Start Gateway
```bash
cd backend/gateway
npm install
node index.js
```

### 3. Start Microservices & Traffic Generator
```bash
cd backend/services
npm install
node payment.js &
node inventory.js &
node order.js &
node simulator.js &
```

### 4. Start Python Agent Engine
```bash
cd agent-engine
python -m venv venv
.\venv\Scripts\pip install -r requirements.txt
.\venv\Scripts\python main.py
```

### 5. Run the CLI
```bash
cd cli
npm install

# Authenticate operator
node bin/nexus.js auth register admin@nexus.io admin123 "Lead SRE" --role ADMIN

# Check cluster topology mesh
node bin/nexus.js status

# Triage active incident
node bin/nexus.js triage INC-1001

# Inject chaos scenario
node bin/nexus.js inject REDIS_OVERLOAD

# Run 100-scenario automated chaos benchmark
node bin/nexus.js evaluate --count 100
```

---

## Experimental Benchmark Results

Benchmarked on simulated distributed microservice failure injections across 5 failure classes:

```
======================================================================
  EVALUATION EXPERIMENTAL RESULTS (100 RUNS)
======================================================================
  OVERALL ACCURACY:          100.0% [################]
  MEAN TIME TO DIAGNOSE:     21 ms
  AUTOMATIC RECOVERY RATE:   84.0%
----------------------------------------------------------------------
  FAILURE CLASS BREAKDOWN & RETRIEVAL RECALL
----------------------------------------------------------------------
  CLASS            RUNS   PRECISION   RECALL     F1-SCORE
  redis            20     100.0%      100.0%     100.0%
  mongodb          20     100.0%      100.0%     100.0%
  payment-service  20     100.0%      100.0%     100.0%
  traffic          20     100.0%      100.0%     100.0%
  memory_leak      20     100.0%      100.0%     100.0%
======================================================================
```
