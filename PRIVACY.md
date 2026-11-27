# Privacy

A wallet that asks a server for blocks tells that server something about
itself. This document says what this chart records, what it does not record,
and who else can see something.

## What the chart records

| Part | What it writes | How long |
|---|---|---|
| ztreamer | Node sync and mempool messages, at `warn` by default (`logs.level`) | The container log files, which the kubelet rotates |
| PIR pods | The same level, from `logs.level` | The container log files |
| Traefik | No access log. The level is the operator's choice | The container log files |
| Prometheus | Metrics only, with no label for a client | 7 days, or 8 GB |
| Host journal | Messages of the operating system and of k3s | The operator's choice |

## What the chart does not record

- **No client IP address.** Wallet TLS ends in the Traefik pod on the node, so
  the ztreamer process sees the address of that pod, not the address of the
  wallet. Only a reverse-proxy access log could hold a wallet address, and the
  chart does not turn one on.
- **No request.** A block range, a transaction ID from `GetTransaction`, and an
  address are arguments of a request. No part of the chart writes them.
- **No DNS query log**, and no query log in the cluster DNS.
- **No analytics**, no error reporting service, and no log shipping to another
  company.

Measured on a 13-region deployment over 24 hours: no wallet address in any log
of ztreamer or Traefik.

Keep `logs.level` at `warn` for the least logging. A higher level, for example
`info` or `debug`, writes more about the node, but still writes no request and
no client address.

## What an operator can still see

An operator holds the hosts, so an operator can read the memory and the disk of
the process that ends the TLS. A wallet trusts the operator of the server it
chooses. Two things reduce what an operator learns:

- Wallet PIR. A PIR request hides which record the wallet asked for.
- More than one region, because a wallet can change the server it uses.

## What other companies can see

| Company | What it learns |
|---|---|
| The DNS provider | The resolver that asked for the name, and the subnet of the client if the resolver sends ECS. The load balancer is DNS only, so wallet traffic does not pass through it |
| The hosting provider | It holds the machine. For a virtual machine it also holds the hypervisor |
| The certificate authority | The public names, which certificate transparency logs make public anyway |
| The private network provider | Metadata of the operator's own hosts. Traffic between hosts stays encrypted |

## Tor

The chart does not block a Tor exit, and it has no rate limit and no country
rule. A Tor user reaches a region like any other client. GeoDNS answers for the
place of the exit, not the place of the user. The chart publishes no onion
service.

## Snapshot trust

A new region can start from a snapshot instead of a sync from the first block.

- The ztreamer index snapshot has an Ed25519 signature. The import refuses a
  manifest that the key did not sign, and a manifest of another network or
  another genesis block. Each range is then verified against the node: the
  import rebuilds the hash chain and the note commitment trees, the node
  attests the roots of each epoch, and the import compares 2 blocks of every
  1,000 byte for byte.
- The Zakura state archive is weaker. It is a file over HTTPS with a SHA-256
  that the operator sets in the values. There is no signature. The node
  validates every block it gets after the restore.

## Changes

This document describes the chart in this repository. An operator can change
the behaviour with the values, so ask the operator of a server what that server
records.
