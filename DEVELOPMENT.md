# Development

Use Make, Python 3.14 or later (the snapshot tests use zstd in tarfile), and Helm 3 or later. Put `helm` on `PATH`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
make deps
make check
make package
```

`make deps` downloads the chart versions in `Chart.lock`. Tests render the chart and check the helper scripts. They do not need a cluster. One test uses a local HTTP server.

Keep local deployment files in `deployments/`. Git ignores this directory. Do not put credentials in examples.
