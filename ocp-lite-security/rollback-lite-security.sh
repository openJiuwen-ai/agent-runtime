#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lite-common.sh"
parse_args "$@"
# Namespace rollback never removes the shared profile or registry credentials.
if [[ $mode != install-only ]]; then
  echo "Project rollback only. Shared SCC and Worker policies are retained. Use --install-only for cluster removal." >&2
fi
for ns in ${projects[@]+"${projects[@]}"}; do
  resources "$ns" | oc -n "$ns" delete --ignore-not-found -f -
done
if [[ $mode == install-only ]]; then
  oc get rolebindings -A -o json |
    jq -e 'all(.items[]; .roleRef.name != "jiuwenbox-lite-scc-use")' >/dev/null ||
    die "check remaining Lite role bindings before uninstalling"
  oc delete scc jiuwenbox-lite-scc --ignore-not-found
  workers rollback
fi
