"""
k8s_context.py
--------------
Pulls pod identity from the Kubernetes Downward API.
When you're debugging a metric anomaly at 2am, you want to know
*which* pod and *which* node it came from without digging through
kubectl — so we bake those into every metric as labels.

The Downward API exposes these as env vars in the Deployment spec.
If they're not present (e.g. running locally), we fall back gracefully.
"""

import os
import logging

from kubernetes import client, config
from kubernetes.client.rest import ApiException

log = logging.getLogger("mongo-eks-exporter.k8s")


def get_pod_labels() -> dict:
    """
    Returns a dict of labels to attach to every Prometheus metric.
    Tries env vars first (Downward API), then falls back to the
    in-cluster Kubernetes API, then to safe defaults.
    """
    labels = {
        "pod_name": os.environ.get("POD_NAME", "unknown"),
        "namespace": os.environ.get("POD_NAMESPACE", "unknown"),
        "node_name": os.environ.get("NODE_NAME", "unknown"),
        "cluster": os.environ.get("CLUSTER_NAME", "unknown"),
    }

    # If all four came through from the Downward API, we're done.
    if all(v != "unknown" for v in labels.values()):
        log.info("Pod identity loaded from Downward API env vars")
        return labels

    # Fall back: try the in-cluster API (works when running inside EKS
    # with a service account that has get/list on pods).
    try:
        _enrich_from_k8s_api(labels)
    except Exception as exc:
        log.debug("Could not enrich labels from K8s API: %s", exc)

    return labels


def _enrich_from_k8s_api(labels: dict):
    """
    Best-effort enrichment from the Kubernetes API.
    We load in-cluster config when running inside EKS,
    or kubeconfig when running locally for development.
    """
    try:
        config.load_incluster_config()
        log.debug("Loaded in-cluster kubeconfig")
    except config.ConfigException:
        config.load_kube_config()
        log.debug("Loaded local kubeconfig (dev mode)")

    v1 = client.CoreV1Api()

    pod_name = labels.get("pod_name", "unknown")
    namespace = labels.get("namespace", "default")

    if pod_name == "unknown" or namespace == "unknown":
        return

    try:
        pod = v1.read_namespaced_pod(name=pod_name, namespace=namespace)
        labels["node_name"] = pod.spec.node_name or labels["node_name"]

        # Grab cluster name from node labels if available
        node = v1.read_node(name=labels["node_name"])
        cluster_tag = (node.metadata.labels or {}).get(
            "alpha.eksctl.io/cluster-name",
            labels.get("cluster", "unknown"),
        )
        labels["cluster"] = cluster_tag
        log.info("Enriched pod labels from K8s API — cluster=%s", cluster_tag)

    except ApiException as exc:
        log.warning("K8s API call failed (status=%s): %s", exc.status, exc.reason)


def list_mongo_pods(namespace: str, label_selector: str = "app=mongodb") -> list:
    """
    Utility function — returns a list of MongoDB pod names in the given
    namespace.  Useful if you want to extend this exporter to scrape
    multiple pods from a single process.
    """
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()

    v1 = client.CoreV1Api()
    pods = v1.list_namespaced_pod(namespace=namespace, label_selector=label_selector)
    names = [p.metadata.name for p in pods.items if p.status.phase == "Running"]
    log.info("Found %d running MongoDB pods in namespace %s", len(names), namespace)
    return names
