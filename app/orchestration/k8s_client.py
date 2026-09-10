"""Cliente Kubernetes mínimo (Fase 0): solo comprobación de vida del API server.

Wrapper fino sobre el cliente oficial ``kubernetes``. Toda interacción real con
el clúster vive en ``app/orchestration/``; ningún otro paquete importa
``kubernetes``.
"""

from __future__ import annotations

_PING_TIMEOUT_S = 3


class K8sClient:
    """Adaptador del API de Kubernetes con superficie mínima."""

    def __init__(self, kubeconfig_path: str) -> None:
        self._kubeconfig_path = kubeconfig_path

    def ping(self) -> bool:
        """Consulta ``/version`` del API server.

        Devuelve ``True`` si responde dentro del timeout, ``False`` ante
        cualquier fallo (kubeconfig ausente, DNS, TLS, timeout...). Nunca lanza.
        """

        try:
            from kubernetes import client, config

            api_client = config.new_client_from_config(
                config_file=self._kubeconfig_path
            )
            client.VersionApi(api_client).get_code(_request_timeout=_PING_TIMEOUT_S)
            return True
        except Exception:
            return False
