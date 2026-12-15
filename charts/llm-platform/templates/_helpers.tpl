{{- define "llm-platform.name" -}}
{{- .Chart.Name -}}
{{- end -}}

{{- define "llm-platform.labels" -}}
app.kubernetes.io/name: {{ include "llm-platform.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}
