{{/* zakura.toml for one node. Argument: dict "ctx" root "node" zakuraNodes item. */}}
{{- define "zecstack.zakuraToml" -}}
[network]
network = {{ .ctx.Values.network | quote }}
identity_dir = "/var/lib/zakura/identity"

[state]
cache_dir = "/var/lib/zakura/state"
ephemeral = false
storage_mode = "archive"

[rpc]
listen_addr = "0.0.0.0:{{ include "zecstack.rpcPort" .ctx }}"
# NetworkPolicy restricts pod access to this release's ztreamer.
enable_cookie_auth = false
{{- if .node.publisher }}
# Publisher credentials and administrative RPC stay inside this pod.
admin_listen_addr = "127.0.0.1:8231"
cookie_dir = "/run/zakura-rpc"
{{- end }}

{{- if .ctx.Values.monitoring.enabled }}
[metrics]
endpoint_addr = "0.0.0.0:9999"
{{- end }}

[health]
listen_addr = "0.0.0.0:8081"
enforce_on_test_networks = true
{{- end -}}
