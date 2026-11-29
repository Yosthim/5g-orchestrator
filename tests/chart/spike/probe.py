# Sonda del spike de F4a (spec-fase-4 §2.3). Sin dependencias.
#   servidor: python3 probe.py srv <sctp|tcp|udp> <puerto>      (imprime la IP de origen que ve)
#   cliente:  python3 probe.py cli <sctp|tcp|udp> <host> <puerto>
# Lectura: OPEN = llegó y respondió · BLOCKED [TimeoutError] = descartado (política)
#          BLOCKED [ConnectionRefusedError] = llegó al pod sin nadie escuchando (NO es bloqueo)
#          SIN-SOPORTE = el nodo no tiene SCTP
import socket, sys
K = {"sctp": (socket.SOCK_STREAM, 132), "tcp": (socket.SOCK_STREAM, 6), "udp": (socket.SOCK_DGRAM, 17)}
mode, proto = sys.argv[1], sys.argv[2]
try:
    s = socket.socket(socket.AF_INET, *K[proto])
except OSError as e:
    sys.exit(f"SIN-SOPORTE {proto}: {e} (¿módulo sctp cargado en el nodo?)")
if mode == "srv":
    port = int(sys.argv[3]); s.bind(("0.0.0.0", port))
    if proto != "udp": s.listen(8)
    while True:
        if proto == "udp":
            _, a = s.recvfrom(64); s.sendto(b"ok", a)
        else:
            c, a = s.accept(); c.close()
        print(f"{proto}/{port} <- {a[0]}", flush=True)       # IP de origen vista por el servidor
else:
    host, port = sys.argv[3], int(sys.argv[4]); s.settimeout(4)
    try:
        if proto == "udp": s.sendto(b"hi", (host, port)); s.recvfrom(16)
        else: s.connect((host, port))
        print(f"OPEN    {proto} {host}:{port}")
    except OSError as e:
        print(f"BLOCKED {proto} {host}:{port} [{type(e).__name__}]")
