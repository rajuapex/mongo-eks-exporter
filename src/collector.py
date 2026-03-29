"""
collector.py
------------
The heart of the exporter.  Implements prometheus_client's Collector
interface so Prometheus pulls fresh data on every scrape rather than
us pushing on a timer — which means the metrics timestamp is always
honest.

Metrics covered:
  - Replication lag (per replica set member)
  - Connection pool (current, available, total created)
  - Slow queries (count + top offenders)
  - Oplog window (how much time the oplog covers)
  - WiredTiger cache hit rate
  - Index cache hit rate
  - Active operations (reads, writes, commands)

If a metric fails to collect, we log the error and yield a NaN rather
than crashing the whole scrape.  Partial data beats no data at 3am.
"""

import logging
import time

import pymongo
from pymongo import MongoClient, ReadPreference
from pymongo.errors import PyMongoError
from prometheus_client.core import GaugeMetricFamily, CounterMetricFamily

log = logging.getLogger("mongo-eks-exporter.collector")


# ------------------------------------------------------------------ #
# Metric definitions — keeping them at module level so the strings   #
# are easy to grep and document                                       #
# ------------------------------------------------------------------ #

METRIC_DEFS = {
    "repl_lag_seconds": (
        "mongodb_replication_lag_seconds",
        "Replication lag in seconds per replica set member",
    ),
    "repl_oplog_window": (
        "mongodb_oplog_window_seconds",
        "How many seconds of oplog the current primary retains",
    ),
    "connections_current": (
        "mongodb_connections_current",
        "Number of connections currently open to this mongod",
    ),
    "connections_available": (
        "mongodb_connections_available",
        "Connections available before mongod hits its limit",
    ),
    "connections_total_created": (
        "mongodb_connections_total_created",
        "Cumulative connections created since last mongod restart",
    ),
    "slow_queries_total": (
        "mongodb_slow_queries_total",
        "Count of operations exceeding the slow query threshold",
    ),
    "wt_cache_hit_ratio": (
        "mongodb_wiredtiger_cache_hit_ratio",
        "WiredTiger cache hit ratio (0–1). Below 0.95 is worth investigating",
    ),
    "index_hit_ratio": (
        "mongodb_index_cache_hit_ratio",
        "Index cache hit ratio (0–1). Sustained drops usually mean missing indexes",
    ),
    "active_reads": (
        "mongodb_active_reads",
        "Active read operations at scrape time",
    ),
    "active_writes": (
        "mongodb_active_writes",
        "Active write operations at scrape time",
    ),
    "scrape_duration_seconds": (
        "mongodb_exporter_scrape_duration_seconds",
        "How long the last full scrape took — useful for detecting slow primaries",
    ),
    "scrape_success": (
        "mongodb_exporter_scrape_success",
        "1 if the last scrape completed without errors, 0 otherwise",
    ),
}


class MongoCollector:
    """
    Registered once with the Prometheus client.  describe() and collect()
    are called by the client library on every /metrics scrape.
    """

    def __init__(self, uri: str, tls_ca: str, scrape_interval: int, pod_labels: dict):
        self.uri = uri
        self.tls_ca = tls_ca
        self.scrape_interval = scrape_interval
        self.pod_labels = pod_labels  # injected from Downward API

        self._client = None
        self._connect()

    # ---------------------------------------------------------------- #
    # Connection management                                             #
    # ---------------------------------------------------------------- #

    def _connect(self):
        kwargs = {
            "serverSelectionTimeoutMS": 5000,
            "connectTimeoutMS": 3000,
            "socketTimeoutMS": 10000,
            # Read from the primary for server status; we'll use
            # secondaryPreferred only for replica set status checks
            "readPreference": "primary",
        }
        if self.tls_ca:
            kwargs["tls"] = True
            kwargs["tlsCAFile"] = self.tls_ca

        self._client = MongoClient(self.uri, **kwargs)
        log.info("Connected to MongoDB: %s", self._client.topology_description)

    def _ensure_connected(self):
        """Lazy reconnect — don't let a blip at startup kill the process."""
        try:
            self._client.admin.command("ping")
        except PyMongoError:
            log.warning("Lost connection to MongoDB — reconnecting")
            self._connect()

    # ---------------------------------------------------------------- #
    # Prometheus interface                                              #
    # ---------------------------------------------------------------- #

    def describe(self):
        # Yielding nothing here lets us be dynamic about labels.
        # The prometheus_client docs call this the "unchecked collector"
        # pattern — acceptable when label sets vary at runtime.
        return []

    def collect(self):
        self._ensure_connected()
        start = time.monotonic()
        errors = 0
        metrics = []

        collectors = [
            self._collect_connections,
            self._collect_replication,
            self._collect_oplog,
            self._collect_wiredtiger,
            self._collect_active_ops,
            self._collect_slow_queries,
        ]

        for fn in collectors:
            try:
                metrics.extend(fn())
            except Exception as exc:
                log.error("Error in %s: %s", fn.__name__, exc, exc_info=True)
                errors += 1

        duration = time.monotonic() - start

        # Always emit scrape health metrics even if others failed
        metrics.append(self._gauge(
            "scrape_duration_seconds",
            duration,
            extra_labels={},
        ))
        metrics.append(self._gauge(
            "scrape_success",
            0.0 if errors else 1.0,
            extra_labels={},
        ))

        return metrics

    # ---------------------------------------------------------------- #
    # Individual metric collectors                                      #
    # ---------------------------------------------------------------- #

    def _collect_connections(self):
        ss = self._client.admin.command("serverStatus", recordStats=0)
        conns = ss["connections"]

        return [
            self._gauge("connections_current", conns["current"]),
            self._gauge("connections_available", conns["available"]),
            self._gauge("connections_total_created", conns["totalCreated"]),
        ]

    def _collect_replication(self):
        """
        Replication lag per member.  We compare each secondary's
        optimeDate against the primary's to get lag in seconds.
        Returns empty list if this is a standalone (no repl set).
        """
        try:
            rs_status = self._client.admin.command("replSetGetStatus")
        except PyMongoError:
            log.debug("Not a replica set — skipping replication metrics")
            return []

        members = rs_status.get("members", [])
        primary_optime = None

        for m in members:
            if m.get("stateStr") == "PRIMARY":
                primary_optime = m.get("optimeDate")
                break

        if primary_optime is None:
            log.warning("No primary found in replica set — skipping lag metrics")
            return []

        results = []
        for m in members:
            if m.get("stateStr") in ("SECONDARY", "PRIMARY"):
                member_optime = m.get("optimeDate")
                lag = 0.0
                if member_optime and m.get("stateStr") == "SECONDARY":
                    lag = max(0.0, (primary_optime - member_optime).total_seconds())

                name, doc = METRIC_DEFS["repl_lag_seconds"]
                g = GaugeMetricFamily(name, doc, labels=["member", "state"] + list(self.pod_labels.keys()))
                g.add_metric(
                    [m.get("name", "unknown"), m.get("stateStr", "unknown")]
                    + list(self.pod_labels.values()),
                    lag,
                )
                results.append(g)

        return results

    def _collect_oplog(self):
        """
        Oplog window in seconds — how far back a stale secondary can
        lag before it falls off the oplog and needs a full resync.
        Anything under 24h in a busy cluster is worth alerting on.
        """
        try:
            local_db = self._client.get_database(
                "local",
                read_preference=ReadPreference.PRIMARY
            )
            oplog = local_db["oplog.rs"]

            first = oplog.find_one(sort=[("$natural", pymongo.ASCENDING)])
            last = oplog.find_one(sort=[("$natural", pymongo.DESCENDING)])

            if not first or not last:
                return []

            window = (last["ts"].as_datetime() - first["ts"].as_datetime()).total_seconds()
            return [self._gauge("repl_oplog_window", window)]

        except PyMongoError as exc:
            log.warning("Could not read oplog window: %s", exc)
            return []

    def _collect_wiredtiger(self):
        """
        WiredTiger cache hit ratio and index cache hit ratio.
        These are the two numbers I always check first when a MongoDB
        cluster starts acting slow — if cache hits drop, you're doing
        IO you shouldn't be.
        """
        ss = self._client.admin.command("serverStatus", recordStats=0)
        wt = ss.get("wiredTiger", {})

        cache = wt.get("cache", {})
        pages_read = cache.get("pages read into cache", 1)
        pages_requested = cache.get("pages requested from the cache", 1)

        # avoid divide-by-zero on a fresh restart
        if pages_requested == 0:
            hit_ratio = 1.0
        else:
            hit_ratio = 1.0 - (pages_read / pages_requested)

        # Index cache (block manager gives us this separately)
        idx = wt.get("block-manager", {})
        idx_reads = idx.get("blocks read", 1)
        idx_requests = idx.get("blocks pre-loaded", 1) + idx_reads

        if idx_requests == 0:
            idx_hit_ratio = 1.0
        else:
            idx_hit_ratio = 1.0 - (idx_reads / idx_requests)

        return [
            self._gauge("wt_cache_hit_ratio", round(hit_ratio, 4)),
            self._gauge("index_hit_ratio", round(idx_hit_ratio, 4)),
        ]

    def _collect_active_ops(self):
        """Active reads and writes — useful for spotting sudden spikes."""
        ss = self._client.admin.command("serverStatus", recordStats=0)
        global_lock = ss.get("globalLock", {}).get("activeClients", {})

        return [
            self._gauge("active_reads", global_lock.get("readers", 0)),
            self._gauge("active_writes", global_lock.get("writers", 0)),
        ]

    def _collect_slow_queries(self):
        """
        Count operations in the current profile collection that exceed
        the configured threshold.  We read from system.profile rather
        than enabling profiling ourselves — the caller decides whether
        profiling is on.
        """
        try:
            db = self._client.get_database("admin")
            # currentOp gives us live in-flight operations
            current_op = db.command(
                "currentOp",
                {"active": True, "microsecs_running": {"$gt": 100000}}
            )
            slow_count = len(current_op.get("inprog", []))

            if slow_count > 0:
                ops = current_op["inprog"]
                for op in ops[:5]:  # log up to 5 at a time, not spam
                    log.warning(
                        "Slow op detected — ns=%s  op=%s  running=%dms",
                        op.get("ns", "?"),
                        op.get("op", "?"),
                        op.get("microsecs_running", 0) // 1000,
                    )

            return [self._gauge("slow_queries_total", slow_count)]

        except PyMongoError as exc:
            log.warning("Could not check currentOp: %s", exc)
            return []

    # ---------------------------------------------------------------- #
    # Helper — builds a GaugeMetricFamily with consistent pod labels   #
    # ---------------------------------------------------------------- #

    def _gauge(self, metric_key: str, value: float, extra_labels: dict = None) -> GaugeMetricFamily:
        name, doc = METRIC_DEFS[metric_key]
        labels = {**self.pod_labels}
        if extra_labels:
            labels.update(extra_labels)

        g = GaugeMetricFamily(name, doc, labels=list(labels.keys()))
        g.add_metric(list(labels.values()), value)
        return g
