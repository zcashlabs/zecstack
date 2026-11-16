"""Materialize pod addresses, validate the upstream config, then start PIR."""
import json
import os
from pathlib import Path
import shutil
import signal
import ssl
import subprocess
import sys
import time
import base64
import urllib.request
import urllib.error


def bootstrap_publisher(config):
    """Seed genuine blocks 0..1; the normal publisher performs full backfill."""
    chain = config["chain"]
    while True:
        try:
            cookie = Path(chain["rpc_cookie"]).read_bytes().strip()
            request = urllib.request.Request(chain["rpc_url"],
                json.dumps({"jsonrpc": "2.0", "id": "bootstrap", "method": "getblockhash", "params": [1]}).encode(),
                {"Content-Type": "application/json", "Authorization": "Basic " + base64.b64encode(cookie).decode()})
            with urllib.request.urlopen(request, timeout=10) as response:
                if json.load(response).get("result"):
                    break
        except (OSError, ValueError):
            pass
        print("Waiting for authenticated Zakura RPC", flush=True)
        time.sleep(5)

    history = config.get("transparent_history", {})
    if history.get("enabled"):
        settings = history["settings"]
        active = Path(settings["publication_root"]) / "active.json"
        initial = Path(settings["initial_publication"]) / "shards.json"
        if not active.exists() and not initial.exists():
            subprocess.run(["/usr/local/bin/zecstack-bootstrap", chain["rpc_url"],
                            chain["rpc_cookie"], settings["data_dir"]], check=True)
            cutoff = settings["recent_from"]
            # The seed is below the archive/recent boundary. A two-tier cutoff
            # must lie inside the journal; the live publisher applies it later.
            geometry = settings["archive_geometry"] if cutoff > 1 else settings["recent_geometry"]
            publish = ["/usr/local/bin/pir-publisher", "publish-history",
                "--data-dir", settings["data_dir"], "--output", settings["initial_publication"],
                "--through", "1", "--recent-geometry", geometry,
                "--range-profile", settings.get("range_profile", "zcash-transparent-range-v1"),
                "--directory-choice", settings.get("directory_choice", "off"),
                "--source-sha", settings["source_sha"],
                "--zakura-rpc-url", chain["rpc_url"], "--zakura-cookie", chain["rpc_cookie"]]
            if cutoff == 1:
                publish += ["--recent-from", "1", "--archive-geometry", settings["archive_geometry"]]
            subprocess.run(publish, check=True)
    details = config.get("transaction_details", {})
    if details.get("enabled"):
        settings = details["settings"]
        if not (Path(settings["root"]) / "active.json").exists():
            subprocess.run(["/usr/local/bin/zecstack-bootstrap", chain["rpc_url"],
                            chain["rpc_cookie"], settings["journal"]], check=True)
            subprocess.run(["/usr/local/bin/pir-publisher", "detail", "bootstrap",
                "--root", settings["root"], "--journal", settings["journal"],
                "--start", "1", "--through", "1"], check=True)


def materialize(value, pod_ip):
    if isinstance(value, str):
        return value.replace("${POD_IP}", pod_ip)
    if isinstance(value, dict):
        return {k: materialize(v, pod_ip) for k, v in value.items()}
    if isinstance(value, list):
        return [materialize(v, pod_ip) for v in value]
    return value


def wait_for_local_publishers(config, timeout=120, poll=3):
    """Wait for authenticated discovery before the query host's one-shot startup."""
    origins = set()
    for name, product in config.items():
        if not isinstance(product, dict) or not product.get('enabled'):
            continue
        settings = product['settings']
        if name == 'enhance':
            settings = settings['synchronization']
            origin, ca = settings['publisher_origin'], settings['trusted_ca']
        else:
            origin, ca = settings['publisher'], settings['publisher_ca']
        if not origin.startswith('https://') or not ca:
            raise ValueError('local publisher discovery requires HTTPS and a trusted CA')
        origins.add((origin.rstrip('/'), ca))
    deadline = time.monotonic() + timeout
    for origin, ca in sorted(origins):
        context = ssl.create_default_context(cafile=ca)
        while True:
            try:
                with urllib.request.urlopen(origin + '/.well-known/pir-service-discovery',
                                            context=context, timeout=5) as response:
                    if not isinstance(json.load(response), dict):
                        raise ValueError('invalid publisher discovery document')
                break
            except urllib.error.HTTPError as error:
                if error.code < 500 and error.code != 429:
                    raise
            except urllib.error.URLError as error:
                if isinstance(error.reason, ssl.SSLCertVerificationError):
                    raise
            if time.monotonic() >= deadline:
                raise TimeoutError('local publisher discovery did not become reachable')
            print('Waiting for local publisher HTTPS discovery', flush=True)
            time.sleep(min(poll, max(0, deadline - time.monotonic())))


def main():
    role = sys.argv[1]
    if role not in ("publisher", "query-server"):
        raise SystemExit("invalid PIR role")
    config = materialize(json.loads(Path(sys.argv[2]).read_text()), os.environ["POD_IP"])
    target = Path("/tmp/pir-config.json")
    target.write_text(json.dumps(config))
    command = ["/usr/local/bin/pir-" + role, "--config", str(target)]
    subprocess.run(command + ["--check"], check=True)
    if os.environ.get("PIR_METRICS") == "true":
        from pir_metrics import start
        enabled = [key for key, value in config.items() if isinstance(value, dict) and value.get("enabled")]
        progress = {}
        if role == "publisher":
            for product, field in (("transparent_history", "listen"), ("transaction_details", "status_listen")):
                listen = config.get(product, {}).get("settings", {}).get(field)
                if product in enabled and listen:
                    progress[product] = "http://" + listen + "/v1/status"
        start(os.environ["POD_IP"], 9190 if role == "publisher" else 9191,
              os.environ.get("PIR_METRICS_ROLE", role), "http://" + config["management_listen"],
              enabled, progress)
    if role == "publisher":
        cookie = config.get("chain", {}).get("rpc_cookie")
        while cookie and not Path(cookie).is_file():
            print("Waiting for Zakura RPC cookie", flush=True)
            time.sleep(5)
    minimum_free = int(os.environ.get("PIR_MINIMUM_FREE_BYTES", "0"))
    while shutil.disk_usage("/data").free < minimum_free:
        print("Waiting for free disk space; PIR data is retained", flush=True)
        time.sleep(15)
    if role == "publisher" and os.environ.get("PIR_BOOTSTRAP_GENESIS") == "true":
        bootstrap_publisher(config)
    if role == "query-server" and os.environ.get("PIR_WAIT_FOR_PUBLISHER") == "true":
        wait_for_local_publishers(config)
    child = subprocess.Popen(command)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda received, frame: child.send_signal(received))
    while child.poll() is None:
        if shutil.disk_usage("/data").free < minimum_free:
            print("Free disk reserve reached; stopping PIR and retaining data", flush=True)
            child.terminate()
            try:
                child.wait(timeout=240)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            raise SystemExit(75)
        time.sleep(3)
    record = {"role": role, "exit_code": child.returncode, "unix_time": int(time.time())}
    for name in ("memory.peak", "memory.events"):
        try:
            record[name] = (Path("/sys/fs/cgroup") / name).read_text().strip()
        except OSError:
            pass
    with Path("/data/pir-exits.jsonl").open("a") as output:
        output.write(json.dumps(record) + "\n")
    print("PIR process exited: " + json.dumps(record), flush=True)
    raise SystemExit(child.returncode)


if __name__ == "__main__":
    main()
