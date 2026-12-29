"""Render the chart and verify deployment contracts without a cluster."""
from pathlib import Path
import json
import re
import subprocess
import tomllib
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


def render(*overrides, defaults=False, release="zecstack", remote=False, files=()):
    command = ["helm", "template", release, str(ROOT / "charts/zecstack"),
               "--namespace", "zecstack"]
    if not defaults:
        command += ["-f", str(ROOT / "examples/single-node.yaml")]
    if remote:
        command += ["-f", str(ROOT / "examples/remote.yaml")]
    for name in files:
        command += ["-f", str(ROOT / "examples" / name)]
    for override in overrides:
        command += ["--set", override]
    return subprocess.run(command, capture_output=True, text=True, check=False)


class ChartTests(unittest.TestCase):
    def manifests(self, *overrides, release="zecstack", remote=False):
        result = render(*overrides, release=release, remote=remote)
        self.assertEqual(result.returncode, 0, result.stderr)
        return list(yaml.safe_load_all(result.stdout))

    def test_direct_mode_and_persistence(self):
        docs = self.manifests()
        self.assertCountEqual([d["kind"] for d in docs], [
            "ConfigMap", "StatefulSet", "Service", "Service", "Ingress",
            "Issuer", "Certificate"])
        sts = next(d for d in docs if d["kind"] == "StatefulSet")
        spec = sts["spec"]
        self.assertEqual(spec["replicas"], 1)
        pod = spec["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertNotIn("initContainers", pod)
        self.assertEqual(len(pod["containers"]), 1)
        container = pod["containers"][0]
        args = container["args"]
        self.assertIn("--zakura-config", args)
        self.assertNotIn("--remote-rpc", args)
        self.assertNotIn("--replicate-from", args)
        self.assertNotIn("livenessProbe", container)
        self.assertNotIn("startupProbe", container)
        self.assertEqual(container["readinessProbe"]["grpc"], {"port": 9067})
        self.assertEqual(args[args.index("--max-tip-age") + 1], "300")
        self.assertIn("--pq-compact-support", args)
        data = next(v for v in container["volumeMounts"] if v["name"] == "data")
        index = args[args.index("--index-dir") + 1]
        self.assertTrue(index.startswith(data["mountPath"] + "/"))
        config = next(d for d in docs if d["kind"] == "ConfigMap")
        toml = tomllib.loads(config["data"]["zakura.toml"])
        self.assertTrue(toml["state"]["cache_dir"].startswith(data["mountPath"] + "/"))
        self.assertTrue(toml["network"]["identity_dir"].startswith(data["mountPath"] + "/"))
        self.assertEqual(toml["state"]["storage_mode"], "archive")
        self.assertFalse(toml["state"]["ephemeral"])
        self.assertNotIn("rpc", toml)
        self.assertNotIn("tracing", toml)
        self.assertNotIn("metrics", toml)
        self.assertNotIn("persistentVolumeClaimRetentionPolicy", spec)
        self.assertEqual(spec["volumeClaimTemplates"][0]["spec"]["accessModes"], ["ReadWriteOnce"])
        headless = next(d for d in docs if d["kind"] == "Service" and d["spec"].get("clusterIP") == "None")
        self.assertEqual(spec["serviceName"], headless["metadata"]["name"])

    def test_tls_and_wallet_routing(self):
        for environment in ("staging", "production"):
            with self.subTest(environment=environment):
                docs = self.manifests("acme.environment=" + environment)
                ingress = next(d for d in docs if d["kind"] == "Ingress")
                certificate = next(d for d in docs if d["kind"] == "Certificate")
                issuer = next(d for d in docs if d["kind"] == "Issuer")
                self.assertEqual(ingress["spec"]["ingressClassName"], "traefik")
                self.assertEqual(ingress["spec"]["tls"][0]["secretName"], certificate["spec"]["secretName"])
                self.assertTrue(certificate["spec"]["secretName"].endswith(environment))
                self.assertEqual(certificate["spec"]["issuerRef"]["name"], issuer["metadata"]["name"])
                acme = issuer["spec"]["acme"]
                self.assertEqual("staging" in acme["server"], environment == "staging")
                self.assertEqual(acme["solvers"][0]["http01"]["ingress"]["ingressClassName"], "traefik")
                paths = ingress["spec"]["rules"][0]["http"]["paths"]
                self.assertEqual([p["path"] for p in paths], ["/cash.z.wallet.sdk.rpc.CompactTxStreamer/", "/health"])
                self.assertEqual(paths[1]["pathType"], "Exact")
                self.assertEqual(paths[1]["backend"], paths[0]["backend"])
                service = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == paths[0]["backend"]["service"]["name"])
                self.assertEqual(service["metadata"]["annotations"]["traefik.ingress.kubernetes.io/service.serversscheme"], "h2c")
                self.assertEqual(service["spec"]["type"], "ClusterIP")
                self.assertEqual([p["port"] for p in service["spec"]["ports"]], [9067])

    def test_acme_contact_email_is_optional(self):
        docs = self.manifests("acme.email=")
        issuer = next(d for d in docs if d["kind"] == "Issuer")
        self.assertNotIn("email", issuer["spec"]["acme"])
        docs = self.manifests("acme.email=ops@example.com")
        issuer = next(d for d in docs if d["kind"] == "Issuer")
        self.assertEqual(issuer["spec"]["acme"]["email"], "ops@example.com")

    def test_configuration_rollout_and_release_isolation(self):
        main = self.manifests()
        test = self.manifests("network=Testnet")
        def checksum(docs):
            sts = next(d for d in docs if d["kind"] == "StatefulSet")
            return sts["spec"]["template"]["metadata"]["annotations"]["checksum/config"]
        self.assertNotEqual(checksum(main), checksum(test))
        other = self.manifests(release="second")
        self.assertFalse({d["metadata"]["name"] for d in main} & {d["metadata"]["name"] for d in other})

    def test_remote_node_wiring_and_storage(self):
        for network, port in (("Mainnet", 8232), ("Testnet", 18232)):
            with self.subTest(network=network):
                docs = self.manifests("network=" + network, remote=True)
                workloads = {d["metadata"]["name"]: d for d in docs if d["kind"] == "StatefulSet"}
                self.assertEqual(len(workloads), 2)
                streamer = workloads["zecstack-zecstack"]["spec"]
                node = workloads["zecstack-zecstack-zakura"]["spec"]
                self.assertNotEqual(streamer["selector"], node["selector"])
                for spec in (streamer, node):
                    self.assertEqual(spec["replicas"], 1)
                    self.assertEqual(len(spec["template"]["spec"]["containers"]), 1)
                    self.assertEqual(len(spec["volumeClaimTemplates"]), 1)
                    self.assertNotIn("persistentVolumeClaimRetentionPolicy", spec)
                client = streamer["template"]["spec"]["containers"][0]
                args = client["args"]
                self.assertNotIn("--zakura-config", args)
                self.assertEqual(args[args.index("--remote-rpc") + 1], f"http://zecstack-zecstack-zakura:{port}")
                self.assertEqual(args[args.index("--replicate-from") + 1], "https://snapshot.ztreamer.sh/mainnet")
                self.assertNotIn("config", [v["name"] for v in client["volumeMounts"]])
                server = node["template"]["spec"]["containers"][0]
                self.assertEqual(server["command"], ["/usr/local/bin/zakurad"])
                self.assertEqual(server["readinessProbe"]["httpGet"]["path"], "/ready")
                self.assertNotIn("livenessProbe", server)
                config = next(d for d in docs if d["kind"] == "ConfigMap")
                toml = tomllib.loads(config["data"]["zakura.toml"])
                self.assertEqual(toml["network"]["network"], network)
                self.assertEqual(toml["rpc"]["listen_addr"], f"0.0.0.0:{port}")
                self.assertFalse(toml["rpc"]["enable_cookie_auth"])
                self.assertTrue(toml["health"]["enforce_on_test_networks"])
                self.assertEqual(toml["state"]["storage_mode"], "archive")
                mount = next(v["mountPath"] for v in server["volumeMounts"] if v["name"] == "data")
                self.assertTrue(toml["state"]["cache_dir"].startswith(mount + "/"))
                self.assertTrue(toml["network"]["identity_dir"].startswith(mount + "/"))
                svc = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == node["serviceName"])
                self.assertEqual(svc["spec"]["selector"], node["selector"]["matchLabels"])
                self.assertEqual(svc["spec"]["clusterIP"], "None")
                self.assertFalse(svc["spec"].get("publishNotReadyAddresses", False))
                self.assertEqual(svc["spec"]["ports"], [{"name": "rpc", "port": port, "targetPort": "rpc"}])
                policy = next(d["spec"] for d in docs if d["kind"] == "NetworkPolicy")
                self.assertEqual(policy["podSelector"], node["selector"])
                self.assertEqual(policy["policyTypes"], ["Ingress"])
                self.assertEqual(policy["ingress"], [{
                    "from": [{"podSelector": streamer["selector"]}],
                    "ports": [{"protocol": "TCP", "port": port}],
                }])

    def test_remote_preserves_public_route(self):
        direct = self.manifests()
        remote = self.manifests(remote=True)
        for kind in ("Ingress", "Issuer", "Certificate"):
            self.assertEqual(next(d for d in direct if d["kind"] == kind),
                             next(d for d in remote if d["kind"] == kind))
        docs = self.manifests("remote.replicateFrom=peer.example.com:9067", remote=True)
        self.assertTrue(docs)

    def test_private_access_needs_no_public_dns_or_cert_manager(self):
        for remote in (False, True):
            docs = self.manifests("ingress.enabled=false", "host=", "acme.email=", remote=remote)
            self.assertFalse({"Ingress", "Issuer", "Certificate"} & {d["kind"] for d in docs})
            self.assertTrue(any(d["kind"] == "StatefulSet" for d in docs))
            for service in (d for d in docs if d["kind"] == "Service"):
                self.assertEqual(service["spec"].get("type", "ClusterIP"), "ClusterIP")

    def test_remote_requires_image_and_source(self):
        for setting in ("remote.replicateFrom=", "remote.replicateFrom=/tmp/archive.tar.zst",
                        "remote.replicateFrom=ftp://invalid.example", "zakura.image.ref=",
                        "mode=invalid"):
            with self.subTest(setting=setting):
                self.assertNotEqual(render(setting, remote=True).returncode, 0)
        self.assertNotEqual(render("mode=remote").returncode, 0)

    def test_snapshot_init_runs_only_with_the_node(self):
        for remote in (False, True):
            with self.subTest(remote=remote):
                docs = self.manifests("snapshot.enabled=true", "snapshot.url=https://example.com/node.tar.zst",
                                      "snapshot.sha256=" + "a" * 64, remote=remote)
                pods = {d["metadata"]["name"]: d["spec"]["template"]["spec"]
                        for d in docs if d["kind"] == "StatefulSet"}
                node_name = "zecstack-zecstack-zakura" if remote else "zecstack-zecstack"
                init = pods[node_name]["initContainers"][0]
                env = {e["name"]: e["value"] for e in init["env"]}
                self.assertEqual(env["CACHE_DIR"], "/data/state" if remote else "/data/zakura")
                self.assertEqual(env["NETWORK"], "Mainnet")
                # Download and extract in one pass by default.
                self.assertEqual(env["SNAPSHOT_STREAM"], "true")
                self.assertNotIn("runAsUser", init["securityContext"])
                self.assertTrue(pods[node_name]["securityContext"]["runAsNonRoot"])
                self.assertEqual(init["volumeMounts"][0], {"name": "data", "mountPath": "/data"})
                if remote:
                    self.assertNotIn("initContainers", pods["zecstack-zecstack"])
                script = next(d for d in docs if d["kind"] == "ConfigMap" and "restore_snapshot.py" in d["data"])
                self.assertEqual(script["data"]["restore_snapshot.py"],
                                 (ROOT / "charts/zecstack/files/restore_snapshot.py").read_text())

    def test_snapshot_requires_https_and_checksum(self):
        for setting in ("snapshot.url=http://example.com/snapshot.tar.zst", "snapshot.sha256=bad"):
            self.assertNotEqual(render("snapshot.enabled=true", "snapshot.url=https://example.com/node.tar.zst",
                                       "snapshot.sha256=" + "a" * 64, setting).returncode, 0)
        self.assertNotEqual(render("snapshot.enabled=true").returncode, 0)
        for connections in (0, 17):
            self.assertNotEqual(render(f"snapshot.connections={connections}").returncode, 0)
        self.assertNotEqual(render("snapshot.stream=yes").returncode, 0)
        docs = yaml.safe_load_all(render("snapshot.enabled=true", "snapshot.url=https://example.com/node.tar.zst",
                                         "snapshot.sha256=" + "a" * 64, "snapshot.stream=false").stdout)
        init = next(d for d in docs if d and d["kind"] == "StatefulSet")["spec"]["template"]["spec"]["initContainers"][0]
        self.assertIn({"name": "SNAPSHOT_STREAM", "value": "false"}, init["env"])

    def test_snapshot_memory_follows_connections(self):
        def resources(*args):
            result = render("snapshot.enabled=true", "snapshot.url=https://example.com/node.tar.zst",
                            "snapshot.sha256=" + "a" * 64, *args)
            self.assertEqual(result.returncode, 0, result.stderr)
            sts = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "StatefulSet")
            return sts["spec"]["template"]["spec"]["initContainers"][0]["resources"]
        # Default is 6 connections (224Mi request, 1120Mi limit).
        self.assertEqual(resources(),
                         {"requests": {"cpu": "1", "memory": "224Mi"}, "limits": {"memory": "1120Mi"}})
        # 128 MiB + 16 MiB per connection; the limit adds 896 MiB of page cache.
        for connections, request, limit in ((1, "144Mi", "1040Mi"), (6, "224Mi", "1120Mi"),
                                            (16, "384Mi", "1280Mi")):
            with self.subTest(connections=connections):
                self.assertEqual(resources(f"snapshot.connections={connections}"),
                                 {"requests": {"cpu": "1", "memory": request}, "limits": {"memory": limit}})
        self.assertEqual(resources("snapshot.resources.requests.memory=512Mi", "snapshot.resources.limits.memory=2Gi"),
                         {"requests": {"memory": "512Mi"}, "limits": {"memory": "2Gi"}})
        for bad in ("snapshot.resources.limits.cpu=1", "snapshot.resources.other=1"):
            with self.subTest(bad=bad):
                self.assertNotEqual(render(bad).returncode, 0)

    def test_bad_or_missing_settings_fail(self):
        self.assertNotEqual(render(defaults=True).returncode, 0)
        for setting in ("image.ref=", "host=", "network=Typo",
                        "acme.environment=prod", "remoteMode=true"):
            with self.subTest(setting=setting):
                self.assertNotEqual(render(setting).returncode, 0)

    def test_monitoring_scrapes_both_modes_and_provisions_grafana(self):
        for remote in (False, True):
            with self.subTest(remote=remote):
                docs = self.manifests("monitoring.enabled=true", "ingress.enabled=false",
                                      release="second", remote=remote)
                configs = {d["metadata"]["name"]: d["data"] for d in docs
                           if d["kind"] == "ConfigMap"}
                scrape = yaml.safe_load(configs["second-zecstack-prometheus"]["prometheus.yml"])
                jobs = {j["job_name"]: j for j in scrape["scrape_configs"]}
                self.assertEqual(set(jobs), {"prometheus", "ztreamer", "zakura"} if remote
                                 else {"prometheus", "ztreamer"})
                services = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Service"}
                for job in ("ztreamer", "zakura") if remote else ("ztreamer",):
                    target = jobs[job]["static_configs"][0]["targets"][0]
                    name, port = target.split(":")
                    service = services[name]["spec"]
                    self.assertTrue(service["publishNotReadyAddresses"])
                    self.assertEqual(service["ports"][0]["port"], int(port))
                datasource = yaml.safe_load(configs["second-zecstack-datasource"]["prometheus.yaml"])
                ds = datasource["datasources"][0]
                self.assertEqual(ds["url"], "http://second-prometheus-server:80")
                self.assertEqual(set(configs["second-zecstack-dashboard"]),
                                 {f"{k}.json" for k in ("overview", "traffic", "zakura", "ztreamer", "pir", "hosts")})
                dashboard = json.loads(configs["second-zecstack-dashboard"]["pir.json"])
                self.assertTrue(dashboard["panels"])
                self.assertTrue(all(p["datasource"]["uid"] == ds["uid"] for p in dashboard["panels"]))
                host = [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])
                        if "pir_host_memory" in t["expr"] or "pir_disk_free" in t["expr"]]
                # Publisher and query can run on different nodes: one series per role.
                self.assertTrue(host)
                self.assertTrue(all("by (role)" in e for e in host), host)
                self.assertFalse(any(d["kind"] in ("Ingress", "ClusterRole", "ClusterRoleBinding") for d in docs))
                self.assertTrue(all(s["spec"].get("type", "ClusterIP") == "ClusterIP" for s in services.values()))
                if remote:
                    toml = tomllib.loads(configs["second-zecstack-zakura"]["zakura.toml"])
                    self.assertEqual(toml["metrics"]["endpoint_addr"], "0.0.0.0:9999")
                    policy = next(d["spec"] for d in docs if d["kind"] == "NetworkPolicy")
                    rule = policy["ingress"][1]
                    self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 9999}])
                    prometheus = next(d for d in docs if d["kind"] == "Deployment"
                                      and d["metadata"]["name"] == "second-prometheus-server")
                    labels = prometheus["spec"]["template"]["metadata"]["labels"]
                    selector = rule["from"][0]["podSelector"]["matchLabels"]
                    self.assertTrue(selector.items() <= labels.items())

    def test_monitoring_can_scrape_each_ingress_controller_pod(self):
        docs = self.manifests("monitoring.enabled=true", "monitoring.traefik.enabled=true")
        service = next(d for d in docs if d["kind"] == "Service"
                       and d["metadata"]["name"].endswith("-traefik-metrics"))
        self.assertEqual(service["metadata"]["namespace"], "kube-system")
        self.assertEqual(service["spec"]["clusterIP"], "None")
        self.assertEqual(service["spec"]["selector"], {"app.kubernetes.io/name": "traefik"})
        config = next(d for d in docs if d["kind"] == "ConfigMap" and "prometheus.yml" in (d.get("data") or {}))
        jobs = {j["job_name"]: j for j in yaml.safe_load(config["data"]["prometheus.yml"])["scrape_configs"]}
        self.assertEqual(jobs["traefik"]["dns_sd_configs"], [{
            "names": [service["metadata"]["name"] + ".kube-system.svc.cluster.local"], "type": "A", "port": 9100}])
        dashboard = json.loads(next(d for d in docs if d["kind"] == "ConfigMap"
                                    and d["metadata"]["name"].endswith("-dashboard"))["data"]["traffic.json"])
        exprs = [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])]
        self.assertTrue(any("traefik_service_requests_total" in e for e in exprs))
        ids = [p["id"] for p in dashboard["panels"]]
        self.assertEqual(len(ids), len(set(ids)))
        docs = self.manifests("monitoring.enabled=true")
        self.assertFalse(any(d["metadata"]["name"].endswith("traefik-metrics") for d in docs))

    def test_cluster_monitoring_reads_nodes_and_kubelet_metrics_only(self):
        on = ("monitoring.enabled=true", "monitoring.traefik.enabled=true", "monitoring.cluster.enabled=true",
              "prometheus.serviceAccounts.server.create=true", "prometheus.server.automountServiceAccountToken=true",
              "prometheus.prometheus-node-exporter.enabled=true", "prometheus.kube-state-metrics.enabled=true",
              "prometheus.prometheus-node-exporter.service.listenOnAllInterfaces=false")
        docs = self.manifests(*on)
        ours = [d for d in docs if d["kind"] in ("ClusterRole", "Role")
                and d["metadata"]["name"].endswith("-prometheus-read")]
        rules = {d["kind"]: d["rules"] for d in ours}
        self.assertEqual(rules["ClusterRole"], [
            {"apiGroups": [""], "resources": ["nodes"], "verbs": ["get", "list", "watch"]},
            {"apiGroups": [""], "resources": ["nodes/metrics"], "verbs": ["get"]}])
        self.assertEqual(rules["Role"], [{"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "watch"]}])
        self.assertNotIn("nodes/proxy", json.dumps([d.get("rules") for d in docs if "Role" in d["kind"]]))
        binding = next(d for d in docs if d["kind"] == "ClusterRoleBinding"
                       and d["metadata"]["name"].endswith("-prometheus-read"))
        prometheus = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"].endswith("prometheus-server"))
        self.assertEqual(binding["subjects"][0]["name"], prometheus["spec"]["template"]["spec"]["serviceAccountName"])
        config = next(d for d in docs if d["kind"] == "ConfigMap" and "prometheus.yml" in (d.get("data") or {}))
        jobs = {j["job_name"]: j for j in yaml.safe_load(config["data"]["prometheus.yml"])["scrape_configs"]}
        self.assertTrue({"node", "kubelet", "kube-state-metrics", "traefik"} <= set(jobs))
        self.assertEqual(jobs["traefik"]["relabel_configs"][-1], {"source_labels": ["__meta_kubernetes_pod_node_name"],
                                                                  "target_label": "node"})
        for job in ("node", "kubelet"):
            labels = {r.get("target_label"): r for r in jobs[job]["relabel_configs"]}
            self.assertEqual(labels["region"]["source_labels"], ["__meta_kubernetes_node_label_zecstack_region"])
        self.assertEqual(jobs["kubelet"]["metrics_path"], "/metrics/cadvisor")
        # Off by default; on without its ServiceAccount token, the schema refuses it.
        self.assertFalse(any(d["metadata"]["name"].endswith("-prometheus-read")
                             for d in self.manifests("monitoring.enabled=true")))
        self.assertNotEqual(render("monitoring.enabled=true", "monitoring.cluster.enabled=true").returncode, 0)

    def test_monitoring_uses_overridden_prometheus_service_name(self):
        docs = self.manifests("monitoring.enabled=true", "prometheus.server.fullnameOverride=custom-prometheus")
        config = next(d for d in docs if d["kind"] == "ConfigMap"
                      and d["metadata"]["name"].endswith("-datasource"))
        self.assertEqual(yaml.safe_load(config["data"]["prometheus.yaml"])["datasources"][0]["url"],
                         "http://custom-prometheus:80")


class HostTests(unittest.TestCase):
    def test_extra_hosts_share_the_certificate_and_routes(self):
        result = render("hosts={rpc.example.com,lightwallet.example.com,eu.example.com}")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        names = ["lightwallet.example.com", "rpc.example.com", "eu.example.com"]
        certificate = next(d for d in docs if d["kind"] == "Certificate")
        self.assertEqual(certificate["spec"]["dnsNames"], names)
        ingress = next(d for d in docs if d["kind"] == "Ingress")
        self.assertEqual(ingress["spec"]["tls"][0]["hosts"], names)
        self.assertEqual([r["host"] for r in ingress["spec"]["rules"]], names)
        paths = {tuple(p["path"] for p in r["http"]["paths"]) for r in ingress["spec"]["rules"]}
        self.assertEqual(paths, {("/cash.z.wallet.sdk.rpc.CompactTxStreamer/", "/health")})

    def test_bad_hosts_fail(self):
        for override in ("hosts={a.example.com,a.example.com}", "hosts[0]="):
            with self.subTest(override=override):
                self.assertNotEqual(render(override).returncode, 0)


class MonitoringReleaseTests(unittest.TestCase):
    def test_monitoring_release_has_no_backend_and_scrapes_all_regions(self):
        result = render(defaults=True, files=["monitoring.yaml"], release="sentinel")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        self.assertFalse([d for d in docs if d["metadata"]["name"].startswith("sentinel-zecstack")
                          and d["kind"] != "ConfigMap"])
        self.assertFalse({d["kind"] for d in docs} & {"Ingress", "Certificate", "Issuer", "IngressRoute"})
        config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "sentinel-zecstack-prometheus")
        jobs = {j["job_name"]: j for j in yaml.safe_load(config["data"]["prometheus.yml"])["scrape_configs"]}
        targets = lambda job: {t: c["labels"]["region"] for c in jobs[job]["static_configs"] for t in c["targets"]}
        self.assertEqual(targets("ztreamer"), {"eu-zecstack-metrics:9999": "eu", "ap-zecstack-metrics:9999": "ap"})
        self.assertEqual(targets("zakura"), {"eu-zecstack-zakura-metrics:9999": "eu", "ap-zecstack-zakura-metrics:9999": "ap"})
        self.assertEqual(targets("pir-query"), {"eu-zecstack-pir-query-metrics:9191": "eu"})
        self.assertEqual(targets("pir-publisher"), {"eu-zecstack-pir-publisher-metrics:9190": "eu"})
        self.assertEqual(len(targets("pir-enhance")), 4)
        self.assertEqual(set(targets("pir-enhance").values()), {"eu"})
        server = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "sentinel-prometheus-server")
        self.assertEqual(server["spec"]["template"]["spec"]["nodeSelector"], {"zecstack-role": "cp"})

    def test_area_labels_on_targets_and_nodes(self):
        result = render("monitoring.enabled=true", "monitoring.cluster.enabled=true", "area=eu",
                        "prometheus.serviceAccounts.server.create=true",
                        "prometheus.server.automountServiceAccountToken=true",
                        "prometheus.prometheus-node-exporter.enabled=true",
                        "monitoring.regions[0].release=sg", "monitoring.regions[0].region=sg",
                        "monitoring.regions[0].area=ap", "monitoring.regions[1].release=lon")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-prometheus"))
        jobs = {j["job_name"]: j for j in yaml.safe_load(config["data"]["prometheus.yml"])["scrape_configs"]}
        labels = {t: c["labels"] for c in jobs["ztreamer"]["static_configs"] for t in c["targets"]}
        self.assertEqual(labels["sg-zecstack-metrics:9999"], {"region": "sg", "area": "ap"})
        self.assertEqual(labels["lon-zecstack-metrics:9999"], {"region": "lon"})
        own = [v for k, v in labels.items() if k not in ("sg-zecstack-metrics:9999", "lon-zecstack-metrics:9999")]
        self.assertEqual(own, [{"region": "zecstack", "area": "eu"}])
        for job in ("node", "kubelet"):
            self.assertIn({"source_labels": ["__meta_kubernetes_node_label_zecstack_area"], "target_label": "area"},
                          jobs[job]["relabel_configs"])

    def test_region_locations_become_map_series(self):
        def rules(*args, **kwargs):
            result = render(*args, **kwargs)
            self.assertEqual(result.returncode, 0, result.stderr)
            config = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "ConfigMap"
                          and d["metadata"]["name"].endswith("-prometheus"))["data"]
            prometheus = yaml.safe_load(config["prometheus.yml"])
            if "regions.yml" not in config:
                return prometheus, None
            group, = yaml.safe_load(config["regions.yml"])["groups"]
            return prometheus, {(r["record"], r["labels"]["region"], r["labels"].get("area")): r["expr"]
                                for r in group["rules"]}

        # The example: two regions with a location; alerts are on.
        prometheus, series = rules(defaults=True, files=["monitoring.yaml"], release="sentinel")
        self.assertEqual(prometheus["rule_files"], ["/etc/config/alerts.yml", "/etc/config/regions.yml"])
        self.assertEqual(series, {
            ("zecstack_region_latitude", "eu", "eu"): "vector(50.11)",
            ("zecstack_region_longitude", "eu", "eu"): "vector(8.68)",
            ("zecstack_region_latitude", "ap", "ap"): "vector(1.35)",
            ("zecstack_region_longitude", "ap", "ap"): "vector(103.82)"})
        # One release, no alerts: its own location. South and west are negative.
        location = ["--set-json", 'location={"latitude":-23.55,"longitude":-46}']
        result = subprocess.run(
            ["helm", "template", "sa", str(ROOT / "charts/zecstack"), "-f", str(ROOT / "examples/single-node.yaml"),
             "--set", "monitoring.enabled=true", *location], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        config = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "ConfigMap"
                      and d["metadata"]["name"].endswith("-prometheus"))["data"]
        prometheus = yaml.safe_load(config["prometheus.yml"])
        self.assertEqual(prometheus["rule_files"], ["/etc/config/regions.yml"])
        self.assertNotIn("alerting", prometheus)
        self.assertEqual([(r["record"], r["expr"], r["labels"]) for r in
                          yaml.safe_load(config["regions.yml"])["groups"][0]["rules"]],
                         [("zecstack_region_latitude", "vector(-23.55)", {"region": "sa"}),
                          ("zecstack_region_longitude", "vector(-46)", {"region": "sa"})])
        # No location: no rule file.
        prometheus, series = rules("monitoring.enabled=true")
        self.assertIsNone(series)
        self.assertNotIn("rule_files", prometheus)
        # The map reads these series.
        overview = json.loads((ROOT / "charts/zecstack/files/dashboards/overview.json").read_text())
        panel, = [p for p in overview["panels"] if p["type"] == "geomap"]
        exprs = " ".join(t["expr"] for t in panel["targets"])
        self.assertIn("zecstack_region_latitude{", exprs)
        self.assertIn("zecstack_region_longitude{", exprs)
        layer, = panel["options"]["layers"]
        self.assertEqual(layer["location"], {"mode": "coords", "latitude": "Latitude", "longitude": "Longitude"})
        names = set(panel["transformations"][1]["options"]["renameByName"].values())
        self.assertLessEqual({"Latitude", "Longitude", layer["config"]["style"]["color"]["field"],
                              layer["config"]["style"]["size"]["field"]}, names)

    def test_bad_locations_fail(self):
        for bad in ('location={"latitude":91,"longitude":0}', 'location={"latitude":0,"longitude":181}',
                    'location={"latitude":50}', 'location={"longitude":8}', 'location={"latitude":"50","longitude":8}',
                    'location={"latitude":50,"longitude":8,"city":"x"}',
                    'monitoring.regions=[{"release":"sg","location":{"latitude":1}}]',
                    'monitoring.regions=[{"release":"sg","location":{}}]'):
            with self.subTest(bad=bad):
                result = subprocess.run(
                    ["helm", "template", "x", str(ROOT / "charts/zecstack"), "-f",
                     str(ROOT / "examples/single-node.yaml"), "--set", "monitoring.enabled=true", "--set-json", bad],
                    capture_output=True, text=True, check=False)
                self.assertNotEqual(result.returncode, 0)

    def test_bad_region_pir_settings_fail(self):
        self.assertNotEqual(render(defaults=True, files=["monitoring.yaml"],
                                   *["monitoring.regions[0].pir.enhanceWorkers=-1"]).returncode, 0)


class FailoverTests(unittest.TestCase):
    def test_wallet_grpc_prefers_the_node_and_fails_over_to_any_region(self):
        result = render("failover.enabled=true", "hosts={rpc.example.com}", release="ap")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        services = {d["metadata"]["name"]: d for d in docs if d["kind"] == "Service"}
        # The node and any Services select the ztreamers of all releases.
        for name in ("ap-zecstack-node", "ap-zecstack-any"):
            self.assertEqual(services[name]["spec"]["selector"], {"app.kubernetes.io/name": "zecstack"})
        self.assertEqual(services["ap-zecstack-node"]["spec"]["internalTrafficPolicy"], "Local")
        self.assertNotIn("internalTrafficPolicy", services["ap-zecstack-any"]["spec"])
        self.assertEqual(services["ap-zecstack-local"]["spec"]["externalName"], "ap-zecstack-node.zecstack.svc.cluster.local.")
        failover = next(d for d in docs if d["kind"] == "TraefikService" and d["metadata"]["name"] == "ap-zecstack-grpc")["spec"]["failover"]
        self.assertEqual(failover["service"]["name"], "ap-zecstack-local")
        self.assertEqual(failover["service"]["healthCheck"]["path"], "/health")
        self.assertEqual(failover["fallback"]["name"], "ap-zecstack-any")
        self.assertTrue(failover["fallback"]["nativeLB"])
        self.assertEqual(failover["errors"], {})
        self.assertEqual({failover["service"]["scheme"], failover["fallback"]["scheme"]}, {"h2c"})
        route = next(d for d in docs if d["kind"] == "IngressRoute")["spec"]
        self.assertEqual(route["routes"][0]["match"],
                         "(Host(`lightwallet.example.com`) || Host(`rpc.example.com`)) && "
                         "PathPrefix(`/cash.z.wallet.sdk.rpc.CompactTxStreamer/`)")
        self.assertEqual(route["routes"][0]["services"], [{"name": "ap-zecstack-grpc", "kind": "TraefikService"}])
        certificate = next(d for d in docs if d["kind"] == "Certificate")
        self.assertEqual(route["tls"]["secretName"], certificate["spec"]["secretName"])
        # /health: the ztreamer on the node while its check passes, else 503
        # from a Service without endpoints. Never another region.
        self.assertEqual(route["routes"][1]["match"],
                         "(Host(`lightwallet.example.com`) || Host(`rpc.example.com`)) && Path(`/health`)")
        self.assertEqual(route["routes"][1]["services"], [{"name": "ap-zecstack-health", "kind": "TraefikService"}])
        health = next(d for d in docs if d["kind"] == "TraefikService" and d["metadata"]["name"] == "ap-zecstack-health")
        self.assertEqual(health["spec"]["failover"]["service"]["name"], "ap-zecstack-local")
        self.assertEqual(health["spec"]["failover"]["fallback"]["name"], "ap-zecstack-down")
        self.assertNotIn("selector", services["ap-zecstack-down"]["spec"])
        # Without PIR, nothing is left for the Ingress.
        self.assertFalse([d for d in docs if d["kind"] == "Ingress"])

    def ztreamer(self, *overrides, release="ap"):
        result = render(*overrides, release=release)
        self.assertEqual(result.returncode, 0, result.stderr)
        sts = next(
            d for d in yaml.safe_load_all(result.stdout)
            if d and d["kind"] == "StatefulSet" and d["metadata"]["name"] == f"{release}-zecstack"
        )
        return next(c for c in sts["spec"]["template"]["spec"]["containers"] if c["name"] == "ztreamer")

    def test_no_failover_objects_by_default(self):
        result = render()
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        self.assertFalse({d["kind"] for d in docs} & {"TraefikService", "IngressRoute"})
        ingress = next(d for d in docs if d["kind"] == "Ingress")
        health = [p for p in ingress["spec"]["rules"][0]["http"]["paths"] if p["path"] == "/health"]
        self.assertEqual(health[0]["backend"]["service"]["name"], "zecstack-zecstack")
        self.assertNotEqual(render("failover.enabled=yes").returncode, 0)

    def test_prestop_drain_hook(self):
        self.assertNotIn("lifecycle", self.ztreamer("failover.enabled=false"))
        self.assertEqual(
            self.ztreamer("failover.enabled=true")["lifecycle"],
            {"preStop": {"sleep": {"seconds": 10}}},
        )
        self.assertNotIn("lifecycle", self.ztreamer("failover.enabled=true", "failover.drainSeconds=0"))
        self.assertEqual(
            self.ztreamer("failover.enabled=true", "failover.drainSeconds=15")["lifecycle"],
            {"preStop": {"sleep": {"seconds": 15}}},
        )
        self.assertNotEqual(render("failover.enabled=true", "failover.drainSeconds=-1").returncode, 0)


class FreshnessTests(unittest.TestCase):
    def ztreamer(self, *overrides):
        result = render(*overrides, release="ap", remote=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        sts = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "StatefulSet" and d["metadata"]["name"] == "ap-zecstack")
        return sts["spec"]["template"]["spec"]["containers"]

    def test_readiness_follows_ztreamer_grpc_health(self):
        containers = self.ztreamer("freshness.enabled=true", "freshness.maxTipAge=120")
        self.assertEqual([c["name"] for c in containers], ["ztreamer"])
        ztreamer = containers[0]
        self.assertEqual(ztreamer["readinessProbe"]["grpc"], {"port": 9067})
        args = ztreamer["args"]
        self.assertEqual(args[args.index("--max-tip-age") + 1], "120")

    def test_on_by_default_and_can_be_disabled(self):
        ztreamer = self.ztreamer()[0]
        self.assertEqual(ztreamer["readinessProbe"]["grpc"], {"port": 9067})
        self.assertEqual(ztreamer["args"][ztreamer["args"].index("--max-tip-age") + 1], "300")
        self.assertIn("--pq-compact-support", ztreamer["args"])

        disabled = self.ztreamer("freshness.enabled=false", "pqCompactSupport=false")[0]
        self.assertIn("tcpSocket", disabled["readinessProbe"])
        self.assertNotIn("--max-tip-age", disabled["args"])
        self.assertNotIn("--pq-compact-support", disabled["args"])
        self.assertNotEqual(render("freshness.enabled=true", "freshness.maxTipAge=0").returncode, 0)

    def test_pq_compact_support_flag(self):
        for extra in ((), ("mode=remote", "remote.node.release=jp")):
            ztreamer = self.ztreamer("pqCompactSupport=true", *extra)[0]
            self.assertIn("--pq-compact-support", ztreamer["args"])
            without = self.ztreamer("pqCompactSupport=false", *extra)[0]
            self.assertNotIn("--pq-compact-support", without["args"])


class LogTests(unittest.TestCase):
    """One log level for ztreamer and the PIR pods; warnings only by default."""

    def pods(self, *overrides):
        result = render(*overrides, "walletPir.publisher.enabled=true", files=["wallet-pir.yaml"])
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        containers = []
        for doc in docs:
            if doc["kind"] in ("StatefulSet", "Deployment"):
                containers += doc["spec"]["template"]["spec"]["containers"]
        return containers

    def levels(self, *overrides):
        found = {}
        for container in self.pods(*overrides):
            args = container.get("args", [])
            if "--log-filter" in args:
                found[container["name"]] = args[args.index("--log-filter") + 1]
            for variable in container.get("env", []):
                if variable["name"] == "RUST_LOG":
                    found[container["name"]] = variable["value"]
        return found

    def test_warnings_only_by_default(self):
        levels = self.levels()
        self.assertIn("ztreamer", levels)
        self.assertIn("pir-publisher", levels)
        self.assertEqual(set(levels.values()), {"warn"})

    def test_one_value_sets_every_pod(self):
        levels = self.levels("logs.level=ztreamer=debug\\,warn")
        self.assertEqual(set(levels.values()), {"ztreamer=debug,warn"})

    def test_an_empty_level_fails(self):
        self.assertNotEqual(render("logs.level=").returncode, 0)


class DnsSolverTests(unittest.TestCase):
    def test_cloudflare_solver_reads_the_token_from_a_secret(self):
        result = render("acme.solver=cloudflare")
        self.assertEqual(result.returncode, 0, result.stderr)
        issuer = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "Issuer")
        self.assertEqual(issuer["spec"]["acme"]["solvers"], [{"dns01": {
            "cnameStrategy": "Follow",
            "cloudflare": {"apiTokenSecretRef": {
                "name": "zecstack-cloudflare", "key": "api-token"}}}}])

    def test_certificates_use_ecdsa_p256_private_keys(self):
        result = render()
        self.assertEqual(result.returncode, 0, result.stderr)
        cert = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "Certificate")
        self.assertEqual(cert["spec"]["privateKey"], {
            "algorithm": "ECDSA",
            "size": 256,
            "rotationPolicy": "Always",
        })

    def test_bad_solver_fails(self):
        for override in ("acme.solver=route53", "acme.cloudflare.secretName="):
            with self.subTest(override=override):
                self.assertNotEqual(render("acme.solver=cloudflare", override).returncode, 0)


class RemotePirTests(unittest.TestCase):
    def test_region_without_pir_routes_pir_to_another_release(self):
        result = render("walletPir.remote.release=eu", "walletPir.remote.enhanceSplit=true",
                        "hosts={rpc.example.com}", release="ap")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        self.assertFalse([d for d in docs if "pir" in d["metadata"]["name"]])
        ingress = next(d for d in docs if d["kind"] == "Ingress")
        for rule in ingress["spec"]["rules"]:
            backends = {p["path"]: p["backend"]["service"]["name"] for p in rule["http"]["paths"]}
            self.assertEqual(backends["/cash.z.wallet.sdk.rpc.CompactTxStreamer/"], "ap-zecstack")
            self.assertEqual(backends["/enhance/v1/"], "eu-zecstack-pir-enhance")
            self.assertEqual(backends["/v1/enhance/"], "eu-zecstack-pir-enhance")
            self.assertEqual(backends["/status/v1/"], "eu-zecstack-pir-query")
            self.assertEqual(len(backends), 10)

    def test_remote_pir_without_split_uses_the_query_service(self):
        result = render("walletPir.remote.release=eu", release="ap")
        self.assertEqual(result.returncode, 0, result.stderr)
        ingress = next(d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "Ingress")
        names = {p["backend"]["service"]["name"] for p in ingress["spec"]["rules"][0]["http"]["paths"]}
        self.assertEqual(names, {"ap-zecstack", "eu-zecstack-pir-query"})

    def test_bad_remote_pir_settings_fail(self):
        self.assertNotEqual(render("walletPir.remote.release=Bad_Name").returncode, 0)
        self.assertEqual(render(files=["wallet-pir.yaml"]).returncode, 0)
        result = render("walletPir.remote.release=eu", files=["wallet-pir.yaml"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("remote/release", result.stderr)


class RegionTests(unittest.TestCase):
    """One release per region; the PIR region's Prometheus scrapes the others."""

    def region(self, release, *files):
        command = ["helm", "template", release, str(ROOT / "charts/zecstack"), "--namespace", "zecstack",
                   "-f", str(ROOT / "examples/single-node.yaml"), "-f", str(ROOT / "examples/remote.yaml")]
        for f in files:
            command += ["-f", str(ROOT / "examples" / f)]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return list(yaml.safe_load_all(result.stdout))

    def test_pir_region_serves_pir_on_every_host(self):
        docs = self.region("eu", "wallet-pir.yaml", "region-pir.yaml")
        self.assertFalse(any("prometheus" in d["metadata"]["name"] for d in docs))
        ingress = next(d for d in docs if d["kind"] == "Ingress")
        self.assertEqual([r["host"] for r in ingress["spec"]["rules"]], ["eu.wallet.example.com", "rpc.wallet.example.com"])
        for rule in ingress["spec"]["rules"]:
            self.assertIn("eu-zecstack-pir-query", {p["backend"]["service"]["name"] for p in rule["http"]["paths"]})
        failover = next(d for d in docs if d["metadata"]["name"] == "eu-zecstack-grpc" and d["kind"] == "TraefikService")["spec"]["failover"]
        self.assertEqual(failover["fallback"]["name"], "eu-zecstack-any")
        ztreamer = next(d for d in docs if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "eu-zecstack")
        self.assertIn("grpc", ztreamer["spec"]["template"]["spec"]["containers"][0]["readinessProbe"])
        issuer = next(d for d in docs if d["kind"] == "Issuer")
        self.assertIn("dns01", issuer["spec"]["acme"]["solvers"][0])

    def test_backend_region_lets_the_monitoring_release_scrape_it(self):
        docs = self.region("na", "region-backend.yaml")
        self.assertFalse(any("prometheus" in d["metadata"]["name"] or "grafana" in d["metadata"]["name"] for d in docs))
        self.assertFalse([d for d in docs if "pir" in d["metadata"]["name"]])
        services = {d["metadata"]["name"] for d in docs if d["kind"] == "Service"}
        self.assertTrue({"na-zecstack-metrics", "na-zecstack-zakura-metrics"} <= services)
        zakura = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "na-zecstack-zakura")
        self.assertEqual(tomllib.loads(zakura["data"]["zakura.toml"])["metrics"]["endpoint_addr"], "0.0.0.0:9999")
        policy = next(d["spec"] for d in docs if d["kind"] == "NetworkPolicy")
        rule = next(r for r in policy["ingress"] if {"protocol": "TCP", "port": 9999} in r["ports"])
        self.assertEqual(rule["from"], [{"podSelector": {"matchLabels": {
            "app.kubernetes.io/component": "server", "app.kubernetes.io/name": "prometheus",
            "app.kubernetes.io/instance": "sentinel"}}}])
        pods = {d["metadata"]["name"]: d["spec"]["template"]["spec"]["containers"][0]["resources"]
                for d in docs if d["kind"] == "StatefulSet"}
        self.assertEqual(pods["na-zecstack"]["requests"], {"cpu": "500m", "memory": "1Gi"})
        self.assertEqual(pods["na-zecstack-zakura"]["requests"], {"cpu": "1", "memory": "4Gi"})
        ingress = next(d for d in docs if d["kind"] == "Ingress")
        names = {p["backend"]["service"]["name"] for p in ingress["spec"]["rules"][0]["http"]["paths"]}
        self.assertEqual(names, {"eu-zecstack-pir-query"})
        # Without monitoring or scrapedBy, the metrics endpoints stay off.
        docs = self.region("na")
        self.assertFalse(any(d["metadata"]["name"].endswith("-metrics") for d in docs))

    def test_dashboards_filter_zecstack_metrics_by_region(self):
        for path in sorted((ROOT / "charts/zecstack/files/dashboards").glob("*.json")):
            dashboard = json.loads(path.read_text())
            names = [v["name"] for v in dashboard["templating"]["list"]]
            self.assertEqual(names[:2], ["area", "region"], path.name)
            self.assertEqual(dashboard["uid"], "zecstack-" + path.stem)
            ids = [p["id"] for p in dashboard["panels"]]
            self.assertEqual(len(ids), len(set(ids)), path.name)
            for p in dashboard["panels"]:
                for t in p.get("targets", []):
                    expr = t["expr"]
                    with self.subTest(dashboard=path.stem, panel=p["title"]):
                        # Testnet section panels are intentionally independent of Mainnet $region/$area filters.
                        if p["title"].startswith("Testnet "):
                            self.assertTrue('job="ztreamer-testnet"' in expr or '.*-testnet' in expr, expr)
                            continue
                        # Zecstack, node-exporter and kubelet metrics carry "region";
                        # Traefik joins it through node_uname_info.
                        if re.search(r'(?<![\w"])(zcash|ztreamer|zakura|pir|node|container)_', expr):
                            self.assertIn('region=~"$region",area=~"$area"', expr)
                        if "node" in names and re.search(r'(?<![\w"])(node_(cpu|disk|network)|container)_', expr):
                            self.assertIn('node=~"$node"', expr)
                        # Target labels of other metrics: the filter is set by hand.
                        for selector in re.findall(r'(?<![\w"])(?:up|scrape_duration_seconds|ALERTS|'
                                                   r'end_of_support_\w+|zecstack_region_\w+)\{[^}]*\}', expr):
                            if "region" in selector:
                                self.assertIn('region=~"$region",area=~"$area"', selector)

    def test_bad_region_settings_fail(self):
        for bad in ("region=Fra", "area=Eu", "monitoring.regions[0].release=sgp,monitoring.regions[0].area=E_U",
                    "monitoring.scrapedBy=Fra", "monitoring.regions[0].region=sgp",
                    "monitoring.regions[0].release=sgp,monitoring.regions[0].mode=other",
                    "monitoring.regions[0].release=sgp,monitoring.regions[0].extra=1"):
            with self.subTest(bad=bad):
                self.assertNotEqual(render(bad, "monitoring.enabled=true").returncode, 0)


class RemoteNodeTests(unittest.TestCase):
    """A remote release with the node of another release; the source serves node RPC."""

    def docs(self, release, *args, files=(), defaults=False):
        command = ["helm", "template", release, str(ROOT / "charts/zecstack"), "--namespace", "zecstack"]
        if not defaults:
            command += ["-f", str(ROOT / "examples/single-node.yaml")]
        for name in files:
            command += ["-f", str(ROOT / "examples" / name)]
        result = subprocess.run(command + list(args), capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [d for d in yaml.safe_load_all(result.stdout) if d]

    def fails(self, release, *args, files=()):
        command = ["helm", "template", release, str(ROOT / "charts/zecstack"), "--namespace", "zecstack",
                   "-f", str(ROOT / "examples/single-node.yaml")]
        for name in files:
            command += ["-f", str(ROOT / "examples" / name)]
        result = subprocess.run(command + list(args), capture_output=True, text=True, check=False)
        return result.returncode != 0

    def test_external_node_release_runs_no_zakura(self):
        for network, port in (("Mainnet", 8232), ("Testnet", 18232)):
            with self.subTest(network=network):
                docs = self.docs("tyo", "--set", "network=" + network, files=["region-remote-node.yaml"])
                self.assertFalse([d["metadata"]["name"] for d in docs if "zakura" in d["metadata"]["name"]])
                self.assertFalse({"ConfigMap", "NetworkPolicy", "PersistentVolumeClaim"} & {d["kind"] for d in docs})
                workloads = [d for d in docs if d["kind"] == "StatefulSet"]
                self.assertEqual([d["metadata"]["name"] for d in workloads], ["tyo-zecstack"])
                pod = workloads[0]["spec"]["template"]["spec"]
                self.assertNotIn("initContainers", pod)
                self.assertEqual([v["name"] for v in pod["volumes"]], ["tmp"])
                args = pod["containers"][0]["args"]
                self.assertNotIn("--zakura-config", args)
                self.assertNotIn("--remote-rpc-cookie", args)
                self.assertEqual(args[args.index("--remote-rpc") + 1], f"http://jp-zecstack-rpc:{port}")
                # host:port is a replication peer: the ztreamer gRPC Service of jp.
                self.assertEqual(args[args.index("--replicate-from") + 1], "jp-zecstack:9067")
                services = {d["metadata"]["name"] for d in docs if d["kind"] == "Service"}
                self.assertIn("tyo-zecstack-metrics", services)
                self.assertNotIn("tyo-zecstack-rpc", services)
                self.assertEqual(workloads[0]["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]
                                 ["requests"]["storage"], "40Gi")

    def test_external_node_settings_override_the_defaults(self):
        docs = self.docs("tyo", "--set", "remote.replicateFrom=https://snapshot.ztreamer.sh/mainnet",
                         files=["region-remote-node.yaml"])
        args = next(d for d in docs if d["kind"] == "StatefulSet")["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertEqual(args[args.index("--replicate-from") + 1], "https://snapshot.ztreamer.sh/mainnet")
        # A node URL without a release: no Zakura image needed, replicateFrom required.
        docs = self.docs("chi", "--set", "mode=remote", "--set", "remote.node.url=http://node.example.com:8232",
                         "--set", "remote.replicateFrom=use-zecstack:9067", "--set", "zakura.image.ref=")
        args = next(d for d in docs if d["kind"] == "StatefulSet")["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertEqual(args[args.index("--remote-rpc") + 1], "http://node.example.com:8232")
        self.assertEqual(args[args.index("--replicate-from") + 1], "use-zecstack:9067")
        self.assertFalse([d for d in docs if "zakura" in d["metadata"]["name"]])

    def test_bad_external_node_settings_fail(self):
        remote = ["--set", "mode=remote"]
        for args in (["--set", "remote.node.release=tyo"],
                     ["--set", "remote.node.release=Jp"],
                     ["--set", "mode=direct"],
                     ["--set", "snapshot.enabled=true", "--set", "snapshot.url=https://example.com/a.tar.zst",
                      "--set", "snapshot.sha256=" + "a" * 64],
                     ["--set", "walletPir.publisher.enabled=true"],
                     ["--set", "nodeRpc.clients={sel}"],
                     ["--set", "remote.node.url=ftp://node.example.com"],
                     ["--set", "remote.node.release=", "--set", "remote.node.url=http://node.example.com:8232"],
                     ["--set", "remote.replicateFrom=http//bad"]):
            with self.subTest(args=args):
                self.assertTrue(self.fails("tyo", *remote, *args, files=["region-remote-node.yaml"]))
        # Without remote.node, remote mode still requires a non-empty Zakura image and replicateFrom.
        self.assertTrue(self.fails("tyo", *remote, "--set", "remote.replicateFrom=jp-zecstack:9067",
                                   "--set", "zakura.image.ref="))
        docs = self.docs("tyo", *remote, "--set", "remote.replicateFrom=jp-zecstack:9067")
        zakura_sts = next(d for d in docs if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "tyo-zecstack-zakura")
        self.assertIn("zakuracore/zakura:1.11.0@sha256:", zakura_sts["spec"]["template"]["spec"]["containers"][0]["image"])

    def test_source_serves_node_rpc_only_to_its_clients(self):
        for network, port in (("Mainnet", 8232), ("Testnet", 18232)):
            with self.subTest(network=network):
                docs = self.docs("jp", "--set", "network=" + network, "--set", "nodeRpc.clients={tyo,sel}")
                sts = next(d for d in docs if d["kind"] == "StatefulSet")
                selector = sts["spec"]["selector"]["matchLabels"]
                container = sts["spec"]["template"]["spec"]["containers"][0]
                self.assertIn({"name": "rpc", "containerPort": port}, container["ports"])
                config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jp-zecstack")
                rpc = tomllib.loads(config["data"]["zakura.toml"])["rpc"]
                self.assertEqual(rpc, {"listen_addr": f"0.0.0.0:{port}", "enable_cookie_auth": False})
                service = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "jp-zecstack-rpc")
                self.assertEqual(service["spec"]["type"], "ClusterIP")
                self.assertEqual(service["spec"]["selector"], selector)
                self.assertTrue(service["spec"]["publishNotReadyAddresses"])
                self.assertEqual(service["spec"]["ports"], [{"name": "rpc", "port": port, "targetPort": "rpc"}])
                ingress = next(d for d in docs if d["kind"] == "Ingress")
                backends = {p["backend"]["service"]["name"] for r in ingress["spec"]["rules"] for p in r["http"]["paths"]}
                self.assertNotIn("jp-zecstack-rpc", backends)
                policy = next(d["spec"] for d in docs if d["kind"] == "NetworkPolicy")
                self.assertEqual(policy["podSelector"]["matchLabels"], selector)
                rules = {tuple(p["port"] for p in r["ports"]): r for r in policy["ingress"]}
                self.assertEqual(set(rules), {(9067,), (port,)})
                self.assertNotIn("from", rules[(9067,)])
                self.assertEqual(rules[(port,)]["from"], [{"podSelector": {
                    "matchLabels": {"app.kubernetes.io/name": "zecstack"},
                    "matchExpressions": [{"key": "app.kubernetes.io/instance", "operator": "In",
                                          "values": ["tyo", "sel"]}]}}])
                # The client ztreamer pods carry these labels.
                client = self.docs("tyo", files=["region-remote-node.yaml"])
                labels = next(d for d in client if d["kind"] == "StatefulSet")["spec"]["template"]["metadata"]["labels"]
                self.assertEqual(labels, {"app.kubernetes.io/name": "zecstack", "app.kubernetes.io/instance": "tyo"})

    def test_node_rpc_and_the_publisher_share_the_node(self):
        # The publisher keeps the cookie admin listener on loopback; clients get the
        # restricted listener without cookie. Zakura allows the admin listener only
        # beside a primary listener without cookie authentication.
        docs = self.docs("jp", "--set", "nodeRpc.clients={tyo}", "--set", "monitoring.scrapedBy=sentinel",
                         "--set", "walletPir.publisher.enabled=true", files=["wallet-pir.yaml"])
        config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jp-zecstack")
        rpc = tomllib.loads(config["data"]["zakura.toml"])["rpc"]
        self.assertEqual(rpc, {"listen_addr": "0.0.0.0:8232", "enable_cookie_auth": False,
                               "admin_listen_addr": "127.0.0.1:8231", "cookie_dir": "/run/zakura-rpc"})
        policy = next(d["spec"] for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "jp-zecstack")
        rules = {tuple(p["port"] for p in r["ports"]): r for r in policy["ingress"]}
        self.assertEqual(set(rules), {(9067,), (8443,), (8232,), (9999, 9190)})
        self.assertEqual(rules[(8232,)]["from"][0]["podSelector"]["matchExpressions"][0]["values"], ["tyo"])
        service = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "jp-zecstack-rpc")
        self.assertNotIn(8231, [p["port"] for p in service["spec"]["ports"]])

    def test_without_clients_node_rpc_stays_on_loopback(self):
        docs = self.docs("jp")
        self.assertFalse({"NetworkPolicy"} & {d["kind"] for d in docs})
        self.assertNotIn("jp-zecstack-rpc", {d["metadata"]["name"] for d in docs})
        container = next(d for d in docs if d["kind"] == "StatefulSet")["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual([p["name"] for p in container["ports"]], ["grpc", "metrics"])
        docs = self.docs("jp", "--set", "walletPir.publisher.enabled=true", files=["wallet-pir.yaml"])
        self.assertNotIn("jp-zecstack-rpc", {d["metadata"]["name"] for d in docs})
        config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "jp-zecstack")
        self.assertEqual(tomllib.loads(config["data"]["zakura.toml"])["rpc"]["listen_addr"], "127.0.0.1:8232")
        policy = next(d["spec"] for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == "jp-zecstack")
        self.assertNotIn(8232, [p["port"] for r in policy["ingress"] for p in r["ports"]])

    def test_bad_node_rpc_settings_fail(self):
        for args in (["--set", "nodeRpc.clients={jp}"],
                     ["--set", "nodeRpc.clients={Tyo}"],
                     ["--set", "nodeRpc.clients={tyo,tyo}"],
                     ["--set", "nodeRpc.clients={tyo}", "-f", str(ROOT / "examples/remote.yaml")]):
            with self.subTest(args=args):
                self.assertTrue(self.fails("jp", *args))

    def test_monitoring_skips_the_zakura_target_of_an_external_node(self):
        def targets(docs):
            config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-prometheus"))
            jobs = {j["job_name"]: j for j in yaml.safe_load(config["data"]["prometheus.yml"])["scrape_configs"]}
            return {job: {t for c in jobs[job]["static_configs"] for t in c["targets"]}
                    for job in ("ztreamer", "zakura") if job in jobs}
        docs = self.docs("sentinel", "--set-json",
                         'monitoring.regions=[{"release":"jp","mode":"direct"},'
                         '{"release":"tyo","area":"ap","mode":"remote-external"},{"release":"na"}]',
                         files=["monitoring.yaml"], defaults=True)
        self.assertEqual(targets(docs), {
            "ztreamer": {"jp-zecstack-metrics:9999", "tyo-zecstack-metrics:9999", "na-zecstack-metrics:9999"},
            "zakura": {"na-zecstack-zakura-metrics:9999"}})
        # A release with its own Prometheus and an external node: no Zakura job.
        docs = self.docs("tyo", "--set", "monitoring.enabled=true", "--set", "monitoring.scrapedBy=",
                         files=["region-remote-node.yaml"])
        self.assertEqual(targets(docs), {"ztreamer": {"tyo-zecstack-metrics:9999"}})


class AlertTests(unittest.TestCase):
    def test_alerts_reach_alertmanager_and_slack_url_stays_in_a_secret(self):
        result = render("monitoring.enabled=true", "monitoring.alerts.enabled=true",
                        "prometheus.alertmanager.enabled=true", release="fra", remote=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        maps = {d["metadata"]["name"]: d["data"] for d in docs if d["kind"] == "ConfigMap"}
        prometheus = yaml.safe_load(maps["fra-zecstack-prometheus"]["prometheus.yml"])
        self.assertEqual(prometheus["rule_files"], ["/etc/config/alerts.yml"])
        self.assertEqual(prometheus["global"]["external_labels"], {"deployment": "zecstack"})
        self.assertEqual(prometheus["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"],
                         ["fra-alertmanager:9093"])
        rules = yaml.safe_load(maps["fra-zecstack-prometheus"]["alerts.yml"])["groups"][0]["rules"]
        self.assertTrue({"ZtreamerDown", "ZakuraBehindTip", "PublisherStale", "PirProductNotReady",
                         "HighServerErrorRate", "HostClockNotSynced", "HostClockDriftHigh"} <= {r["alert"] for r in rules})
        self.assertTrue(all(r["labels"]["severity"] in ("warning", "critical") for r in rules))
        receiver = yaml.safe_load(maps["fra-alertmanager"]["alertmanager.yml"])["receivers"][0]
        self.assertEqual(receiver["slack_configs"][0]["api_url_file"], "/etc/alertmanager/slack/url")
        self.assertIn("CommonLabels.deployment", receiver["slack_configs"][0]["title"])
        self.assertNotIn("hooks.slack.com", result.stdout)
        alertmanager = next(d for d in docs if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "fra-alertmanager")
        volume = next(v for v in alertmanager["spec"]["template"]["spec"]["volumes"] if v["name"] == "slack")
        self.assertEqual(volume["secret"], {"secretName": "zecstack-alertmanager-slack", "optional": True})
        self.assertTrue(all(d["spec"].get("type", "ClusterIP") == "ClusterIP" for d in docs if d["kind"] == "Service"))

    def test_alerts_need_monitoring_and_alertmanager(self):
        for args in (("monitoring.alerts.enabled=true",),
                     ("monitoring.enabled=true", "monitoring.alerts.enabled=true")):
            with self.subTest(args=args):
                self.assertNotEqual(render(*args).returncode, 0)
        docs = yaml.safe_load_all(render("monitoring.enabled=true").stdout)
        self.assertFalse(any(d and "alertmanager" in d["metadata"]["name"] for d in docs))


if __name__ == "__main__":
    unittest.main()


class NotesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import shutil
        import tempfile
        cls._tmp = tempfile.TemporaryDirectory()
        cls._chart = Path(cls._tmp.name) / "chart"
        shutil.copytree(ROOT / "charts/zecstack", cls._chart)
        notes_tpl = (cls._chart / "templates/NOTES.txt").read_text()
        (cls._chart / "templates/notes-render.yaml").write_text(
            '{{- define "zecstack._notes" -}}\n' + notes_tpl + '\n{{- end -}}\n'
            'notes: |\n{{ include "zecstack._notes" . | indent 2 }}\n'
        )

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def notes(self, *overrides, defaults=False, release="zecstack", files=()):
        command = ["helm", "template", release, str(self._chart),
                   "--namespace", "zecstack", "--show-only", "templates/notes-render.yaml"]
        if not defaults:
            command += ["-f", str(ROOT / "examples/single-node.yaml")]
        for name in files:
            command += ["-f", str(ROOT / "examples" / name)]
        for override in overrides:
            command += ["--set", override]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return yaml.safe_load(result.stdout)["notes"]

    def test_public_staging_and_production_notes(self):
        staging = self.notes()
        self.assertIn("https://lightwallet.example.com", staging)
        self.assertIn("acme.environment=production", staging)
        self.assertIn("grpcurl -insecure lightwallet.example.com:443", staging)
        self.assertIn("curl -i -k https://lightwallet.example.com/health", staging)

        prod = self.notes("acme.environment=production")
        self.assertNotIn("-insecure", prod)
        self.assertNotIn("curl -i -k", prod)
        self.assertIn("grpcurl lightwallet.example.com:443", prod)
        self.assertIn("curl -i https://lightwallet.example.com/health", prod)

    def test_private_and_monitoring_only_notes(self):
        private = self.notes("ingress.enabled=false", "host=")
        self.assertIn("zecstack-zecstack.zecstack.svc.cluster.local:9067", private)
        self.assertNotIn("Public endpoints", private)

        mon = self.notes(defaults=True, release="sentinel", files=["monitoring.yaml"])
        self.assertIn("port-forward svc/sentinel-grafana 3000:80", mon)
        self.assertIn("get secret sentinel-grafana", mon)
        self.assertNotIn("Wallet backend", mon)


class DashboardTests(unittest.TestCase):
    def test_dashboard_json_matches_its_generator(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["python3", str(ROOT / "tools/dashboard.py"), tmp], check=True)
            made = {p.name: p.read_text() for p in Path(tmp).glob("*.json")}
            have = {p.name: p.read_text() for p in (ROOT / "charts/zecstack/files/dashboards").glob("*.json")}
            self.assertEqual(made, have, "run `make dashboard`")

    def test_testnet_monitoring_scrapes_separate_job_and_dashboard_section(self):
        result = render(
            defaults=True, files=["monitoring.yaml"], release="sentinel",
            *[
                "monitoring.testnetRegions[0].release=dfw",
                "monitoring.testnetRegions[0].region=dfw",
                "monitoring.testnetRegions[0].area=na",
                "monitoring.testnetRegions[0].namespace=zecstack-testnet",
                "monitoring.testnetRegions[1].release=sg",
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-prometheus"))
        jobs = {j["job_name"]: j for j in yaml.safe_load(config["data"]["prometheus.yml"])["scrape_configs"]}
        self.assertIn("ztreamer-testnet", jobs)
        tlabels = {t: c["labels"] for c in jobs["ztreamer-testnet"]["static_configs"] for t in c["targets"]}
        self.assertEqual(
            tlabels["dfw-zecstack-metrics.zecstack-testnet.svc:9999"],
            {"network": "testnet", "testnet_region": "dfw", "testnet_area": "na", "testnet_namespace": "zecstack-testnet"},
        )
        self.assertEqual(
            tlabels["sg-zecstack-metrics.zecstack-testnet.svc:9999"],
            {"network": "testnet", "testnet_region": "sg", "testnet_namespace": "zecstack-testnet"},
        )
        for lbls in tlabels.values():
            self.assertNotIn("region", lbls)
            self.assertNotIn("area", lbls)

        overview = json.loads((ROOT / "charts/zecstack/files/dashboards/overview.json").read_text())
        row_titles = [p["title"] for p in overview["panels"] if p["type"] == "row"]
        self.assertIn("Testnet", row_titles)
        ids = [p["id"] for p in overview["panels"]]
        self.assertEqual(len(ids), len(set(ids)))
        testnet_row = next(p for p in overview["panels"] if p["type"] == "row" and p["title"] == "Testnet")
        mainnet_panels = [p for p in overview["panels"] if p["gridPos"]["y"] < testnet_row["gridPos"]["y"]]
        for p in mainnet_panels:
            for t in p.get("targets", []):
                if "zcash_chain_verified_block_height" in t["expr"]:
                    self.assertIn('network!="testnet"', t["expr"], p["title"])
                if "kube_pod_status_ready" in t["expr"]:
                    self.assertIn('namespace!~".*-testnet"', t["expr"], p["title"])
