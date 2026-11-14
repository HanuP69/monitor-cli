# NEXUS Operating Systems Interview Guide (Love Babbar One-Shot Mapped)

This guide maps every core topic taught in **Love Babbar's Operating System One-Shot** directly to production implementations in the NEXUS codebase. Use this during placement, FAANG, and product company interviews.

---

## 1. Quick Reference Architecture Mapping

| Love Babbar OS Topic | NEXUS Source File | Core Class / Function | Key Interview Concept |
|---|---|---|---|
| **Process Synchronization** | [`nexus/os_core/producer_consumer.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/producer_consumer.py) | `BoundedBuffer[T]` | Bounded buffer, counting semaphores (`empty`, `full`), binary semaphore (`mutex`). |
| **Readers-Writers Problem** | [`nexus/os_core/readers_writers.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/readers_writers.py) | `ReadWriteLock` | Shared ($S$) vs Exclusive ($X$) locks, writer-preference to prevent writer starvation. |
| **Deadlock Avoidance** | [`nexus/os_core/bankers_algorithm.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/bankers_algorithm.py) | `BankersAlgorithm` | Dijkstra's Banker's Algorithm, Safety State check, Safe Sequence detection $\langle P_0, \dots \rangle$. |
| **Memory Management (LRU)** | [`nexus/os_core/lru_cache.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/lru_cache.py) | `LRUCache[K, V]` | Page replacement algorithm, $O(1)$ `get` & `put` using Doubly Linked List + Hash Map. |
| **CPU Scheduling** | [`nexus/os_core/scheduler.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/scheduler.py) | `PriorityTaskScheduler` | Preemptive Priority Scheduling with dynamic **Aging** to prevent indefinite starvation. |
| **Processes vs Threads** | [`nexus/os_core/thread_pool.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/thread_pool.py) | `WorkerThreadPool` | Thread lifecycle, worker threads, shared vs thread-local memory, graceful shutdown. |

---

## 2. Topic 1: Process Synchronization & Classical Problems

### Interview Question: *"Explain the Producer-Consumer problem. How do you implement a bounded buffer using semaphores?"*

#### Theoretical Explanation (Love Babbar)
The Producer-Consumer (or Bounded Buffer) problem involves two classes of processes:
1. **Producer:** Generates data items and places them into a buffer of size $N$.
2. **Consumer:** Removes items from the buffer one by one.

**Synchronization Requirements:**
- Producer must wait if the buffer is **full** (`empty == 0`).
- Consumer must wait if the buffer is **empty** (`full == 0`).
- Mutual exclusion must be maintained on the buffer itself so concurrent access does not corrupt pointers or data.

**Standard Semaphores:**
- `empty = Semaphore(capacity)` (Counting Semaphore: tracks available vacant slots)
- `full = Semaphore(0)` (Counting Semaphore: tracks occupied slots)
- `mutex = Semaphore(1)` (Binary Semaphore: guards critical section)

#### Implementation in NEXUS
Found in [`nexus/os_core/producer_consumer.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/producer_consumer.py):
```python
class BoundedBuffer(Generic[T]):
    def __init__(self, capacity: int = 16):
        self.capacity = capacity
        self._buffer: Deque[T] = deque(maxlen=capacity)
        self.empty = threading.Semaphore(capacity)  # Free slots
        self.full = threading.Semaphore(0)          # Filled slots
        self.mutex = threading.Semaphore(1)        # Binary lock

    def put(self, item: T, timeout: float | None = None) -> bool:
        self.empty.acquire()       # Wait for an empty slot
        self.mutex.acquire()       # Lock critical section
        try:
            self._buffer.append(item)
        finally:
            self.mutex.release()   # Unlock
        self.full.release()        # Signal consumer that item is ready
        return True

    def get(self, timeout: float | None = None) -> T:
        self.full.acquire()        # Wait until at least 1 item is produced
        self.mutex.acquire()       # Lock critical section
        try:
            item = self._buffer.popleft()
        finally:
            self.mutex.release()   # Unlock
        self.empty.release()       # Signal producer that slot is free
        return item
```
**Used in NEXUS Runtime:** [`nexus/worker.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/worker.py) buffers incoming telemetry tasks using `BoundedBuffer(capacity=1024)`.

---

## 3. Topic 2: Readers-Writers Problem & Starvation Prevention

### Interview Question: *"What is the Readers-Writers problem? How do you prevent writer starvation?"*

#### Theoretical Explanation (Love Babbar)
- Multiple reader threads can read shared data concurrently without conflict (Shared Lock $S$).
- A writer thread requires exclusive access (Exclusive Lock $X$). No readers or other writers can be active.
- **Writer Starvation Problem:** If readers keep arriving while a reader is reading, the writer could wait indefinitely.
- **Solution:** Implement **Writer-Priority Readers-Writers Lock**. When a writer is waiting (`_writers_waiting > 0`), incoming readers are blocked until the writer gets the lock and finishes!

#### Implementation in NEXUS
Found in [`nexus/os_core/readers_writers.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/readers_writers.py):
```python
class ReadWriteLock:
    def __init__(self):
        self._condition = threading.Condition()
        self._readers = 0
        self._writer = False
        self._writers_waiting = 0

    def acquire_read(self):
        with self._condition:
            # Block readers if a writer is writing OR waiting!
            while self._writer or self._writers_waiting > 0:
                self._condition.wait()
            self._readers += 1

    def acquire_write(self):
        with self._condition:
            self._writers_waiting += 1
            while self._readers > 0 or self._writer:
                self._condition.wait()
            self._writers_waiting = max(0, self._writers_waiting - 1)
            self._writer = True
```
**Used in NEXUS Runtime:** In [`nexus/worker.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/worker.py) to protect the incident registry while allowing high-throughput concurrent reads.

---

## 4. Topic 3: Deadlock Avoidance (Banker's Algorithm)

### Interview Question: *"What are the 4 conditions of deadlock? Explain Banker's Algorithm."*

#### 4 Necessary Conditions for Deadlock (Coffman Conditions)
1. **Mutual Exclusion:** Resources cannot be shared simultaneously.
2. **Hold and Wait:** A process holds at least one resource and waits for another.
3. **No Preemption:** Resources cannot be forcibly taken away.
4. **Circular Wait:** Closed chain of processes where each waits for a resource held by the next.

#### Banker's Algorithm (Dijkstra)
Banker's algorithm avoids deadlocks by testing for **Safe State** before granting any resource request:
$$\text{Need}[i][j] = \text{Max}[i][j] - \text{Allocation}[i][j]$$
A state is safe if there exists an execution sequence $\langle P_0, P_1, \dots, P_{n-1} \rangle$ where every process's remaining need can be satisfied by current $\text{Available} + \sum \text{Allocation}_{\text{completed}}$.

#### Implementation in NEXUS
Found in [`nexus/os_core/bankers_algorithm.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/bankers_algorithm.py):
```python
class BankersAlgorithm:
    def is_safe(self) -> bool:
        work = list(self.available)
        finish = [False] * self.processes
        safe_sequence = []

        while len(safe_sequence) < self.processes:
            found = False
            for p in range(self.processes):
                if not finish[p] and all(self.need[p][j] <= work[j] for j in range(self.resources)):
                    for j in range(self.resources):
                        work[j] += self.allocation[p][j]
                    finish[p] = True
                    safe_sequence.append(p)
                    found = True
                    break
            if not found:
                return False
        return True
```
**Used in NEXUS Runtime:** In [`nexus/executor.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/executor.py) before initiating invasive cluster remediation (e.g., pod restarts, memory scaling), ensuring system resources remain in a safe state!

---

## 5. Topic 4: Page Replacement & O(1) LRU Cache

### Interview Question: *"Why does OS use Page Replacement? How do you implement LRU Cache in O(1)?"*

#### Theoretical Explanation (Love Babbar)
When main memory (RAM) is full and a page fault occurs, the OS must choose a victim page to evict.
- **LRU (Least Recently Used):** Replaces the page that has not been referenced for the longest period.
- **Data Structure:** Hash Map (stores keys $\to$ node pointers for $O(1)$ lookup) + Doubly Linked List (maintains access order with head as MRU and tail as LRU for $O(1)$ update/eviction).

#### Implementation in NEXUS
Found in [`nexus/os_core/lru_cache.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/lru_cache.py):
```python
class LRUCache(Generic[K, V]):
    def __init__(self, capacity: int = 128):
        self.capacity = capacity
        self._map: dict[K, _Node] = {}
        self.head = _Node()  # MRU
        self.tail = _Node()  # LRU
        self.head.next = self.tail
        self.tail.prev = self.head

    def get(self, key: K) -> V | None:
        node = self._map.get(key)
        if not node:
            self.misses += 1
            return None
        self.hits += 1
        self._remove(node)
        self._add_front(node)  # Move to front as Most Recently Used
        return node.value
```

---

## 6. Topic 5: CPU Scheduling with Dynamic Aging

### Interview Question: *"How does Priority Scheduling work? What is starvation, and how does Aging solve it?"*

#### Theoretical Explanation (Love Babbar)
- In Priority CPU Scheduling, the CPU is allocated to the process with the highest priority (e.g. $P0 > P1 > P2 > P3$).
- **Starvation (Indefinite Blocking):** If high-priority processes continually arrive, low-priority processes may never execute.
- **Aging:** Gradual increase in priority of processes that wait in the system for long durations. Eventually, an aged low-priority task reaches P0 and gets CPU time!

#### Implementation in NEXUS
Found in [`nexus/os_core/scheduler.py`](file:///c:/Users/enup1/OneDrive/Desktop/monitor-cli-main/monitor-cli-main/nexus/os_core/scheduler.py):
```python
class ScheduledTask:
    def effective_priority(self, aging_interval: float = 5.0, max_boost: int = 3) -> int:
        boost = min(max_boost, int(self.age_seconds() // aging_interval))
        return max(0, self.base_priority - boost)
```
Tasks in `PriorityTaskScheduler` dynamically get promoted to higher priority queues over time.
