{{/* PIR publisher sidecars. They run in the pod of the Zakura node: the Zakura pod in remote
mode, the ztreamer pod (embedded Zakura) in direct mode. The publisher reads the node's
authenticated admin RPC on loopback with the cookie in the rpc-cookie volume. */}}

{{- define "zecstack.publisherAnnotations" -}}
{{- if .Values.walletPir.publisher.enabled }}
checksum/publisher: {{ toJson .Values.walletPir.publisher.config | sha256sum }}
checksum/pir-launch: {{ .Files.Get "files/pir-launch.py" | sha256sum }}
checksum/pir-metrics: {{ .Files.Get "files/pir_metrics.py" | sha256sum }}
{{- end }}
{{- end -}}

{{- define "zecstack.publisherContainers" -}}
{{- if .Values.walletPir.publisher.enabled }}
- name: pir-publisher
  image: {{ required "Set walletPir.image.ref" .Values.walletPir.image.ref | quote }}
  imagePullPolicy: {{ .Values.walletPir.image.pullPolicy }}
  command: [python3, /etc/pir/launch.py, publisher, /etc/pir/publisher.json]
  env:
    - name: POD_IP
      valueFrom:
        fieldRef:
          fieldPath: status.podIP
    - name: HOME
      value: /data
    - name: RUST_LOG
      value: {{ .Values.logs.level | quote }}
    - name: PIR_MINIMUM_FREE_BYTES
      value: {{ .Values.walletPir.minimumFreeBytes | int64 | quote }}
    - name: PIR_BOOTSTRAP_GENESIS
      value: {{ .Values.walletPir.publisher.bootstrapGenesis | quote }}
    - name: PIR_METRICS
      value: {{ ne (include "zecstack.metrics" .) "" | quote }}
  {{- if include "zecstack.metrics" . }}
  ports:
    - name: pir-metrics
      containerPort: 9190
  {{- end }}
  securityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities:
      drop: [ALL]
  # Publisher preparation must not remove the synced node from its RPC
  # Service. Inspect publisher /ready separately on loopback port 18080.
  resources:
    {{- toYaml .Values.walletPir.publisher.resources | nindent 12 }}
  volumeMounts:
    - name: pir-data
      mountPath: /data
    - name: pir-config
      mountPath: /etc/pir
      readOnly: true
    - name: rpc-cookie
      mountPath: /run/zakura-rpc
      readOnly: true
    - name: pir-tmp
      mountPath: /tmp
{{- if .Values.walletPir.publisher.https.enabled }}
- name: pir-https
  image: {{ default .Values.walletPir.image.ref .Values.walletPir.publisher.https.image | quote }}
  imagePullPolicy: {{ .Values.walletPir.image.pullPolicy }}
  command: [/usr/local/bin/caddy, run, --config, /etc/pir/Caddyfile, --adapter, caddyfile]
  env:
    - name: XDG_CONFIG_HOME
      value: /tmp/config
    - name: XDG_DATA_HOME
      value: /tmp/data
  securityContext:
    allowPrivilegeEscalation: false
    readOnlyRootFilesystem: true
    capabilities:
      drop: [ALL]
  resources:
    {{- toYaml .Values.walletPir.publisher.https.resources | nindent 12 }}
  ports:
    - name: publications
      containerPort: 8443
  volumeMounts:
    - name: pir-config
      mountPath: /etc/pir
      readOnly: true
    - name: pir-tls
      mountPath: /etc/pir-tls
      readOnly: true
    - name: https-tmp
      mountPath: /tmp
{{- end }}
{{- end }}
{{- end -}}

{{- define "zecstack.publisherVolumes" -}}
{{- if .Values.walletPir.publisher.enabled }}
- name: rpc-cookie
  emptyDir:
    medium: Memory
    sizeLimit: 1Mi
- name: pir-tmp
  emptyDir: {}
- name: pir-config
  configMap:
    name: {{ include "zecstack.name" . }}-pir
- name: pir-data
  persistentVolumeClaim:
    claimName: {{ include "zecstack.name" . }}-pir-publisher
{{- if .Values.walletPir.publisher.https.enabled }}
- name: https-tmp
  emptyDir: {}
- name: pir-tls
  secret:
    secretName: {{ include "zecstack.publisherSecret" . }}
    defaultMode: 0440
    items:
      - key: tls.crt
        path: tls.crt
      - key: tls.key
        path: tls.key
{{- end }}
{{- end }}
{{- end -}}
