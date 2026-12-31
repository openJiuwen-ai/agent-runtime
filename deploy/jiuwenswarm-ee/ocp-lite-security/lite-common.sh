#!/usr/bin/env bash
# Shared CLI and transport for the OCP Lite administration scripts.
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
mode=all
user=core
key=
secret=
config=
projects=()
die() { echo "error: $*" >&2; exit 1; }

parse_args() {
  while (($#)); do
    case "$1" in
      --install-only|--auth-only)
        [[ $mode == all ]] || die "choose one scope"
        mode=${1#--} ;;
      --ssh-user) user=${2:?missing SSH user}; shift ;;
      --ssh-key) key=${2:?missing SSH key}; shift ;;
      --pull-secret) secret=${2:?missing secret name}; shift ;;
      --docker-config) config=${2:?missing Docker config}; shift ;;
      -*) die "unknown option $1" ;;
      *) projects+=("$1") ;;
    esac
    shift
  done
  if [[ ${LITE_AUTH_ONLY:-0} == 1 ]]; then
    [[ $mode != install-only ]] || die "conflicting scopes"
    mode=auth-only
  fi
  [[ $user =~ ^[a-z_][a-z0-9_-]*$ ]] || die "invalid SSH user"
  [[ -z $key || -r $key ]] || die "cannot read SSH key"
  [[ -z $config || ( -f $config && -n $secret ) ]] || die "supply --pull-secret NAME and a readable Docker config"
  [[ -z $secret || $secret =~ ^[a-z0-9][a-z0-9.-]*$ ]] || die "invalid Secret name"
  if [[ $mode == install-only ]]; then
    [[ ${#projects[@]} == 0 && -z $secret ]] || die "no project arguments with --install-only"
  elif ((${#projects[@]} == 0)); then
    projects=("${NAMESPACE:-jiuwenswarm}")
  fi
  # Bash before 4.4 treats empty arrays as unbound under nounset.
  local ns
  for ns in ${projects[@]+"${projects[@]}"}; do
    [[ $ns =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ && ${#ns} -le 63 ]] || die "invalid namespace"
  done
}

resources() {
  local ns=$1
  if [[ -n $ns ]]; then
    NS=$ns yq '.items |= map(select(.kind != "SecurityContextConstraints")) | .items[].metadata.namespace = strenv(NS) | (.items[] | select(.kind == "RoleBinding") | .subjects[].namespace) = strenv(NS)' "$ROOT/scc-and-rbac.yaml"
  else
    yq '.items[] | select(.kind == "SecurityContextConstraints")' "$ROOT/scc-and-rbac.yaml"
  fi
}

worker() (
  set -eu
  local ip=$1 op=$2 tmp='' dest dest_scp opts
  [[ $ip =~ ^[0-9a-fA-F:.]+$ ]] || die "invalid Worker InternalIP"
  dest="$user@$ip"
  opts=(-o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10 -o ServerAliveInterval=10 -o ServerAliveCountMax=2)
  if [[ -n $key ]]; then opts+=(-i "$key" -o IdentitiesOnly=yes); fi
  remote() { timeout 120 ssh "${opts[@]}" "$dest" "$@"; }
  echo "==> $op on $ip"
  if [[ $op == install ]]; then
    tmp=$(remote 'mktemp -d /tmp/jiuwenbox.XXXXXXXXXX' </dev/null)
    [[ $tmp =~ ^/tmp/jiuwenbox\.[a-zA-Z0-9]{10}$ ]] || die "invalid staging directory"
    trap 'remote "rm -f $tmp/jiuwenbox-lite-selinux.cil $tmp/jiuwenbox-lite-seccomp.json && rmdir $tmp" </dev/null' EXIT
    if [[ $ip == *:* ]]; then dest_scp="$user@[$ip]"; else dest_scp=$dest; fi
    timeout 60 scp -q "${opts[@]}" "$ROOT"/jiuwenbox-lite-{selinux.cil,seccomp.json} "$dest_scp:$tmp/"
  fi
  remote "sudo -n bash -s -- $op $cil $profile $tmp" < "$ROOT/lite-worker.sh"
)

workers() {
  local list ip cil profile
  cil=$(sha256sum "$ROOT/jiuwenbox-lite-selinux.cil" | cut -d' ' -f1)
  profile=$(sha256sum "$ROOT/jiuwenbox-lite-seccomp.json" | cut -d' ' -f1)
  list=$(oc get nodes -l node-role.kubernetes.io/worker -o json |
    jq -er 'if (.items|length)==0 then error("no Workers") else .items[] |
      ([.status.addresses[] | select(.type=="InternalIP") | .address][0] // error("missing InternalIP")) end')
  while read -r ip; do worker "$ip" "$1"; done <<< "$list"
}
