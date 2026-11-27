![zecstack by Zcash Labs](./brand/banner.svg)

# zecstack [![GitHub Actions][gha-badge]][gha] [![X][x-badge]][x]

[gha]: https://github.com/zcashlabs/zecstack/actions/workflows/check.yml
[gha-badge]: https://github.com/zcashlabs/zecstack/actions/workflows/check.yml/badge.svg?branch=main
[x]: https://x.com/zcashlabs
[x-badge]: https://img.shields.io/twitter/follow/zcashlabs

Use this Helm chart to run a Zcash wallet server on Kubernetes.

Run ztreamer with an embedded Zakura node or a separate node. Add PIR services, snapshot restore, TLS ingress, Prometheus, and Grafana as needed.

The PIR publisher runs in the pod of the Zakura node: the ztreamer pod with an embedded node (`mode: direct`), or the Zakura pod (`mode: remote`). To move a remote-mode release to direct mode without a copy of the node state, set `zakura.storage.existingClaim` to the Zakura volume of that release (see `values.yaml`).

See the [chart values](charts/zecstack/values.yaml), [examples](examples), and [development instructions](DEVELOPMENT.md).
Read what the chart records in [PRIVACY.md](PRIVACY.md), and how to report a security problem in [SECURITY.md](SECURITY.md).

## Architecture

### Pods

Select the mode with `mode`. In both modes, the PIR publisher runs in the pod of the Zakura node.

<img src="docs/diagrams/pods.svg" alt="Pods in direct mode and in remote mode" width="900">

### Regions and failover

Install one release for each region. Each node runs Traefik. A GeoDNS service sends the shared name to a healthy region.

<img src="docs/diagrams/regions-failover.svg" alt="A wallet reaches the nearest healthy region, with failover" width="900">

Traefik sends each request to the ztreamer on its node. When that ztreamer is not ready, gRPC goes to a ready ztreamer of another region, and `/health` gives 503.

<img src="docs/diagrams/node-routing.svg" alt="How one node routes wallet gRPC and /health" width="900">

With `freshness.enabled`, ztreamer is not ready while its served tip is old.

### PIR

One release serves PIR. Other regions send PIR paths to that release.

<img src="docs/diagrams/pir.svg" alt="The wallet PIR path" width="900">

### Monitoring

A release with only monitoring scrapes all region releases. Set `monitoring.scrapedBy` in each region release.

Each metric has the label `region`. The optional label `area` groups regions, for example by continent. Set `region` and `area` for each item of `monitoring.regions`, and label each node with `zecstack-region` and `zecstack-area`. The dashboards have the variables Area and Region, and an Areas table.

The overview dashboard has a map with one marker per region: green when ztreamer is ready, orange when an alert for the region fires, red when ztreamer is not ready. To put a region on the map, set `location` (`latitude`, `longitude`) in the release with monitoring, or in each item of `monitoring.regions`. The browser loads the map tiles from the internet.

<img src="docs/diagrams/monitoring.svg" alt="The monitoring release scrapes every region; only alerts leave the cluster" width="900">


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

<img src="docs/diagrams/remote-node.svg" alt="A small region keeps only an index and uses the node of a full region" width="900">

1. In the source release (`jp`), set `nodeRpc.clients: [tyo]`. Upgrade it. The chart adds the Service `jp-zecstack-rpc`. Zakura listens on all addresses. A NetworkPolicy admits port 8232 only from the ztreamer pods of the client releases. No Ingress uses the Service.
2. In the new release (`tyo`), set `mode: remote` and `remote.node.release: jp`. The release has no Zakura pod, volume, ConfigMap or Service. ztreamer reads `http://jp-zecstack-rpc:8232` and replicates its index from `jp-zecstack:9067`. Set `remote.replicateFrom` to use another source.
3. In the monitoring release, add the release to `monitoring.regions` with `mode: remote-external`. Prometheus then scrapes its ztreamer and adds no Zakura target.

Node RPC of the source has no authentication. Zakura makes a new RPC cookie at each start, so a cookie in another pod is not stable. Zakura has no fixed user or password option. Without cookie authentication, Zakura serves only its restricted method set; it includes all the methods that ztreamer remote mode calls. The NetworkPolicy is the access control. The PIR publisher keeps its admin RPC on loopback (`127.0.0.1:8231`) with the cookie.

## Snapshot restore

`snapshot.enabled` restores a Zakura archive into an empty node volume in an init container. Existing node data is never replaced.

With `snapshot.stream: true` (default), the init container downloads the archive with `snapshot.connections` parallel range requests and extracts it in the same pass. It checks the SHA-256 at the end. On a mismatch, it removes the staged data and fails. Peak disk: the node state only. An interrupted restore starts again from zero. Use 6 to 12 connections for a fast CDN.

Memory: the restore holds 2 ranges of 8 MiB for each connection. Measured peak RSS: 72 MiB at 1 connection, 152 MiB at 6, 314 MiB at 16 (`MemoryTests` in `tests/test_restore_snapshot.py`). The cgroup also counts the page cache of the extracted files. When `snapshot.resources` is empty, the chart sets the request to 128 MiB + 16 MiB per connection and the limit to that plus 896 MiB. If you set `snapshot.resources`, keep `limits.memory` at least that large.

With `snapshot.stream: false`, the init container downloads the full archive, checks it, then extracts it. An interrupted download continues. Peak disk: the archive and the state.
