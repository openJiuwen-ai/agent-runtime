# coding: utf-8
"""deploy/jiuwenswarm-ee 离线渲染用例：OCP Lite A/B 三模式与非法组合（不连集群）。

运行（仓库根目录，需 bash + yq v4）：
    python3 -m unittest discover -s deploy/jiuwenswarm-ee/tests -p 'test_*.py' -v
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[1]
TYPE = "jiuwenbox_lite_selinux.process"
PROFILE = "jiuwenbox-lite-seccomp.json"

BASE_ENV = """\
NAMESPACE="zgs"
CLUSTER_TYPE=openshift
SANDBOX_TYPE=jiuwenbox-lite
AGENT_RUNTIME_DEPLOY_MODE={mode}
OBSERVABILITY_ENABLED=false
MARIADB_IMAGE="mariadb:11.8"
MYSQL_IMAGE="mysql:8.0"
POSTGRESQL_IMAGE="postgres:16"
REDIS_IMAGE="redis:7-alpine"
MINIO_IMAGE="quay.io/minio/minio:latest"
AGENTSERVER_IMAGE="example/jiuwenswarm-core:1.0"
GATEWAY_IMAGE="example/jiuwenswarm-core:1.0"
JIUWENBOX_IMAGE="example/jiuwenswarm-sandbox:1.0"
WEB_IMAGE="example/jiuwenswarm-web:1.0"
WEB_SERVER_IMAGE="example/jiuwenswarm-web-server:1.0"
IDENTITY_IMAGE="example/jiuwenswarm-identity:1.0"
MANAGER_SERVER_IMAGE="example/jiuwenswarm-manager-server:1.0"
MANAGER_WEB_IMAGE="example/jiuwenswarm-manager-web:1.0"
AGENT_RUNTIME_IMAGE="example/jiuwenswarm-agent-runtime:1.0"
CLUSTER_API_SERVER="https://api.example:6443"
"""


def _available() -> bool:
    return shutil.which("bash") is not None and shutil.which("yq") is not None


@unittest.skipUnless(_available(), "需要 bash 与 yq v4")
class LiteSecurityRenderTest(unittest.TestCase):
    def _render(self, *, mode: str, stage: str, extra: str = "",
                cluster_type: str = "openshift",
                sandbox_type: str = "jiuwenbox-lite",
                render_twice: bool = False, targets=()) -> tuple[int, str, dict]:
        work = Path(tempfile.mkdtemp(prefix="lite-render-test-"))
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        conf = work / "conf"
        tmp = work / "tmp"
        conf.mkdir()
        tmp.mkdir()
        env = work / "env"
        env_text = BASE_ENV.format(mode=mode)
        env_text = env_text.replace("CLUSTER_TYPE=openshift",
                                    f"CLUSTER_TYPE={cluster_type}")
        env_text = env_text.replace("SANDBOX_TYPE=jiuwenbox-lite",
                                    f"SANDBOX_TYPE={sandbox_type}")
        if stage == "type":
            env_text += f"JIUWENBOX_LITE_SELINUX_TYPE={TYPE}\n"
        elif stage == "local":
            env_text += (f"JIUWENBOX_LITE_SELINUX_TYPE={TYPE}\n"
                         f"JIUWENBOX_LITE_SECCOMP_LOCALHOST={PROFILE}\n")
        env_text += extra
        env.write_text(env_text, encoding="utf-8")
        sub_env = dict(os.environ)
        sub_env.update({
            "DEPLOY_ENV_FILE": str(env),
            "DEPLOY_CONF_DIR": str(conf),
            "DEPLOY_TMP_DIR": str(tmp),
        })
        runs = 2 if render_twice else 1
        out = ""
        code = 0
        for _ in range(runs):
            proc = subprocess.run(
                [str(TOOL_DIR / "deploy.sh"), *targets, "up", "--render-only"],
                cwd=TOOL_DIR, env=sub_env, capture_output=True, text=True,
                timeout=120,
            )
            code, out = proc.returncode, proc.stdout + proc.stderr
            if code != 0:
                break
        return code, out, {"conf": conf}

    @staticmethod
    def _json(path: Path, expr: str):
        yq = shutil.which("yq")
        if yq is None:
            raise RuntimeError("yq not found in PATH")
        out = subprocess.run(
            [yq, "-o=json", expr, str(path)], capture_output=True,
            text=True, check=True).stdout
        return json.loads(out)

    def _target(self, conf: Path, mode: str):
        if mode == "full":
            doc = self._json(conf / "agentserver.json", ".")
            matches = [c for c in doc["rawdata"]["containers"]
                       if c.get("container_id") == "c-jiuwenbox"]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["name"], "jiuwenbox")
            return doc, matches[0]
        doc = self._json(conf / "agentserver.yaml",
                         'select(.kind == "StatefulSet")')
        matches = [c for c in doc["spec"]["template"]["spec"]["containers"]
                   if c.get("name") == "jiuwenbox"]
        self.assertEqual(len(matches), 1)
        return doc, matches[0]

    def test_example_disables_sandbox_by_default(self):
        lines = (TOOL_DIR / ".env.example").read_text().splitlines()
        self.assertEqual([line for line in lines if line.startswith("SANDBOX_TYPE=")],
                         ["SANDBOX_TYPE=off"])
        example = [
            '# SANDBOX_TYPE="jiuwenbox-lite"',
            '# JIUWENBOX_LITE_SELINUX_TYPE="jiuwenbox_lite_selinux.process"',
            '# JIUWENBOX_LITE_SECCOMP_LOCALHOST="jiuwenbox-lite-seccomp.json"',
        ]
        start = lines.index(example[0])
        self.assertEqual(lines[start:start + len(example)], example)

    def test_manager_without_runtime(self):
        code, output, files = self._render(mode="full", stage="local", targets=("manager",))
        self.assertEqual(code, 0, output)
        self.assertTrue((files["conf"] / "manager-server.yaml").exists())
        self.assertFalse((files["conf"] / "runtime.yaml").exists())

    def test_three_modes_and_stages(self):
        for mode in ("full", "routing", "off"):
            for stage in ("off", "type", "local"):
                with self.subTest(mode=mode, stage=stage):
                    code, out, files = self._render(mode=mode, stage=stage)
                    self.assertEqual(code, 0, out)
                    conf = files["conf"]
                    doc, target = self._target(conf, mode)
                    sec = target["securityContext"]
                    if stage == "off":
                        self.assertNotIn("seLinuxOptions", sec)
                        self.assertEqual(sec["seccompProfile"],
                                         {"type": "Unconfined"})
                    else:
                        self.assertEqual(sec["seLinuxOptions"],
                                         {"type": TYPE})
                        if stage == "type":
                            self.assertEqual(sec["seccompProfile"],
                                             {"type": "Unconfined"})
                        else:
                            self.assertEqual(
                                sec["seccompProfile"],
                                {"type": "Localhost",
                                 "localhostProfile": PROFILE})
                    # Lite sidecar must stay rootless in every mode/stage.
                    self.assertNotEqual(sec.get("privileged"), True)
                    self.assertIs(sec.get("runAsNonRoot"), True)
                    self.assertIs(sec.get("allowPrivilegeEscalation"), False)
                    self.assertEqual(
                        set(sec.get("capabilities", {}).get("add") or []),
                        set())
                    self.assertEqual(
                        set(sec.get("capabilities", {}).get("drop") or []),
                        {"ALL"})
                    if mode == "full":
                        box = next(c for c in doc["rawdata"]["containers"]
                                   if c["container_id"] == "c-jiuwenbox")
                        env = {e["name"]: e.get("value", "")
                               for e in box.get("env", [])}
                        self.assertFalse(
                            any(k.startswith("AGENT_RUNTIME_LITE_") for k in env))
                        # runtime.yaml 批准 env 与 agentserver.json 一致
                        rt = self._json(conf / "runtime.yaml",
                                        'select(.kind == "Deployment" '
                                        'and .metadata.name == '
                                        '"jiuwenswarm-agent-runtime")')
                        rt_env = {e["name"]: e.get("value", "")
                                  for e in rt["spec"]["template"]["spec"]["containers"][0]["env"]}
                        if stage == "off":
                            self.assertFalse(
                                any(k.startswith("AGENT_RUNTIME_LITE_") for k in rt_env))
                        else:
                            self.assertEqual(rt_env["AGENT_RUNTIME_LITE_SELINUX_TYPE"], TYPE)
                            self.assertEqual(rt_env["AGENT_RUNTIME_LITE_APPROVED_IMAGE"],
                                             target["image"])
                            self.assertEqual(
                                rt_env.get("AGENT_RUNTIME_LITE_SECCOMP_LOCALHOST", ""),
                                PROFILE if stage == "local" else "")

    def test_k8s_lite_keeps_original_security_context(self):
        """普通 K8s Lite 保持改前 root+caps 规格，不受 OCP rootless 改动影响。"""
        for mode in ("full", "routing", "off"):
            with self.subTest(mode=mode):
                code, out, files = self._render(
                    mode=mode, stage="off", cluster_type="k8s",
                    sandbox_type="jiuwenbox-lite")
                self.assertEqual(code, 0, out)
                _, target = self._target(files["conf"], mode)
                sec = target["securityContext"]
                self.assertEqual(sec.get("runAsUser"), 0)
                self.assertEqual(sec.get("runAsGroup"), 0)
                self.assertEqual(
                    set(sec.get("capabilities", {}).get("add") or []),
                    {"SETUID", "SETGID", "SETFCAP"})
                self.assertNotIn("runAsNonRoot", sec)
                self.assertNotIn("allowPrivilegeEscalation", sec)
                self.assertNotIn("seLinuxOptions", sec)
                self.assertEqual(sec.get("seccompProfile"),
                                 {"type": "Unconfined"})

    def test_target_is_unique_when_rendered_twice(self):
        for mode in ("full", "routing"):
            with self.subTest(mode=mode):
                code, out, files = self._render(mode=mode, stage="local",
                                                render_twice=True)
                self.assertEqual(code, 0, out)
                self._target(files["conf"], mode)

    def test_invalid_combinations_render_nonzero(self):
        cases = [
            dict(mode="full", stage="off",
                 extra="JIUWENBOX_LITE_SELINUX_TYPE=jiuwenbox_lite_selinux.process\n",
                 cluster_type="k8s", sandbox_type="jiuwenbox"),
            dict(mode="full", stage="off",
                 extra="JIUWENBOX_LITE_SELINUX_TYPE=jiuwenbox_lite_selinux.process\n",
                 sandbox_type="off"),
            dict(mode="full", stage="off",
                 extra=f"JIUWENBOX_LITE_SECCOMP_LOCALHOST={PROFILE}\n"),
            dict(mode="full", stage="off",
                 extra="JIUWENBOX_LITE_SELINUX_TYPE=container_t\n"
                       f"JIUWENBOX_LITE_SECCOMP_LOCALHOST={PROFILE}\n"),
            dict(mode="full", stage="off",
                 extra="JIUWENBOX_LITE_SELINUX_TYPE=bad type\n"),
            dict(mode="full", stage="off",
                 extra=f"JIUWENBOX_LITE_SELINUX_TYPE={TYPE}\n"
                       "JIUWENBOX_LITE_SECCOMP_LOCALHOST=../evil.json\n"),
            dict(mode="full", stage="off",
                 extra=f"JIUWENBOX_LITE_SELINUX_TYPE={TYPE}\n"
                       "JIUWENBOX_LITE_SECCOMP_LOCALHOST=localhost/x.json\n"),
        ]
        for case in cases:
            with self.subTest(case=case):
                code, out, _ = self._render(**case)
                self.assertNotEqual(code, 0, out)

    def test_k8s_and_off_baseline_omit_new_fields(self):
        cases = [
            dict(mode="full", stage="off", cluster_type="k8s",
                 sandbox_type="jiuwenbox"),
            dict(mode="routing", stage="off", cluster_type="k8s",
                 sandbox_type="jiuwenbox"),
            dict(mode="off", stage="off", cluster_type="k8s",
                 sandbox_type="jiuwenbox"),
            dict(mode="routing", stage="off", cluster_type="openshift",
                 sandbox_type="off"),
            dict(mode="off", stage="off", cluster_type="k8s",
                 sandbox_type="off"),
        ]
        for case in cases:
            with self.subTest(case=case):
                code, out, files = self._render(**case)
                self.assertEqual(code, 0, out)
                conf = files["conf"]
                for manifest in ("agentserver.json", "agentserver.yaml"):
                    path = conf / manifest
                    if not path.is_file():
                        continue
                    text = path.read_text(encoding="utf-8")
                    self.assertNotIn("JIUWENBOX_LITE_SELINUX_TYPE", text)
                    if manifest == "agentserver.json":
                        doc = self._json(path, ".")
                        for container in doc["rawdata"]["containers"]:
                            sec = container.get("securityContext") or {}
                            self.assertNotIn("seLinuxOptions", sec)
                            self.assertNotIn(
                                "localhostProfile",
                                (sec.get("seccompProfile") or {}))
                    else:
                        doc = self._json(
                            path, 'select(.kind == "StatefulSet")')
                        for container in doc["spec"]["template"]["spec"]["containers"]:
                            sec = container.get("securityContext") or {}
                            self.assertNotIn("seLinuxOptions", sec)
                            self.assertNotIn(
                                "localhostProfile",
                                (sec.get("seccompProfile") or {}))


if __name__ == "__main__":
    unittest.main()
