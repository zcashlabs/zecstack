"""Exercise restore failures and restarts with real zstd archives and a fake HTTP peer."""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
