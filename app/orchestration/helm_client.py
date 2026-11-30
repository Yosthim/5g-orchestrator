"""Adaptador del CLI ``helm`` v3 (subprocess). Portable Linux/Windows."""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import yaml


class HelmError(Exception):
    """Fallo de una invocación a helm."""

    def __init__(self, message: str, returncode: int | None = None, stderr: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class HelmClient:
    def __init__(self, helm_bin: str, timeout: int, kubeconfig: str) -> None:
        self._bin = helm_bin
        self._timeout = timeout
        self._kubeconfig = kubeconfig

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        argv = [self._bin, *args]
        try:
            return subprocess.run(
                argv,
                env={**os.environ, "KUBECONFIG": self._kubeconfig},
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout + 60,
            )
        except subprocess.TimeoutExpired as exc:
            raise HelmError(f"helm {args[0]} excedió el tiempo límite") from exc
        except OSError as exc:
            raise HelmError(f"no se pudo ejecutar helm: {exc}") from exc

    def _check(self, proc: subprocess.CompletedProcess[str], what: str) -> None:
        if proc.returncode != 0:
            stderr = (proc.stderr or "").strip()
            raise HelmError(
                f"helm {what} falló (rc={proc.returncode}): {stderr}",
                returncode=proc.returncode,
                stderr=stderr,
            )

    def install(
        self, release: str, chart_path: str, namespace: str, values: dict[str, Any]
    ) -> None:
        # Los values pueden contener K/OPc: archivo temporal, borrado siempre.
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False, encoding="utf-8"
        )
        try:
            with tmp:
                yaml.safe_dump(values, tmp, allow_unicode=True)
            proc = self._run(
                [
                    "upgrade", "--install", release, str(chart_path),
                    "-n", namespace, "-f", tmp.name,
                    "--wait", "--timeout", f"{self._timeout}s",
                ]
            )
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        self._check(proc, "upgrade --install")

    def uninstall(self, release: str, namespace: str) -> None:
        proc = self._run(["uninstall", release, "-n", namespace])
        if proc.returncode != 0 and "not found" in (proc.stderr or "").lower():
            return
        self._check(proc, "uninstall")

    def status(self, release: str, namespace: str) -> str | None:
        """Estado del release (``deployed``, ``failed``…) o ``None`` si no existe.

        Lo usa el Reconciler para decidir si un ``CREATING`` interrumpido llegó a desplegarse.
        """

        proc = self._run(["status", release, "-n", namespace, "-o", "json"])
        if proc.returncode != 0 and "not found" in (proc.stderr or "").lower():
            return None
        self._check(proc, "status")
        try:
            data = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise HelmError(f"helm status devolvió JSON inválido: {exc}") from exc
        status = (data.get("info") or {}).get("status")
        return None if status is None else str(status)

    def lint(self, chart_path: str, values_file: str) -> None:
        self._check(self._run(["lint", str(chart_path), "-f", str(values_file)]), "lint")

    def template(self, chart_path: str, values_file: str) -> None:
        self._check(
            self._run(["template", "t", str(chart_path), "-f", str(values_file)]), "template"
        )

    def show_chart(self, chart_path: str) -> dict[str, Any]:
        proc = self._run(["show", "chart", str(chart_path)])
        self._check(proc, "show chart")
        data = yaml.safe_load(proc.stdout) or {}
        annotations = data.get("annotations") or {}
        contract = annotations.get("contract")
        version = data.get("version")
        return {
            "name": data.get("name"),
            "version": None if version is None else str(version),
            "contract": None if contract is None else str(contract),
        }
