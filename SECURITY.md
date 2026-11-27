# Security

## Report a problem

Send a report to **tom@zcashlabs.com**. Do not open a public issue for a
security problem.

Give these details, as far as you know them:

- What the problem is, and what an attacker can do with it.
- The version, the commit, or the chart version.
- The steps to make it happen again.
- Your name, if you want the credit.

We answer a report in 5 working days. We tell you what we found, and when we
plan a fix. If the problem is in another project, we tell you which one, and we
send the report on if you agree.

There is no bounty program.

## What this covers

This repository holds a Helm chart and its tests. A report is in scope if it is
about:

- The chart: a template, a default value, a rendered manifest.
- A privilege, a secret, or a network rule that the chart makes.
- The Python files in the chart, for example the snapshot restore.
- The documents here, if they tell an operator to do something unsafe.

## What this does not cover

These are other projects. Report a problem to them, not here:

- `ztreamer`, the index and light-wallet server.
- `zakura`, the node.
- The wallet PIR server.
- Kubernetes, k3s, Traefik, Prometheus, Grafana and cert-manager.

An operator must also keep the parts that this chart does not control: the
hosts, the Kubernetes cluster, the DNS, the certificates and the secrets.

## What an operator must do

The chart does not hold a secret. It reads each secret from a Kubernetes Secret
that the operator makes. Keep these private:

- The Cloudflare API token for the DNS-01 solver.
- The Alertmanager receiver URL, for example a Slack webhook.
- The PIR tokens and the private certificate authority.
- The Kubernetes configuration file, and the SSH keys of the hosts.

Keep the Kubernetes API, the node RPC, Prometheus, Grafana and Alertmanager off
the public internet. The chart serves only the wallet gRPC paths and `/health`
in public.
