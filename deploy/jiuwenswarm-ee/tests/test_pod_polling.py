"""Exercise Pod wait loops without contacting a cluster."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")

# Each Pod query consumes one line from stdin, even in a command substitution.
_POLL = r"""
set -uo pipefail
source ./deploy.sh || exit 1
CONF_DIR=$1
KCTL_NS=test
KCTL_TOKEN=kubeconfig
DEPLOY_JSON_PROGRESS=1
WAIT_TIMEOUT_SECS=$2
touch "$CONF_DIR/redis.yaml" || exit 1
has_alive_dependents() { return 1; }
kctl_run() { :; }
kctl_tmpdir() { echo "$CONF_DIR"; }
kctl_http() {
  local status body
  read -r status body || return 1
  if [ -n "$body" ]; then
    printf '%s\n' "$body" > "$3" || return 1
  fi
  echo "$status"
}
sleep() { echo retry; }
if [ "$3" = ready ]; then
  component_expected_images() { echo "redis:7"; }
  wait_ready redis
else
  delete_component redis 1 1
fi <<< "$4"
"""


@unittest.skipUnless(BASH and shutil.which("yq"), "requires bash and yq v4")
class PodPollingTest(unittest.TestCase):
    def _poll(self, *responses, ready=False):
        interval = 10 if ready else 5
        with tempfile.TemporaryDirectory() as work:
            result = subprocess.run(
                [BASH, "-s", "--", work, str(interval * len(responses)),
                 "ready" if ready else "delete", "\n".join(responses)],
                cwd=TOOL_DIR, input=_POLL, check=False, capture_output=True,
                encoding="utf-8", timeout=10,
            )
        events = [json.loads(line.removeprefix("@@DEPLOY_JSON@@"))
                  for line in result.stdout.splitlines() if line.startswith("@@DEPLOY_JSON@@")]
        return result, events

    def test_unconfirmed_deletion_fails_on_timeout(self):
        for response in ("000", "403", "500", "200 {", "200 {}", '200 {"items":{}}',
                         '200 {"items":[]}{"items":[{}]}', '200 {"items":[{}]}'):
            with self.subTest(response=response):
                result, events = self._poll(response)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual([e["state"] for e in events if e["event"] == "component"], ["start", "fail"])
                self.assertEqual(events[-1]["status"], "failed")

    def test_empty_response_cannot_reuse_a_previous_list(self):
        result, events = self._poll('503 {"items":[]}', "200")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(events[-1]["status"], "failed")

    def test_waits_for_confirmed_empty_list_after_query_error(self):
        result, events = self._poll("503", '200 {"items":[{}]}', '200 {"items":[]}')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines().count("retry"), 2)
        self.assertEqual([e["state"] for e in events], ["start", "ok"])

    def test_readiness_still_retries_and_checks_images(self):
        pod = {"spec": {"containers": [{"image": "redis:7"}]},
               "status": {"containerStatuses": [{"ready": True}]}}
        current = "200 " + json.dumps({"items": [pod]})
        result, _ = self._poll("503", current.replace("redis:7", "redis:6"), current, ready=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines().count("retry"), 2)
