"""Restore a checksum-pinned Zakura archive into an unused cache (Python 3.14+)."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import time
import urllib.error
import urllib.request

CHUNK = 8 * 1024 * 1024
RESERVE = 10 * 1024**3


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
               "--user-agent=zecstack-snapshot/0.4", "--enable-color=false",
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
    # The public snapshot CDN rejects Python's generic default user agent.
    headers = {"User-Agent": "zecstack-snapshot/0.4"}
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
    """Accept only regular database files and directories for the selected network."""
    count, total, last = 0, 0, time.monotonic()
    with tarfile.open(archive, mode="r|zst") as stream:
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


def restore(cache, url, expected, network, reserve=RESERVE, connections=1):
    """Stage on the same volume, then atomically install state; never replace live data."""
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
    stage = work / "extract"
    stage.mkdir()
    log("Extracting Zakura archive snapshot")
    extract(archive, stage, network, reserve)
    # Persist writes before publishing a state tree that future attempts will adopt.
    os.sync()
    (stage / "state").rename(cache / "state")
    os.sync()
    shutil.rmtree(work)
    log("Snapshot restore complete")


def main():
    restore(Path(os.environ["CACHE_DIR"]), os.environ["SNAPSHOT_URL"],
            os.environ["SNAPSHOT_SHA256"], os.environ["NETWORK"],
            connections=int(os.environ.get("SNAPSHOT_CONNECTIONS", "1")))


if __name__ == "__main__":
    main()
