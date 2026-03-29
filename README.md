# mongo-eks-exporter

A Prometheus exporter for MongoDB running inside Amazon EKS.

I built this after spending too many late nights correlating replication
lag spikes, connection pool exhaustion, and slow query logs across three
different dashboards. This ties them into a single Prometheus scrape
target with pod-level label enrichment from the Kubernetes Downward API,
so you always know *which* pod, node, and cluster a metric came from.

---

## Metrics exposed

| Metric | Description |
|---|---|
| `mongodb_replication_lag_seconds` | Lag per replica set member vs primary |
| `mongodb_oplog_window_seconds` | How much history the oplog retains |
| `mongodb_connections_current` | Open connections right now |
| `mongodb_connections_available` | Connections before hitting the limit |
| `mongodb_connections_total_created` | Cumulative connections since restart |
| `mongodb_slow_queries_total` | In-flight ops exceeding threshold |
| `mongodb_wiredtiger_cache_hit_ratio` | WT cache efficiency (0–1) |
| `mongodb_index_cache_hit_ratio` | Index cache efficiency (0–1) |
| `mongodb_active_reads` | Active read ops at scrape time |
| `mongodb_active_writes` | Active write ops at scrape time |
| `mongodb_exporter_scrape_duration_seconds` | How long the scrape took |
| `mongodb_exporter_scrape_success` | 1 = clean scrape, 0 = partial failure |

Every metric carries these labels from the Kubernetes Downward API:
`pod_name`, `namespace`, `node_name`, `cluster`

---

## Quick start

### Running locally (against a local MongoDB)

```bash
git clone https://github.com/rajuapex/mongo-eks-exporter.git
cd mongo-eks-exporter

pip install -r requirements.txt

export MONGO_URI="mongodb://localhost:27017/"
export EXPORTER_PORT=9216
export SCRAPE_INTERVAL_SECONDS=30

python src/exporter.py
```

Then visit `http://localhost:9216/metrics`.

---

### Deploying to EKS

1. **Update the Secret** in `k8s/deployment.yaml` with your real connection string,
   or better — populate it via [External Secrets Operator](https://external-secrets.io/)
   backed by AWS Secrets Manager:

   ```yaml
   MONGO_URI: "mongodb://exporter:yourpassword@mongo-headless:27017/?replicaSet=rs0&authSource=admin"
   ```

2. **Apply the manifests:**

   ```bash
   kubectl apply -f k8s/deployment.yaml
   ```

3. **Verify the exporter is running:**

   ```bash
   kubectl -n monitoring get pods -l app=mongo-eks-exporter
   kubectl -n monitoring port-forward svc/mongo-eks-exporter 9216:9216
   curl http://localhost:9216/metrics | grep mongodb_
   ```

4. **If you're using kube-prometheus-stack**, the `ServiceMonitor` in the
   manifest will wire everything up automatically. Confirm Prometheus picked
   it up at `http://<prometheus>:9090/targets`.

---

## Configuration

All configuration is via environment variables — no config files to mount.

| Variable | Default | Description |
|---|---|---|
| `MONGO_URI` | *(required)* | MongoDB connection string — mount from a Secret |
| `EXPORTER_PORT` | `9216` | Port to expose `/metrics` on |
| `SCRAPE_INTERVAL_SECONDS` | `30` | How often to query MongoDB |
| `SLOW_QUERY_THRESHOLD_MS` | `100` | currentOp threshold for slow query logging |
| `LOG_SLOW_QUERIES` | `true` | Whether to log slow ops to stdout |
| `MONGO_TLS_CA_FILE` | *(unset)* | Path to CA cert if using TLS |
| `POD_NAME` | `unknown` | Injected by Downward API |
| `POD_NAMESPACE` | `unknown` | Injected by Downward API |
| `NODE_NAME` | `unknown` | Injected by Downward API |
| `CLUSTER_NAME` | `unknown` | Set manually in the Deployment env |

---

## Running tests

```bash
pip install pytest pytest-cov
pytest tests/ -v --cov=src --cov-report=term-missing
```

---

## MongoDB user permissions

The exporter needs a MongoDB user with minimal privileges.
Run this against your replica set primary:

```javascript
use admin
db.createUser({
  user: "exporter",
  pwd: "yourpassword",
  roles: [
    { role: "clusterMonitor", db: "admin" },
    { role: "read", db: "local" }   // for oplog window
  ]
})
```

`clusterMonitor` gives read-only access to `serverStatus`, `replSetGetStatus`,
and `currentOp`. Nothing more.

---

## Project layout

```
mongo-eks-exporter/
├── src/
│   ├── exporter.py       # Entry point — starts HTTP server, handles signals
│   ├── collector.py      # Prometheus collector — all MongoDB scraping logic
│   ├── k8s_context.py    # Kubernetes Downward API + K8s API integration
│   └── config.py         # Env-var based config loader
├── k8s/
│   └── deployment.yaml   # Namespace, RBAC, Deployment, Service, ServiceMonitor
├── tests/
│   └── test_collector.py # Unit tests (mocked pymongo)
├── .github/
│   └── workflows/
│       └── ci.yml        # Test + Docker build/push on merge to main
├── Dockerfile
├── requirements.txt
└── README.md
```

---

## Author

**Nagaraju Krishnappa** — Senior SRE  
[github.com/rajuapex](https://github.com/rajuapex)

Built from real production pain points. Feedback and PRs welcome.
