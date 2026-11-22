{{- define "zecstack.snapshotInit" -}}
initContainers:
  - name: restore-snapshot
    image: {{ .ctx.Values.snapshot.image | quote }}
    imagePullPolicy: IfNotPresent
    command: [python3, -B, -u, /restore/restore_snapshot.py]
    env:
      - name: CACHE_DIR
        value: {{ .cache | quote }}
      - name: SNAPSHOT_URL
        value: {{ .ctx.Values.snapshot.url | quote }}
      - name: SNAPSHOT_SHA256
        value: {{ .ctx.Values.snapshot.sha256 | quote }}
      - name: NETWORK
        value: {{ .ctx.Values.network | quote }}
      - name: SNAPSHOT_CONNECTIONS
        value: {{ .ctx.Values.snapshot.connections | quote }}
      - name: SNAPSHOT_STREAM
        value: {{ .ctx.Values.snapshot.stream | quote }}
    securityContext:
      allowPrivilegeEscalation: false
      readOnlyRootFilesystem: true
      capabilities:
        drop: [ALL]
    resources:
      requests:
        cpu: "1"
        memory: 256Mi
      limits:
        memory: 1Gi
    volumeMounts:
      - name: {{ .volume | default "data" }}
        mountPath: /data
      - name: snapshot-script
        mountPath: /restore
        readOnly: true
{{- end -}}
