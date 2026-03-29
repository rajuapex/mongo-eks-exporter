"""
mongo-eks-exporter
------------------
Scrapes MongoDB internals and exposes them as Prometheus metrics.
Designed to run as a sidecar or standalone Deployment inside EKS.

I built this after spending too many late nights correlating slow query
logs with replication lag spikes and connection pool exhaustion — all
in separate tools. This ties them together in one scrape target.

Author: Nagaraju Krishnappa (https://github.com/rajuapex)
"""

import os
import sys
import time
import logging
import signal

from prometheus_client import start_http_server, REGISTRY
from collector import MongoCollector
from k8s_context import get_pod_labels
from config import load_config

# ------------------------------------------------------------------ #
# Logging — structured enough for Splunk/Fluentbit to parse cleanly   #
# ------------------------------------------------------------------ #
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("mongo-eks-exporter")


def handle_shutdown(signum, frame):
    """Graceful shutdown so Kubernetes doesn't log a messy exit."""
    log.info("Caught signal %s — shutting down cleanly", signum)
    sys.exit(0)


def register_collector(cfg, pod_labels):
    collector = MongoCollector(
        uri=cfg["mongo_uri"],
        tls_ca=cfg.get("tls_ca_file"),
        scrape_interval=cfg["scrape_interval"],
        pod_labels=pod_labels,
    )
    REGISTRY.register(collector)
    return collector


def run():
    cfg = load_config()

    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)

    # Pull pod metadata from the Downward API so every metric
    # automatically carries namespace, pod name, and node info.
    pod_labels = get_pod_labels()
    log.info("Running on pod: %s  namespace: %s",
             pod_labels.get("pod_name", "unknown"),
             pod_labels.get("namespace", "unknown"))

    collector = register_collector(cfg, pod_labels)

    port = cfg["port"]
    start_http_server(port)
    log.info("Prometheus metrics available on :%d/metrics", port)

    # Keep the process alive — the collector does its own timing.
    while True:
        time.sleep(cfg["scrape_interval"])
        log.debug("Heartbeat — scrape interval %ds", cfg["scrape_interval"])


if __name__ == "__main__":
    run()
