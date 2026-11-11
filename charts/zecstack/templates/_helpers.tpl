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
