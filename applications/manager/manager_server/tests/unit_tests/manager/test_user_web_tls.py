# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved
"""Exercise the certificate lifecycle using OpenSSL and an in-memory Secret API."""

import base64
import importlib.util
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess

import pytest

DEPLOY = Path(__file__).resolve().parents[6] / "deploy"
TOOL = DEPLOY / "jiuwenswarm-ee"
SCRIPT = TOOL / "web_tls.py"
spec = importlib.util.spec_from_file_location("web_tls", SCRIPT)
tls = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tls)


class TestSecrets(tls.Secrets):
    __test__ = False

    def __init__(self):
        super().__init__("web-test")
        self.objects = {}
        self.maps = {}

    def request(self, method, name, resource=None, *, kind="secret", namespace=None):
        if kind == "configmap":
            if method == "GET":
                return self.maps.get(namespace)
            self.maps[namespace] = resource
            return resource
        if method == "GET":
            return self.objects.get(name)
        self.objects[resource["metadata"]["name"]] = resource
        return resource


def test_managed_certificate_defaults_to_localhost(tmp_path):
    store = TestSecrets()
    ca = tmp_path / "root.pem"
    digest = tls.prepare(store, tls.names(""), tmp_path, ca)
    root = ca.read_bytes()
    cert = tmp_path / "tls.crt"
    tls.openssl("verify", "-CAfile", ca, "-verify_hostname", "localhost", cert)
    tls.openssl("verify", "-CAfile", ca, "-verify_ip", "127.0.0.1", cert)
    assert tls.openssl("verify", "-CAfile", ca, "-verify_ip", "192.0.2.12", cert, check=False).returncode != 0
    assert tls.prepare(store, tls.names("localhost"), tmp_path, ca) == digest

    assert tls.prepare(store, tls.names("192.0.2.12"), tmp_path, ca) != digest
    tls.openssl("verify", "-CAfile", ca, "-verify_ip", "192.0.2.12", cert)
    assert ca.read_bytes() == root


def test_public_names_and_custom_certificate_lifecycle(tmp_path, caplog):
    store = TestSecrets()
    ca = tmp_path / "root.pem"
    hosts = tls.names("web.example.test,192.0.2.12")
    digest = tls.prepare(store, hosts.copy(), tmp_path, ca)
    root = ca.read_bytes()
    cert_key = "jiuwenswarm-web.web-test.crt"
    assert store.maps["web-test"]["data"] == {cert_key: root.decode()}
    store.maps["manager"] = {"metadata": {"namespace": "manager", "name": tls.PROBE_TRUST},
                             "data": {"other.space.crt": "another anchor"}}
    assert tls.prepare(store, hosts, tmp_path, ca, manager_namespace="manager") == digest
    assert store.maps["manager"]["data"] == {"other.space.crt": "another anchor", cert_key: root.decode()}
    for dns in ["jiuwenswarm-web.web-test", "jiuwenswarm-web.web-test.svc.cluster.local"]:
        tls.openssl("verify", "-CAfile", ca, "-verify_hostname", dns, tmp_path / "tls.crt")
    for kind, value in tls.names("localhost,127.0.0.1,::1,192.0.2.12,web.example.test"):
        flag = "-verify_ip" if kind == "IP" else "-verify_hostname"
        tls.openssl("verify", "-CAfile", ca, flag, value, tmp_path / "tls.crt")
    assert tls.prepare(store, hosts.copy(), tmp_path, ca) == digest
    hosts = tls.names("web.example.test")
    changed = tls.prepare(store, hosts, tmp_path, ca)
    assert changed != digest
    assert root == ca.read_bytes()
    leaf = store.objects[tls.LEAF]
    del leaf["metadata"]["annotations"][tls.OWNER]
    del store.objects[tls.CA]
    with caplog.at_level(logging.INFO):
        assert tls.prepare(store, hosts, tmp_path, ca) == changed
    assert "Manager will verify the certificate using its own trust store" in caplog.text
    with pytest.raises(ValueError, match=r"DNS other\.example\.test$"):
        tls.prepare(store, tls.names("other.example.test"), tmp_path, ca)
    assert store.objects == {tls.LEAF: leaf}
    assert cert_key not in store.maps["web-test"]["data"]
    assert not ca.exists()
    # An explicitly supplied but unrelated CA must still stop deployment.
    wrong_ca = tmp_path / "wrong-ca.pem"
    tls.openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=Other CA",
                "-keyout", tmp_path / "wrong.key", "-out", wrong_ca)
    leaf["data"]["ca.crt"] = base64.b64encode(wrong_ca.read_bytes()).decode()
    with pytest.raises(subprocess.CalledProcessError):
        tls.prepare(store, hosts, tmp_path, ca)
    assert cert_key not in store.maps["web-test"]["data"]
    leaf["data"]["ca.crt"] = base64.b64encode(root).decode()
    assert tls.prepare(store, hosts=tls.names("web.example.test"), directory=tmp_path, ca_out=ca) == changed
    assert store.maps["web-test"]["data"] == {cert_key: root.decode()}
    assert store.objects[tls.LEAF] is leaf


@pytest.mark.parametrize("missing", ["web-custom.web-test", "web-custom.web-test.svc.cluster.local", None])
def test_custom_certificate_covers_registered_and_configured_probe_hosts(tmp_path, missing):
    store = TestSecrets()
    required = ["web.example.test", "web-custom.web-test", "web-custom.web-test.svc.cluster.local"]
    san = ",".join(f"DNS:{host}" for host in required if host != missing)
    key, cert = tmp_path / "customer.key", tmp_path / "customer.crt"
    tls.openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=web.example.test",
                "-addext", f"subjectAltName={san}", "-keyout", key, "-out", cert)
    leaf = store.save(tls.LEAF, "kubernetes.io/tls", {"tls.crt": cert.read_bytes(), "tls.key": key.read_bytes()})
    del leaf["metadata"]["annotations"][tls.OWNER]
    leaf["data"]["ca.crt"] = base64.b64encode(cert.read_bytes()).decode()
    public_hosts = tls.names("web.example.test")
    ca = tmp_path / "public-ca.crt"
    if missing:
        with pytest.raises(ValueError) as error:
            tls.prepare(store, public_hosts, tmp_path, ca, service="web-custom")
        assert str(error.value) == f"Web TLS certificate does not cover DNS {missing}"
        assert not store.maps
    else:
        digest = tls.prepare(store, public_hosts, tmp_path, ca, service="web-custom")
        assert digest
        assert tls.prepare(store, set(), tmp_path, ca, service="web-custom") == digest
    assert store.objects == {tls.LEAF: leaf}


@pytest.mark.skipif(
    shutil.which("yq") is None or shutil.which("jq") is None,
    reason="OpenShift Web reconciliation requires yq and jq",
)
@pytest.mark.parametrize(("mode", "edge_cert", "termination"), [
    ("True", "", "passthrough"), ("false", "customer-certificate", "edge"),
    ("true", "customer-certificate", "reencrypt"),
])
def test_ocp_web_reconciliation_emits_one_patch_per_resource(tmp_path, mode, edge_cert, termination):
    manager = (TOOL / "templates/manager-server.template.yaml").read_text()
    manager = manager.replace("<<MANAGER_SERVER_IMAGE>>", "manager:candidate").replace("<<NAMESPACE>>", "web-test")
    (tmp_path / "manager-server.yaml").write_text(manager)
    fixture = Path(__file__).resolve().parent / "fixtures" / "reconcile_web_tls.sh"
    # Prefer the installed Bash (including Homebrew on macOS) and keep yq discoverable.
    tool_path = os.pathsep.join(("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", os.environ["PATH"]))
    subprocess.run([fixture, TOOL, tmp_path, mode, edge_cert], env={**os.environ, "PATH": tool_path}, check=True)
    pod = json.loads((tmp_path / "deployments-jiuwenswarm-web.json").read_text())["spec"]["template"]["spec"]
    assert pod["containers"][0]["image"] == "web:latest"
    scheme = "http" if mode == "false" else "https"
    assert pod["containers"][0]["readinessProbe"]["httpGet"]["scheme"] == scheme.upper()
    env = {item["name"]: item["value"] for item in pod["containers"][0]["env"]}
    assert env == {"WEB_TLS_VERIFY": mode.lower(), "USER_WEB_EDGE_TLS": str(mode == "false").lower()}
    if mode == "false":
        assert pod["volumes"] == [{"name": "web-tls", "$patch": "delete"}]
        assert pod["containers"][0]["volumeMounts"] == [{"mountPath": "/etc/nginx/web-tls", "$patch": "delete"}]
        assert not (tmp_path / "web-ca.crt").exists()
    else:
        assert pod["volumes"][0]["secret"]["secretName"] == tls.LEAF
    assert json.loads((tmp_path / "services-jiuwenswarm-web.json").read_text())["spec"]["ports"][0]["name"] == scheme
    route = json.loads((tmp_path / "routes-jiuwenswarm-web.json").read_text())["spec"]
    assert route["port"]["targetPort"] == scheme
    assert route["tls"]["termination"] == termination
    assert not {"key", "certificate", "externalCertificate", "caCertificate"}.intersection(route["tls"])
    if termination == "reencrypt":
        assert route["tls"]["destinationCACertificate"].strip() == "public test CA"
    deployment = json.loads((tmp_path / "deployments-jiuwenswarm-manager-server.json").read_text())
    manager_pod = deployment["spec"]["template"]["spec"]
    assert manager_pod["volumes"][0]["configMap"]["name"] == tls.PROBE_TRUST
    container = manager_pod["containers"][0]
    assert container["image"] == "manager:candidate"
    assert container["volumeMounts"][0]["readOnly"] is True
    # user_web 探活已移除：不再注入 MANAGER_WEB_USER_WEB_TARGET
    assert not any(
        isinstance(item, dict) and item.get("name") == "MANAGER_WEB_USER_WEB_TARGET"
        for item in (container.get("env") or [])
    )
