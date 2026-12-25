{{- define "pod" -}}
automountServiceAccountToken: false
enableServiceLinks: false
securityContext: { runAsNonRoot: true, runAsUser: {{ . }}, runAsGroup: {{ . }}, fsGroup: {{ . }}, seccompProfile: { type: RuntimeDefault } }
{{- end }}
{{- define "container" -}}
securityContext: { allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: { drop: [ALL] } }
{{- end }}
{{- /* list of the values and the name of an image */}}
{{- define "image" -}}
{{- $v := index . 0 }}{{ $name := index . 1 }}
{{- with index $v.image.digests $name }}{{ $v.image.registry }}dtps-{{ $name }}@{{ . }}{{ else }}{{ $v.image.registry }}dtps-{{ $name }}:{{ $v.image.tag }}{{ end }}
{{- end }}
{{- /* labels that open the way to servers */}}
{{- define "uses" -}}
{{- range . }}
dtps/{{ . }}: "true"
{{- end }}
{{- end }}
{{- /* environment of a service: list of the values, its name and its settings */}}
{{- define "environment" -}}
{{- $v := index . 0 }}{{ $name := index . 1 }}{{ $s := index . 2 }}
- { name: DTPS_ENVIRONMENT, value: {{ $v.environment }} }
- { name: DTPS_SECRETS_DIR, value: /run/secrets/dtps }
- { name: DTPS_KAFKA_SERVERS, value: "kafka:9092" }
- { name: DTPS_CLIENT_ID, value: {{ $name }}-service }
- { name: DTPS_OTLP_ENDPOINT, value: {{ $v.otlp | quote }} }
- { name: DTPS_PUBLIC_URL, value: {{ $v.address | quote }} }
- { name: DTPS_S3_PUBLIC_URL, value: {{ $v.address | quote }} }
{{- with $s.pool }}
- { name: DTPS_POOL_SIZE, value: {{ . | quote }} }
{{- end }}
{{- if eq $name "identity" }}
{{- $port := regexFind ":[0-9]+$" $v.address }}
- { name: DTPS_ALLOWED_ORIGINS, value: {{ list (printf "https://%s%s" $v.hosts.customer $port) (printf "https://%s%s" $v.hosts.admin $port) (printf "https://%s%s" $v.hosts.operations $port) | toJson | quote }} }
{{- end }}
{{- range $key, $value := $s.env }}
- { name: {{ $key }}, value: {{ $value | quote }} }
{{- end }}
{{- end }}
