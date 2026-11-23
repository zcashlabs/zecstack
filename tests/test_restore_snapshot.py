"""Exercise restore failures and restarts with real zstd archives and a fake HTTP peer."""
import functools
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import os
from pathlib import Path
import re
import ssl
import subprocess
import tarfile
import tempfile
import threading
import unittest
import urllib.request
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "charts/zecstack/files/restore_snapshot.py"
spec = importlib.util.spec_from_file_location("restore_snapshot", SCRIPT)
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)
URL = "https://example.com/zakura.tar.zst"


class Response(io.BytesIO):
    def __init__(self, data, offset=None):
        super().__init__(data if offset is None else data[offset:])
        self.status = 200 if offset is None else 206
        self.url = URL
        self.headers = {"Content-Length": str(len(data) if offset is None else len(data) - offset)}
        if offset is not None:
            self.headers["Content-Range"] = f"bytes {offset}-{len(data)-1}/{len(data)}"


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"
        self.archive = self.root / "fixture.tar.zst"
        self.make_archive()

    def make_archive(self, entries=None):
        if entries is None:
            entries = [("state/v30/mainnet/CURRENT", b"MANIFEST-000001\n"),
                       ("state/v30/mainnet/MANIFEST-000001", os.urandom(8192))]
        with tarfile.open(self.archive, "w:zst") as output:
            for name, value in entries:
                member = tarfile.TarInfo(name)
                if value is None:
                    member.type = tarfile.SYMTYPE
                    member.linkname = "/tmp/outside"
                    output.addfile(member)
                else:
                    member.size = len(value)
                    output.addfile(member, io.BytesIO(value))
        self.data = self.archive.read_bytes()
        self.sha = hashlib.sha256(self.data).hexdigest()

    def run_restore(self, sha=None):
        restore.restore(self.cache, URL, sha or self.sha, "Mainnet", reserve=0)

    def test_restore_and_restart_preserve_database(self):
        with patch.object(restore.urllib.request, "urlopen", return_value=Response(self.data)):
            self.run_restore()
        current = self.cache / "state/v30/mainnet/CURRENT"
        self.assertEqual(current.read_text(), "MANIFEST-000001\n")
        self.assertFalse((self.cache / ".zecstack-snapshot").exists())
        current.write_text("node advanced")
        with patch.object(restore.urllib.request, "urlopen") as fetch:
            self.run_restore()
            fetch.assert_not_called()
        self.assertEqual(current.read_text(), "node advanced")

    def test_existing_unmarked_data_is_not_replaced(self):
        self.cache.mkdir()
        (self.cache / "existing").write_text("keep")
        with patch.object(restore.urllib.request, "urlopen") as fetch:
            self.run_restore()
            fetch.assert_not_called()
        self.assertEqual((self.cache / "existing").read_text(), "keep")

    def test_snapshot_cdn_accepts_identified_downloader(self):
        def fetch(request, timeout):
            agent = request.get_header("User-agent", "Python-urllib/3.14")
            if agent.startswith("Python-urllib/"):
                raise restore.urllib.error.HTTPError(URL, 403, "Forbidden", {}, None)
            return Response(self.data)
        with patch.object(restore.urllib.request, "urlopen", side_effect=fetch):
            self.run_restore()
        self.assertTrue((self.cache / "state/v30/mainnet/CURRENT").exists())

    def test_checksum_mismatch_never_installs_state(self):
        with patch.object(restore.urllib.request, "urlopen", return_value=Response(self.data)):
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                self.run_restore("0" * 64)
        self.assertFalse((self.cache / "state").exists())
        self.assertFalse(list(self.cache.rglob("*.tar.zst")))

    def test_partial_download_resumes_and_discards_partial_extraction(self):
        work = self.cache / ".zecstack-snapshot"
        stage = work / "extract/state/v30/mainnet"
        stage.mkdir(parents=True)
        (stage / "partial").write_text("incomplete")
        offset = 128
        (work / f"{self.sha}.tar.zst").write_bytes(self.data[:offset])
        with patch.object(restore.urllib.request, "urlopen", return_value=Response(self.data, offset)) as fetch:
            self.run_restore()
        self.assertEqual(fetch.call_args.args[0].get_header("Range"), f"bytes={offset}-")
        self.assertFalse((self.cache / "state/v30/mainnet/partial").exists())
        self.assertTrue((self.cache / "state/v30/mainnet/CURRENT").exists())

    def test_server_can_ignore_range(self):
        work = self.cache / ".zecstack-snapshot"
        work.mkdir(parents=True)
        (work / f"{self.sha}.tar.zst").write_bytes(self.data[:128])
        with patch.object(restore.urllib.request, "urlopen", return_value=Response(self.data)):
            self.run_restore()
        self.assertTrue((self.cache / "state/v30/mainnet/CURRENT").exists())

    def test_parallel_retry_preserves_download_control_file(self):
        work = self.cache / ".zecstack-snapshot"
        work.mkdir(parents=True)
        archive = work / f"{self.sha}.tar.zst"
        control = archive.with_name(archive.name + ".aria2")
        archive.write_bytes(self.data[:128])
        control.write_bytes(b"pending pieces")
        with patch.object(restore, "download_parallel", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                restore.restore(self.cache, URL, self.sha, "Mainnet", reserve=0, connections=4)
        self.assertEqual(archive.read_bytes(), self.data[:128])
        self.assertEqual(control.read_bytes(), b"pending pieces")
        self.assertFalse((self.cache / "state").exists())

    def test_failed_extraction_retries_verified_download(self):
        with patch.object(restore.urllib.request, "urlopen", return_value=Response(self.data)):
            with patch.object(restore.os, "sync", side_effect=OSError("interrupted")):
                with self.assertRaisesRegex(OSError, "interrupted"):
                    self.run_restore()
        self.assertFalse((self.cache / "state").exists())
        with patch.object(restore.urllib.request, "urlopen") as fetch:
            self.run_restore()
            fetch.assert_not_called()
        self.assertTrue((self.cache / "state/v30/mainnet/CURRENT").exists())

    def test_invalid_archives_never_install_state(self):
        for entry in [("state/../../outside", b"bad"),
                      ("/state/v30/mainnet/CURRENT", b"bad"),
                      ("state/v30/mainnet/link", None),
                      ("state/v30/testnet/CURRENT", b"bad"),
                      ("state/v30/mainnet/not-a-database", b"bad")]:
            with self.subTest(entry=entry[0]):
                self.make_archive([entry])
                with patch.object(restore.urllib.request, "urlopen", return_value=Response(self.data)):
                    with self.assertRaises(RuntimeError):
                        self.run_restore()
                self.assertFalse((self.cache / "state").exists())
        self.assertFalse((self.root / "outside").exists())

    def test_insufficient_disk_never_installs_state(self):
        with patch.object(restore.urllib.request, "urlopen", return_value=Response(self.data)):
            with patch.object(restore.shutil, "disk_usage") as disk:
                disk.return_value.free = 0
                with self.assertRaisesRegex(RuntimeError, "Insufficient disk"):
                    self.run_restore()
        self.assertFalse((self.cache / "state").exists())


class Server(BaseHTTPRequestHandler):
    """HTTPS file server with Range support and fault settings."""
    data = b""
    ranges = True        # False: ignore Range and send the full object.
    fail = set()         # Range starts that fail once with 500.
    slow = None          # This range start waits, then records the requests seen.
    seen = None
    agents, requests, active, peak = [], [], 0, 0
    lock = threading.Lock()

    def do_GET(self):
        cls = type(self)
        with cls.lock:
            cls.agents.append(self.headers.get("User-Agent", ""))
            cls.active += 1
            cls.peak = max(cls.peak, cls.active)
        try:
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
            if not (cls.ranges and match):
                self.send(200, cls.data)
                return
            start, end = int(match[1]), min(int(match[2]), len(cls.data) - 1)
            with cls.lock:
                cls.requests.append(start)
                failed = start in cls.fail
                cls.fail.discard(start)
            if failed:
                self.send(500, b"")
                return
            if start == cls.slow:
                threading.Event().wait(0.5)  # time.sleep is patched
                with cls.lock:
                    cls.seen = len(cls.requests)
            self.send(206, cls.data[start:end + 1],
                      {"Content-Range": f"bytes {start}-{end}/{len(cls.data)}"})
        finally:
            with cls.lock:
                cls.active -= 1

    def send(self, status, body, headers=None):
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class StreamRestoreTests(unittest.TestCase):
    """Streamed restore against a local HTTPS server."""

    @classmethod
    def setUpClass(cls):
        cls.certs = tempfile.TemporaryDirectory()
        cert, key = Path(cls.certs.name) / "cert.pem", Path(cls.certs.name) / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"https://localhost:{cls.server.server_port}/zakura.tar.zst"
        cls.client = ssl.create_default_context(cafile=str(cert))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.certs.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"
        self.archive = self.root / "fixture.tar.zst"
        RestoreTests.make_archive(self, [
            ("state/v30/mainnet/CURRENT", b"MANIFEST-000001\n"),
            ("state/v30/mainnet/MANIFEST-000001", os.urandom(8192)),
            ("state/v30/mainnet/000001.sst", os.urandom(200_000))])
        Server.data, Server.ranges, Server.fail, Server.slow = self.data, True, set(), None
        Server.agents, Server.requests, Server.peak = [], [], 0
        opener = functools.partial(urllib.request.urlopen, context=self.client)
        # Trust the test certificate; use small ranges; do not wait between retries.
        for target, name, value in ((restore.urllib.request, "urlopen", opener),
                                    (restore, "RANGE", 4096),
                                    (restore.time, "sleep", lambda seconds: None)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_restore(self, sha=None, connections=4):
        restore.restore(self.cache, self.url, sha or self.sha, "Mainnet", reserve=0,
                        connections=connections, stream=True)

    def assertRestored(self):
        state = self.cache / "state/v30/mainnet"
        self.assertEqual((state / "CURRENT").read_text(), "MANIFEST-000001\n")
        self.assertEqual(len((state / "000001.sst").read_bytes()), 200_000)
        self.assertFalse((self.cache / ".zecstack-snapshot").exists())

    def test_parallel_ranges_restore_in_order(self):
        self.run_restore()
        self.assertRestored()
        # Each range once, in parallel, with the identified user agent.
        self.assertEqual(sorted(Server.requests), list(range(0, len(self.data), 4096)))
        self.assertGreater(len(Server.requests), 10)
        self.assertTrue(all(a.startswith("zecstack-snapshot/") for a in Server.agents))
        self.assertLessEqual(Server.peak, 4)
        # No archive file is written: the stream goes to the tar reader.
        self.assertFalse(list(self.cache.rglob("*.tar.zst")))

    def test_one_connection_and_a_server_without_range(self):
        self.run_restore(connections=1)
        self.assertRestored()
        restore.shutil.rmtree(self.cache)
        Server.ranges = False
        self.run_restore()
        self.assertRestored()

    def test_slow_range_bounds_the_read_ahead(self):
        # Workers stop at 2 * connections + 2 ranges after the next range to read.
        Server.slow = 4096
        self.run_restore()
        self.assertRestored()
        self.assertGreater(len(Server.requests), 20)
        self.assertLessEqual(Server.seen, 2 + 10)

    def test_failed_range_is_retried(self):
        Server.fail = {4096 * 3, 4096 * 7}
        self.run_restore()
        self.assertRestored()
        self.assertEqual(Server.requests.count(4096 * 3), 2)

    def test_checksum_mismatch_removes_staged_data(self):
        with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch; staged data removed"):
            self.run_restore("0" * 64)
        self.assertFalse((self.cache / "state").exists())
        self.assertFalse((self.cache / ".zecstack-snapshot/extract").exists())
        # The next attempt starts again from zero and succeeds.
        self.run_restore()
        self.assertRestored()

    def test_restart_discards_an_interrupted_attempt(self):
        work = self.cache / ".zecstack-snapshot"
        (work / "extract/state/v30/mainnet").mkdir(parents=True)
        (work / "extract/state/v30/mainnet/partial").write_text("incomplete")
        (work / f"{self.sha}.tar.zst").write_bytes(self.data[:128])
        self.run_restore()
        self.assertRestored()
        self.assertFalse((self.cache / "state/v30/mainnet/partial").exists())

    def test_existing_data_is_kept(self):
        self.cache.mkdir()
        (self.cache / "existing").write_text("keep")
        self.run_restore()
        self.assertEqual(Server.agents, [])
        self.assertFalse((self.cache / "state").exists())

    def test_invalid_archives_never_install_state(self):
        for entry in [("state/../../outside", b"bad"),
                      ("state/v30/mainnet/link", None),
                      ("state/v30/testnet/CURRENT", b"bad")]:
            with self.subTest(entry=entry[0]):
                RestoreTests.make_archive(self, [entry])
                Server.data = self.data
                with self.assertRaises(RuntimeError):
                    self.run_restore()
                self.assertFalse((self.cache / "state").exists())
                self.assertFalse((self.cache / ".zecstack-snapshot/extract").exists())
        self.assertFalse((self.root / "outside").exists())

    def test_truncated_object_fails(self):
        Server.data = self.data[:-1000]
        with self.assertRaises((RuntimeError, tarfile.TarError)):
            self.run_restore()
        self.assertFalse((self.cache / "state").exists())

    def test_insufficient_disk_never_installs_state(self):
        with patch.object(restore.shutil, "disk_usage") as disk:
            disk.return_value.free = 0
            with self.assertRaisesRegex(RuntimeError, "Insufficient disk"):
                self.run_restore()
        self.assertFalse((self.cache / "state").exists())


# Runs one streamed restore in a new process and prints its peak RSS (VmHWM) in MiB.
CHILD = """
import functools, importlib.util, re, ssl, sys, urllib.request
from pathlib import Path
script, url, sha, cache, ca, connections = sys.argv[1:]
spec = importlib.util.spec_from_file_location("restore_snapshot", script)
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)
restore.urllib.request.urlopen = functools.partial(
    urllib.request.urlopen, context=ssl.create_default_context(cafile=ca))
restore.log = lambda message: None
restore.restore(Path(cache), url, sha, "Mainnet", reserve=0, connections=int(connections), stream=True)
print(int(re.search(r"VmHWM:\\s+(\\d+)", Path("/proc/self/status").read_text())[1]) // 1024)
"""


@unittest.skipUnless(Path("/proc/self/status").exists(), "needs Linux /proc")
class MemoryTests(unittest.TestCase):
    """Peak memory of a streamed restore at 1, 6 and 16 connections.

    The archive (about 320 MiB, incompressible like RocksDB files) is larger
    than the read-ahead at 16 connections, so the buffers fill up.
    """

    @classmethod
    def setUpClass(cls):
        StreamRestoreTests.setUpClass.__func__(cls)
        cls.temp = tempfile.TemporaryDirectory()
        archive = Path(cls.temp.name) / "big.tar.zst"
        with tarfile.open(archive, "w:zst") as output:
            member = tarfile.TarInfo("state/v30/mainnet/CURRENT")
            member.size = 16
            output.addfile(member, io.BytesIO(b"MANIFEST-000001\n"))
            for index in range(5):
                member = tarfile.TarInfo(f"state/v30/mainnet/{index:06}.sst")
                member.size = 64 << 20
                output.addfile(member, io.BytesIO(os.urandom(member.size)))
        cls.data = archive.read_bytes()
        cls.sha = hashlib.sha256(cls.data).hexdigest()
        archive.unlink()

    @classmethod
    def tearDownClass(cls):
        StreamRestoreTests.tearDownClass.__func__(cls)
        cls.temp.cleanup()

    def test_peak_memory_fits_the_chart_estimate(self):
        Server.data, Server.ranges, Server.fail, Server.slow = self.data, True, set(), None
        ca = str(Path(self.certs.name) / "cert.pem")
        peaks = {}
        for connections in (1, 6, 16):
            cache = Path(self.temp.name) / f"cache{connections}"
            result = subprocess.run(["python3", "-I", "-c", CHILD, str(SCRIPT), self.url, self.sha,
                                     str(cache), ca, str(connections)],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            peaks[connections] = int(result.stdout.split()[-1])
            restore.shutil.rmtree(cache)
        print(f"\nStreamed restore peak RSS (MiB) by connections: {peaks}", flush=True)
        for connections, peak in peaks.items():
            # The estimate in templates/_snapshot.tpl: 128 MiB + 16 MiB per connection.
            self.assertLessEqual(peak, 128 + 16 * connections, peaks)
        # The read-ahead grows with the connections: 2 ranges of 8 MiB each.
        self.assertLessEqual((peaks[16] - peaks[6]) / 10, 20, peaks)


if __name__ == "__main__":
    unittest.main()
