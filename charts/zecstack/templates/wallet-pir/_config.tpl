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
{{- if include "zecstack.enhanceSplit" . -}}
{{- $_ := unset $config "enhance" -}}
{{- end -}}
{{- $config | toPrettyJson -}}
{{- end -}}

{{/* Non-empty when Enhance runs as separate ingress, router and worker pods. */}}
{{- define "zecstack.enhanceSplit" -}}
{{- if and .Values.walletPir.query.enabled .Values.walletPir.enhanceSplit.enabled -}}true{{- end -}}
{{- end -}}

{{/* Settings of query.config.enhance that every split role shares. */}}
{{- define "zecstack.enhanceBase" -}}
{{- $enhance := .Values.walletPir.query.config.enhance | default dict -}}
{{- if not (and $enhance.enabled $enhance.settings) -}}
{{- fail "walletPir.enhanceSplit requires an enabled walletPir.query.config.enhance" -}}
{{- end -}}
{{- $settings := deepCopy $enhance.settings -}}
{{- $source := omit (required "Set walletPir.query.config.enhance.settings.synchronization" $settings.synchronization) "shards" -}}
{{- if .Values.walletPir.query.useLocalPublisher -}}
{{- $_ := set $source "publisher_origin" (printf "https://%s-pir-publisher.%s.svc:8443" (include "zecstack.name" .) .Release.Namespace) -}}
{{- $_ := set $source "trusted_ca" "/etc/pir-ca/ca.crt" -}}
{{- end -}}
{{- dict "source" $source "sealed_shards" ($settings.sealed_shards | default 6) "matvec" ($settings.matvec | default dict) | toJson -}}
{{- end -}}

{{/* Private peer origins. Pod DNS names stay the same when a pod restarts. */}}
{{- define "zecstack.enhancePeer" -}}
{{- $name := include "zecstack.name" .root -}}
{{- printf "http://%s-pir-enhance-%s-%d.%s-pir-enhance-%s.%s.svc:%d" $name .role (int .index) $name .role .root.Release.Namespace (int .port) -}}
{{- end -}}

{{/* One pir-query-server process that serves only one Enhance role. */}}
{{- define "zecstack.enhanceRoleConfig" -}}
{{- $root := .root -}}
{{- $split := $root.Values.walletPir.enhanceSplit -}}
{{- $base := include "zecstack.enhanceBase" $root | fromJson -}}
{{- $sync := deepCopy $base.source -}}
{{- $settings := dict "data_dir" "/data/enhance" "synchronization" $sync -}}
{{- $config := dict "management_listen" "127.0.0.1:18081" "enhance" (dict "enabled" true "settings" $settings) -}}
{{- $domains := list -}}
{{- range $split.domains }}{{ $domains = append $domains (int .) }}{{ end -}}
{{- if eq .role "worker" -}}
{{- $_ := set $settings "role" "worker" -}}
{{- $_ := set $settings "listen" "${POD_IP}:8091" -}}
{{- $_ := set $settings "sealed_shards" (int $base.sealed_shards) -}}
{{- $_ := set $settings "matvec" $base.matvec -}}
{{- $_ := set $sync "shards" $domains -}}
{{- else if eq .role "router" -}}
{{- $_ := set $settings "role" "packing-router" -}}
{{- $_ := set $settings "listen" "${POD_IP}:8092" -}}
{{- $_ := set $settings "control_listen" "${POD_IP}:8093" -}}
{{- $workers := list -}}
{{- range $i := until (int $split.workers) -}}
{{- $workers = append $workers (include "zecstack.enhancePeer" (dict "root" $root "role" "worker" "index" $i "port" 8091)) -}}
{{- end -}}
{{- $map := dict -}}
{{- range $domains }}{{ $_ := set $map (toString .) $workers }}{{ end -}}
{{- $_ := set $sync "workers" $map -}}
{{- else if eq .role "ingress" -}}
{{- $_ := set $config "public_listen" "${POD_IP}:8090" -}}
{{- $_ := set $settings "role" "query-ingress" -}}
{{- $_ := set $settings "control_listen" "127.0.0.1:8083" -}}
{{- $router := dict
      "control_origin" (include "zecstack.enhancePeer" (dict "root" $root "role" "router" "index" 0 "port" 8093))
      "query_origin" (include "zecstack.enhancePeer" (dict "root" $root "role" "router" "index" 0 "port" 8092)) -}}
{{- /* List every protocol domain: a new domain then needs only a router and worker change. */ -}}
{{- $map := dict -}}
{{- range $d := until 24 }}{{ $_ := set $map (toString $d) (list $router) }}{{ end -}}
{{- $_ := set $sync "routers" $map -}}
{{- end -}}
{{- $config | toPrettyJson -}}
{{- end -}}
