"""Exercise the enterprise deployment readiness loop without a cluster."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
POLL = r"""
set -uo pipefail
source ./deploy.sh || exit 1
CONF_DIR=$1
KCTL_NS=fixture
KCTL_TOKEN=fixture
WAIT_TIMEOUT_SECS=$2
kctl_tmpdir() { echo "$CONF_DIR"; }
kctl_http() {
  local body
  read -r body || return 1
  printf '%s\n' "$body" > "$3"
  echo query >> "$CONF_DIR/polls"
  echo 200
}
sleep() { :; }
wait_ready "$3" < "$CONF_DIR/responses"
"""


def pods(count, *, image="web:v1", ready=True):
    pod = {
        "spec": {"containers": [{"image": image}]},
        "status": {"containerStatuses": [{"ready": ready}]},
    }
    return json.dumps({"items": [pod] * count}) + "\n"


@unittest.skipUnless(BASH and shutil.which("yq"), "requires bash and yq v4")
class TestReplicaReadiness(unittest.TestCase):
    def poll(self, responses, *, component="web", kind="Deployment", replicas=2, success=True):
        spec = {"template": {"spec": {"containers": [{"image": "web:v1"}]}}}
        if replicas is not None:
            spec["replicas"] = replicas
        workload = {"kind": kind, "metadata": {"name": "fixture"}, "spec": spec}
        with tempfile.TemporaryDirectory() as directory:
            conf = Path(directory)
            (conf / f"{component}.yaml").write_text(
                "kind: Service\nmetadata: {name: fixture}\n---\n" + json.dumps(workload),
                encoding="utf-8",
            )
            (conf / "responses").write_text("".join(responses), encoding="utf-8")
            result = subprocess.run(
                [BASH, "-s", "--", directory, str(10 * len(responses)), component],
                cwd=TOOL_DIR, input=POLL, check=False, capture_output=True,
                encoding="utf-8", timeout=20,
            )
            log = result.stdout + result.stderr
            self.assertEqual(result.returncode == 0, success, log)
            if not success:
                self.assertIn("就绪等待超时", log)
            polls = conf / "polls"
            self.assertEqual(len(polls.read_text().splitlines()) if polls.exists() else 0,
                             len(responses), log)

    def test_scale_up_waits_for_second_pod(self):
        self.poll([pods(1), pods(2)])

    def test_missing_replica_times_out(self):
        self.poll([pods(1), pods(1)], success=False)

    def test_scale_down_waits_for_old_replica_to_leave(self):
        self.poll([pods(2), pods(1)], replicas=1)

    def test_stateful_set_checks_count_readiness_and_image(self):
        self.poll([pods(1), pods(2, ready=False), pods(2, image="web:old"), pods(2)],
                  component="mysql", kind="StatefulSet")

    def test_daemon_set_does_not_have_a_fixed_count(self):
        self.poll([pods(3)], component="otel", kind="DaemonSet", replicas=None)

    def test_submitted_and_non_workload_components_do_not_poll(self):
        for component in ("web-server", "secret"):
            with self.subTest(component=component):
                self.poll([], component=component)
