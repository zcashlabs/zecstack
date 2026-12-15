"""PIR manifest contracts: private controls, safe node readiness, durable state."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import ssl
import threading
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class PirTests(unittest.TestCase):
    def test_memory_metrics_separate_anonymous_cache_and_unavailable_counters(self):
        spec = importlib.util.spec_from_file_location('metrics', ROOT / 'charts/zecstack/files/pir_metrics.py')
        metrics = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(metrics)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'memory.current').write_text('1000')
            (root / 'memory.peak').write_text('1200')
            (root / 'memory.max').write_text('max')
            (root / 'memory.stat').write_text('anon 200\nfile 700\n')
            (root / 'memory.events').write_text('oom 3\noom_kill 2\n')
            (root / 'meminfo').write_text('MemTotal: 9999 kB\nMemAvailable: 2048 kB\n')
            values = metrics.resources(root, root / 'meminfo', root)
            self.assertEqual(values['pir_cgroup_anon_bytes'], 200)
            self.assertEqual(values['pir_cgroup_file_bytes'], 700)
            self.assertEqual(values['pir_host_memory_available_bytes'], 2048 * 1024)
            self.assertEqual(values['pir_cgroup_oom_kills_total'], 2)
            self.assertNotIn('pir_cgroup_memory_limit_bytes', values)
            (root / 'memory.stat').unlink()
            self.assertNotIn('pir_cgroup_anon_bytes', metrics.resources(root, root / 'meminfo', root))

    def test_local_discovery_retries_unavailable_but_preserves_tls_validation(self):
        spec = importlib.util.spec_from_file_location('launch', ROOT / 'charts/zecstack/files/pir-launch.py')
        launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launch)
        class Handler(BaseHTTPRequestHandler):
            calls = 0
            unavailable = False
            def do_GET(self):
                Handler.calls += 1
                self.send_response(503 if Handler.calls == 1 or Handler.unavailable else 200)
                self.end_headers()
                self.wfile.write(b'{"products":{}}')
            def log_message(self, *args):
                pass
        with tempfile.TemporaryDirectory() as directory:
            cert, key = Path(directory)/'cert.pem', Path(directory)/'key.pem'
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                            '-keyout',str(key),'-out',str(cert),'-subj','/CN=localhost',
                            '-addext','subjectAltName=DNS:localhost'],check=True,capture_output=True)
            server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert,key)
            server.socket = context.wrap_socket(server.socket,server_side=True)
            worker = threading.Thread(target=server.serve_forever,daemon=True)
            worker.start()
            config = {'status':{'enabled':True,'settings':{'publisher':f'https://localhost:{server.server_port}','publisher_ca':str(cert)}}}
            try:
                launch.wait_for_local_publishers(config,timeout=1,poll=.01)
                self.assertEqual(Handler.calls,2)
                Handler.unavailable = True
                with self.assertRaises(TimeoutError):
                    launch.wait_for_local_publishers(config,timeout=.02,poll=.01)
                config['status']['settings']['publisher'] = f'https://127.0.0.1:{server.server_port}'
                with self.assertRaises(urllib.error.URLError) as failure:
                    launch.wait_for_local_publishers(config,timeout=1,poll=.01)
                self.assertIsInstance(failure.exception.reason,ssl.SSLCertVerificationError)
            finally:
                server.shutdown()
                server.server_close()
                worker.join()

    def render(self, *args):
        return subprocess.run([
            "helm", "template", "trial", str(ROOT / "charts/zecstack"),
            "--namespace", "zecstack", "-f", str(ROOT / "examples/single-node.yaml"),
            "-f", str(ROOT / "examples/remote.yaml"),
            "-f", str(ROOT / "examples/wallet-pir.yaml"), *args,
        ], capture_output=True, text=True)

    def test_query_config_and_readiness(self):
        result = self.render("--set", "ingress.enabled=false")
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = list(yaml.safe_load_all(result.stdout))
        config = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'].endswith('-pir'))
        query = json.loads(config['data']['query.json'])
        self.assertEqual(query['public_listen'], '${POD_IP}:8090')
        self.assertEqual(query['management_listen'], '127.0.0.1:18081')
        for product in ('enhance', 'status', 'receiver', 'transparent_history', 'transaction_details'):
            self.assertTrue(query[product]['enabled'])
        self.assertTrue(query['transparent_history']['settings']['full_holdings'])
        sts = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'].endswith('-pir-query'))
        container = sts['spec']['template']['spec']['containers'][0]
        self.assertIn('http://127.0.0.1:18081/ready', container['readinessProbe']['exec']['command'])
        self.assertNotIn('livenessProbe', container)
        reserve = next(e['value'] for e in container['env'] if e['name'] == 'PIR_MINIMUM_FREE_BYTES')
        self.assertEqual(int(reserve), 30 * 1024**3)
        self.assertEqual(sts['spec']['volumeClaimTemplates'][0]['spec']['accessModes'], ['ReadWriteOnce'])
        service = next(d for d in docs if d['kind'] == 'Service' and d['metadata']['name'].endswith('-pir-query'))
        self.assertEqual([p['port'] for p in service['spec']['ports']], [8090])
        self.assertFalse(service['spec'].get('publishNotReadyAddresses', False))

    def test_publisher_cookie_is_shared_only_with_node(self):
        result = self.render('--set', 'walletPir.publisher.enabled=true')
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = list(yaml.safe_load_all(result.stdout))
        node = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'].endswith('-zakura'))
        pod = node['spec']['template']['spec']
        containers = {c['name']: c for c in pod['containers']}
        self.assertEqual(set(containers), {'zakura', 'pir-publisher', 'pir-https'})
        self.assertEqual(containers['pir-https']['resources']['limits']['memory'], '128Mi')
        self.assertNotIn('readinessProbe', containers['pir-publisher'])
        self.assertEqual(containers['zakura']['readinessProbe']['httpGet']['path'], '/ready')
        cookie = next(m for m in containers['pir-publisher']['volumeMounts'] if m['name'] == 'rpc-cookie')
        self.assertTrue(cookie['readOnly'])
        self.assertEqual(next(v for v in pod['volumes'] if v['name'] == 'rpc-cookie')['emptyDir']['medium'], 'Memory')
        config = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'].endswith('-zakura'))
        self.assertIn('admin_listen_addr = "127.0.0.1:8231"', config['data']['zakura.toml'])
        service = next(d for d in docs if d['kind'] == 'Service' and d['metadata']['name'].endswith('-zakura'))
        self.assertNotIn(8231, [p['port'] for p in service['spec']['ports']])
        self.assertTrue(service['spec']['publishNotReadyAddresses'])
        pvc = next(d for d in docs if d['kind'] == 'PersistentVolumeClaim' and d['metadata']['name'].endswith('-pir-publisher'))
        self.assertEqual(pvc['metadata']['annotations']['helm.sh/resource-policy'], 'keep')

    def test_direct_publisher_shares_the_ztreamer_pod(self):
        result = self.render('--set', 'mode=direct', '--set', 'walletPir.publisher.enabled=true',
                             '--set', 'zakura.storage.existingClaim=data-trial-zecstack-zakura-0',
                             '--set', 'monitoring.scrapedBy=sentinel')
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = list(yaml.safe_load_all(result.stdout))
        names = {d['metadata']['name'] for d in docs if d['kind'] == 'StatefulSet'}
        self.assertNotIn('trial-zecstack-zakura', names)
        sts = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'] == 'trial-zecstack')
        pod = sts['spec']['template']['spec']
        containers = {c['name']: c for c in pod['containers']}
        self.assertEqual(set(containers), {'ztreamer', 'pir-publisher', 'pir-https'})
        self.assertIn('checksum/publisher', sts['spec']['template']['metadata']['annotations'])
        # The node writes the cookie, the publisher only reads it; the cookie stays in memory.
        mounts = {c: {m['name']: m for m in containers[c]['volumeMounts']} for c in containers}
        self.assertNotIn('readOnly', mounts['ztreamer']['rpc-cookie'])
        self.assertTrue(mounts['pir-publisher']['rpc-cookie']['readOnly'])
        self.assertNotIn('rpc-cookie', mounts['pir-https'])
        volumes = {v['name']: v for v in pod['volumes']}
        self.assertEqual(volumes['rpc-cookie']['emptyDir']['medium'], 'Memory')
        # The Zakura state and identity stay on the existing claim, at the remote-mode paths.
        self.assertEqual(volumes['zakura-data']['persistentVolumeClaim']['claimName'], 'data-trial-zecstack-zakura-0')
        self.assertEqual(mounts['ztreamer']['zakura-data']['mountPath'], '/var/lib/zakura')
        config = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'trial-zecstack')
        toml = tomllib.loads(config['data']['zakura.toml'])
        self.assertEqual(toml['state']['cache_dir'], '/var/lib/zakura/state')
        self.assertEqual(toml['network']['identity_dir'], '/var/lib/zakura/identity')
        # Node RPC is loopback only; the publisher uses the authenticated admin listener.
        self.assertEqual(toml['rpc']['listen_addr'], '127.0.0.1:8232')
        self.assertEqual(toml['rpc']['admin_listen_addr'], '127.0.0.1:8231')
        self.assertEqual(toml['rpc']['cookie_dir'], '/run/zakura-rpc')
        self.assertNotIn('metrics', toml)
        self.assertNotIn('tracing', toml)
        self.assertFalse([d for d in docs if d['kind'] == 'Service' and d['metadata']['name'] == 'trial-zecstack-zakura'])
        # The publisher Services select the ztreamer pod.
        selector = sts['spec']['selector']['matchLabels']
        for name in ('trial-zecstack-pir-publisher', 'trial-zecstack-pir-publisher-metrics'):
            service = next(d for d in docs if d['kind'] == 'Service' and d['metadata']['name'] == name)
            self.assertEqual(service['spec']['selector'], selector, name)
        pvc = next(d for d in docs if d['kind'] == 'PersistentVolumeClaim' and d['metadata']['name'] == 'trial-zecstack-pir-publisher')
        self.assertEqual(pvc['metadata']['annotations']['helm.sh/resource-policy'], 'keep')
        # Only PIR pods reach the publications; wallet gRPC stays open.
        policy = next(d for d in docs if d['kind'] == 'NetworkPolicy' and d['metadata']['name'] == 'trial-zecstack')
        self.assertEqual(policy['spec']['podSelector']['matchLabels'], selector)
        rules = {tuple(p['port'] for p in r['ports']): r for r in policy['spec']['ingress']}
        self.assertNotIn('from', rules[(9067,)])
        self.assertIn('pir-query', rules[(8443,)]['from'][0]['podSelector']['matchExpressions'][0]['values'])
        self.assertIn((9999, 9190), rules)
        self.assertNotIn(8231, [p for r in rules for p in r])
        self.assertNotIn(8232, [p for r in rules for p in r])

    def test_direct_mode_without_a_claim_keeps_the_state_in_the_ztreamer_volume(self):
        result = self.render('--set', 'mode=direct', '--set', 'walletPir.publisher.enabled=true')
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = list(yaml.safe_load_all(result.stdout))
        config = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'trial-zecstack')
        toml = tomllib.loads(config['data']['zakura.toml'])
        self.assertEqual(toml['state']['cache_dir'], '/var/lib/ztreamer/zakura')
        sts = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'] == 'trial-zecstack')
        self.assertNotIn('zakura-data', {v['name'] for v in sts['spec']['template']['spec']['volumes']})

    def test_invalid_pir_configuration_is_rejected(self):
        for override in ('zakura.storage.existingClaim=old-zakura',
                         'walletPir.query.config.management_listen=0.0.0.0:18081',
                         'walletPir.query.config.public_listen=0.0.0.0:8090',
                         'walletPir.query.replicas=2'):
            with self.subTest(override=override):
                self.assertNotEqual(self.render('--set', override).returncode, 0)

    def test_ingress_exposes_only_wallet_prefixes(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        ingress = next(d for d in yaml.safe_load_all(result.stdout) if d['kind'] == 'Ingress')
        paths = ingress['spec']['rules'][0]['http']['paths']
        self.assertEqual([p['path'] for p in paths], [
            '/cash.z.wallet.sdk.rpc.CompactTxStreamer/', '/health', '/enhance/v1/',
            '/status/v1/', '/transparent/v1/', '/receiver/v1/',
            '/v1/enhance/', '/v1/status/', '/v2/', '/v1/receiver/'])

    def test_local_publisher_uses_tls_and_query_gets_only_ca(self):
        result = self.render('--set', 'walletPir.publisher.enabled=true,walletPir.query.useLocalPublisher=true')
        self.assertEqual(result.returncode, 0, result.stderr)
        docs = list(yaml.safe_load_all(result.stdout))
        config = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'].endswith('-pir'))
        query = json.loads(config['data']['query.json'])
        origin = 'https://trial-zecstack-pir-publisher.zecstack.svc:8443'
        for name in ('status', 'receiver', 'transparent_history', 'transaction_details'):
            self.assertEqual(query[name]['settings']['publisher'], origin)
            self.assertEqual(query[name]['settings']['publisher_ca'], '/etc/pir-ca/ca.crt')
        self.assertEqual(query['enhance']['settings']['synchronization']['publisher_origin'], origin)
        caddy = config['data']['Caddyfile']
        self.assertIn('path /.well-known/pir-service-discovery\n', caddy)
        self.assertIn('method GET', caddy)
        self.assertIn('respond 404', caddy)
        self.assertNotIn('handle /control', caddy)
        sts = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'].endswith('-pir-query'))
        ca = next(v for v in sts['spec']['template']['spec']['volumes'] if v['name'] == 'publisher-ca')
        self.assertEqual(ca['secret']['items'], [{'key': 'ca.crt', 'path': 'ca.crt'}])
        self.assertNotEqual(self.render('--set', 'walletPir.query.useLocalPublisher=true').returncode, 0)

    def test_pod_address_materialization_preserves_typed_settings(self):
        spec = importlib.util.spec_from_file_location('launch', ROOT / 'charts/zecstack/files/pir-launch.py')
        launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launch)
        value = {'listen': '${POD_IP}:8090', 'nested': [True, 12, None, '$(touch forbidden)']}
        self.assertEqual(launch.materialize(value, '10.42.1.5'),
                         {'listen': '10.42.1.5:8090', 'nested': [True, 12, None, '$(touch forbidden)']})


class TwoNodeTests(unittest.TestCase):
    def render(self, *args):
        return subprocess.run([
            "helm", "template", "trial", str(ROOT / "charts/zecstack"),
            "--namespace", "zecstack", "-f", str(ROOT / "examples/single-node.yaml"),
            "-f", str(ROOT / "examples/remote.yaml"),
            "-f", str(ROOT / "examples/wallet-pir.yaml"),
            "-f", str(ROOT / "examples/two-node.yaml"), *args,
        ], capture_output=True, text=True)

    def docs(self, *args):
        result = self.render(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return list(yaml.safe_load_all(result.stdout))

    def test_each_workload_runs_on_its_node(self):
        docs = self.docs('--set', 'monitoring.enabled=true')
        pods = {d['metadata']['name']: d['spec']['template']['spec'] for d in docs
                if d['kind'] in ('StatefulSet', 'Deployment')}
        expected = {'trial-zecstack': 'backend', 'trial-zecstack-zakura': 'backend',
                    'trial-zecstack-pir-query': 'query'}
        for name, role in expected.items():
            self.assertEqual(pods[name]['nodeSelector'], {'zecstack-role': role}, name)
        monitoring = [s for n, s in pods.items() if n not in expected]
        self.assertTrue(monitoring)
        for spec in monitoring:
            self.assertEqual(spec['nodeSelector'], {'zecstack-role': 'backend'})

    def test_no_placement_by_default(self):
        result = subprocess.run([
            "helm", "template", "trial", str(ROOT / "charts/zecstack"), "--namespace", "zecstack",
            "-f", str(ROOT / "examples/single-node.yaml"), "-f", str(ROOT / "examples/remote.yaml"),
            "-f", str(ROOT / "examples/wallet-pir.yaml")], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        for d in yaml.safe_load_all(result.stdout):
            if d['kind'] == 'StatefulSet':
                spec = d['spec']['template']['spec']
                for key in ('nodeSelector', 'affinity', 'tolerations'):
                    self.assertNotIn(key, spec)

    def test_pir_has_its_own_public_host_and_certificate(self):
        docs = self.docs()
        ingresses = {d['metadata']['name']: d for d in docs if d['kind'] == 'Ingress'}
        wallet, pir = ingresses['trial-zecstack'], ingresses['trial-zecstack-pir']
        self.assertEqual([r['host'] for r in wallet['spec']['rules']], ['wallet.example.com'])
        self.assertEqual([p['path'] for p in wallet['spec']['rules'][0]['http']['paths']],
                         ['/cash.z.wallet.sdk.rpc.CompactTxStreamer/', '/health'])
        self.assertEqual([r['host'] for r in pir['spec']['rules']], ['pir.example.com'])
        paths = pir['spec']['rules'][0]['http']['paths']
        self.assertEqual([p['path'] for p in paths],
                         ['/enhance/v1/', '/status/v1/', '/transparent/v1/', '/receiver/v1/',
                          '/v1/enhance/', '/v1/status/', '/v2/', '/v1/receiver/'])
        self.assertFalse(any('internal' in p['path'] or p['path'] in ('/', '/ready', '/health')
                             for p in paths))
        self.assertEqual({p['backend']['service']['name'] for p in paths}, {'trial-zecstack-pir-query'})
        certs = {d['spec']['secretName']: d['spec']['dnsNames'] for d in docs if d['kind'] == 'Certificate'}
        self.assertEqual(certs[pir['spec']['tls'][0]['secretName']], ['pir.example.com'])
        self.assertEqual(certs[wallet['spec']['tls'][0]['secretName']], ['wallet.example.com'])
        self.assertEqual(len(certs), 2)
        for cert in (d for d in docs if d['kind'] == 'Certificate'):
            self.assertEqual(cert['spec']['privateKey'], {
                'algorithm': 'ECDSA',
                'size': 256,
                'rotationPolicy': 'Always',
            })

    def test_query_reaches_publisher_by_service_dns_with_ca(self):
        docs = self.docs()
        config = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'].endswith('-pir'))
        query = json.loads(config['data']['query.json'])
        self.assertEqual(query['status']['settings']['publisher'],
                         'https://trial-zecstack-pir-publisher.zecstack.svc:8443')
        self.assertEqual(query['enhance']['settings']['synchronization']['trusted_ca'], '/etc/pir-ca/ca.crt')
        policy = next(d for d in docs if d['kind'] == 'NetworkPolicy' and d['metadata']['name'].endswith('-zakura'))
        rule = policy['spec']['ingress'][0]
        self.assertEqual(rule['ports'], [{'protocol': 'TCP', 'port': 8443}])
        selector = rule['from'][0]['podSelector']
        self.assertEqual(selector['matchLabels'], {'app.kubernetes.io/instance': 'trial'})
        self.assertEqual(selector['matchExpressions'], [{
            'key': 'app.kubernetes.io/name', 'operator': 'In',
            'values': ['pir-query', 'pir-enhance-worker', 'pir-enhance-router', 'pir-enhance-ingress']}])

    def test_publisher_https_limit_is_configurable(self):
        docs = self.docs('--set', 'walletPir.publisher.https.resources.limits.memory=512Mi')
        node = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'].endswith('-zakura'))
        https = next(c for c in node['spec']['template']['spec']['containers'] if c['name'] == 'pir-https')
        self.assertEqual(https['resources']['limits']['memory'], '512Mi')

    def test_readiness_can_route_ready_products_alone(self):
        def probe(*args):
            docs = self.docs(*args)
            sts = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'].endswith('-pir-query'))
            return sts['spec']['template']['spec']['containers'][0]['readinessProbe']['exec']['command']
        self.assertIn('http://127.0.0.1:18081/ready', probe())
        command = probe('--set', 'walletPir.query.readiness=any')
        self.assertEqual(command[:2], ['python3', '-c'])
        self.assertIn('http://127.0.0.1:18081/health', command[2])
        script = command[2]
        for health, code in (({'a': True, 'b': False}, 0), ({'a': False, 'b': False}, 1)):
            body = json.dumps({'products': {k: {'phase': 'running', 'ready': v} for k, v in health.items()}, 'ready': False})
            stub = script.replace("urllib.request.urlopen('http://127.0.0.1:18081/health', timeout=4)",
                                  "__import__('io').StringIO(" + repr(body) + ")")
            self.assertEqual(subprocess.run(['python3', '-c', stub]).returncode, code, health)
        self.assertNotEqual(self.render('--set', 'walletPir.query.readiness=some').returncode, 0)

    def test_new_claim_prefix_selects_a_new_query_volume(self):
        docs = self.docs('--set', 'walletPir.query.storage.claimPrefix=data-fra')
        sts = next(d for d in docs if d['kind'] == 'StatefulSet' and d['metadata']['name'].endswith('-pir-query'))
        self.assertEqual(sts['spec']['volumeClaimTemplates'][0]['metadata']['name'], 'data-fra')
        mounts = sts['spec']['template']['spec']['containers'][0]['volumeMounts']
        self.assertEqual(next(m for m in mounts if m['mountPath'] == '/data')['name'], 'data-fra')
        for bad in ('walletPir.query.storage.claimPrefix=Data_1',
                    'walletPir.query.host=https://pir.example.com',
                    'placement.nodeSelector.zecstack-role=1'):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.render('--set', bad).returncode, 0)


class EnhanceSplitTests(unittest.TestCase):
    render = TwoNodeTests.render
    docs = TwoNodeTests.docs

    def split(self, *args):
        return self.docs('--set', 'walletPir.enhanceSplit.enabled=true', *args)

    def test_roles_follow_the_publisher_and_name_their_peers(self):
        docs = self.split()
        cm = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'] == 'trial-zecstack-pir-enhance')
        roles = {k[:-5]: json.loads(v) for k, v in cm['data'].items()}
        self.assertEqual(set(roles), {'worker', 'router', 'ingress'})
        origin = 'https://trial-zecstack-pir-publisher.zecstack.svc:8443'
        for config in roles.values():
            self.assertEqual(config['management_listen'], '127.0.0.1:18081')
            self.assertEqual(set(config) - {'management_listen', 'public_listen'}, {'enhance'})
            sync = config['enhance']['settings']['synchronization']
            self.assertEqual((sync['publisher_origin'], sync['trusted_ca']), (origin, '/etc/pir-ca/ca.crt'))
        worker, router, ingress = (roles[r]['enhance']['settings'] for r in ('worker', 'router', 'ingress'))
        self.assertEqual((worker['role'], worker['listen']), ('worker', '${POD_IP}:8091'))
        self.assertEqual(worker['synchronization']['shards'], [0, 1, 2, 3, 4])
        self.assertNotIn('public_listen', roles['worker'])
        peer = 'http://trial-zecstack-pir-enhance-{0}-{1}.trial-zecstack-pir-enhance-{0}.zecstack.svc:{2}'
        workers = [peer.format('worker', i, 8091) for i in (0, 1)]
        self.assertEqual(router['role'], 'packing-router')
        self.assertEqual(router['synchronization']['workers'], {str(d): workers for d in range(5)})
        self.assertEqual(ingress['role'], 'query-ingress')
        self.assertEqual(roles['ingress']['public_listen'], '${POD_IP}:8090')
        self.assertEqual(ingress['control_listen'], '127.0.0.1:8083')
        routers = ingress['synchronization']['routers']
        self.assertEqual(set(routers), {str(d) for d in range(24)})
        self.assertEqual(routers['7'], [{'control_origin': peer.format('router', 0, 8093),
                                         'query_origin': peer.format('router', 0, 8092)}])
        query = json.loads(next(d for d in docs if d['kind'] == 'ConfigMap'
                                and d['metadata']['name'] == 'trial-zecstack-pir')['data']['query.json'])
        self.assertNotIn('enhance', query)
        self.assertTrue(query['status']['enabled'])

    def test_pods_run_on_the_query_node_with_the_shared_token(self):
        docs = self.split('--set', 'walletPir.enhanceSplit.workers=3')
        sets = {d['metadata']['name']: d for d in docs if d['kind'] == 'StatefulSet'}
        replicas = {r: sets['trial-zecstack-pir-enhance-' + r]['spec']['replicas'] for r in ('worker', 'router', 'ingress')}
        self.assertEqual(replicas, {'worker': 3, 'router': 1, 'ingress': 1})
        for role in ('worker', 'router', 'ingress'):
            sts = sets['trial-zecstack-pir-enhance-' + role]
            pod = sts['spec']['template']['spec']
            self.assertEqual(pod['nodeSelector'], {'zecstack-role': 'query'})
            self.assertEqual(sts['spec']['podManagementPolicy'], 'Parallel')
            env = {e['name']: e for e in pod['containers'][0]['env']}
            self.assertEqual(env['ENHANCE_INTERNAL_TOKEN']['valueFrom']['secretKeyRef'],
                             {'name': 'trial-zecstack-pir-enhance-token', 'key': 'token'})
            self.assertEqual(env['PIR_METRICS_ROLE']['value'], 'enhance-' + role)
            self.assertIn('/etc/pir-enhance/%s.json' % role, pod['containers'][0]['command'])
            self.assertIn('http://127.0.0.1:18081/ready', pod['containers'][0]['readinessProbe']['exec']['command'])
        secrets = [d for d in docs if d['kind'] == 'Secret' and d['metadata']['name'] == 'trial-zecstack-pir-enhance-token']
        self.assertEqual(len(secrets), 1)
        self.assertGreaterEqual(len(secrets[0]['data']['token']), 64)
        docs = self.split('--set', 'walletPir.enhanceSplit.internalTokenSecret=mine')
        self.assertFalse([d for d in docs if d['kind'] == 'Secret' and 'enhance' in d['metadata']['name']])

    def test_only_peers_reach_private_listeners(self):
        docs = self.split()
        policies = {d['metadata']['name']: d['spec']['ingress'] for d in docs if d['kind'] == 'NetworkPolicy'}
        def rule(role):
            [only] = policies['trial-zecstack-pir-enhance-' + role]
            return only.get('from'), [p['port'] for p in only['ports']]
        source = lambda r: [{'podSelector': {'matchLabels': {
            'app.kubernetes.io/name': 'pir-enhance-' + r, 'app.kubernetes.io/instance': 'trial'}}}]
        self.assertEqual(rule('worker'), (source('router'), [8091]))
        self.assertEqual(rule('router'), (source('ingress'), [8092, 8093]))
        self.assertEqual(rule('ingress'), (None, [8090]))

    def test_wallets_reach_enhance_through_its_ingress(self):
        docs = self.split()
        pir = next(d for d in docs if d['kind'] == 'Ingress' and d['metadata']['name'] == 'trial-zecstack-pir')
        backends = {p['path']: p['backend']['service']['name'] for p in pir['spec']['rules'][0]['http']['paths']}
        for path, backend in backends.items():
            self.assertEqual(backend, 'trial-zecstack-pir-enhance' if 'enhance' in path else 'trial-zecstack-pir-query', path)
        service = next(d for d in docs if d['kind'] == 'Service' and d['metadata']['name'] == 'trial-zecstack-pir-enhance')
        self.assertEqual(service['spec']['selector']['app.kubernetes.io/name'], 'pir-enhance-ingress')

    def test_monitoring_scrapes_each_role(self):
        docs = self.split('--set', 'monitoring.enabled=true')
        prom = next(d for d in docs if d['kind'] == 'ConfigMap' and 'prometheus.yml' in (d.get('data') or {}))
        jobs = {j['job_name']: j for j in yaml.safe_load(prom['data']['prometheus.yml'])['scrape_configs']}
        self.assertEqual(jobs['pir-enhance']['static_configs'][0]['targets'], [
            'trial-zecstack-pir-enhance-worker-0.trial-zecstack-pir-enhance-worker:9191',
            'trial-zecstack-pir-enhance-worker-1.trial-zecstack-pir-enhance-worker:9191',
            'trial-zecstack-pir-enhance-router-0.trial-zecstack-pir-enhance-router:9191',
            'trial-zecstack-pir-enhance-ingress-0.trial-zecstack-pir-enhance-ingress:9191'])

    def test_bad_split_settings_fail(self):
        for bad in ('walletPir.enhanceSplit.domains={0,1,2,3,4,5}',
                    'walletPir.enhanceSplit.domains={24}',
                    'walletPir.enhanceSplit.workers=0',
                    'walletPir.query.config.enhance.enabled=false'):
            with self.subTest(bad=bad):
                self.assertNotEqual(self.render('--set', 'walletPir.enhanceSplit.enabled=true', '--set', bad).returncode, 0)
