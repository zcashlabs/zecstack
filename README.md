![zecstack by Zcash Labs](./brand/banner.svg)

# zecstack [![GitHub Actions][gha-badge]][gha] [![X][x-badge]][x]

[gha]: https://github.com/zcashlabs/zecstack/actions/workflows/check.yml
[gha-badge]: https://github.com/zcashlabs/zecstack/actions/workflows/check.yml/badge.svg?branch=main
[x]: https://x.com/zcashlabs
[x-badge]: https://img.shields.io/twitter/follow/zcashlabs

A Helm chart for deploying a [Zcash](https://z.cash) light-wallet server stack on Kubernetes, maintained by [Zcash Labs](https://zcashlabs.com).

zecstack packages [ztreamer](https://github.com/zcashlabs/ztreamer) with an embedded or separate [Zakura](https://github.com/zakura-core/zakura) full node, along with optional Wallet PIR services, streamed snapshot restore, TLS ingress via Traefik and cert-manager, multi-region failover, and Prometheus/Grafana monitoring.

- **Configuration:** [chart values](charts/zecstack/values.yaml) and [example configs](examples)
- **Contributing & tests:** [DEVELOPMENT.md](DEVELOPMENT.md)
- **Policies:** [PRIVACY.md](PRIVACY.md) and [SECURITY.md](SECURITY.md)

## Quickstart

### Prerequisites

- Kubernetes 1.28+ with Traefik ingress (k3s bundles both Traefik and `local-path` storage out of the box)
- [`cert-manager`](https://cert-manager.io/) installed in the cluster for automatic Let's Encrypt TLS
- A DNS `A`/`AAAA` record pointing your hostname to the node's public IP (unless running with `ingress.enabled: false`)

### Container images

- **`ztreamer`:** Prebuilt multi-arch images (`linux/amd64` and `linux/arm64`, embedding Zakura 1.11.0) are published to GHCR at [`ghcr.io/zcashlabs/ztreamer`](https://github.com/zcashlabs/ztreamer/pkgs/container/ztreamer). The chart defaults `image.ref` to `ztreamer` v0.4.5 pinned by immutable digest, with `--pq-compact-support` (`pqCompactSupport: true`) and gRPC freshness health checks (`freshness.enabled: true`, `--max-tip-age 300`) enabled by default.
- **`zakura` (`mode: remote` only):** Official images are published on Docker Hub at [`zakuracore/zakura`](https://hub.docker.com/r/zakuracore/zakura/tags). The chart defaults `zakura.image.ref` to Zakura 1.11.0 pinned by immutable digest. In the default `direct` mode, Zakura runs embedded inside `ztreamer`, so no separate Zakura image is required.

### Install

1. Copy [`examples/single-node.yaml`](examples/single-node.yaml) to `my-values.yaml` and set `host` and (optionally) `acme.email` (override `image.ref` only if you want a custom build). On non-k3s clusters, set `storage.className` to your SSD/NVMe `StorageClass`.
2. Deploy the chart (leave `acme.environment: staging` on your first install to verify certificate issuance before switching to `production`):

   ```sh
   # From a local checkout
   make deps
   helm upgrade --install zecstack charts/zecstack \
     -n zecstack --create-namespace \
     -f my-values.yaml
   ```

   Tagged releases are also published as an OCI chart to GHCR:

   ```sh
   helm upgrade --install zecstack oci://ghcr.io/zcashlabs/charts/zecstack \
     -n zecstack --create-namespace \
     -f my-values.yaml
   ```

3. Verify pods, TLS certificate, health check, and gRPC endpoint:

   ```sh
   kubectl -n zecstack get pods,certificate
   curl -i -k https://lightwallet.example.com/health
   grpcurl -insecure lightwallet.example.com:443 cash.z.wallet.sdk.rpc.CompactTxStreamer/GetLightdInfo
   ```

   Once the staging certificate reports `Ready`, switch `acme.environment` to `production`, re-run `helm upgrade`, and drop `-k` / `-insecure`.

## Hardware and storage sizing

Recommended starting resources for Mainnet (leave headroom for Kubernetes/k3s and Linux page cache):

| Deployment | CPU | Memory | Storage | Notes |
| --- | --- | --- | --- | --- |
| Full region (`mode: direct`) | 4+ vCPU | 8+ GiB | 1 TiB NVMe | Single pod storing Zakura archive state + `ztreamer` index |
| Full region (`mode: remote`) | 4+ vCPU per pod | 8+ GiB per pod | 1 TiB Zakura + 100 GiB index | Separate `ztreamer` and Zakura StatefulSets; schedule independently |
| Index-only region (`remote.node`) | 1–2 vCPU | 2–4 GiB | 40 GiB SSD | ~18 GB `ztreamer` index only; shares another region's Zakura node |
| Monitoring (`examples/monitoring.yaml`) | 1–2 vCPU | 2+ GiB | 10 GiB Prometheus + 1 GiB Grafana | 7-day / 8 GB Prometheus retention by default |

Enabling Wallet PIR adds a publisher sidecar (`2`–`4` vCPU, `4`–`8` GiB RAM, `250` GiB storage) and query serving (`2`–`4` vCPU, `4`–`10` GiB RAM, `250` GiB storage).

## Architecture

### Deployment modes

Choose between an embedded or separate Zakura node with `mode`. In both modes, the optional PIR publisher runs as a sidecar in whichever pod hosts Zakura (`ztreamer` in `direct` mode, Zakura in `remote` mode).

To migrate an existing `remote` release to `direct` mode without copying chain state, set `zakura.storage.existingClaim` to the release's Zakura PVC (see [`values.yaml`](charts/zecstack/values.yaml)).

<img src="docs/diagrams/pods.svg" alt="Pod layout for zecstack in direct mode and remote mode" width="900">

### Regions and failover

Deploy one Helm release per region. Each node runs Traefik, and GeoDNS steers a shared hostname to the nearest region passing `/health`.

<img src="docs/diagrams/regions-failover.svg" alt="Wallet traffic routed through GeoDNS to the nearest healthy region, with cross-region failover" width="900">

Traefik forwards incoming wallet gRPC requests to the local `ztreamer` pod on that node. If the local pod is not ready, gRPC traffic fails over to a ready `ztreamer` in another region while `/health` returns `503` so GeoDNS removes the node from rotation.

<img src="docs/diagrams/node-routing.svg" alt="Per-node Traefik routing for CompactTxStreamer gRPC and /health" width="900">

With `freshness.enabled` (enabled by default), `ztreamer` marks itself unready via `grpc.health.v1` whenever its served chain tip lags behind `freshness.maxTipAge` (default `300` s) or Zakura is unreachable. TLS certificates issued by `cert-manager` use ECDSA P-256 keys (`rotationPolicy: Always`), and the Cloudflare DNS-01 solver follows CNAME delegations (`cnameStrategy: Follow`).

### Wallet PIR

A single region hosts the PIR services (publisher, query, and optional split Enhance workers). Other regions proxy PIR routes to that release over the cluster network.

<img src="docs/diagrams/pir.svg" alt="Wallet PIR publishing and query request flow" width="900">

### Monitoring

A dedicated monitoring-only release scrapes every regional release. Set `monitoring.scrapedBy` in each region to enable its metrics endpoints and allow scraping.

All metrics carry a `region` label and an optional `area` label for grouping regions (for example, by continent). Set `region` and `area` on each entry in `monitoring.regions`, and label Kubernetes nodes with `zecstack-region` and `zecstack-area`. Grafana dashboards provide `Area` and `Region` filters along with an Areas summary table.

The overview dashboard includes a world map with one marker per region: green when `ztreamer` is ready, orange when a regional alert is firing, and red when `ztreamer` is unready. To place regions on the map, set `location` (`latitude`, `longitude`) on the monitoring release or each entry in `monitoring.regions`. Map tiles are fetched by your browser from the internet. To monitor Testnet releases in a separate namespace without mixing them into Mainnet panels or alerts, list them in `monitoring.testnetRegions`.

<img src="docs/diagrams/monitoring.svg" alt="Private monitoring release scraping regional metrics and sending only alerts outside the cluster" width="900">

### Logs and privacy

Logging is kept minimal by default to protect wallet privacy (see [PRIVACY.md](PRIVACY.md) for the full policy).

- `logs.level` controls the `RUST_LOG` filter for both `ztreamer` and PIR pods. It defaults to `warn`, producing minimal output unless something fails (for example, set `info` or `ztreamer=debug,warn` when debugging).
- Pods write only to local container log files; no logs are shipped to external services.
- No client IP addresses, wallet addresses, or request parameters are logged. Keep Traefik access logs disabled (the default), as they record client IPs and request paths.

## Multi-region setup

Install one release per region in a single namespace using the examples as starting points:

- [`examples/region-pir.yaml`](examples/region-pir.yaml): full region hosting the PIR services.
- [`examples/region-backend.yaml`](examples/region-backend.yaml): full region without local PIR; forwards PIR paths to the PIR region.
- [`examples/region-remote-node.yaml`](examples/region-remote-node.yaml): lightweight, index-only region backed by another region's Zakura node.
- [`examples/monitoring.yaml`](examples/monitoring.yaml): monitoring-only release running Prometheus, Grafana, and Alertmanager across all regions, with six prebuilt dashboards (overview, wallet traffic, Zakura, ztreamer, PIR, and hosts & pods). Set `monitoring.cluster.enabled` to include host, container, and pod metrics (see [`values.yaml`](charts/zecstack/values.yaml)).

Each region serves both its own regional hostname and a shared hostname (`hosts`), with GeoDNS resolving the shared hostname to the nearest region passing `/health`. Enable `failover.enabled` in each region so Traefik routes wallet gRPC locally when healthy and fails over to a ready `ztreamer` in another region when not. This requires Traefik's `providers.kubernetesCRD.allowExternalNameServices: true` (used by the failover health check) and `allowEmptyServices` (enabled by default in k3s) so `/health` returns `503` when the local `ztreamer` is unready. When failover is enabled, `ztreamer` also waits `failover.drainSeconds` (default `10`, via a native `preStop` sleep hook requiring Kubernetes 1.29+; set to `0` on Kubernetes 1.28) before receiving `SIGTERM` so Traefik can flip traffic to another region before shutdown. `freshness.enabled` is on by default so `ztreamer` stays ready only while its gRPC health reports `SERVING` (served tip within `freshness.maxTipAge` and Zakura reachable).

### Index-only regions (shared Zakura node)

A smaller server can run `ztreamer` in `remote` mode against another release's embedded Zakura node in the same namespace. The node stores only the `ztreamer` index (~18 GB on Mainnet), and all traffic between pods stays on the cluster network.

<img src="docs/diagrams/remote-node.svg" alt="An index-only remote release connecting to a full region's embedded Zakura node over the cluster network" width="900">

1. In the source release (for example, `jp`), set `nodeRpc.clients: [tyo]` and upgrade. The chart creates the internal `jp-zecstack-rpc` Service (with no Ingress), binds Zakura's RPC listener on all interfaces, and applies a `NetworkPolicy` allowing port `8232` only from the listed client `ztreamer` pods.
2. In the new release (`tyo`), set `mode: remote` and `remote.node.release: jp`. The chart omits the Zakura pod, PVC, ConfigMap, and Service. `ztreamer` reads `http://jp-zecstack-rpc:8232` and replicates its index from `jp-zecstack:9067` (set `remote.replicateFrom` to replicate from another source).
3. In the monitoring release, add the client release to `monitoring.regions` with `mode: remote-external` so Prometheus scrapes `ztreamer` without adding a Zakura target.

The shared node RPC endpoint runs without cookie authentication because Zakura generates a new cookie on every restart and has no static username/password option. Without cookie auth, Zakura exposes only its restricted RPC method set, which covers everything `ztreamer` remote mode needs, while the `NetworkPolicy` restricts network access to authorized client pods. The PIR publisher continues to use the cookie-authenticated admin RPC on loopback (`127.0.0.1:8231`).

## Snapshot restore

Setting `snapshot.enabled` runs an init container that restores a Zakura state archive into an empty node volume. Existing node data is never overwritten.

- **Streamed restore (`snapshot.stream: true`, default):** Downloads the archive with `snapshot.connections` parallel HTTP range requests (default `6`) and extracts it in a single pass, verifying the SHA-256 checksum at the end. On a mismatch, the init container deletes staged data and fails. Peak disk usage is only the extracted node state, though an interrupted restore restarts from scratch. Use 6 to 12 connections against a fast CDN.
- **Memory sizing:** Streamed restore buffers two 8 MiB ranges per connection. Measured peak RSS is 72 MiB at 1 connection, 152 MiB at 6, and 314 MiB at 16 (`MemoryTests` in [`tests/test_restore_snapshot.py`](tests/test_restore_snapshot.py)), and Kubernetes cgroup accounting also counts page cache for extracted files. When `snapshot.resources` is empty, the chart automatically requests `128 MiB + 16 MiB` per connection and sets `limits.memory` to that request plus `896 MiB`. If you configure `snapshot.resources` manually, keep `limits.memory` at least that large.
- **Buffered restore (`snapshot.stream: false`):** Downloads the full archive first (resumable if interrupted), verifies the checksum, and then extracts it. Peak disk usage is the archive plus the extracted state.
