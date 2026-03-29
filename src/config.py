"""
config.py
---------
Configuration is intentionally env-var driven so the same image works
across dev, staging, and prod without rebuilding.  Secrets (the URI)
come in via a Kubernetes Secret mounted as an env var — never baked
into the image or a ConfigMap.
"""

import os
import logging

log = logging.getLogger("mongo-eks-exporter.config")

DEFAULTS = {
    "port": 9216,
    "scrape_interval": 30,
    "slow_query_threshold_ms": 100,
    "log_slow_queries": True,
}


def load_config() -> dict:
    uri = os.environ.get("MONGO_URI")
    if not uri:
        raise EnvironmentError(
            "MONGO_URI is not set. Mount it from a Kubernetes Secret — "
            "do not hardcode it anywhere."
        )

    cfg = {
        "mongo_uri": uri,
        "port": int(os.environ.get("EXPORTER_PORT", DEFAULTS["port"])),
        "scrape_interval": int(
            os.environ.get("SCRAPE_INTERVAL_SECONDS", DEFAULTS["scrape_interval"])
        ),
        "slow_query_threshold_ms": int(
            os.environ.get("SLOW_QUERY_THRESHOLD_MS", DEFAULTS["slow_query_threshold_ms"])
        ),
        "log_slow_queries": os.environ.get("LOG_SLOW_QUERIES", "true").lower() == "true",
        "tls_ca_file": os.environ.get("MONGO_TLS_CA_FILE"),  # optional
    }

    log.info(
        "Config loaded — port=%d  scrape_interval=%ds  slow_query_ms=%d",
        cfg["port"],
        cfg["scrape_interval"],
        cfg["slow_query_threshold_ms"],
    )
    return cfg
