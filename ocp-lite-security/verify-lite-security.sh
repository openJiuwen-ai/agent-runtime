#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAMESPACE="${1:-${NAMESPACE:-jiuwenswarm}}"

command -v oc >/dev/null 2>&1 || { echo "error: oc not found" >&2; exit 1; }
for file in scc-and-rbac.yaml lite-seccomp-profile.json; do
  [ -f "$SCRIPT_DIR/$file" ] || { echo "error: missing $file" >&2; exit 1; }
done

echo "==> Checking cluster resources"
oc get scc jiuwenbox-lite-scc >/dev/null
oc get rolebinding jiuwenbox-lite-scc-use -n "$NAMESPACE" >/dev/null
oc get rolebinding jiuwenbox-lite-scc-use -n "$NAMESPACE" -o yaml | grep -q 'jiuwenswarm-agent-runtime-sa'
oc get scc jiuwenbox-lite-scc -o jsonpath='{.seccompProfiles}' | grep -q 'localhost/jiuwenbox-lite.json'
echo "cluster resources: OK"

LOCAL_SHA="$(sha256sum "$SCRIPT_DIR/lite-seccomp-profile.json" | awk '{print $1}')"
WORKERS="$(oc get nodes -l node-role.kubernetes.io/worker -o name | sed 's#^node/##')"
[ -n "$WORKERS" ] || { echo "error: no worker nodes found" >&2; exit 1; }

for node in $WORKERS; do
  echo "==> Checking ${node}"
  oc debug "node/${node}" -- chroot /host /bin/bash -c \
    "semodule -l | grep -q '^jiuwenbox_lite' && test -s /var/lib/kubelet/seccomp/jiuwenbox-lite.json"
  REMOTE_SHA="$(oc debug "node/${node}" -- chroot /host /bin/bash -c \
    "sha256sum /var/lib/kubelet/seccomp/jiuwenbox-lite.json" | grep -E '^[0-9a-f]{64}' | tail -1)"
  [ "$LOCAL_SHA" = "$REMOTE_SHA" ] || { echo "error: seccomp SHA mismatch on ${node}" >&2; exit 1; }
  echo "  SELinux module: OK"
  echo "  seccomp profile: OK (${REMOTE_SHA})"
done

echo "All checks passed."
