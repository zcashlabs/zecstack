"""Restore a checksum-pinned Zakura archive into an unused cache (Python 3.14+)."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request

CHUNK = 1024 * 1024
RESERVE = 10 * 1024**3
# Streamed restore: the size of one HTTP range request. The reader holds
# window(connections) + 1 range buffers: 2 * RANGE (16 MiB) per connection.
# Measured peak RSS (tests/test_restore_snapshot.py, MemoryTests): about
# 100 MiB + 16 MiB per connection. The chart sets the memory limit from it.
RANGE = 8 * 1024 * 1024


def window(connections):
    """Ranges fetched or in flight ahead of the reader."""
    return 2 * connections + 2
# The public snapshot CDN rejects Python's generic default user agent.
USER_AGENT = "zecstack-snapshot/0.4"


def log(message):
    print(message, flush=True)


def matches_checksum(path, expected):
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == expected


def copy_stream(source, target, disk, reserve):
    """Copy with bounded memory, disk headroom and progress messages."""
    total, last = 0, time.monotonic()
    while chunk := source.read(CHUNK):
        if shutil.disk_usage(disk).free < len(chunk) + reserve:
            raise RuntimeError("Insufficient disk space; keep 10 GiB free during restore")
        target.write(chunk)
        total += len(chunk)
        if time.monotonic() - last >= 30:
            log(f"Transferred {total / 1024**3:.1f} GiB in this attempt")
            last = time.monotonic()
    return total


def download_parallel(url, archive, expected, reserve, connections):
    """Use aria2's resumable range downloads and verify its completed output."""
    downloader = shutil.which("aria2c")
    if downloader is None:
        raise RuntimeError("Parallel download requires aria2c in the snapshot image")
    command = [downloader, "--continue=true", "--auto-file-renaming=false",
               "--allow-overwrite=true", "--file-allocation=none",
               "--follow-torrent=false", "--follow-metalink=false",
               f"--user-agent={USER_AGENT}", "--enable-color=false",
               "--show-console-readout=false", "--summary-interval=30",
               "--max-tries=5", "--retry-wait=5", "--connect-timeout=15", "--timeout=60",
               f"--max-connection-per-server={connections}", f"--split={connections}",
               "--min-split-size=16M", f"--dir={archive.parent}", f"--out={archive.name}", url]
    with subprocess.Popen(command) as process:
        while process.poll() is None:
            if shutil.disk_usage(archive.parent).free < reserve:
                process.terminate()
                raise RuntimeError("Insufficient disk space; keep 10 GiB free during restore")
            time.sleep(5)
        if process.returncode:
            raise RuntimeError(f"aria2 download failed with status {process.returncode}; retry will resume")
    if not matches_checksum(archive, expected):
        archive.unlink(missing_ok=True)
        archive.with_name(archive.name + ".aria2").unlink(missing_ok=True)
        raise RuntimeError("Snapshot SHA-256 mismatch; download removed")
    log("Archive SHA-256 verified")


def download(url, archive, expected, reserve, connections=1):
    """Resume an interrupted HTTPS transfer, then verify all archive bytes."""
    if matches_checksum(archive, expected):
        log("Archive checksum already verified")
        return
    if connections > 1:
        download_parallel(url, archive, expected, reserve, connections)
        return
    offset = archive.stat().st_size if archive.exists() else 0
    headers = {"User-Agent": USER_AGENT}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=60)
    except urllib.error.HTTPError as error:
        if error.code == 416:
            # A complete but invalid file cannot be resumed. Retry from zero next time.
            archive.unlink(missing_ok=True)
        raise
    with response:
        if not response.url.startswith("https://"):
            raise RuntimeError("Snapshot redirect must use HTTPS")
        if response.status == 206:
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if not match or int(match[1]) != offset or int(match[2]) + 1 != int(match[3]):
                raise RuntimeError("Invalid download resume response")
            mode = "ab"
        elif response.status == 200:
            mode = "wb"  # The server can ignore Range and send the full archive.
        else:
            raise RuntimeError(f"Unexpected HTTP status: {response.status}")
        with archive.open(mode) as target:
            copied = copy_stream(response, target, archive.parent, reserve)
        length = response.headers.get("Content-Length")
        if length is not None and copied != int(length):
            raise RuntimeError("Incomplete download; the next init attempt will resume it")
    if not matches_checksum(archive, expected):
        archive.unlink()
        raise RuntimeError("Snapshot SHA-256 mismatch; download removed")
    log("Archive SHA-256 verified")


def extract(archive, stage, network, reserve):
    """Extract a downloaded archive file."""
    with archive.open("rb") as source:
        extract_from(source, stage, network, reserve)


def extract_from(source, stage, network, reserve):
    """Accept only regular database files and directories for the selected network."""
    count, total, last = 0, 0, time.monotonic()
    with tarfile.open(fileobj=source, mode="r|zst", bufsize=64 * 1024) as stream:
        for member in stream:
            path = PurePosixPath(member.name)
            parts = path.parts
            if path.is_absolute() or ".." in parts or not parts or parts[0] != "state":
                raise RuntimeError(f"Unsafe archive path: {member.name}")
            if len(parts) >= 2 and not re.fullmatch(r"v[0-9]+", parts[1]):
                raise RuntimeError(f"Unexpected database version path: {member.name}")
            if len(parts) >= 3 and parts[2] != network.lower():
                raise RuntimeError(f"Snapshot network does not match {network}")
            if not (member.isdir() or member.isfile()) or (member.isfile() and len(parts) < 4):
                raise RuntimeError(f"Unsupported archive entry: {member.name}")
            target = stage.joinpath(*parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with stream.extractfile(member) as source, target.open("xb") as output:
                    copied = copy_stream(source, output, stage, reserve)
                if copied != member.size:
                    raise RuntimeError(f"Incomplete archive entry: {member.name}")
                count += 1
                total += copied
                if time.monotonic() - last >= 30:
                    log(f"Extracted {count} files, {total / 1024**3:.1f} GiB")
                    last = time.monotonic()
    if not list((stage / "state").glob(f"v*/{network.lower()}/CURRENT")):
        raise RuntimeError("Snapshot has no RocksDB CURRENT file")
    log(f"Extracted {count} database files")


class RangeStream:
    """Read an HTTPS object in order while threads fetch the next ranges.

    read() returns the bytes in order and adds them to the SHA-256. When the
    server ignores Range, one sequential GET reads the object.

    Memory: the ranges use a fixed set of window + 1 buffers (fetched, in
    flight, and the one in use). The buffers are used again: no allocation
    per range, so freed memory cannot accumulate in the allocator.
    """

    def __init__(self, url, connections, size=None):
        size = size or RANGE
        self.url, self.size = url, size
        self.digest, self.done, self.total = hashlib.sha256(), 0, None
        self.current, self.view, self.offset = None, memoryview(b""), 0
        self.response, self.error, self.stopped = None, None, False
        self.ranges, self.results, self.next = [], {}, 0
        self.window, self.free = window(connections), []
        self.condition, self.lock = threading.Condition(), threading.Lock()
        self.started = self.last = time.monotonic()
        response = self.open(0, size - 1)
        if response.status == 200:
            # The server ignores Range: read the full object on this connection.
            self.response = response
            length = response.headers.get("Content-Length")
            self.total = None if length is None else int(length)
            return
        with response:
            self.total = self.content_range(response, 0, size - 1)
            self.ranges = [(start, min(start + size, self.total) - 1)
                           for start in range(0, self.total, size)]
            self.results[0] = self.body(response, *self.ranges[0], self.buffer())
        self.pending = iter(range(1, len(self.ranges)))
        for _ in range(min(connections, len(self.ranges) - 1)):
            threading.Thread(target=self.worker, daemon=True).start()

    def buffer(self):
        with self.condition:
            return self.free.pop() if self.free else bytearray(self.size)

    def open(self, start, end):
        request = urllib.request.Request(self.url, headers={
            "User-Agent": USER_AGENT, "Range": f"bytes={start}-{end}"})
        response = urllib.request.urlopen(request, timeout=60)
        if not response.url.startswith("https://"):
            response.close()
            raise RuntimeError("Snapshot redirect must use HTTPS")
        if response.status not in (200, 206):
            response.close()
            raise RuntimeError(f"Unexpected HTTP status: {response.status}")
        return response

    def content_range(self, response, start, end):
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if not match:
            raise RuntimeError("Invalid range response")
        total = int(match[3])
        if (int(match[1]) != start or int(match[2]) != min(end, total - 1)
                or (self.total is not None and total != self.total)):
            raise RuntimeError("Invalid range response")
        return total

    @staticmethod
    def body(response, start, end, buffer):
        """Read the range into buffer. Return (buffer, length)."""
        length = end - start + 1
        view, filled = memoryview(buffer)[:length], 0
        while filled < length:
            count = response.readinto(view[filled:])
            if not count:
                raise RuntimeError(f"Incomplete range {start}-{end}")
            filled += count
        return buffer, length

    def fetch(self, start, end, buffer):
        for attempt in range(1, 6):
            if self.stopped:
                return None
            try:
                with self.open(start, end) as response:
                    if response.status != 206:
                        raise RuntimeError("Server stopped answering range requests")
                    self.content_range(response, start, end)
                    return self.body(response, start, end, buffer)
            except (OSError, RuntimeError) as error:
                if attempt == 5:
                    raise
                log(f"Range {start}-{end} failed ({error}); retry {attempt}")
                time.sleep(5 * attempt)

    def worker(self):
        try:
            while True:
                with self.lock:
                    index = next(self.pending, None)
                if index is None:
                    return
                with self.condition:
                    self.condition.wait_for(lambda: self.stopped or index < self.next + self.window)
                    if self.stopped:
                        return
                data = self.fetch(*self.ranges[index], self.buffer())
                with self.condition:
                    if data is None or self.stopped:
                        return
                    self.results[index] = data
                    self.condition.notify_all()
        except BaseException as error:  # read() raises it.
            with self.condition:
                self.error = self.error or error
                self.condition.notify_all()

    def refill(self):
        """Take the next bytes in order. Return False at the end of the object."""
        if self.response is not None:
            self.view = memoryview(self.response.read(self.size))
        elif self.next == len(self.ranges):
            self.view = memoryview(b"")
        else:
            with self.condition:
                self.condition.wait_for(lambda: self.error or self.next in self.results)
                if self.next not in self.results:
                    raise RuntimeError(f"Snapshot download failed: {self.error}")
                if self.current is not None:
                    self.free.append(self.current)
                self.current, length = self.results.pop(self.next)
                self.view = memoryview(self.current)[:length]
                self.next += 1
                self.condition.notify_all()
        self.offset = 0
        if not self.view:
            return False
        self.digest.update(self.view)
        self.done += len(self.view)
        if time.monotonic() - self.last >= 30:
            self.last = time.monotonic()
            rate = self.done / (self.last - self.started) / 1024**2
            of = "" if self.total is None else f" of {self.total / 1024**3:.1f}"
            log(f"Downloaded {self.done / 1024**3:.1f}{of} GiB, {rate:.0f} MiB/s")
        return True

    def read(self, size=-1):
        if self.offset == len(self.view) and not self.refill():
            return b""
        if size is None or size < 0:
            size = len(self.view) - self.offset
        # A copy: the buffer is used again for a later range.
        data = bytes(self.view[self.offset:self.offset + size])
        self.offset += len(data)
        return data

    def finish(self):
        """Read the bytes after the end of the tar stream. Return the SHA-256."""
        while self.refill():
            pass
        if self.total is not None and self.done != self.total:
            raise RuntimeError("Incomplete download")
        return self.digest.hexdigest()

    def close(self):
        with self.condition:
            self.stopped = True
            self.results.clear()
            self.free.clear()
            self.current, self.view = None, memoryview(b"")
            self.condition.notify_all()
        if self.response is not None:
            self.response.close()


def stream_restore(url, stage, expected, network, reserve, connections):
    """Download and extract in one pass. Remove the staged data on any failure."""
    stage.mkdir()
    try:
        source = RangeStream(url, connections)
        try:
            extract_from(source, stage, network, reserve)
            digest = source.finish()
        finally:
            source.close()
        if digest != expected:
            raise RuntimeError("Snapshot SHA-256 mismatch; staged data removed")
        log("Archive SHA-256 verified")
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def restore(cache, url, expected, network, reserve=RESERVE, connections=1, stream=False):
    """Stage on the same volume, then atomically install state; never replace live data.

    stream=False: download the archive (resumable), verify it, then extract.
    Peak disk: archive plus state. stream=True: download and extract in one
    pass and verify the SHA-256 at the end. Peak disk: the state only. An
    interrupted streamed restore starts again from zero.
    """
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
        raise ValueError("A SHA-256 checksum is required")
    if not url.startswith("https://") or network not in ("Mainnet", "Testnet"):
        raise ValueError("Use an HTTPS URL and Mainnet or Testnet")
    if not 1 <= connections <= 16:
        raise ValueError("Snapshot connections must be between 1 and 16")
    expected = expected.lower()
    if cache.is_symlink():
        raise RuntimeError("Cache directory must not be a symlink")
    cache.mkdir(parents=True, exist_ok=True)
    work = cache / ".zecstack-snapshot"
    if work.is_symlink():
        raise RuntimeError("Restore directory must not be a symlink")
    if any(path != work for path in cache.iterdir()):
        # Also handles a restart between the atomic rename and scratch cleanup.
        log("Existing node data found; skip snapshot restore")
        if work.exists():
            shutil.rmtree(work)
        return
    work.mkdir(exist_ok=True)
    stage = work / "extract"
    if stream:
        # A streamed restore cannot reuse anything of an earlier attempt.
        for path in work.iterdir():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        log(f"Streaming Zakura archive snapshot ({connections} connections)")
        stream_restore(url, stage, expected, network, reserve, connections)
        install(cache, work, stage)
        return
    # Only a download with this checksum can be reused. Never reuse extracted files.
    archive = work / f"{expected}.tar.zst"
    control = archive.with_name(archive.name + ".aria2")
    for path in work.iterdir():
        if (path == archive or (connections > 1 and path == control)) and path.is_file() and not path.is_symlink():
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    log("Downloading Zakura archive snapshot")
    download(url, archive, expected, reserve, connections)
    stage.mkdir()
    log("Extracting Zakura archive snapshot")
    extract(archive, stage, network, reserve)
    install(cache, work, stage)


def install(cache, work, stage):
    """Atomically move the verified state into the cache."""
    # Persist writes before publishing a state tree that future attempts will adopt.
    os.sync()
    (stage / "state").rename(cache / "state")
    os.sync()
    shutil.rmtree(work)
    log("Snapshot restore complete")


def main():
    restore(Path(os.environ["CACHE_DIR"]), os.environ["SNAPSHOT_URL"],
            os.environ["SNAPSHOT_SHA256"], os.environ["NETWORK"],
            connections=int(os.environ.get("SNAPSHOT_CONNECTIONS", "1")),
            stream=os.environ.get("SNAPSHOT_STREAM", "false") == "true")


if __name__ == "__main__":
    main()
