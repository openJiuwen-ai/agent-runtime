#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAMESPACE="${1:-${NAMESPACE:-jiuwenswarm}}"

command -v oc >/dev/null 2>&1 || { echo "error: oc not found" >&2; exit 1; }
[ -f "$SCRIPT_DIR/ocp-lite-security.yaml" ] || { echo "error: missing ocp-lite-security.yaml" >&2; exit 1; }

echo "==> Deleting cluster resources from namespace ${NAMESPACE}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
sed "s/<<NAMESPACE>>/${NAMESPACE}/g" "$SCRIPT_DIR/ocp-lite-security.yaml" > "$TMP_DIR/ocp-lite-security.yaml"
oc delete -f "$TMP_DIR/ocp-lite-security.yaml" --ignore-not-found

WORKERS="$(oc get nodes -l node-role.kubernetes.io/worker -o name | sed 's#^node/##')"
for node in $WORKERS; do
  echo "==> Removing policy from ${node}"
  oc debug "node/${node}" -- chroot /host /bin/bash -c \
    "semodule -r jiuwenbox_lite || true; rm -f /var/lib/kubelet/seccomp/jiuwenbox-lite.json"
done

echo "Rollback complete."
echo "Remember to clear JIUWENBOX_LITE_SELINUX_TYPE and JIUWENBOX_LITE_SECCOMP_LOCALHOST from .env.custom."
