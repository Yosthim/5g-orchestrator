// open5gs-core-full — aprovisionamiento de suscriptores en UNA sola sesión mongosh.
//
// Por qué no open5gs-dbctl directamente: cada llamada a dbctl lanza un proceso mongosh
// (Node.js, ~14 s de CPU medidos en el gate F1a). remove+add por suscriptor = 2N+1 procesos:
// con el limit del Job, ~6 min para 2 suscriptores y ~25 min para 10. Aquí: 1 proceso.
//
// Fidelidad: el documento es COPIA LITERAL de las plantillas de open5gs-dbctl 0.10.3
// (misc/db/open5gs-dbctl del tag v2.7.5, sha256 93b36e5a…, el mismo script que trae la imagen
// gradiant/open5gs-dbctl:0.10.3):
//   - con SD  -> add_ue_with_slice {imsi k opc apn sst sd}
//   - sin SD  -> add_ue_with_apn   {imsi k opc apn}   (sst=1 y SIN campo sd: "sd":"" sería SD=0)
// tests/dbctl_equivalence.js comprueba campo a campo que ambos producen el mismo documento.
//
// Idempotencia: deleteMany({imsi}) + insertOne -> reintentos del Job y helm upgrade no duplican.
// Entrada: /subscribers/subscribers.json (Secret) = [{imsi,k,opc,dnn,sst,sd|null}, ...]

const fs = require('fs');
const subs = JSON.parse(fs.readFileSync('/subscribers/subscribers.json', 'utf8'));

function ambr() {
  return {
    "downlink": { "value": NumberInt(1000000000), "unit": NumberInt(0) },
    "uplink":   { "value": NumberInt(1000000000), "unit": NumberInt(0) }
  };
}

function subscriberDoc(s) {
  const slice = { "sst": NumberInt(s.sst) };
  if (s.sd) slice["sd"] = s.sd;                       // add_ue_with_apn no escribe sd
  slice["default_indicator"] = true;
  slice["session"] = [{
    "name": s.dnn,
    "type": NumberInt(3),
    "qos": {
      "index": NumberInt(9),
      "arp": {
        "priority_level": NumberInt(8),
        "pre_emption_capability": NumberInt(1),
        "pre_emption_vulnerability": NumberInt(2)
      }
    },
    "ambr": ambr(),
    "pcc_rule": [],
    "_id": new ObjectId()
  }];
  slice["_id"] = new ObjectId();
  return {
    "_id": new ObjectId(),
    "schema_version": NumberInt(1),
    "imsi": s.imsi,
    "msisdn": [],
    "imeisv": [],
    "mme_host": [],
    "mm_realm": [],
    "purge_flag": [],
    "slice": [slice],
    "security": { "k": s.k, "op": null, "opc": s.opc, "amf": "8000" },
    "ambr": ambr(),
    "access_restriction_data": 32,
    "network_access_mode": 0,
    "subscriber_status": 0,
    "operator_determined_barring": 0,
    "subscribed_rau_tau_timer": 12,
    "__v": 0
  };
}

print('[subscribers] ping: ' + JSON.stringify(db.adminCommand({ ping: 1 })));
for (const s of subs) {
  const del = db.subscribers.deleteMany({ "imsi": s.imsi });
  db.subscribers.insertOne(subscriberDoc(s));
  print('[subscribers] ' + s.imsi + '  dnn=' + s.dnn + ' sst=' + s.sst + ' sd=' + (s.sd || '-') +
        (del.deletedCount ? '  (reemplazado)' : ''));
}

// Verificación (sin imprimir K/OPc): cada IMSI exactamente una vez, con su slice y DNN.
let bad = 0;
for (const s of subs) {
  const n = db.subscribers.countDocuments({ "imsi": s.imsi });
  const d = db.subscribers.findOne({ "imsi": s.imsi },
    { "_id": 0, "slice.sst": 1, "slice.sd": 1, "slice.session.name": 1 });
  print('[subscribers] verificado ' + s.imsi + ' x' + n + ' ' + (d ? JSON.stringify(d.slice) : '(ausente)'));
  if (n !== 1) bad++;
}
print('[subscribers] total en la base: ' + db.subscribers.countDocuments({}));
if (bad === 0) print('[subscribers] OK: ' + subs.length + ' suscriptor(es) aprovisionado(s)');
quit(bad === 0 ? 0 : 1);
