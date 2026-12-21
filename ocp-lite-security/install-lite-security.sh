#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAMESPACE="${1:-${NAMESPACE:-jiuwenswarm}}"

command -v oc >/dev/null 2>&1 || { echo "error: oc not found" >&2; exit 1; }
for file in scc-and-rbac.yaml lite-selinux-policy.cil lite-seccomp-profile.json; do
  [ -f "$SCRIPT_DIR/$file" ] || { echo "error: missing $file" >&2; exit 1; }
done

echo "==> Applying cluster resources to namespace ${NAMESPACE}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
sed "s/<<NAMESPACE>>/${NAMESPACE}/g" "$SCRIPT_DIR/scc-and-rbac.yaml" > "$TMP_DIR/scc-and-rbac.yaml"
oc apply -f "$TMP_DIR/scc-and-rbac.yaml"

WORKERS="$(oc get nodes -l node-role.kubernetes.io/worker -o name | sed 's#^node/##')"
[ -n "$WORKERS" ] || { echo "error: no worker nodes found" >&2; exit 1; }

CIL_B64="$(base64 < "$SCRIPT_DIR/lite-selinux-policy.cil" | tr -d '\n')"
JSON_B64="$(base64 < "$SCRIPT_DIR/lite-seccomp-profile.json" | tr -d '\n')"

for node in $WORKERS; do
  echo "==> Installing SELinux module on ${node}"
  oc debug "node/${node}" -- chroot /host /bin/bash -c \
    "printf '%s' '$CIL_B64' | base64 -d > /tmp/lite-selinux-policy.cil && semodule -i /tmp/lite-selinux-policy.cil && rm -f /tmp/lite-selinux-policy.cil"

  echo "==> Installing seccomp profile on ${node}"
  oc debug "node/${node}" -- chroot /host /bin/bash -c \
    "mkdir -p /var/lib/kubelet/seccomp && printf '%s' '$JSON_B64' | base64 -d > /var/lib/kubelet/seccomp/jiuwenbox-lite.json && chmod 0644 /var/lib/kubelet/seccomp/jiuwenbox-lite.json"
done

echo "Install complete."
echo "Configure the application with:"
echo "  JIUWENBOX_LITE_SELINUX_TYPE=jiuwenbox_lite.process"
echo "  JIUWENBOX_LITE_SECCOMP_LOCALHOST=jiuwenbox-lite.json"
