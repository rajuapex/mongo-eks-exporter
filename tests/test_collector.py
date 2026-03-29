"""
tests/test_collector.py
-----------------------
Unit tests for the collector.  I'm mocking pymongo rather than spinning
up a real MongoDB — fast feedback matters more than integration coverage
at this layer.  Integration tests live in tests/integration/ and need
a real cluster.
"""

import pytest
from unittest.mock import MagicMock, patch, PropertyMock
from datetime import datetime, timezone, timedelta

# Patch the MongoClient before importing collector
with patch("pymongo.MongoClient"):
    from collector import MongoCollector


POD_LABELS = {
    "pod_name": "mongo-exporter-abc12",
    "namespace": "monitoring",
    "node_name": "ip-10-0-1-42.ec2.internal",
    "cluster": "prod-eks-cluster",
}


def make_collector():
    with patch("collector.MongoClient"):
        c = MongoCollector(
            uri="mongodb://localhost:27017",
            tls_ca=None,
            scrape_interval=30,
            pod_labels=POD_LABELS,
        )
    return c


def test_collect_connections_returns_three_metrics():
    c = make_collector()
    c._client = MagicMock()
    c._client.admin.command.return_value = {
        "connections": {
            "current": 42,
            "available": 958,
            "totalCreated": 10500,
        }
    }

    metrics = c._collect_connections()
    assert len(metrics) == 3

    names = [m.name for m in metrics]
    assert "mongodb_connections_current" in names
    assert "mongodb_connections_available" in names
    assert "mongodb_connections_total_created" in names


def test_replication_lag_calculated_correctly():
    c = make_collector()
    c._client = MagicMock()

    now = datetime.now(tz=timezone.utc)
    lag_seconds = 45

    c._client.admin.command.return_value = {
        "members": [
            {
                "name": "mongo-0:27017",
                "stateStr": "PRIMARY",
                "optimeDate": now,
            },
            {
                "name": "mongo-1:27017",
                "stateStr": "SECONDARY",
                "optimeDate": now - timedelta(seconds=lag_seconds),
            },
        ]
    }

    metrics = c._collect_replication()
    # One metric per member that is PRIMARY or SECONDARY
    assert len(metrics) == 2

    # Find the secondary metric and verify lag value
    secondary_metric = None
    for m in metrics:
        for sample in m.samples:
            if "SECONDARY" in sample.labels.get("state", ""):
                secondary_metric = sample
                break

    assert secondary_metric is not None
    assert secondary_metric.value == pytest.approx(lag_seconds, abs=1.0)


def test_wiredtiger_cache_hit_ratio_within_bounds():
    c = make_collector()
    c._client = MagicMock()
    c._client.admin.command.return_value = {
        "wiredTiger": {
            "cache": {
                "pages read into cache": 500,
                "pages requested from the cache": 10000,
            },
            "block-manager": {
                "blocks read": 100,
                "blocks pre-loaded": 9900,
            },
        }
    }

    metrics = c._collect_wiredtiger()
    assert len(metrics) == 2

    for m in metrics:
        for sample in m.samples:
            assert 0.0 <= sample.value <= 1.0, (
                f"{m.name} value {sample.value} is outside [0, 1]"
            )


def test_wiredtiger_no_divide_by_zero_on_fresh_restart():
    c = make_collector()
    c._client = MagicMock()
    c._client.admin.command.return_value = {
        "wiredTiger": {
            "cache": {
                "pages read into cache": 0,
                "pages requested from the cache": 0,
            },
            "block-manager": {
                "blocks read": 0,
                "blocks pre-loaded": 0,
            },
        }
    }
    # Should not raise
    metrics = c._collect_wiredtiger()
    assert len(metrics) == 2


def test_collect_returns_scrape_health_metrics_on_failure():
    """
    Even if every sub-collector explodes, we still want to see
    scrape_success=0 in Prometheus rather than an empty scrape.
    """
    c = make_collector()
    c._client = MagicMock()

    # Make _ensure_connected a no-op
    c._ensure_connected = MagicMock()

    # Make every sub-collector raise
    c._collect_connections = MagicMock(side_effect=Exception("boom"))
    c._collect_replication = MagicMock(side_effect=Exception("boom"))
    c._collect_oplog = MagicMock(side_effect=Exception("boom"))
    c._collect_wiredtiger = MagicMock(side_effect=Exception("boom"))
    c._collect_active_ops = MagicMock(side_effect=Exception("boom"))
    c._collect_slow_queries = MagicMock(side_effect=Exception("boom"))

    metrics = c.collect()
    names = [m.name for m in metrics]

    assert "mongodb_exporter_scrape_success" in names
    assert "mongodb_exporter_scrape_duration_seconds" in names

    for m in metrics:
        if m.name == "mongodb_exporter_scrape_success":
            for sample in m.samples:
                assert sample.value == 0.0


def test_active_ops_metric_names():
    c = make_collector()
    c._client = MagicMock()
    c._client.admin.command.return_value = {
        "globalLock": {
            "activeClients": {
                "readers": 3,
                "writers": 7,
            }
        }
    }

    metrics = c._collect_active_ops()
    names = [m.name for m in metrics]
    assert "mongodb_active_reads" in names
    assert "mongodb_active_writes" in names
