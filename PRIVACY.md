# Privacy

When a Zcash wallet queries a server for blocks or transactions, that server can observe network-level and request metadata. This document explains what a default `zecstack` deployment logs and retains, what it avoids recording, and what remains visible to the operator and third-party infrastructure providers.

## What the chart logs and retains

| Component | What is recorded | Retention |
| --- | --- | --- |
| `ztreamer` | Node sync and mempool diagnostics, controlled by `logs.level` (defaults to `warn`) | Container log files, rotated by kubelet |
| PIR pods | Service diagnostics at the same `logs.level` | Container log files, rotated by kubelet |
| Traefik | No access logs; error log level is configured by the operator | Container log files, rotated by kubelet |
| Prometheus | Aggregate service and host metrics only, with no per-client labels | 7 days or 8 GB, whichever comes first |
| Host journal | OS and k3s system messages | Operator-configured |

## What the chart does not record

- **Client IP addresses.** Wallet TLS terminates at Traefik on the node, so `ztreamer` only sees the Traefik pod's IP address, not the client's. Client IPs would only be written if Traefik access logging were enabled, and the chart leaves it off.
- **Wallet request arguments.** Requested block ranges, `GetTransaction` transaction IDs, and transparent addresses are never written to logs by any component in the chart.
- **DNS queries.** Cluster DNS query logging is not enabled.
- **Analytics and external telemetry.** The chart includes no analytics, crash reporting, or log shipping to third-party services.

In a 24-hour audit of a 13-region deployment, no client IP addresses appeared in `ztreamer` or Traefik logs.

Leave `logs.level` at `warn` to keep logging minimal. Raising it to `info` or `debug` adds node diagnostics for troubleshooting, but still does not log client IP addresses or wallet request parameters.

## What an operator can still observe

Anyone who controls the host can inspect memory and disk on the machine terminating TLS, so connecting to a public wallet server still involves trusting its operator with transport-level metadata. Two features reduce how much any single operator can learn:

- **Wallet PIR** hides which specific records a wallet is retrieving.
- **Multi-region deployments** allow wallets to rotate across servers rather than sending all queries to one location.

## Third-party visibility

| Provider | What it can observe |
| --- | --- |
| DNS provider | The recursive resolver looking up the hostname, plus the client subnet if that resolver forwards EDNS Client Subnet (ECS). Because load balancing is DNS-only, wallet traffic does not pass through the DNS provider. |
| Hosting provider | Controls the underlying machine (and the hypervisor, for virtual machines). |
| Certificate authority | The public hostnames on issued certificates, which are already published in Certificate Transparency logs. |
| Private network provider | Connection metadata between the operator's own hosts. Inter-host cluster traffic remains encrypted. |

## Tor

The chart does not block Tor exit nodes and enforces no IP-based rate limits or country restrictions. Tor clients connect like any other user; GeoDNS resolves based on the exit node's location rather than the user's. The chart does not publish an onion service.

## Snapshot integrity

New regions can bootstrap from snapshots instead of syncing from genesis. The two snapshot mechanisms carry different verification guarantees:

- **`ztreamer` index snapshots** are signed with an Ed25519 key. During import, `ztreamer` rejects any manifest with an invalid signature, a different network, or a mismatched genesis block. Each imported range is then verified against the Zakura node: `ztreamer` rebuilds the hash chain and note commitment trees, checks epoch roots against the node, and compares 2 of every 1,000 blocks byte for byte.
- **Zakura state archives** carry a weaker guarantee. They are downloaded over HTTPS and verified against a SHA-256 digest set by the operator in `values.yaml`, without a cryptographic signature. After restore, Zakura validates all newly received blocks as usual.

## Scope of this document

This document describes the default behavior of the chart in this repository. Operators can change logging and ingress behavior through Helm values, so check the policy of the specific server you use.
