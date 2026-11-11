"""Export aggregate PIR readiness and container usage; no wallet data."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import threading
import urllib.request

PRODUCTS = ("enhance", "status", "transparent_history", "transaction_details", "receiver")


def resources(cgroup=Path("/sys/fs/cgroup"), meminfo=Path("/proc/meminfo"), data=Path("/data")):
    """Keep resident anonymous memory distinct from reclaimable file cache."""
    values = {}
    for source, metric in (("memory.current", "pir_cgroup_memory_bytes"),
                           ("memory.peak", "pir_cgroup_memory_peak_bytes"),
                           ("memory.max", "pir_cgroup_memory_limit_bytes")):
        try:
            values[metric] = int((cgroup / source).read_text())
        except (OSError, ValueError):
            pass
    for source, fields in (
        ("memory.stat", {"anon": "pir_cgroup_anon_bytes", "file": "pir_cgroup_file_bytes"}),
        ("memory.events", {"oom_kill": "pir_cgroup_oom_kills_total"}),
    ):
        try:
            raw = dict(line.split() for line in (cgroup / source).read_text().splitlines())
            for field, metric in fields.items():
                if field in raw:
                    values[metric] = int(raw[field])
        except (OSError, ValueError):
            pass
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                values["pir_host_memory_available_bytes"] = int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    try:
        values["pir_disk_free_bytes"] = shutil.disk_usage(data).free
    except OSError:
        pass
    return values


def start(address, port, role, management, enabled, progress_urls=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            status, up = {}, 0
            try:
                with urllib.request.urlopen(management + "/health", timeout=2) as response:
                    status, up = json.load(response), 1
            except (OSError, ValueError):
                pass
            labels = 'role="' + role + '"'
            lines = [f'pir_process_up{{{labels}}} {up}',
                     f'pir_ready{{{labels}}} {int(bool(status.get("ready")))}']
            for product in PRODUCTS:
                if product in enabled:
                    ready = status.get("products", {}).get(product, {}).get("ready", False)
                    lines.append(f'pir_product_ready{{{labels},product="{product}"}} {int(bool(ready))}')
            for metric, value in resources().items():
                lines.append(f'{metric}{{{labels}}} {value}')
            if role == "publisher":
                for product, url in (progress_urls or {}).items():
                    if product not in enabled:
                        continue
                    try:
                        with urllib.request.urlopen(url, timeout=2) as response:
                            progress = json.load(response)
                        heights = {
                            "pir_backfill_height": progress.get("journal_height", progress.get("journal_end")),
                            "pir_chain_height": progress.get("node_height"),
                            "pir_publication_height": (progress.get("published") or {}).get("tip"),
                        }
                        for metric, value in heights.items():
                            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                                lines.append(f'{metric}{{{labels},product="{product}"}} {value}')
                    except (OSError, ValueError, AttributeError):
                        pass
            data = ("\n".join(lines) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer((address, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
