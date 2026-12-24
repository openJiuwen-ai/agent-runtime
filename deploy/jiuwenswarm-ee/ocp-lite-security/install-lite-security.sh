#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lite-common.sh"
parse_args "$@"
if [[ $mode != auth-only ]]; then
  workers install
  resources "" | oc apply -f -
fi
for ns in ${projects[@]+"${projects[@]}"}; do
  oc get scc jiuwenbox-lite-scc >/dev/null
  if [[ -n $config ]]; then
    oc -n "$ns" create secret generic "$secret" --type=kubernetes.io/dockerconfigjson \
      --from-file=".dockerconfigjson=$config" --dry-run=client -o yaml |
      oc -n "$ns" apply --server-side -f -
  fi
  if [[ -n $secret ]]; then
    kind=$(oc -n "$ns" get secret "$secret" -o jsonpath='{.type}')
    [[ $kind == kubernetes.io/dockerconfigjson || $kind == kubernetes.io/dockercfg ]] || die "invalid pull secret type"
  fi
  resources "$ns" | oc -n "$ns" apply -f -
  if [[ -n $secret ]]; then
    oc -n "$ns" secrets link jiuwenbox-lite-sa "$secret" --for=pull
  fi
done
