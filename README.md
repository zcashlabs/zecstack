# zecstack

Use this Helm chart to run a Zcash wallet server on Kubernetes.

Run ztreamer with an embedded Zakura node or a separate node. Add PIR services, snapshot restore, TLS ingress, Prometheus, and Grafana as needed.

The PIR publisher runs in the pod of the Zakura node: the ztreamer pod with an embedded node (`mode: direct`), or the Zakura pod (`mode: remote`). To move a remote-mode release to direct mode without a copy of the node state, set `zakura.storage.existingClaim` to the Zakura volume of that release (see `values.yaml`).

See the [chart values](charts/zecstack/values.yaml), [examples](examples), and [development instructions](DEVELOPMENT.md).

## Architecture

### Pods

Select the mode with `mode`. In both modes, the PIR publisher runs in the pod of the Zakura node.

```mermaid
flowchart LR
  subgraph direct["mode: direct"]
    zt["ztreamer pod<br/>ztreamer + embedded Zakura"]
    pubd["PIR publisher<br/>sidecar, optional"]
    vd[("volume<br/>index + Zakura state")]
    zt --- vd
    pubd -- "admin RPC, loopback, cookie" --> zt
  end
  subgraph remote["mode: remote"]
    ztr["ztreamer pod"]
    zk["Zakura pod"]
    pubr["PIR publisher<br/>sidecar, optional"]
    vi[("volume<br/>index")]
    vz[("volume<br/>Zakura state")]
    ztr -- "JSON-RPC" --> zk
    ztr --- vi
    zk --- vz
    pubr -- "admin RPC, loopback, cookie" --> zk
  end
  snap["Zakura snapshot<br/>(optional restore)"] -. "init container" .-> vd
  snap -. "init container" .-> vz
  sig["signed ztreamer snapshot"] -. "index import" .-> ztr
```

### Regions and failover

Install one release for each region. Each node runs Traefik. A GeoDNS service sends the shared name to a healthy region.

```mermaid
flowchart LR
  w["Wallet"] -- "DNS: shared name" --> dns["GeoDNS<br/>health check: GET /health"]
  dns -- "nearest healthy region" --> ta
  subgraph a["Region A node"]
    ta["Traefik"] --> za["ztreamer"]
  end
  subgraph b["Region B node"]
    tb["Traefik"] --> zb["ztreamer"]
  end
  ta -. "local ztreamer not ready" .-> zb
```

Traefik sends each request to the ztreamer on its node. When that ztreamer is not ready, gRPC goes to a ready ztreamer of another region, and `/health` gives 503.

```mermaid
flowchart TD
  req["Request on a node"] --> path{"Path?"}
  path -- "CompactTxStreamer gRPC" --> g{"Local ztreamer ready?"}
  path -- "/health" --> h{"Local ztreamer ready?"}
  g -- "yes" --> local["Service REL-node<br/>(internalTrafficPolicy Local)"]
  g -- "no" --> any["Service REL-any<br/>(ready ztreamer of any region)"]
  h -- "yes" --> ok["200"]
  h -- "no" --> down["503<br/>(Service REL-down, no endpoints)"]
```

With `freshness.enabled`, ztreamer is not ready while its served tip is old.

### PIR

One release serves PIR. Other regions send PIR paths to that release.

```mermaid
flowchart LR
  node["Zakura node"] -- "admin RPC" --> pub["PIR publisher"]
  pub -- "publications<br/>HTTPS, private CA" --> q["PIR query"]
  pub -- "publications" --> ew["Enhance workers"]
  w["Wallet"] -- "PIR paths, on each host" --> q
  w -- "Enhance path" --> ei["Enhance ingress"] --> er["Enhance router"] --> ew
```

### Monitoring

A release with only monitoring scrapes all region releases. Set `monitoring.scrapedBy` in each region release.

Each metric has the label `region`. The optional label `area` groups regions, for example by continent. Set `region` and `area` for each item of `monitoring.regions`, and label each node with `zecstack-region` and `zecstack-area`. The dashboards have the variables Area and Region, and an Areas table.

The overview dashboard has a map with one marker per region: green when ztreamer is ready, orange when an alert for the region fires, red when ztreamer is not ready. To put a region on the map, set `location` (`latitude`, `longitude`) in the release with monitoring, or in each item of `monitoring.regions`. The browser loads the map tiles from the internet.

```mermaid
flowchart LR
  subgraph mon["Monitoring release"]
    prom["Prometheus"] --> graf["Grafana<br/>6 dashboards"]
    prom --> am["Alertmanager"]
  end
  am --> slack["Slack"]
  r1["Region releases:<br/>ztreamer, Zakura, PIR metrics"] --> prom
  r2["monitoring.cluster:<br/>node-exporter, kubelet,<br/>kube-state-metrics, Traefik"] --> prom
```


## Regions

Run one release per region in one namespace:

- [`region-pir.yaml`](examples/region-pir.yaml): the region with PIR.
- [`region-backend.yaml`](examples/region-backend.yaml): a region without PIR. Its hosts send PIR to the PIR region.
- [`monitoring.yaml`](examples/monitoring.yaml): a release with only Prometheus, Grafana and Alertmanager for all regions. Six dashboards (overview, wallet traffic, Zakura, ztreamer, PIR, hosts and pods). Set `monitoring.cluster.enabled` for host, container and pod metrics (see `values.yaml`).

Each region serves its own name and a shared name (`hosts`). A GeoDNS service sends the shared name to the nearest region that passes its `/health` check. Set `failover.enabled` in each region. Traefik sends wallet gRPC to the ztreamer on the node that got the request. When it fails, Traefik sends the request to a ready ztreamer in another region. Traefik must allow ExternalName Services (`providers.kubernetesCRD.allowExternalNameServices: true`); the failover health check uses one. Set `freshness.enabled` too: the ztreamer pod is then ready only while its gRPC health is SERVING (served tip at most `freshness.maxTipAge` old, node reachable). `/health` gives 503 when the ztreamer on the node is not ready (Traefik `allowEmptyServices`, the k3s default).
