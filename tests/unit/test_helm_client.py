"""HelmClient real con ``subprocess.run`` parcheado."""

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from app.orchestration.helm_client import HelmClient, HelmError

KUBECONFIG = "/ruta/kubeconfig"


def _proc(rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr=stderr)


@pytest.fixture
def helm() -> HelmClient:
    return HelmClient("helm", 600, KUBECONFIG)


def test_helmclient_argv(helm: HelmClient) -> None:
    with patch("subprocess.run", return_value=_proc()) as run:
        helm.install("core", "charts/x.tgz", "tb-1-aaaa", {"global": {}})

    argv = run.call_args.args[0]
    assert argv[:4] == ["helm", "upgrade", "--install", "core"]
    assert argv[4] == "charts/x.tgz"
    assert argv[argv.index("-n") + 1] == "tb-1-aaaa"
    assert argv[argv.index("-f") + 1].endswith(".yaml")
    assert "--wait" in argv
    assert argv[argv.index("--timeout") + 1] == "600s"
    assert run.call_args.kwargs["timeout"] == 660


def test_helmclient_rc_nonzero_raises(helm: HelmClient) -> None:
    with patch("subprocess.run", return_value=_proc(1, stderr="boom")):
        with pytest.raises(HelmError) as exc:
            helm.install("core", "x.tgz", "ns", {})

    assert exc.value.returncode == 1
    assert exc.value.stderr == "boom"


def test_helmclient_uninstall_not_found_ok(helm: HelmClient) -> None:
    stderr = "Error: uninstall: Release not loaded: core: release: not found"
    with patch("subprocess.run", return_value=_proc(1, stderr=stderr)):
        helm.uninstall("core", "ns")  # no lanza


def test_helmclient_uninstall_other_error_raises(helm: HelmClient) -> None:
    with patch("subprocess.run", return_value=_proc(1, stderr="connection refused")):
        with pytest.raises(HelmError):
            helm.uninstall("core", "ns")


def test_helmclient_env_kubeconfig(helm: HelmClient) -> None:
    with patch("subprocess.run", return_value=_proc(stdout="name: c\nversion: 1.0.0\n")) as run:
        helm.install("core", "x.tgz", "ns", {})
        helm.uninstall("core", "ns")
        helm.lint("x.tgz", "v.yaml")
        helm.template("x.tgz", "v.yaml")
        helm.show_chart("x.tgz")

    assert run.call_count == 5
    for call in run.call_args_list:
        assert call.kwargs["env"]["KUBECONFIG"] == KUBECONFIG


def test_helmclient_lint_template_argv(helm: HelmClient) -> None:
    with patch("subprocess.run", return_value=_proc()) as run:
        helm.lint("x.tgz", "v.yaml")
        helm.template("x.tgz", "v.yaml")

    assert run.call_args_list[0].args[0] == ["helm", "lint", "x.tgz", "-f", "v.yaml"]
    assert run.call_args_list[1].args[0] == ["helm", "template", "t", "x.tgz", "-f", "v.yaml"]
    with patch("subprocess.run", return_value=_proc(1, stderr="fail")):
        with pytest.raises(HelmError):
            helm.lint("x.tgz", "v.yaml")
        with pytest.raises(HelmError):
            helm.template("x.tgz", "v.yaml")


def test_helmclient_show_chart(helm: HelmClient) -> None:
    salida = 'name: open5gs-core-full\nversion: 1.1.0\nannotations:\n  contract: "1.1"\n'
    with patch("subprocess.run", return_value=_proc(stdout=salida)):
        assert helm.show_chart("x.tgz") == {
            "name": "open5gs-core-full", "version": "1.1.0", "contract": "1.1",
        }


def test_helmclient_show_chart_without_contract(helm: HelmClient) -> None:
    salida = "name: otro\nversion: 0.1.0\n"
    with patch("subprocess.run", return_value=_proc(stdout=salida)):
        assert helm.show_chart("x.tgz")["contract"] is None


def test_helmclient_utf8_stderr(helm: HelmClient) -> None:
    stderr = "subscribers[1].imsi está duplicado"
    with patch("subprocess.run", return_value=_proc(1, stderr=stderr)) as run:
        with pytest.raises(HelmError) as exc:
            helm.template("x.tgz", "v.yaml")

    assert "está duplicado" in exc.value.stderr
    assert run.call_args.kwargs["encoding"] == "utf-8"
    assert run.call_args.kwargs["errors"] == "replace"


def test_helmclient_subprocess_timeout_becomes_helmerror(helm: HelmClient) -> None:
    with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("helm", 660)):
        with pytest.raises(HelmError):
            helm.install("core", "x.tgz", "ns", {})


def test_helmclient_values_tempfile_removed(helm: HelmClient) -> None:
    vistos: dict[str, Any] = {}

    def _ok(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        path = Path(argv[argv.index("-f") + 1])
        vistos["path"] = path
        vistos["existe_durante"] = path.exists()
        vistos["contenido"] = yaml.safe_load(path.read_text(encoding="utf-8"))
        return _proc()

    def _falla(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        _ok(argv)
        return _proc(1, stderr="falló")

    values = {"global": {"dnn": "internet"}, "subscribers": [{"imsi": "1", "k": "AA", "opc": "BB"}]}
    with patch("subprocess.run", side_effect=_ok):
        helm.install("core", "x.tgz", "ns", values)
    assert vistos["existe_durante"] is True
    assert vistos["contenido"] == values
    assert not vistos["path"].exists()

    with patch("subprocess.run", side_effect=_falla):
        with pytest.raises(HelmError):
            helm.install("core", "x.tgz", "ns", values)
    assert not vistos["path"].exists()
