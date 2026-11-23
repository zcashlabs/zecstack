{{- define "zecstack.name" -}}
{{- printf "%s-zecstack" .Release.Name | trunc 40 | trimSuffix "-" -}}
{{- end -}}
{{- define "zecstack.selector" -}}
app.kubernetes.io/name: zecstack
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
{{- define "zecstack.labels" -}}
{{ include "zecstack.selector" . }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | quote }}
{{- end -}}

{{- define "zecstack.zakuraSelector" -}}
app.kubernetes.io/name: zakura
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
{{/* The pod of the Zakura node and the PIR publisher. */}}
{{- define "zecstack.publisherSelector" -}}
{{- if eq .Values.mode "direct" -}}
{{ include "zecstack.selector" . }}
{{- else -}}
{{ include "zecstack.zakuraSelector" . }}
{{- end -}}
{{- end -}}
{{/* "true" in remote mode with the node of another release (remote.node). */}}
{{- define "zecstack.externalNode" -}}
{{- if and (eq .Values.mode "remote") (or .Values.remote.node.release .Values.remote.node.url) }}true{{ end -}}
{{- end -}}
{{/* "true" in remote mode with the Zakura StatefulSet of this release. */}}
{{- define "zecstack.localZakura" -}}
{{- if and (eq .Values.mode "remote") (not (include "zecstack.externalNode" .)) }}true{{ end -}}
{{- end -}}
{{/* "true" in direct mode when other releases read the node JSON-RPC. */}}
{{- define "zecstack.nodeRpc" -}}
{{- if and (eq .Values.mode "direct") .Values.nodeRpc.clients }}true{{ end -}}
{{- end -}}
{{/* The ztreamer Service of a release, for gRPC and replication: release name as the argument. */}}
{{- define "zecstack.releaseName" -}}
{{- printf "%s-zecstack" . | trunc 40 | trimSuffix "-" -}}
{{- end -}}
{{- define "zecstack.rpcPort" -}}
{{- if eq .Values.network "Testnet" -}}18232{{- else -}}8232{{- end -}}
{{- end -}}

{{/* Pod placement. Argument: a values map with nodeSelector, affinity and tolerations. */}}
{{- define "zecstack.placement" -}}
{{- with .nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* Public PIR wallet routes: canonical prefixes, then the legacy aliases that
the query server mounts on the same handlers. Private paths use neither. The
Services are this release's, or those of walletPir.remote.release. */}}
{{- define "zecstack.pirPaths" -}}
{{- $remote := .Values.walletPir.remote.release }}
{{- $target := include "zecstack.name" . }}
{{- $split := include "zecstack.enhanceSplit" . }}
{{- if and (not .Values.walletPir.query.enabled) $remote }}
{{- $target = printf "%s-zecstack" $remote }}
{{- $split = .Values.walletPir.remote.enhanceSplit }}
{{- end }}
{{- range list "/enhance/v1/" "/status/v1/" "/transparent/v1/" "/receiver/v1/" "/v1/enhance/" "/v1/status/" "/v2/" "/v1/receiver/" }}
- path: {{ . }}
  pathType: Prefix
  backend:
    service:
      name: {{ $target }}-{{ if and $split (contains "enhance" .) }}pir-enhance{{ else }}pir-query{{ end }}
      port:
        name: wallet
{{- end }}
{{- end -}}

{{/* Region label of this release's metrics. Default: the release name. */}}
{{- define "zecstack.region" -}}
{{- .Values.region | default .Release.Name -}}
{{- end -}}

{{/* "true" when metrics endpoints are on: this release runs Prometheus, or
monitoring.scrapedBy names the release whose Prometheus scrapes it. */}}
{{- define "zecstack.metrics" -}}
{{- if or .Values.monitoring.enabled .Values.monitoring.scrapedBy }}true{{ end -}}
{{- end -}}

{{/* NetworkPolicy peers: each Prometheus server that may scrape this release. */}}
{{- define "zecstack.scrapers" -}}
{{- $releases := list -}}
{{- if .Values.monitoring.enabled }}{{ $releases = append $releases .Release.Name }}{{ end -}}
{{- with .Values.monitoring.scrapedBy }}{{ $releases = append $releases . }}{{ end -}}
{{- range $releases | uniq }}
- podSelector:
    matchLabels:
      app.kubernetes.io/component: server
      app.kubernetes.io/name: prometheus
      app.kubernetes.io/instance: {{ . }}
{{- end }}
{{- end -}}

{{/* Public names of this release: host, then hosts. */}}
{{- define "zecstack.hosts" -}}
{{- $hosts := prepend (.Values.hosts | default list) (required "Set host to your public DNS name" .Values.host) | uniq -}}
{{- toJson $hosts -}}
{{- end -}}

{{/* A map as a Kubernetes label selector string: "k1=v1,k2=v2". */}}
{{- define "zecstack.labelSelector" -}}
{{- $out := list -}}
{{- range $k, $v := . }}{{ $out = append $out (printf "%s=%s" $k $v) }}{{ end -}}
{{- join "," $out -}}
{{- end -}}
