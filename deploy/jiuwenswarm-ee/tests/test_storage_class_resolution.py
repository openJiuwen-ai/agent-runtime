"""Offline checks for StorageClass resolution during partial deployments."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")

# Run the actual target selection, including optional dependencies, and stop
# before rendering. By default the only class is "fast", with no default.
PROBE = r"""
set -uo pipefail
source ./deploy.sh
DEPLOY_VARS[DATA_STORAGE_CLASS]="$1"
DEPLOY_VARS[WORKSPACE_STORAGE_CLASS]="$2"
DEPLOY_VARS[AGENT_MEMORY_IMAGE]="$3"
DEPLOY_VARS[AGENT_RUNTIME_DEPLOY_MODE]=full
provider="$4"
shift 4
read_env_from_file() { :; }
check_dependency() { :; }
check_vars() { :; }
link_mtls_check() { :; }
kctl_check_vars() { :; }
kctl_ensure_namespace() { :; }
resolve_builtin_svc_locations() { :; }
check_skill_publish_secret() { :; }
ensure_manager_deploy_credentials() { :; }
component_probe_code() {
  if [[ "$1" == nfs-sc && "$provider" == nfs ]]; then echo 200; else echo 404; fi
}
kctl_http() {
  case "$2" in
    /apis/storage.k8s.io/v1/storageclasses/fast) echo 200;;
    /apis/storage.k8s.io/v1/storageclasses/jiuwenswarm-storage) echo 200;;
    /apis/storage.k8s.io/v1/storageclasses)
      if [[ "$provider" == default ]]; then
        echo '{"items":[{"metadata":{"name":"standard","annotations":{"storageclass.kubernetes.io/is-default-class":"true"}}}]}' > "$3"
      else
        echo '{"items":[]}' > "$3"
      fi
      echo 200;;
    *) echo 404;;
  esac
}
render_templates() {
  echo "render: ${TARGETS[*]}"
  echo "classes: ${DEPLOY_VARS[DATA_STORAGE_CLASS]}:${DEPLOY_VARS[WORKSPACE_STORAGE_CLASS]}"
  exit 0
}
main up "$@"
"""


@unittest.skipUnless(BASH, "requires bash")
class StorageClassResolutionTest(unittest.TestCase):
    def deploy(self, *targets, data="", workspace="", memory="", provider=""):
        with tempfile.TemporaryDirectory() as home:
            return subprocess.run(
                [
                    BASH,
                    "-s",
                    "--",
                    data,
                    workspace,
                    memory,
                    provider,
                    *targets,
                ],
                cwd=ROOT,
                input=PROBE,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                env={"HOME": home, "PATH": os.environ["PATH"]},
            )

    def test_no_volume(self):
        result = self.deploy("redis")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("render: redis", result.stdout)

    def test_only_data_volume(self):
        result = self.deploy("mariadb", data="fast")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("classes: fast:\n", result.stdout)

    def test_only_workspace_volume(self):
        result = self.deploy("gateway", workspace="fast")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("classes: :fast\n", result.stdout)

    def test_nfs_only_fills_required_classes(self):
        result = self.deploy("mariadb", provider="nfs")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("classes: jiuwenswarm-storage:\n", result.stdout)

    @unittest.skipUnless(shutil.which("yq"), "requires yq v4")
    def test_mixed_targets_preserve_explicit_class(self):
        result = self.deploy("mariadb", "gateway", data="fast", provider="default")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("classes: fast:standard", result.stdout)

    def test_missing_configured_class(self):
        result = self.deploy("mariadb", data="missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("StorageClass missing", result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("yq"), "requires yq v4")
    def test_auto_added_memory_requires_data_volume(self):
        result = self.deploy("runtime", workspace="fast", memory="example/memory:1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("StorageClass", result.stdout + result.stderr)
        self.assertNotIn("render:", result.stdout)
