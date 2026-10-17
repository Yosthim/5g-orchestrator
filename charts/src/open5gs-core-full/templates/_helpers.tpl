{{/*
Nombre del Service de MongoDB. DEBE ser "<release>-mongodb": es el nombre que los
subcharts PCF y UDR calculan por defecto para su DB_URI mediante
common.names.dependency.fullname (chartName "mongodb"). Si se cambia aquí, hay que
pasar dbURI explícito a pcf/udr.
*/}}
{{- define "o5gs.mongodb.fullname" -}}
{{- printf "%s-mongodb" .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* URI que usan el Job de suscriptores y (por defecto) PCF/UDR. */}}
{{- define "o5gs.mongodb.uri" -}}
{{- printf "mongodb://%s:%d/open5gs" (include "o5gs.mongodb.fullname" .) (int .Values.mongodb.port) -}}
{{- end -}}

{{/*
Labels de un componente propio del umbrella (mongodb, job de suscriptores).
app.kubernetes.io/name = nombre del componente, igual que en las NFs (donde el alias
del subchart, p. ej. "amf", termina en ese label). El motor (F1b) usa este label
para poblar PodStatus.cnf.
Uso: include "o5gs.labels" (dict "component" "mongodb" "context" $)
*/}}
{{- define "o5gs.selectorLabels" -}}
app.kubernetes.io/name: {{ .component }}
app.kubernetes.io/instance: {{ .context.Release.Name }}
{{- end -}}

{{- define "o5gs.labels" -}}
{{ include "o5gs.selectorLabels" . }}
app.kubernetes.io/part-of: {{ .context.Chart.Name }}
app.kubernetes.io/managed-by: {{ .context.Release.Service }}
helm.sh/chart: {{ include "common.names.chart" .context }}
{{- end -}}
