{{/* =========================================================================
  o5gs-contract — traducción contrato (doc maestro 4.2) -> configuración Open5GS.

  Regla general de todos los helpers: si la clave global.* del contrato está presente,
  MANDA; si no, se usa la lista local del subchart (valores upstream de Gradiant). Así el
  subchart sigue renderizando igual que upstream cuando no recibe contrato, y el motor
  solo necesita conocer global.* (nunca las claves internas de cada NF).

  Todos reciben el contexto raíz del subchart (".") y devuelven YAML (lista o mapa) que el
  llamador decodifica con fromYamlArray / fromYaml.
========================================================================= */}}

{{/* Mapa global seguro (en un render de nivel superior .Values.global puede ser nil). */}}
{{- define "o5gs.contract.global" -}}
{{- toYaml (.Values.global | default dict) -}}
{{- end -}}

{{/* ---------- utilidades IPv4 (sprig no trae aritmética de CIDR) ---------- */}}

{{/* "a.b.c.d" -> entero */}}
{{- define "o5gs.contract.ipToInt" -}}
{{- $o := splitList "." . -}}
{{- if ne (len $o) 4 -}}{{- fail (printf "IPv4 inválida: %q" .) -}}{{- end -}}
{{- $n := 0 -}}
{{- range $o -}}
{{- $v := atoi . -}}
{{- if or (lt $v 0) (gt $v 255) (not (regexMatch "^[0-9]{1,3}$" .)) -}}{{- fail (printf "octeto IPv4 inválido: %q" .) -}}{{- end -}}
{{- $n = add (mul $n 256) $v -}}
{{- end -}}
{{- $n -}}
{{- end -}}

{{/* entero -> "a.b.c.d" */}}
{{- define "o5gs.contract.intToIp" -}}
{{- $n := int64 . -}}
{{- printf "%d.%d.%d.%d" (div $n 16777216) (mod (div $n 65536) 256) (mod (div $n 256) 256) (mod $n 256) -}}
{{- end -}}

{{/*
  CIDR -> {network, prefix, mask, size, first, last, gateway}
  Valida: formato a.b.c.d/p, 8 <= p <= 30, y que sea dirección de RED (bits de host a 0):
  "10.45.0.5/16" se rechaza en vez de "corregirse" en silencio.
  gateway = primera IP utilizable (red + 1): es la IP que el UPF asigna a ogstun y que
  el SMF anuncia como gateway del pool de UEs.
*/}}
{{- define "o5gs.contract.cidr" -}}
{{- if not (regexMatch "^[0-9]{1,3}(\\.[0-9]{1,3}){3}/[0-9]{1,2}$" .) -}}
{{- fail (printf "CIDR inválido: %q (formato esperado a.b.c.d/p)" .) -}}
{{- end -}}
{{- $p := splitList "/" . -}}
{{- $prefix := atoi (index $p 1) -}}
{{- if or (lt $prefix 8) (gt $prefix 30) -}}{{- fail (printf "CIDR %q: el prefijo debe estar entre /8 y /30" .) -}}{{- end -}}
{{- $net := int64 (include "o5gs.contract.ipToInt" (index $p 0)) -}}
{{- $size := 1 -}}
{{- range until (int (sub 32 $prefix)) -}}{{- $size = mul $size 2 -}}{{- end -}}
{{- if ne (mod $net $size) 0 -}}
{{- fail (printf "CIDR %q no es una dirección de red (bits de host distintos de 0); ¿quisiste %s/%d?" . (include "o5gs.contract.intToIp" (sub $net (mod $net $size))) $prefix) -}}
{{- end -}}
network: {{ index $p 0 | quote }}
prefix: {{ $prefix }}
size: {{ $size }}
first: {{ $net }}
last: {{ sub (add $net $size) 1 }}
gateway: {{ include "o5gs.contract.intToIp" (add $net 1) | quote }}
{{- end -}}

{{/* ---------- PLMN ---------- */}}

{{/* plmn_id en el formato de Open5GS; mcc/mnc SIEMPRE como string ("01" != 1). */}}
{{- define "o5gs.contract.plmnId" -}}
mcc: {{ .mcc | toString | quote }}
mnc: {{ .mnc | toString | quote }}
{{- end -}}

{{/* AMF guami: PLMN del contrato + amf_id local (region/set no forman parte del contrato). */}}
{{- define "o5gs.contract.amf.guamiList" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- if $g.plmn -}}
{{- $amfId := dict "region" 2 "set" 1 -}}
{{- with .Values.config.guamiList }}{{ with (first .).amf_id }}{{ $amfId = . }}{{ end }}{{ end -}}
- plmn_id: {{- include "o5gs.contract.plmnId" $g.plmn | nindent 4 }}
  amf_id: {{- toYaml $amfId | nindent 4 }}
{{- else -}}
{{- toYaml .Values.config.guamiList -}}
{{- end -}}
{{- end -}}

{{/* AMF tai: PLMN + TAC del contrato (un TAC por testbed). */}}
{{- define "o5gs.contract.amf.taiList" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- if and $g.plmn $g.tac -}}
- plmn_id: {{- include "o5gs.contract.plmnId" $g.plmn | nindent 4 }}
  tac: {{ int $g.tac }}
{{- else -}}
{{- toYaml .Values.config.taiList -}}
{{- end -}}
{{- end -}}

{{/* S-NSSAI en formato Open5GS: sst entero, sd string hexadecimal de 6 dígitos (opcional). */}}
{{- define "o5gs.contract.snssai" -}}
sst: {{ int .sst }}
{{- if .sd }}
sd: {{ .sd | toString | quote }}
{{- end }}
{{- end -}}

{{/* AMF plmn_support: PLMN + lista de slices del contrato. */}}
{{- define "o5gs.contract.amf.plmnList" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- if and $g.plmn $g.slices -}}
- plmn_id: {{- include "o5gs.contract.plmnId" $g.plmn | nindent 4 }}
  s_nssai:
  {{- range $g.slices }}
  - {{- include "o5gs.contract.snssai" . | nindent 4 }}
  {{- end }}
{{- else -}}
{{- toYaml .Values.config.plmnList -}}
{{- end -}}
{{- end -}}

{{/* NRF serving: PLMN del contrato. Si no coincide con el de los UEs, el NRF los trata como roaming. */}}
{{- define "o5gs.contract.nrf.servingList" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- if $g.plmn -}}
- plmn_id: {{- include "o5gs.contract.plmnId" $g.plmn | nindent 4 }}
{{- else -}}
{{- toYaml .Values.config.servingList -}}
{{- end -}}
{{- end -}}

{{/* NSSF nsi: una entrada por slice; uri vacía => el config de la NSSF pone el NRF del release. */}}
{{- define "o5gs.contract.nssf.nsiList" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- if $g.slices -}}
{{- range $g.slices }}
- uri: ""
  {{- include "o5gs.contract.snssai" . | nindent 2 }}
{{- end }}
{{- else -}}
{{- toYaml .Values.config.nsiList -}}
{{- end -}}
{{- end -}}

{{/* ---------- Pool de UEs (ueSubnet + dnn) ---------- */}}

{{/* SMF session: pool + gateway + DNN del contrato. */}}
{{- define "o5gs.contract.smf.subnetList" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- if and $g.ueSubnet $g.dnn -}}
{{- $c := include "o5gs.contract.cidr" $g.ueSubnet | fromYaml -}}
- subnet: {{ $g.ueSubnet | quote }}
  gateway: {{ $c.gateway | quote }}
  dnn: {{ $g.dnn | quote }}
{{- else -}}
{{- toYaml .Values.config.subnetList -}}
{{- end -}}
{{- end -}}

{{/*
  UPF session: mismo pool/gateway/DNN + campos que consume el entrypoint del UPF
  (dev, mask, createDev, enableNAT). Estos tres últimos se toman de la primera entrada
  local (defaults: ogstun, true, true) porque no son parte del contrato.
*/}}
{{- define "o5gs.contract.upf.subnetList" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- if and $g.ueSubnet $g.dnn -}}
{{- $c := include "o5gs.contract.cidr" $g.ueSubnet | fromYaml -}}
{{- $l := dict "dev" "ogstun" "createDev" true "enableNAT" true -}}
{{- with .Values.config.subnetList }}{{ $l = merge (deepCopy (first .)) $l }}{{ end -}}
- subnet: {{ $g.ueSubnet | quote }}
  gateway: {{ $c.gateway | quote }}
  dnn: {{ $g.dnn | quote }}
  dev: {{ $l.dev | quote }}
  mask: {{ $c.prefix }}
  createDev: {{ $l.createDev }}
  enableNAT: {{ $l.enableNAT }}
{{- else -}}
{{- toYaml .Values.config.subnetList -}}
{{- end -}}
{{- end -}}

{{/* ---------- Exposición ---------- */}}

{{/* global.exposure con defaults vacíos; mode "" = sin contrato (comportamiento upstream). */}}
{{- define "o5gs.contract.exposure" -}}
{{- $g := include "o5gs.contract.global" . | fromYaml -}}
{{- $e := $g.exposure | default dict -}}
mode: {{ $e.mode | default "" | quote }}
address: {{ $e.address | default "" | quote }}
ngapNodePort: {{ $e.ngapNodePort | default 0 | int }}
{{- end -}}

{{/*
  Etiqueta común de los pods expuestos a la RAN (AMF y UPF) y selector de los Services de
  exposición en dedicated-ip. MetalLB solo comparte una IP entre dos Services con
  externalTrafficPolicy Local si sus selectores son IDÉNTICOS (verificado con MetalLB v0.14.9,
  docs/spike-netpol.md): ambos Services seleccionan los dos pods y el targetPort por nombre
  (ngap / gtpu) deja en cada puerto solo al pod que lo declara.
*/}}
{{- define "o5gs.contract.exposedLabel" -}}
o5gs-contract/exposed: "true"
{{- end -}}

{{- define "o5gs.contract.exposedSelector" -}}
app.kubernetes.io/instance: {{ .Release.Name }}
{{ include "o5gs.contract.exposedLabel" . }}
{{- end -}}
