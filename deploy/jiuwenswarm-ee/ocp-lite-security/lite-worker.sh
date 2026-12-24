#!/usr/bin/env bash
# Executed on the Worker via sudo. Keep privileged staging private.
set -euo pipefail
op=$1 cil=$2 profile=$3
dest=/var/lib/kubelet/seccomp/jiuwenbox-lite.json
work=$(mktemp -d)
trap 'rm -f "$work/jiuwenbox_lite.cil" "$work/profile.json"; rmdir "$work"' EXIT
cd "$work"
modules=$(semodule -lfull)
installed=false
if grep -Eq '^[0-9]+[[:space:]]+jiuwenbox_lite[[:space:]]' <<< "$modules"; then
  installed=true
fi
if [[ $op == rollback ]]; then
  if $installed; then semodule -r jiuwenbox_lite; fi
  rm -f "$dest"
  exit 0
fi
[[ $(getenforce) == Enforcing ]] || exit 1
matches() { [[ -f $1 && $(sha256sum "$1" | cut -d' ' -f1) == "$2" ]]; }
extract_module() {
  # RHCOS writes the CIL to the current directory and reports status on stdout.
  rm -f jiuwenbox_lite.cil
  semodule -c -E jiuwenbox_lite >/dev/null
  [[ -s jiuwenbox_lite.cil ]] || { echo "No CIL exported by semodule" >&2; exit 1; }
}
if $installed; then extract_module; fi
if [[ $op == install ]]; then
  if ! matches jiuwenbox_lite.cil "$cil"; then
    install -m 600 "$4/lite-selinux-policy.cil" jiuwenbox_lite.cil
    matches jiuwenbox_lite.cil "$cil"
    semodule -i jiuwenbox_lite.cil
    extract_module
  fi
  if ! matches "$dest" "$profile"; then
    install -m 600 "$4/lite-seccomp-profile.json" profile.json
    matches profile.json "$profile"
    install -D -m 644 profile.json "$dest"
  fi
fi
matches jiuwenbox_lite.cil "$cil" || { echo "SELinux module missing or differs" >&2; exit 1; }
matches "$dest" "$profile" || { echo "seccomp profile missing or differs" >&2; exit 1; }
