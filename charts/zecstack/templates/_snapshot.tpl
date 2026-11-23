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
      {{- with .ctx.Values.snapshot.resources }}
      {{- toYaml . | nindent 6 }}
      {{- else }}
      {{- /* Peak RSS: 128 MiB + 16 MiB per connection (measured, see
      files/restore_snapshot.py). The limit adds 896 MiB for the page cache of
      the extracted files, which the cgroup counts. */}}
      {{- $rss := add 128 (mul 16 (int .ctx.Values.snapshot.connections)) }}
      requests:
        cpu: "1"
        memory: {{ printf "%dMi" $rss }}
      limits:
        memory: {{ printf "%dMi" (add $rss 896) }}
      {{- end }}
    volumeMounts:
      - name: {{ .volume | default "data" }}
        mountPath: /data
      - name: snapshot-script
        mountPath: /restore
        readOnly: true
{{- end -}}
