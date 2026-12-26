"""Check the image patches sent for existing enterprise workloads."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
RECONCILE = r"""
set -uo pipefail
source ./deploy.sh || exit 1
CONF_DIR=$1
KCTL_NS=fixture
kctl_tmpdir() { echo "$CONF_DIR"; }
kctl_http() { cp "$CONF_DIR/live.json" "$3" && echo 200; }
kctl_patch() { echo "$2" > "$3"; echo 200; }
kctl_patch_strategic() { echo "$2" >> "$CONF_DIR/patches"; echo 200; }
ensure_workload "$CONF_DIR/desired.yaml"
"""

POLL = r"""
set -uo pipefail
source ./deploy.sh || exit 1
CONF_DIR=$1
KCTL_NS=fixture
KCTL_TOKEN=fixture
WAIT_TIMEOUT_SECS=10
kctl_tmpdir() { echo "$CONF_DIR"; }
kctl_http() { cp "$CONF_DIR/live.json" "$3" && echo 200; }
sleep() { :; }
wait_ready agentserver
"""


def workload(images, replicas):
    containers = [{"name": name, "image": image} for name, image in images.items()]
    return json.dumps({
        "kind": "StatefulSet",
        "metadata": {"name": "jiuwenswarm-agentserver"},
        "spec": {"replicas": replicas, "template": {"spec": {"containers": containers}}},
    })


@unittest.skipUnless(BASH and shutil.which("yq"), "requires bash and yq v4")
class TestWorkloadImages(unittest.TestCase):
    def reconcile(self, live, desired, replicas=1):
        with tempfile.TemporaryDirectory() as directory:
            conf = Path(directory)
            (conf / "live.json").write_text(workload(live, 1), encoding="utf-8")
            (conf / "desired.yaml").write_text(workload(desired, replicas), encoding="utf-8")
            result = subprocess.run(
                [BASH, "-s", "--", directory], input=RECONCILE, cwd=TOOL_DIR,
                capture_output=True, check=False, encoding="utf-8", timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            patches = conf / "patches"
            if not patches.exists():
                return []
            return [json.loads(line)["spec"]["template"]["spec"]["containers"]
                    for line in patches.read_text(encoding="utf-8").splitlines()]

    def test_sidecar_only_upgrade_while_scaling(self):
        patches = self.reconcile(
            {"agent": "agent:v1", "jiuwenbox": "box:v1"},
            {"agent": "agent:v1", "jiuwenbox": "box:v2"},
            replicas=2,
        )
        self.assertEqual(patches, [[{"name": "jiuwenbox", "image": "box:v2"}]])

    def test_one_patch_for_both_images_ignores_injected_container(self):
        patches = self.reconcile(
            {"injected": "extra:v1", "agent": "agent:v1", "jiuwenbox": "box:v1"},
            {"agent": "agent:v2", "jiuwenbox": "box:v2"},
        )
        self.assertEqual(patches, [[
            {"name": "agent", "image": "agent:v2"},
            {"name": "jiuwenbox", "image": "box:v2"},
        ]])

    def test_no_patch_for_reordered_containers_or_missing_sidecar(self):
        desired = {"agent": "agent:v1", "jiuwenbox": "box:v1"}
        self.assertEqual(self.reconcile({"jiuwenbox": "box:v1", "agent": "agent:v1"}, desired), [])
        self.assertEqual(self.reconcile({"agent": "agent:v1"}, desired), [])

    def test_single_container_upgrade(self):
        self.assertEqual(self.reconcile({"agent": "agent:v1"}, {"agent": "agent:v2"}),
                         [[{"name": "agent", "image": "agent:v2"}]])

    def poll(self, manifests, pods, *, unready=None, success=True):
        documents = []
        for index, images in enumerate(manifests):
            doc = json.loads(workload(images, 1))
            doc["metadata"]["name"] = f"agentserver-{index}"
            documents.append(json.dumps(doc))
        items = []
        for images in pods:
            containers = [{"name": name, "image": image} for name, image in images.items()]
            statuses = [{"name": name, "ready": name != unready} for name in images]
            items.append({
                "spec": {"containers": containers, "initContainers": [{"name": "init", "image": "init:v1"}]},
                "status": {"containerStatuses": statuses},
            })
        with tempfile.TemporaryDirectory() as directory:
            conf = Path(directory)
            (conf / "agentserver.yaml").write_text("\n---\n".join(documents), encoding="utf-8")
            (conf / "live.json").write_text(json.dumps({"items": items}), encoding="utf-8")
            result = subprocess.run(
                [BASH, "-s", "--", directory], input=POLL, cwd=TOOL_DIR,
                capture_output=True, check=False, encoding="utf-8", timeout=20,
            )
            log = result.stdout + result.stderr
            self.assertEqual(result.returncode == 0, success, log)
            if not success:
                self.assertIn("mode=all", log)

    def test_injected_image_is_ignored_but_container_must_be_ready(self):
        desired = {"agent": "agent:v1", "jiuwenbox": "box:v2"}
        pod = {"injected": "extra:v1", **desired}
        self.poll([desired], [pod])
        self.poll([desired], [pod], unready="injected", success=False)

    def test_wait_requires_every_managed_image_under_the_right_name(self):
        desired = {"agent": "agent:v1", "jiuwenbox": "box:v2"}
        for images in (
            {"agent": "agent:v1"},
            {"agent": "agent:v1", "jiuwenbox": "box:v1", "extra": "box:v2"},
            {"agent": "box:v2", "jiuwenbox": "agent:v1"},
        ):
            with self.subTest(images=images):
                self.poll([desired], [images], success=False)

    def test_each_pod_must_match_one_complete_workload(self):
        first = {"agent": "agent:v1", "jiuwenbox": "box:v1"}
        second = {"agent": "agent:v2", "jiuwenbox": "box:v2"}
        self.poll([first, second], [first, second])
        mixed = {"agent": "agent:v1", "jiuwenbox": "box:v2"}
        self.poll([first, second], [first, mixed], success=False)
