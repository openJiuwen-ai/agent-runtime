#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/lite-common.sh"
parse_args "$@"
oc get scc jiuwenbox-lite-scc -o json | jq -e '.seccompProfiles | index("localhost/jiuwenbox-lite-seccomp.json") != null' >/dev/null
for ns in ${projects[@]+"${projects[@]}"}; do
  oc -n "$ns" get sa jiuwenbox-lite-sa >/dev/null
  for sa in jiuwenswarm-agent-runtime-sa jiuwenbox-lite-sa; do
    oc -n "$ns" auth can-i use scc/jiuwenbox-lite-scc --as="system:serviceaccount:$ns:$sa"
  done
  if [[ -n $secret ]]; then
    oc -n "$ns" get secret "$secret" >/dev/null
    oc -n "$ns" get sa jiuwenbox-lite-sa -o json |
      jq -e --arg name "$secret" 'any(.imagePullSecrets[]?; .name==$name)' >/dev/null
  fi
done
if [[ $mode != auth-only ]]; then workers verify; fi
echo "All checks passed."
