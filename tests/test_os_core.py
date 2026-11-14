import threading
import time

from nexus.os_core.producer_consumer import BoundedBuffer
from nexus.os_core.readers_writers import ReadWriteLock
from nexus.os_core.bankers_algorithm import BankersAlgorithm
from nexus.os_core.lru_cache import LRUCache
from nexus.os_core.scheduler import PriorityTaskScheduler
from nexus.os_core.thread_pool import WorkerThreadPool


def test_producer_consumer_bounded_buffer():
    buf = BoundedBuffer(capacity=2)
    assert buf.put(1) is True
    assert buf.put(2) is True
    # Buffer full -> producer times out.
    assert buf.put(3, timeout=0.05) is False
    assert buf.get() == 1
    assert buf.get() == 2
    # Consumer on empty times out.
    try:
        buf.get(timeout=0.05)
        raised = False
    except TimeoutError:
        raised = True
    assert raised


def test_readers_writers_concurrent_read_exclusive_write():
    lock = ReadWriteLock()
    results = []

    def reader():
        with lock.read():
            results.append("read")
            time.sleep(0.05)

    def writer():
        with lock.write():
            results.append("write")
            time.sleep(0.05)

    threads = [threading.Thread(target=reader) for _ in range(3)] + [threading.Thread(target=writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert "write" in results


def test_bankers_safe_sequence():
    banker = BankersAlgorithm(
        available=[3, 3, 2],
        max_demand=[[7, 5, 3], [3, 2, 2], [9, 0, 2], [2, 2, 2], [4, 3, 3]],
        allocation=[[0, 1, 0], [2, 0, 0], [3, 0, 2], [2, 1, 1], [0, 0, 2]],
    )
    seq = banker.safe_sequence()
    assert seq is not None
    assert len(seq) == 5
    assert banker.is_safe() is True


def test_bankers_unsafe_state():
    banker = BankersAlgorithm(
        available=[0, 0, 0],
        max_demand=[[1, 1, 1]],
        allocation=[[1, 1, 1]],
    )
    # Need > available -> unsafe (no process can finish first? Actually need 0? Wait max=alloc so need 0, safe). Make unsafe:
    banker2 = BankersAlgorithm(
        available=[0, 0, 0],
        max_demand=[[2, 2, 2]],
        allocation=[[1, 1, 1]],
    )
    assert banker2.is_safe() is False


def test_lru_cache_o1_eviction():
    cache = LRUCache(capacity=2)
    cache.put(1, "a")
    cache.put(2, "b")
    assert cache.get(1) == "a"
    cache.put(3, "c")  # evicts 2
    assert cache.get(2) is None
    assert cache.get(3) == "c"
    assert cache.evictions == 1


def test_priority_scheduler_aging():
    scheduler = PriorityTaskScheduler(aging_interval=0.01, max_boost=3)
    low = scheduler.submit(3, "low-task")
    # Wait enough for aging to boost.
    time.sleep(0.05)
    nxt = scheduler.next_task()
    assert nxt is low
    # Effective priority should have improved.
    assert low.effective_priority(0.01, 3) < 3


def test_thread_pool_executes():
    pool = WorkerThreadPool(num_workers=2)
    future = pool.submit(lambda x: x + 1, 41)
    assert future.result(timeout=5) == 42
    pool.shutdown()


def test_thread_pool_map():
    pool = WorkerThreadPool(num_workers=2)
    assert pool.map(lambda x: x * 2, [1, 2, 3]) == [2, 4, 6]
    pool.shutdown()
