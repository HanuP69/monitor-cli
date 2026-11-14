# NEXUS DBMS Interview Guide (Love Babbar One-Shot Mapped)

This guide maps every core topic taught in **Love Babbar's DBMS One-Shot** directly to production implementations in the NEXUS codebase. Use this during placement, FAANG, and product company interviews.

---

## 1. Quick Reference Architecture Mapping

| Love Babbar DBMS Topic | NEXUS Source File | Core Class / SQL | Key Interview Concept |
|---|---|---|---|
| **Relational Keys & Normalization** | [`nexus/db_core/schema_models.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/schema_models.py) & `db/schema.sql` | `INCIDENTS`, `SERVICES`, `Table` | Candidate Keys, Primary Keys, Foreign Keys, 1NF, 2NF, 3NF, BCNF. |
| **Transactions & ACID Properties** | [`nexus/db_core/transactions.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/transactions.py) | `transaction_scope`, `TransactionManager` | Atomicity (all-or-nothing rollback), Isolation levels (`READ COMMITTED`, `SERIALIZABLE`), WAL Durability. |
| **Concurrency Control (2PL)** | [`nexus/db_core/concurrency.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/concurrency.py) | `TwoPhaseLockingManager` | Two-Phase Locking (Growing vs Shrinking Phase), Strict 2PL with `SELECT ... FOR UPDATE` row locks. |
| **B+ Tree Indexing Architecture** | [`nexus/db_core/indexing.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/indexing.py) | `BTreeIndexDescriptor`, `explain_query` | B+ Tree vs BST, composite indexing, Index Scan vs Seq Scan in query planning. |
| **Distributed Caching (Cache-Aside)** | [`nexus/db_core/cache_aside.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/cache_aside.py) | `CacheAside` | Cache-Aside pattern (lazy load), Redis TTL, Cache Hit/Miss, Write-Invalidation. |

---

## 2. Topic 1: Database Normalization (1NF, 2NF, 3NF, BCNF)

### Interview Question: *"Explain 1NF, 2NF, 3NF, and BCNF with examples from your project."*

#### Theoretical Definitions (Love Babbar)
1. **1NF (First Normal Form):** Every cell in a table must contain **atomic values** (no composite or multi-valued attributes like comma-separated lists).
2. **2NF (Second Normal Form):** Must be in 1NF and have **no partial dependency**. All non-prime attributes must be fully functionally dependent on the primary key ($X \to Y$ where $X$ is candidate key, not a proper subset).
3. **3NF (Third Normal Form):** Must be in 2NF and have **no transitive dependency**. For every functional dependency $X \to Y$, either:
   - $X$ is a Super Key, OR
   - $Y$ is a Prime Attribute (part of a candidate key).
4. **BCNF (Boyce-Codd Normal Form):** Stricter than 3NF. For every non-trivial functional dependency $X \to Y$, $X$ must be a **Super Key**.

#### Implementation in NEXUS
Found in [`nexus/db_core/schema_models.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/schema_models.py):
- **1NF Enforcement:** Incident tags and evidence items are not stored as comma-separated text strings. Instead, normalized associative tables (`incident_tags`, `evidence`) store one atomic record per tag/evidence item with foreign keys pointing to `incidents.id`.
- **2NF & 3NF Enforcement:** If we placed `service_owner_email` or `service_port` directly in the `incidents` table:
  $$\text{incident\_id} \to \text{service\_id} \to \text{service\_owner\_email}$$
  This would cause a **transitive dependency** ($\text{incident\_id} \to \text{service\_owner\_email}$). If an incident is deleted, we might lose service details (**deletion anomaly**). If a service owner changes, we'd have to update every incident record (**update anomaly**).
  - **Resolution:** Separated into `services` table (`service_id -> name, host, port, owner`) and `incidents` table (`incident_id -> service_id, severity, status, detected_at`).

---

## 3. Topic 2: Transactions & ACID Properties

### Interview Question: *"What are the ACID properties? How does your system guarantee them?"*

#### The 4 ACID Properties (Love Babbar)
1. **Atomicity:** All operations within a transaction execute successfully, or none do (All-or-Nothing).
2. **Consistency:** Database transitions from one valid state to another, satisfying all schema constraints, foreign keys, and invariants.
3. **Isolation:** Concurrent transactions execute without interfering with one another.
4. **Durability:** Once committed, changes are permanent and survive system crashes (guaranteed by Write-Ahead Log - WAL).

#### Implementation in NEXUS
Found in [`nexus/db_core/transactions.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/transactions.py):
```python
class TransactionManager:
    @contextmanager
    def transaction(self, isolation_level: str = "READ COMMITTED"):
        conn = self.pool.getconn()
        try:
            conn.autocommit = False
            with conn.cursor() as cur:
                cur.execute(f"SET TRANSACTION ISOLATION LEVEL {isolation_level}")
            yield conn
            conn.commit()  # Atomicity & Durability
        except Exception:
            conn.rollback()  # Rollback on failure
            raise
        finally:
            self.pool.putconn(conn)
```
- When an incident is logged, the incident record, outbox event, and initial telemetry snapshot are committed in **one atomic transaction**. If outbox creation fails, incident insertion rolls back completely!

---

## 4. Topic 3: Concurrency Control & Two-Phase Locking (Strict 2PL)

### Interview Question: *"What is Two-Phase Locking (2PL)? How does Strict 2PL prevent cascading aborts?"*

#### Theoretical Explanation (Love Babbar)
- **Two-Phase Locking (2PL) Protocol:**
  - **Phase 1: Growing Phase:** Locks are acquired, but no locks can be released.
  - **Phase 2: Shrinking Phase:** Locks are released, but no new locks can be acquired.
- **Cascading Rollback Problem in Basic 2PL:** If transaction $T_1$ releases an Exclusive lock on item $A$ during its shrinking phase, and transaction $T_2$ reads item $A$, if $T_1$ subsequently aborts, $T_2$ must also abort!
- **Strict 2PL Solution:** All Exclusive locks ($X$-locks) acquired by a transaction must be **held until the transaction commits or aborts** (`COMMIT` or `ROLLBACK`).

#### Implementation in NEXUS
Found in [`nexus/db_core/concurrency.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/concurrency.py):
```python
def claim_incident_for_update(conn, incident_id: str):
    # Acquires an Exclusive Row Lock (X-Lock) on the incident row.
    # Other concurrent workers trying to claim the same incident will wait or skip.
    cur = conn.cursor()
    cur.execute(
        "SELECT * FROM incidents WHERE id = %s FOR UPDATE",
        (incident_id,)
    )
    return cur.fetchone()
```
Exclusive row lock is held until the end of the transaction, ensuring serializable incident resolution without double-processing.

---

## 5. Topic 4: Indexing & B+ Trees

### Interview Question: *"Why are B+ Trees used for database indexes instead of Binary Search Trees or Hash Tables?"*

#### Theoretical Explanation (Love Babbar)
1. **High Fan-Out:** B+ Trees have large branching factors (order $M \ge 100$), meaning tree height is typically $\le 3$ even for millions of records, minimizing expensive disk I/O operations.
2. **Range Queries:** Unlike Hash Indexes (which only support $O(1)$ equality lookups), all leaf nodes in a B+ Tree are **linked in a doubly-linked list**. Range queries (e.g. `WHERE timestamp BETWEEN t1 AND t2`) simply find the start leaf and traverse sequentially!
3. **Data Records at Leaves:** Non-leaf nodes only hold keys, allowing more index keys to fit inside each memory page buffer.

#### Implementation in NEXUS
Found in [`nexus/db_core/indexing.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/indexing.py):
Composite indexes are created in `db/schema.sql`:
```sql
CREATE INDEX idx_incidents_service_created ON incidents(service, detected_at DESC);
CREATE INDEX idx_telemetry_service_time ON metric_samples(service, timestamp DESC);
```
Query plan tests verify that filtering by service and date performs an **Index Scan** rather than a sequential table scan.

---

## 6. Topic 5: Cache-Aside Pattern with Redis

### Interview Question: *"Explain the Cache-Aside pattern. How do you handle cache invalidation?"*

#### Theoretical Explanation (Love Babbar / System Design)
In **Cache-Aside (Lazy Loading)**:
1. Application receives a read request.
2. Check Redis cache first.
   - **Cache Hit:** Return data immediately ($O(1)$ latency).
   - **Cache Miss:** Read data from PostgreSQL database ($O(\log N)$ via index), populate Redis with a TTL (e.g. 300s), and return data.
3. **Cache Invalidation on Mutation:** On update (`PATCH /api/incidents/:id`), update database inside an ACID transaction and **delete/invalidate** the cache key (`cache.delete(...)`).

#### Implementation in NEXUS
Found in [`nexus/db_core/cache_aside.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/db_core/cache_aside.py) and wired into [`nexus/api/incidents.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/api/incidents.py):
```python
# Read path in nexus/api/incidents.py
cached = _incident_cache.get(f"incident:{incident_id}")
if cached:
    return cached
# Cache miss -> Query DB
db_row = query_incident(incident_id)
_incident_cache.put(f"incident:{incident_id}", db_row)

# Mutation path in nexus/api/incidents.py
_incident_cache.delete(f"incident:{incident_id}")
update_incident_in_db(incident_id, status)
```
