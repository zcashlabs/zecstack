# zecstack

Use this Helm chart to run a Zcash wallet server on Kubernetes.

Run ztreamer with an embedded Zakura node or a separate node. Add PIR services, snapshot restore, TLS ingress, Prometheus, and Grafana as needed.

The PIR publisher runs in the pod of the Zakura node: the ztreamer pod with an embedded node (`mode: direct`), or the Zakura pod (`mode: remote`). To move a remote-mode release to direct mode without a copy of the node state, set `zakura.storage.existingClaim` to the Zakura volume of that release (see `values.yaml`).

See the [chart values](charts/zecstack/values.yaml), [examples](examples), and [development instructions](DEVELOPMENT.md).

## Regions

Run one release per region in one namespace:

- [`region-pir.yaml`](examples/region-pir.yaml): the region with PIR.
- [`region-backend.yaml`](examples/region-backend.yaml): a region without PIR. Its hosts send PIR to the PIR region.
- [`monitoring.yaml`](examples/monitoring.yaml): a release with only Prometheus, Grafana and Alertmanager for all regions. Six dashboards (overview, wallet traffic, Zakura, ztreamer, PIR, hosts and pods). Set `monitoring.cluster.enabled` for host, container and pod metrics (see `values.yaml`).

Each region serves its own name and a shared name (`hosts`). A GeoDNS service sends the shared name to the nearest region that passes its `/health` check. Set `failover.enabled` in each region. Traefik sends wallet gRPC to the ztreamer on the node that got the request. When it fails, Traefik sends the request to a ready ztreamer in another region. Traefik must allow ExternalName Services (`providers.kubernetesCRD.allowExternalNameServices: true`); the failover health check uses one. Set `freshness.enabled` too: the ztreamer pod is then ready only while its gRPC health is SERVING (served tip at most `freshness.maxTipAge` old, node reachable). `/health` gives 503 when the ztreamer on the node is not ready (Traefik `allowEmptyServices`, the k3s default).
