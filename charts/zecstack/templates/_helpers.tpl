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
