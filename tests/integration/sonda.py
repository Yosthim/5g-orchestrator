"""Sonda de aislamiento de E2E-2. Solo stdlib: se monta por ConfigMap en los pods de prueba.

Uso:  python3 sonda.py cli <tcp|sctp|gtpu|pfcp> <host> <puerto> [timeout_s]

Sin captura en el nodo, lo UDP se decide con la respuesta de la aplicación: GTP-U Echo
Request → Echo Response (2152) y PFCP Heartbeat Request → Response (8805).

Salida (una línea):
  OPEN     llegó y respondió
  BLOCKED  sin respuesta dentro del timeout (descartado por política)
  REFUSED  rechazo activo: el paquete LLEGÓ al destino (no es un bloqueo)
  ERROR    fallo local (p. ej. sin soporte SCTP): la sonda no demuestra nada
"""

import socket
import struct
import sys
import time

TIMEOUT_S = 4.0
GTPU_ECHO_REQUEST, GTPU_ECHO_RESPONSE = 1, 2
PFCP_HEARTBEAT_REQUEST, PFCP_HEARTBEAT_RESPONSE = 1, 2
PFCP_IE_RECOVERY_TIMESTAMP = 96
PFCP_PORT = 8805
_NTP_EPOCH_OFFSET = 2208988800  # segundos entre 1900 y 1970
_IPPROTO_SCTP = 132


def gtpu_echo_request(seq: int = 1) -> bytes:
    """Cabecera GTPv1-U con flag S: versión 1, PT=1, TEID 0, longitud 4."""

    return struct.pack("!BBHIHBB", 0x32, GTPU_ECHO_REQUEST, 4, 0, seq, 0, 0)


def is_gtpu_echo_response(data: bytes) -> bool:
    return len(data) >= 8 and data[0] >> 5 == 1 and data[1] == GTPU_ECHO_RESPONSE


def pfcp_heartbeat_request(seq: int = 1, recovery: int | None = None) -> bytes:
    """PFCP Heartbeat Request (sin SEID) con el IE Recovery Time Stamp, obligatorio."""

    if recovery is None:
        recovery = int(time.time()) + _NTP_EPOCH_OFFSET
    ie = struct.pack("!HHI", PFCP_IE_RECOVERY_TIMESTAMP, 4, recovery)
    cuerpo = seq.to_bytes(3, "big") + b"\x00" + ie
    return struct.pack("!BBH", 0x20, PFCP_HEARTBEAT_REQUEST, len(cuerpo)) + cuerpo


def is_pfcp_heartbeat_response(data: bytes) -> bool:
    return len(data) >= 8 and data[0] >> 5 == 1 and data[1] == PFCP_HEARTBEAT_RESPONSE


def _udp(
    host: str, port: int, mensaje: bytes, es_respuesta, timeout: float, local_port: int
) -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        if local_port:
            try:  # el peer PFCP puede contestar al 8805 en lugar del puerto de origen
                s.bind(("0.0.0.0", local_port))
            except OSError:
                pass
        s.settimeout(timeout)
        s.connect((host, port))  # socket conectado: un ICMP "unreachable" → ConnectionRefused
        s.send(mensaje)
        fin = time.monotonic() + timeout
        while True:
            data = s.recv(2048)
            if es_respuesta(data):
                return "OPEN"
            restante = fin - time.monotonic()
            if restante <= 0:
                raise TimeoutError
            s.settimeout(restante)


def probe(proto: str, host: str, port: int, timeout: float = TIMEOUT_S) -> str:
    """Una sonda; devuelve ``OPEN``, ``BLOCKED``, ``REFUSED`` o ``ERROR <motivo>``."""

    try:
        if proto in ("tcp", "sctp"):
            numero = socket.IPPROTO_TCP if proto == "tcp" else _IPPROTO_SCTP
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM, numero) as s:
                s.settimeout(timeout)
                s.connect((host, port))
            return "OPEN"
        if proto == "gtpu":
            return _udp(host, port, gtpu_echo_request(), is_gtpu_echo_response, timeout, 0)
        if proto == "pfcp":
            return _udp(
                host, port, pfcp_heartbeat_request(), is_pfcp_heartbeat_response, timeout,
                PFCP_PORT,
            )
        return f"ERROR protocolo desconocido {proto}"
    except TimeoutError:
        return "BLOCKED"
    except (ConnectionRefusedError, ConnectionResetError):
        return "REFUSED"
    except OSError as exc:
        return f"ERROR {type(exc).__name__}: {exc}"


def main(argv: list[str]) -> int:
    if len(argv) < 4 or argv[0] != "cli":
        print(__doc__)
        return 2
    proto, host, port = argv[1], argv[2], int(argv[3])
    timeout = float(argv[4]) if len(argv) > 4 else TIMEOUT_S
    resultado = probe(proto, host, port, timeout)
    estado, _, motivo = resultado.partition(" ")
    print(f"{estado} {proto} {host}:{port} {motivo}".rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
