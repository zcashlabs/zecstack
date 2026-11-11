{{- define "zecstack.publisherSecret" -}}
{{- default (printf "%s-pir-publisher-tls" (include "zecstack.name" .)) .Values.walletPir.publisher.https.existingSecret -}}
{{- end -}}

{{- define "zecstack.queryConfig" -}}
{{- $config := deepCopy .Values.walletPir.query.config -}}
{{- if .Values.walletPir.query.useLocalPublisher -}}
{{- if not (and .Values.walletPir.publisher.enabled .Values.walletPir.publisher.https.enabled) -}}
{{- fail "walletPir.query.useLocalPublisher requires publisher.enabled and publisher.https.enabled" -}}
{{- end -}}
{{- $origin := printf "https://%s-pir-publisher.%s.svc:8443" (include "zecstack.name" .) .Release.Namespace -}}
{{- range $product := list "enhance" "status" "transparent_history" "transaction_details" "receiver" -}}
{{- $section := get $config $product -}}
{{- if and $section $section.enabled -}}
{{- if eq $product "enhance" -}}
{{- $_ := set $section.settings.synchronization "publisher_origin" $origin -}}
{{- $_ := set $section.settings.synchronization "trusted_ca" "/etc/pir-ca/ca.crt" -}}
{{- else -}}
{{- $_ := set $section.settings "publisher" $origin -}}
{{- $_ := set $section.settings "publisher_ca" "/etc/pir-ca/ca.crt" -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $config | toPrettyJson -}}
{{- end -}}
