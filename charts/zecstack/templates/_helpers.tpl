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

{{/* Zakura nodes as a JSON list. "zakura" serves ztreamer in remote mode.
"pir-node" is a second node for the publisher (walletPir.publisher.node). */}}
{{- define "zecstack.zakuraNodes" -}}
{{- $pub := .Values.walletPir.publisher -}}
{{- $own := and $pub.enabled $pub.node.enabled -}}
{{- $nodes := list -}}
{{- if eq .Values.mode "remote" -}}
{{- $nodes = append $nodes (dict "role" "zakura" "publisher" (and $pub.enabled (not $own)) "rpc" true
    "placement" .Values.zakura.placement "storage" .Values.zakura.storage "resources" .Values.zakura.resources) -}}
{{- end -}}
{{- if $own -}}
{{- $nodes = append $nodes (dict "role" "pir-node" "publisher" true "rpc" false
    "placement" $pub.node.placement "storage" $pub.node.storage
    "resources" (default .Values.zakura.resources $pub.node.resources)) -}}
{{- end -}}
{{- toJson $nodes -}}
{{- end -}}

{{/* Selector of one Zakura node. Argument: dict "ctx" root "node" zakuraNodes item. */}}
{{- define "zecstack.nodeSelectorLabels" -}}
app.kubernetes.io/name: {{ .node.role }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
{{- end -}}

{{/* Selector of the Zakura pod that runs the publisher. */}}
{{- define "zecstack.publisherSelector" -}}
app.kubernetes.io/name: {{ if .Values.walletPir.publisher.node.enabled }}pir-node{{ else }}zakura{{ end }}
app.kubernetes.io/instance: {{ .Release.Name }}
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
the query server mounts on the same handlers. Private paths use neither. */}}
{{- define "zecstack.pirPaths" -}}
{{- $split := include "zecstack.enhanceSplit" . }}
{{- range list "/enhance/v1/" "/status/v1/" "/transparent/v1/" "/receiver/v1/" "/v1/enhance/" "/v1/status/" "/v2/" "/v1/receiver/" }}
- path: {{ . }}
  pathType: Prefix
  backend:
    service:
      name: {{ include "zecstack.name" $ }}-{{ if and $split (contains "enhance" .) }}pir-enhance{{ else }}pir-query{{ end }}
      port:
        name: wallet
{{- end }}
{{- end -}}
