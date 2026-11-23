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


### Logs

The chart keeps logs small, because a wallet user must stay private.

- One setting, `logs.level`, gives the log filter of ztreamer and of the PIR pods. The default is `warn`: a pod writes almost nothing until something fails. Use a filter in `RUST_LOG` syntax, for example `info` or `ztreamer=debug,warn`.
- A pod writes to its log file only. The chart sends no log to another service.
- The pods log no wallet address, no request and no client IP. Turn the Traefik access log off, because it holds the client IP and the path of each request. It is off in the Traefik default.


## Regions

Run one release per region in one namespace:

- [`region-pir.yaml`](examples/region-pir.yaml): the region with PIR.
- [`region-backend.yaml`](examples/region-backend.yaml): a region without PIR. Its hosts send PIR to the PIR region.
- [`region-remote-node.yaml`](examples/region-remote-node.yaml): a small region. ztreamer uses the node of another region. The server keeps only the index.
- [`monitoring.yaml`](examples/monitoring.yaml): a release with only Prometheus, Grafana and Alertmanager for all regions. Six dashboards (overview, wallet traffic, Zakura, ztreamer, PIR, hosts and pods). Set `monitoring.cluster.enabled` for host, container and pod metrics (see `values.yaml`).

Each region serves its own name and a shared name (`hosts`). A GeoDNS service sends the shared name to the nearest region that passes its `/health` check. Set `failover.enabled` in each region. Traefik sends wallet gRPC to the ztreamer on the node that got the request. When it fails, Traefik sends the request to a ready ztreamer in another region. Traefik must allow ExternalName Services (`providers.kubernetesCRD.allowExternalNameServices: true`); the failover health check uses one. Set `freshness.enabled` too: the ztreamer pod is then ready only while its gRPC health is SERVING (served tip at most `freshness.maxTipAge` old, node reachable). `/health` gives 503 when the ztreamer on the node is not ready (Traefik `allowEmptyServices`, the k3s default).

### Small regions with the node of another region

A small server can run ztreamer in remote mode with the embedded Zakura of another release in the namespace. The server keeps only the ztreamer index (about 18 GB on Mainnet). The pods talk over the cluster network.

```mermaid
flowchart LR
  subgraph jp["release jp (mode: direct)"]
    zj["ztreamer + embedded Zakura"]
  end
  subgraph tyo["release tyo (mode: remote)"]
    zt["ztreamer, index only"]
  end
  zt -- "JSON-RPC: jp-zecstack-rpc:8232" --> zj
  zt -- "index replication: jp-zecstack:9067" --> zj
```

1. In the source release (`jp`), set `nodeRpc.clients: [tyo]`. Upgrade it. The chart adds the Service `jp-zecstack-rpc`. Zakura listens on all addresses. A NetworkPolicy admits port 8232 only from the ztreamer pods of the client releases. No Ingress uses the Service.
2. In the new release (`tyo`), set `mode: remote` and `remote.node.release: jp`. The release has no Zakura pod, volume, ConfigMap or Service. ztreamer reads `http://jp-zecstack-rpc:8232` and replicates its index from `jp-zecstack:9067`. Set `remote.replicateFrom` to use another source.
3. In the monitoring release, add the release to `monitoring.regions` with `mode: remote-external`. Prometheus then scrapes its ztreamer and adds no Zakura target.

Node RPC of the source has no authentication. Zakura makes a new RPC cookie at each start, so a cookie in another pod is not stable. Zakura has no fixed user or password option. Without cookie authentication, Zakura serves only its restricted method set; it includes all the methods that ztreamer remote mode calls. The NetworkPolicy is the access control. The PIR publisher keeps its admin RPC on loopback (`127.0.0.1:8231`) with the cookie.

## Snapshot restore

`snapshot.enabled` restores a Zakura archive into an empty node volume in an init container. Existing node data is never replaced.

With `snapshot.stream: true` (default), the init container downloads the archive with `snapshot.connections` parallel range requests and extracts it in the same pass. It checks the SHA-256 at the end. On a mismatch, it removes the staged data and fails. Peak disk: the node state only. An interrupted restore starts again from zero. Use 6 to 12 connections for a fast CDN.

Memory: the restore holds 2 ranges of 8 MiB for each connection. Measured peak RSS: 72 MiB at 1 connection, 152 MiB at 6, 314 MiB at 16 (`MemoryTests` in `tests/test_restore_snapshot.py`). The cgroup also counts the page cache of the extracted files. When `snapshot.resources` is empty, the chart sets the request to 128 MiB + 16 MiB per connection and the limit to that plus 896 MiB. If you set `snapshot.resources`, keep `limits.memory` at least that large.

With `snapshot.stream: false`, the init container downloads the full archive, checks it, then extracts it. An interrupted download continues. Peak disk: the archive and the state.
