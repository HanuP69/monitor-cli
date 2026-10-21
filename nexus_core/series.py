"""Time-series bucketing for metric samples.

The baseline kept a rolling window of raw values in process memory, which
meant a restart lost every baseline and two workers held two different
baselines for the same metric (ADR 0001).

Here the durable representation is a *bucketed* series: one row per
(service, metric, bucket) holding count/min/max/mean/p50/p95. That is
enough to rebuild a robust baseline (the median of the bucket medians is a
robust centre), it bounds the row count, and it survives a restart because
it lives in PostgreSQL.

The bucket p50 series is what baselines are computed over. Raw per-request
detail belongs in `spans`, not here — a metric label must never carry a
trace id or request id, because that is how a Prometheus-style store
explodes (ADR 0007).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

__all__ = ["Bucket", "BucketAccumulator", "bucketize", "percentile"]


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile. `q` is in [0, 1]."""
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    position = q * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[int(position)]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


@dataclass
class Bucket:
    """The aggregate of every sample that fell into one time bucket."""

    bucket: float
    count: int = 0
    minimum: float | None = None
    maximum: float | None = None
    total: float = 0.0
    _values: list[float] = field(default_factory=list, repr=False)

    def add(self, value: float) -> None:
        value = float(value)
        self.count += 1
        self.total += value
        self._values.append(value)
        self.minimum = value if self.minimum is None else min(self.minimum, value)
        self.maximum = value if self.maximum is None else max(self.maximum, value)

    @property
    def mean(self) -> float:
        return self.total / self.count if self.count else 0.0

    @property
    def p50(self) -> float:
        return percentile(self._values, 0.50) if self._values else 0.0

    @property
    def p95(self) -> float:
        return percentile(self._values, 0.95) if self._values else 0.0

    def as_row(self) -> dict:
        return {
            "bucket": self.bucket,
            "count": self.count,
            "min": self.minimum,
            "max": self.maximum,
            "mean": self.mean,
            "p50": self.p50,
            "p95": self.p95,
        }


class BucketAccumulator:
    """Collects raw samples into time buckets.

    The bucket width is configurable because the right value depends on the
    scrape interval: a 1 s scraper with 10 s buckets still produces a
    useful p95, but a 1-minute scraper with 1 s buckets produces 60 rows
    that are all the same sample.
    """

    def __init__(self, bucket_seconds: float = 10.0):
        self.bucket_seconds = float(bucket_seconds)
        self._buckets: dict[int, Bucket] = {}

    def bucket_start(self, timestamp: float) -> int:
        """The start of the bucket containing `timestamp`."""
        if self.bucket_seconds <= 0:
            return int(timestamp)
        return int(timestamp // self.bucket_seconds) * int(self.bucket_seconds)

    def add(self, timestamp: float, value: float) -> Bucket:
        key = self.bucket_start(timestamp)
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = Bucket(bucket=float(key))
            self._buckets[key] = bucket
        bucket.add(value)
        return bucket

    def flush(self) -> list[Bucket]:
        """Return the accumulated buckets, oldest first, and reset."""
        rows = [self._buckets[key] for key in sorted(self._buckets)]
        self._buckets.clear()
        return rows

    def rows(self) -> list[dict]:
        return [bucket.as_row() for bucket in (self._buckets[key] for key in sorted(self._buckets))]


def bucketize(
    samples: Iterable[tuple[float, float]],
    bucket_seconds: float = 10.0,
) -> list[Bucket]:
    """Bucket a series of (timestamp, value) pairs."""
    accumulator = BucketAccumulator(bucket_seconds)
    for timestamp, value in samples:
        accumulator.add(timestamp, value)
    return accumulator.flush()
