NS=h1; kubectl create ns $NS
LB=$(kubectl -n metallb-system get ipaddresspool testbeds-pool -o jsonpath='{.spec.addresses[0]}' | cut -d- -f1 | cut -d/ -f1); echo "LB=$LB"

svc() {  # svc <nombre> <selector> <politica> <proto> <puerto> <spec.loadBalancerIP: si|no>
cat <<EOF | kubectl -n $NS apply -f - >/dev/null
apiVersion: v1
kind: Service
metadata:
  name: $1
  annotations: {metallb.io/allow-shared-ip: "$NS", metallb.io/loadBalancerIPs: "$LB"}
spec:
  type: LoadBalancer
  externalTrafficPolicy: $3
  $( [ "$6" = si ] && echo "loadBalancerIP: $LB" )
  selector: {app.kubernetes.io/name: $2, app.kubernetes.io/instance: core}
  ports: [{name: p, protocol: $4, port: $5, targetPort: $5}]
EOF
}
ver() { sleep 6
  kubectl -n $NS get svc -o custom-columns='SVC:.metadata.name,EXTERNAL-IP:.status.loadBalancer.ingress[0].ip'
  kubectl -n $NS get events -o custom-columns='SVC:.involvedObject.name,RAZON:.reason,MSG:.message' | grep -v -E 'IPAllocated|nodeAssigned'
  kubectl -n $NS delete svc,events --all >/dev/null; sleep 4; echo; }

echo "== T1 chart 1.0.0 literal (spec.loadBalancerIP + anotacion, selectores distintos, Local)"
svc ngap amf Local SCTP 38412 si; svc gtpu upf Local UDP 2152 si; ver
echo "== T2 V1 (solo anotacion, selectores distintos, Local)"
svc ngap amf Local SCTP 38412 no; svc gtpu upf Local UDP 2152 no; ver
echo "== T3 V3 (selector identico, Local)"
svc ngap ran Local SCTP 38412 no; svc gtpu ran Local UDP 2152 no; ver
echo "== T4 V2 (un solo Service, dos puertos, Local)"
cat <<EOF | kubectl -n $NS apply -f - >/dev/null
apiVersion: v1
kind: Service
metadata: {name: ran, annotations: {metallb.io/loadBalancerIPs: "$LB"}}
spec:
  type: LoadBalancer
  externalTrafficPolicy: Local
  selector: {app.kubernetes.io/instance: core, exposed: "true"}
  ports:
  - {name: ngap, protocol: SCTP, port: 38412, targetPort: ngap}
  - {name: gtpu, protocol: UDP, port: 2152, targetPort: gtpu}
EOF
ver
echo "== T5 control (selectores distintos, Cluster)"
svc ngap amf Cluster SCTP 38412 no; svc gtpu upf Cluster UDP 2152 no; ver
kubectl delete ns $NS
