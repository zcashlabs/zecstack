"""PIR manifest contracts: private controls, safe node readiness, durable state."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import ssl
import threading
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

    def test_invalid_pir_configuration_is_rejected(self):
        for override in ('mode=direct,walletPir.publisher.enabled=true',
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
            '/cash.z.wallet.sdk.rpc.CompactTxStreamer/', '/enhance/v1/',
            '/status/v1/', '/transparent/v1/', '/receiver/v1/'])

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
