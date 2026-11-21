from __future__ import annotations

import pytest
from nexus_core.series import Bucket, BucketAccumulator, bucketize, percentile


def test_percentile_empty_and_single():
    assert percentile([], 0.5) == 0.0
    assert percentile([42.0], 0.5) == 42.0
    assert percentile([42.0], 0.99) == 42.0


def test_percentile_linear_interpolation():
    values = [10.0, 20.0, 30.0, 40.0, 50.0]
    assert percentile(values, 0.0) == 10.0
    assert percentile(values, 1.0) == 50.0
    assert percentile(values, 0.5) == 30.0
    assert percentile(values, 0.25) == 20.0
    assert percentile(values, 0.75) == 40.0


def test_bucket_statistics():
    b = Bucket(bucket=100.0)
    assert b.count == 0
    assert b.mean == 0.0
    assert b.p50 == 0.0
    assert b.p95 == 0.0

    b.add(10.0)
    b.add(20.0)
    b.add(30.0)
    assert b.count == 3
    assert b.minimum == 10.0
    assert b.maximum == 30.0
    assert b.mean == pytest.approx(20.0)
    assert b.p50 == pytest.approx(20.0)
    assert b.p95 == pytest.approx(29.0)

    row = b.as_row()
    assert row["bucket"] == 100.0
    assert row["count"] == 3
    assert row["min"] == 10.0
    assert row["max"] == 30.0


def test_bucket_accumulator():
    acc = BucketAccumulator(bucket_seconds=10.0)
    assert acc.bucket_start(14.5) == 10
    assert acc.bucket_start(20.0) == 20
    assert acc.bucket_start(29.9) == 20

    acc.add(12.0, 100.0)
    acc.add(15.0, 200.0)
    acc.add(25.0, 50.0)

    rows = acc.rows()
    assert len(rows) == 2
    assert rows[0]["bucket"] == 10.0
    assert rows[0]["count"] == 2
    assert rows[0]["mean"] == 150.0

    flushed = acc.flush()
    assert len(flushed) == 2
    assert acc.flush() == []


def test_bucketize_utility():
    samples = [
        (1.0, 10.0),
        (2.0, 20.0),
        (11.0, 30.0),
        (12.0, 40.0),
    ]
    buckets = bucketize(samples, bucket_seconds=10.0)
    assert len(buckets) == 2
    assert buckets[0].bucket == 0.0
    assert buckets[0].count == 2
    assert buckets[1].bucket == 10.0
    assert buckets[1].count == 2
