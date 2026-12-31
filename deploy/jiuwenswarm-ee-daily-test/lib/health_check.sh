#!/usr/bin/env bash
# Step 4 runs before the first managed Memory configuration can be published.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source ./conf/config.env

c_info() { printf "\033[36m[INFO]\033[0m %s\n" "$*"; }
c_ok()   { printf "\033[32m[ OK ]\033[0m %s\n" "$*"; }
c_err()  { printf "\033[31m[ERR ]\033[0m %s\n" "$*" >&2; }

# Inspect one snapshot. Exit 2 for image errors and 3 while waiting for pods.
check_pods() {
  kubectl get pods -n "$NAMESPACE" -o json | python3 -c '
import json
import sys

try:
    pods = json.load(sys.stdin)["items"]
except (ValueError, KeyError, TypeError):
    sys.exit(1)
if not pods:
    sys.exit(3)

blocked = []
waiting = []
warnings = []
rows = []
image_error = False
for pod in pods:
    meta, spec = pod["metadata"], pod["spec"]
    name = meta["name"]
    status = pod.get("status", {})
    phase = "Terminating" if meta.get("deletionTimestamp") else status.get("phase", "Unknown")
    states = {s["name"]: s for s in status.get("containerStatuses", [])}
    all_states = [*states.values(), *status.get("initContainerStatuses", [])]
    reasons = [s.get("state", {}).get("waiting", {}).get("reason") for s in all_states]
    reasons = [r for r in reasons if r]
    if any(r in ("ImagePullBackOff", "ErrImagePull", "InvalidImageName") for r in reasons):
        image_error = True

    # Restartable init containers are sidecars and must also be ready.
    containers = {c["name"]: c for c in spec["containers"]}
    expected = set(containers)
    expected.update(c["name"] for c in spec.get("initContainers", []) if c.get("restartPolicy") == "Always")
    unready = expected - {s["name"] for s in all_states if s.get("ready") is True}
    total = len(expected)
    ready = total - len(unready)
    ip, node = status.get("podIP", "-"), spec.get("nodeName", "-")
    row = f"{name}\t{ready}/{total}\t{phase}\t{ip}\t{node}"
    rows.append(row)

    # Only the managed container may wait for publication. Its startup probe checks port 8138.
    if meta.get("labels", {}).get("app") == "jiuwenswarm-agent-memory":
        env = containers.get("agent-memory", {}).get("env", [])
        managed = any(e["name"] == "AGENT_RUNTIME_URL" and (e.get("value") or "").strip() for e in env)
        memory = states.get("agent-memory", {})
        restarts = memory.get("restartCount", 0)
        if managed and restarts > 0:
            warnings.append(f"[WARN] {name}/agent-memory restartCount={restarts}")
        if (managed and unready == {"agent-memory"} and memory.get("started") is True
                and memory.get("state", {}).get("running", {}).get("startedAt")):
            waiting.append(name)
            unready.clear()

    if phase != "Running" or reasons or unready or not total:
        blocked.append(" ".join([row, *sorted(unready), *reasons]))

if blocked:
    print("Pods not ready", *blocked, *warnings, sep="\n    ")
    sys.exit(2 if image_error else 3)
print(f"Health check passed ({len(pods) - len(waiting)}/{len(pods)} pods ready)")
for name in waiting:
    print(f"[INFO] {name}/agent-memory control port :8138 is ready, waiting for configuration "
          "in step 6 before serving on :8137 and becoming Ready")
for warning in warnings:
    print(warning)
print("NAME\tREADY\tSTATUS\tIP\tNODE", *rows, sep="\n")
'
}

printf "\n\033[1;35m==== 4. Health check for %s (timeout %ss) ====\033[0m\n" "$NAMESPACE" "$HEALTH_TIMEOUT"
deadline=$(( SECONDS + HEALTH_TIMEOUT ))
last_report=""
spin='|/-\'; i=0
while [ "$SECONDS" -lt "$deadline" ]; do
  delay=5
  report="$(check_pods)"
  case $? in
    0) printf "\r\033[K"; c_ok "$report"; exit 0 ;;
    2) c_err "Image pull failed"; printf "%s\n" "$report"; exit 2 ;;
    3)
      if [ -z "$report" ]; then
        report="Waiting for pods to be created"
        delay=3
      fi ;;
    *) report="Failed to read pod status from Kubernetes" ;;
  esac
  if [ "$report" != "$last_report" ]; then
    printf "\r\033[K"; c_info "$report"
    last_report="$report"
  else
    printf "\r\033[36m[INFO]\033[0m Waiting for pods... %s   " "${spin:i%4:1}"; i=$((i+1))
  fi
  sleep "$delay"
done

c_err "Health check timed out"
printf "%s\n" "$last_report"
exit 1
