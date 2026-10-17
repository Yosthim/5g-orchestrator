#!/usr/bin/env node
// Comprueba que files/provision.js escribe EXACTAMENTE el mismo documento que open5gs-dbctl
// (mismos campos, mismo orden, mismos tipos NumberInt; solo difieren los ObjectId aleatorios).
//
// Uso: node tests/dbctl_equivalence.js <ruta a open5gs-dbctl>
//   open5gs-dbctl: misc/db/open5gs-dbctl del tag v2.7.5 de open5gs (sha256 93b36e5a…), o
//   extraído de la imagen:  sudo k3s ctr run --rm docker.io/gradiant/open5gs-dbctl:0.10.3 t \
//                            cat /usr/local/bin/open5gs-dbctl > /tmp/open5gs-dbctl
// Requiere bash y node. No necesita MongoDB: ejecuta el JS de ambos con un "db" simulado.
const { execFileSync } = require('child_process');
const fs = require('fs'), os = require('os'), path = require('path'), vm = require('vm');

const dbctl = process.argv[2];
if (!dbctl) { console.error('uso: node tests/dbctl_equivalence.js <open5gs-dbctl>'); process.exit(2); }
const provision = fs.readFileSync(path.join(__dirname, '..', 'open5gs-core-full', 'files', 'provision.js'), 'utf8');

// mongosh simulado: guarda el --eval que dbctl le pasa
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'eq-'));
fs.writeFileSync(path.join(tmp, 'mongosh'), '#!/bin/bash\nprintf "%s" "$2" > "$EVAL_OUT"\n', { mode: 0o755 });
function dbctlJs(args) {
  const out = path.join(tmp, 'eval.js');
  execFileSync('bash', [dbctl, ...args], { env: { ...process.env, PATH: tmp + ':' + process.env.PATH, EVAL_OUT: out } });
  return fs.readFileSync(out, 'utf8');
}

// Entorno mongosh simulado: NumberInt/ObjectId marcados para comparar tipos
function sandbox(extra) {
  const docs = [];
  const ctx = {
    NumberInt: (n) => ({ $numberInt: Number(n) }),
    ObjectId: function () { return { $oid: 'X' }; },
    db: { subscribers: {
      insertOne: (d) => { docs.push(d); return { acknowledged: true }; },
      deleteMany: () => ({ deletedCount: 0 }), deleteOne: () => ({ deletedCount: 0 }),
      countDocuments: () => 1, findOne: () => ({ slice: [] }) },
      adminCommand: () => ({ ok: 1 }) },
    print: () => {}, quit: () => {}, JSON, ...extra };
  return { ctx: vm.createContext(ctx), docs };
}
const canon = (d) => JSON.stringify(d);   // conserva el orden de las claves

const K = '465B5CE8B199B49FAA5F0A2EE238A6BC', OPC = 'E8ED289DEBA952E4283B54E88E6183CA';
const cases = [
  { name: 'add_ue_with_slice (con SD)', args: ['add_ue_with_slice', '999700000000001', K, OPC, 'internet', '1', '000001'],
    sub: { imsi: '999700000000001', k: K, opc: OPC, dnn: 'internet', sst: 1, sd: '000001' } },
  { name: 'add_ue_with_apn (sst=1 sin SD)', args: ['add_ue_with_apn', '999700000000002', K, OPC, 'internet'],
    sub: { imsi: '999700000000002', k: K, opc: OPC, dnn: 'internet', sst: 1, sd: null } },
];
let fails = 0;
for (const c of cases) {
  const a = sandbox({}); vm.runInContext(dbctlJs(c.args), a.ctx);
  const fakeFs = { readFileSync: () => JSON.stringify([c.sub]) };
  const b = sandbox({ require: (m) => (m === 'fs' ? fakeFs : require(m)) }); vm.runInContext(provision, b.ctx);
  const same = a.docs.length === 1 && b.docs.length === 1 && canon(a.docs[0]) === canon(b.docs[0]);
  console.log((same ? 'OK   ' : 'FAIL ') + c.name);
  if (!same) { fails++; console.log('  dbctl    :', canon(a.docs[0])); console.log('  provision:', canon(b.docs[0])); }
}
console.log(fails ? `${fails} diferencia(s)` : 'TODO OK: provision.js == open5gs-dbctl');
process.exit(fails ? 1 : 0);
