#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lite-common.sh"
parse_args "$@"
# Namespace rollback never removes the shared profile or registry credentials.
for ns in "${projects[@]}"; do
  resources "$ns" | oc -n "$ns" delete --ignore-not-found -f -
done
if [[ $mode == install-only ]]; then
  oc get rolebindings -A -o json |
    jq -e 'all(.items[]; .roleRef.name != "jiuwenbox-lite-scc-use")' >/dev/null ||
    die "check remaining Lite role bindings before uninstalling"
  oc delete scc jiuwenbox-lite-scc --ignore-not-found
  workers rollback
fi
